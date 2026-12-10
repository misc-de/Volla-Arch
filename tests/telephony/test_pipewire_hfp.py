# PipeWire's hands-free gateway as built (pipewire-audio-plinius: pinned commit + our patches, from
# the source cache), with a headset's voice assistant key in mind.
#
# A phone with two SIM slots and one SIM shows the gateway two modems (ofono2mm), the empty slot's
# in state FAILED. The gateway took whichever GetManagedObjects listed first: with the empty slot,
# headsets and cars were told there is no network (+CIND service 0) and their commands got
# ERROR (patch 0005). modemmanager.c runs in hfp_modem_harness against fake_modemmanager.py.
#
# A headset's AT+BVRA=1 (patch 0004) came after the checks for a modem and its network: without
# them it got ERROR and the voice assistant never heard of it. The gateway's AT command parser
# runs in hfp_bvra_harness against fake_assistant.py, with and without modem and network.

import json
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

HERE = Path(__file__).parent
FAKE = HERE / "fake_modemmanager.py"
ASSISTANT = HERE / "fake_assistant.py"
HEADSET = "00:11:22:33:44:55"  # the harness's device address
REGISTERED, INITIALIZING, FAILED = 8, 1, -1
SIM = {"path": "/org/freedesktop/ModemManager1/Modem/0", "device": "/ril_0", "quality": 80}
EMPTY = {"path": "/org/freedesktop/ModemManager1/Modem/1", "device": "/ril_1", "quality": 0}
# What the bluez5 plugin is built with in the package (meson options of build())
CONFIG_H = """\
#define HAVE_BLUEZ_5_BACKEND_NATIVE 1
#define HAVE_BLUEZ_5_BACKEND_NATIVE_MM 1
#define HAVE_BLUEZ_5_BACKEND_HSP_NATIVE 1
#define HAVE_BLUEZ_5_BACKEND_HFP_NATIVE 1
"""


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("pipewire-hfp")
    try:
        r = run_prepare("pipewire-audio-plinius", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src" / "pipewire"
    shutil.rmtree(work, ignore_errors=True)


def build(tree, d, name, pkgs):
    (d / "config.h").write_text(CONFIG_H)
    flags = [f"-I{d}", f"-I{tree}/spa/include", f"-I{tree}/spa/include-private",
             f"-I{tree}/spa/plugins/bluez5", "-lm"]
    return compile_c(d / name, [HERE / "c" / f"{name}.c"], flags=flags, pkgs=pkgs)


@pytest.fixture(scope="module")
def harness(tree, tmp_path_factory):
    return build(tree, tmp_path_factory.mktemp("hfp-modem"), "hfp_modem_harness",
                 ("dbus-1", "ModemManager"))


@pytest.fixture(scope="module")
def bvra(tree, tmp_path_factory):
    return build(tree, tmp_path_factory.mktemp("hfp-bvra"), "hfp_bvra_harness",
                 ("dbus-1", "ModemManager", "bluez"))


class Bus:
    """A dbus-daemon of the test's own: its socket in tmp, nothing activatable."""

    def __init__(self, d):
        if shutil.which("dbus-daemon") is None:
            pytest.skip("no dbus-daemon")
        conf = d / "bus.conf"
        conf.write_text(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={d / "bus"}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
""")
        self.proc = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork", "--print-address"],
                                     stdout=subprocess.PIPE, text=True,
                                     env={"PATH": "/usr/bin:/bin", "HOME": str(d)})
        self.address = self.proc.stdout.readline().strip()
        assert self.address.startswith("unix:"), "dbus-daemon gave no address"

    def stop(self):
        self.proc.send_signal(signal.SIGTERM)
        self.proc.wait(timeout=10)


def run(harness, tmp_path, modems, fail_later=None, ms=800):
    """The gateway's events while the fake ModemManager lists modems (in that order); fail_later
    turns that modem FAILED once listed. Returns (event lines, number of GetManagedObjects)."""
    bus = Bus(tmp_path)
    log = tmp_path / "calls"
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"log": str(log), "modems": modems, "fail_later": fail_later,
                                "delay_ms": 200}))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address}
    fake = subprocess.Popen([sys.executable, "-I", str(FAKE), str(spec)], stdout=subprocess.PIPE,
                            text=True, env=env)
    try:
        assert fake.stdout.readline().strip() == "READY"
        r = subprocess.run([str(harness), str(ms)], capture_output=True, text=True, env=env,
                           timeout=30)
        assert r.returncode == 0, r.stderr
        calls = log.read_text().split() if log.exists() else []
        return r.stdout.split("\n")[:-1], len(calls)
    finally:
        fake.terminate()
        fake.wait(timeout=10)
        bus.stop()


def modem(base, state):
    return {**base, "state": state}


def test_the_sim_slot_is_taken_when_the_empty_slot_comes_first(harness, tmp_path):
    events, listed = run(harness, tmp_path, [modem(EMPTY, FAILED), modem(SIM, REGISTERED)])
    assert f"modem {SIM['path']}" in events
    assert f"modem {EMPTY['path']}" not in events
    assert "service 1" in events and "signal 4" in events
    assert events[-1] == "available 1"
    assert listed == 1


def test_the_sim_slot_is_kept_when_it_comes_first(harness, tmp_path):
    events, _ = run(harness, tmp_path, [modem(SIM, REGISTERED), modem(EMPTY, FAILED)])
    assert [e for e in events if e.startswith("modem ")] == ["modem -", f"modem {SIM['path']}"]
    assert "service 1" in events
    assert events[-1] == "available 1"


def test_a_modem_that_fails_after_it_was_taken_gives_way(harness, tmp_path):
    """Found while still starting up, the empty slot is taken; once it is FAILED the gateway
    lists the modems again and takes the one with the SIM."""
    events, listed = run(harness, tmp_path, [modem(EMPTY, INITIALIZING), modem(SIM, REGISTERED)],
                         fail_later=EMPTY["path"])
    modems = [e for e in events if e.startswith("modem ")]
    assert modems == ["modem -", f"modem {EMPTY['path']}", "modem -", f"modem {SIM['path']}"]
    assert listed == 2
    let_go = len(events) - 1 - events[::-1].index("modem -")
    assert "service 1" in events[let_go:] and "service 1" not in events[:let_go]
    assert events[-1] == "available 1"


def test_no_modem_when_the_only_one_failed(harness, tmp_path):
    events, _ = run(harness, tmp_path, [modem(EMPTY, FAILED)])
    assert [e for e in events if e.startswith("modem ")] == ["modem -"]
    assert "service 1" not in events
    assert events[-1] == "available 0"


def headset(bvra, tmp_path, modem_present, network, *commands, assistant=True):
    """The gateway's replies to a headset's commands, and what the voice assistant heard."""
    bus = Bus(tmp_path)
    log = tmp_path / "assistant"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address}
    fake = None
    try:
        if assistant:
            fake = subprocess.Popen([sys.executable, "-I", str(ASSISTANT), str(log)],
                                    stdout=subprocess.PIPE, text=True, env=env)
            assert fake.stdout.readline().strip() == "READY"
        r = subprocess.run([str(bvra), str(int(modem_present)), str(int(network)), *commands],
                           capture_output=True, text=True, env=env, timeout=30)
        assert r.returncode == 0, r.stderr
        replies = dict(line.split(" -> ", 1) for line in r.stdout.splitlines())
        heard = []
        if fake:
            # The signals are on their way when the harness ends; the assistant writes them down
            deadline = time.monotonic() + 5
            want = sum(1 for c in commands if c.startswith("AT+BVRA="))
            while time.monotonic() < deadline:
                heard = log.read_text().splitlines() if log.exists() else []
                if len(heard) >= want:
                    break
                time.sleep(0.05)
            time.sleep(0.2)  # nothing more than expected comes either
            heard = log.read_text().splitlines() if log.exists() else []
        return replies, heard
    finally:
        if fake:
            fake.terminate()
            fake.wait(timeout=10)
        bus.stop()


@pytest.mark.parametrize("modem_present,network", [(False, False), (True, False), (True, True)],
                         ids=["no modem", "modem without network", "modem with network"])
def test_the_headset_key_reaches_the_assistant(bvra, tmp_path, modem_present, network):
    """As on the phone with the empty SIM slot taken (modem, no network): the call commands still
    get ERROR there, voice recognition goes to the assistant all the same."""
    replies, heard = headset(bvra, tmp_path, modem_present, network, "AT+BVRA=1", "AT+BVRA=0", "ATA")
    assert replies["AT+BVRA=1"] == "OK"
    assert replies["AT+BVRA=0"] == "OK"
    assert heard == [f"{HEADSET} on", f"{HEADSET} off"]
    if not network:
        assert replies["ATA"] == "ERROR"


def test_the_headset_learns_when_no_assistant_runs(bvra, tmp_path):
    replies, _ = headset(bvra, tmp_path, False, False, "AT+BVRA=1", assistant=False)
    assert replies["AT+BVRA=1"] == "ERROR"


def test_a_second_start_is_not_passed_on(bvra, tmp_path):
    """The key pressed while the assistant already listens: OK, but no second signal."""
    replies, heard = headset(bvra, tmp_path, True, True, "AT+BVRA=1", "AT+BVRA=1")
    assert replies["AT+BVRA=1"] == "OK"
    assert heard == [f"{HEADSET} on"]


def test_enhanced_voice_recognition_is_left_to_the_parser(bvra, tmp_path):
    """AT+BVRA=2 (enhanced voice recognition) is not offered: the caller answers ERROR."""
    replies, heard = headset(bvra, tmp_path, True, True, "AT+BVRA=2")
    assert replies["AT+BVRA=2"] == "unhandled"
    assert heard == []
