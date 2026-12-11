# tools/bus-audit.sh with its logger (runs on the phone as root) and its report: the inventory of
# who uses oFono and ModemManager on the system bus and which Wayland clients bind phoc's
# privileged globals (docs/PLAN-SANDBOX.md B2, phoc log week). The logger watches a private
# dbus-daemon of the test with stand-ins for oFono and ModemManager; phoc's journal lines come
# from a file; bus-audit.sh talks to a fake ssh and sudo.

import base64
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from conftest import TOOLS, load_script

gi = pytest.importorskip("gi")
from gi.repository import Gio, GLib  # noqa: E402

LOGGER = TOOLS / "bus-audit-logger.py"
CONTROL = TOOLS / "bus-audit.sh"
audit = load_script(LOGGER, "bus_audit_logger")

BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>{listen}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""

# Owns the names it is given and answers every call with an error, as a busy oFono might
OWNER = r"""
import sys
from gi.repository import Gio, GLib
bus = Gio.DBusConnection.new_for_address_sync(sys.argv[1],
    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
for name in sys.argv[2:]:
    bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                  "RequestName", GLib.Variant("(su)", (name, 4)), None, 0, -1, None)
print(bus.get_unique_name(), flush=True)
GLib.MainLoop().run()
"""

PHOC_LINES = """\
Privileged globals: mode log from /usr/share/phoc/plinius-privileged.conf, 4 profiles allowed
Client not on the list binds zwlr_screencopy_manager_v1: pid 4711, exe /home/someone/.local/bin/grab, label unconfined
Client not on the list binds zwp_virtual_keyboard_manager_v1: pid 4712, exe /usr/bin/wtype, label plinius.x (complain)
Client not on the list binds zwlr_screencopy_manager_v1: pid 4713, exe /home/someone/.local/bin/grab, label unconfined
"""


class PrivateBus:
    def __init__(self, tmp):
        sock = Path(tmp) / "bus"
        listen = (f"unix:path={sock}" if len(str(sock)) < 100
                  else f"unix:abstract=busaudit-{uuid.uuid4().hex}")
        conf = Path(tmp) / "bus.conf"
        conf.write_text(BUS_CONFIG.format(listen=listen))
        self.proc = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork",
                                      "--print-address"], stdout=subprocess.PIPE, text=True)
        self.address = self.proc.stdout.readline().strip()
        assert self.address

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)


@pytest.fixture
def bus(tmp_path):
    b = PrivateBus(tmp_path)
    procs = []

    def own(*names):
        p = subprocess.Popen([sys.executable, "-I", "-c", OWNER, b.address, *names],
                             stdout=subprocess.PIPE, text=True)
        procs.append(p)
        return p.stdout.readline().strip()
    b.own = own
    yield b
    for p in procs:
        p.kill()
        p.wait()
    b.close()


def client(address):
    return Gio.DBusConnection.new_for_address_sync(
        address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
        Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)


def call(conn, dest, path, iface, member, args=None):
    try:
        conn.call_sync(dest, path, iface, member, args, None, Gio.DBusCallFlags.NONE, 2000, None)
    except GLib.Error:
        pass  # the stand-ins answer every call with an error; the call was made


class Logger:
    def __init__(self, tmp_path, bus_address, until=None, **extra):
        self.dir = tmp_path / "log"
        self.dir.mkdir(exist_ok=True)
        (self.dir / "until").write_text(f"{until or int(time.time()) + 3600}\n")
        journal = tmp_path / "phoc.txt"
        journal.write_text(PHOC_LINES)
        env = {k: v for k, v in os.environ.items() if not k.startswith("BUSAUDIT_")}
        env.update({"BUSAUDIT_DIR": str(self.dir), "BUSAUDIT_BUS": bus_address,
                    "BUSAUDIT_JOURNAL": f"sh -c 'cat {journal}; exec sleep 600'",
                    "BUSAUDIT_FLUSH": "0.3", "BUSAUDIT_CHECK": "0.1", **extra})
        self.proc = subprocess.Popen([sys.executable, "-I", str(LOGGER)], env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def text(self):
        return "".join(p.read_text() for p in sorted(self.dir.glob("busaudit-*.txt")))

    def wait_for(self, needle, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if needle in self.text():
                return
            assert self.proc.poll() is None, self.proc.communicate()
            time.sleep(0.05)
        raise AssertionError(f"{needle!r} not in\n{self.text()}")

    def finish(self, timeout=10):
        out, err = self.proc.communicate(timeout=timeout)
        return self.proc.returncode, err

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def started(logger):
    logger.wait_for("# start ")
    logger.wait_for("N ", timeout=10)  # the journal's lines: the logger is ready
    time.sleep(0.3)


def test_logs_who_calls_ofono_and_modemmanager_without_arguments(tmp_path, bus):
    ofono = bus.own("org.ofono")
    bus.own("org.freedesktop.ModemManager1")
    bus.own("org.example.Other")
    log = Logger(tmp_path, bus.address)
    try:
        started(log)
        c = client(bus.address)
        call(c, "org.ofono", "/ril_0", "org.ofono.VoiceCallManager", "Dial",
             GLib.Variant("(ss)", ("+4915112345678", "")))
        call(c, "org.ofono", "/", "org.ofono.Manager", "GetModems")
        # A GDBus proxy calls the unique name of the owner, not the well-known one
        call(c, ofono, "/", "org.ofono.Manager", "GetModems")
        call(c, "org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1",
             "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
        call(c, "org.example.Other", "/", "org.example.Other", "Secret")
        log.wait_for("org.freedesktop.DBus.ObjectManager.GetManagedObjects")
        log.wait_for("C ")
        (log.dir / "until").write_text(f"{int(time.time()) - 1}\n")
        rc, err = log.finish()
        assert rc == 0, err
    finally:
        log.kill()
    text = log.text()
    me = f"uid={os.getuid()} "
    assert f"bus org.ofono org.ofono.VoiceCallManager.Dial {me}" in text
    assert f"bus org.freedesktop.ModemManager1 org.freedesktop.DBus.ObjectManager.GetManagedObjects {me}" in text
    exe = os.path.realpath(sys.executable)
    assert f"exe={exe} " in text
    # GetModems twice: once by name, once by the owner's unique name, both counted for oFono
    getmodems = [ln for ln in text.splitlines() if ln.startswith("C ") and "GetModems" in ln]
    assert sum(int(ln.split()[2]) for ln in getmodems) == 2
    assert [ln for ln in text.splitlines() if ln.startswith("N ") and "GetModems" in ln].__len__() == 1
    assert "+4915112345678" not in text and "Secret" not in text and "org.example" not in text
    assert "wayland phoc zwlr_screencopy_manager_v1 exe=~/.local/bin/grab label=unconfined" in text
    assert "wayland phoc zwp_virtual_keyboard_manager_v1 exe=/usr/bin/wtype label=plinius.x(complain)" in text
    assert "someone" not in text and "4711" not in text
    assert text.splitlines()[-1].endswith("until reached")


def test_a_caller_gone_before_the_bus_said_who(tmp_path, bus):
    bus.own("org.ofono")
    log = Logger(tmp_path, bus.address)
    try:
        started(log)
        # Send and hang up at once: the logger's question about the sender comes too late
        c = client(bus.address)
        msg = Gio.DBusMessage.new_method_call("org.ofono", "/", "org.ofono.Manager", "GetModems")
        msg.set_flags(Gio.DBusMessageFlags.NO_REPLY_EXPECTED)
        c.send_message(msg, Gio.DBusSendMessageFlags.NONE)
        c.flush_sync(None)
        c.close_sync(None)
        log.wait_for("org.ofono.Manager.GetModems")
    finally:
        log.kill()
    line = next(ln for ln in log.text().splitlines() if "GetModems" in ln)
    assert line.endswith("uid=? label=- exe=gone unit=-") or f"uid={os.getuid()}" in line


def test_stops_on_sigterm_and_writes_the_counts(tmp_path, bus):
    bus.own("org.ofono")
    log = Logger(tmp_path, bus.address, BUSAUDIT_FLUSH="3600")
    try:
        started(log)
        call(client(bus.address), "org.ofono", "/", "org.ofono.Manager", "GetModems")
        log.wait_for("N ", timeout=5)
        log.wait_for("GetModems")
        log.proc.send_signal(signal.SIGTERM)
        rc, err = log.finish()
        assert rc == 0, err
    finally:
        log.kill()
    text = log.text()
    assert any(ln.startswith("C ") and " 1 bus org.ofono org.ofono.Manager.GetModems " in ln
               for ln in text.splitlines())
    assert text.splitlines()[-1].endswith("stopped")


def test_a_lost_bus_ends_with_status_1_for_systemd_to_restart(tmp_path, bus):
    log = Logger(tmp_path, bus.address)
    try:
        started(log)
        bus.close()
        rc, _ = log.finish()
    finally:
        log.kill()
    assert rc == 1
    assert log.text().splitlines()[-1].endswith("lost bus")


def test_a_journal_that_cannot_start_ends_with_status_1(tmp_path, bus):
    log = Logger(tmp_path, bus.address, BUSAUDIT_JOURNAL="/nonexistent/journalctl")
    try:
        log.wait_for("# end ")
        rc, _ = log.finish()
    finally:
        log.kill()
    assert rc == 1 and "lost journal" in log.text()


def test_a_journalctl_that_ends_is_started_again(tmp_path, bus, monkeypatch):
    # In this process: a journalctl that ends twice, then the loop is cut short
    runs = []
    sleeps = []

    class Stop(Exception):
        pass

    def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            raise Stop
    monkeypatch.setattr(audit.time, "sleep", fake_sleep)
    counted = []
    a = audit.Audit.__new__(audit.Audit)
    a.log = type("L", (), {"count": lambda self, k: counted.append(k)})()
    lines = tmp_path / "lines.txt"
    lines.write_text(PHOC_LINES)
    with pytest.raises(Stop):
        a.journal(["sh", "-c", f"cat {lines}; echo run >> {tmp_path / 'runs'}"])
    runs = (tmp_path / "runs").read_text().split()
    assert runs == ["run", "run"] and sleeps == [10, 10]
    assert len(counted) == 6


def test_no_bus_ends_with_status_1(tmp_path):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / "until").write_text(f"{int(time.time()) + 60}\n")
    env = dict(os.environ, BUSAUDIT_DIR=str(log_dir),
               BUSAUDIT_BUS=f"unix:path={tmp_path}/nobus")
    r = subprocess.run([sys.executable, "-I", str(LOGGER)], env=env, capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 1
    text = "".join(p.read_text() for p in log_dir.glob("busaudit-*.txt"))
    assert "cannot watch the bus: Error" in text


@pytest.mark.parametrize("until", [None, "", "x", "1"])
def test_nothing_to_do_without_time_left(tmp_path, until):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    if until is not None:
        (log_dir / "until").write_text(until)
    env = dict(os.environ, BUSAUDIT_DIR=str(log_dir), BUSAUDIT_BUS="unix:path=/nonexistent")
    r = subprocess.run([sys.executable, "-I", str(LOGGER)], env=env, capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0 and "nothing to do" in r.stdout
    assert list(log_dir.glob("busaudit-*")) == []


# --- helpers ---

def test_words_labels_homes_and_units():
    assert audit.word("  a b\tc ") == "a_b_c" and audit.word("") == "-"
    assert audit.home_tilde("/home/someone/bin/x") == "~/bin/x"
    assert audit.home_tilde("/home/someone") == "~"
    assert audit.home_tilde("/usr/bin/x") == "/usr/bin/x"
    assert audit.label_word(b"plinius.ai (enforce)\0") == "plinius.ai(enforce)"
    assert audit.label_word("unconfined\n") == "unconfined"
    assert audit.label_word(None) == "-" and audit.label_word(b"") == "-"
    assert audit.label_word(list(b"plinius.ssh (complain)\0")) == "plinius.ssh(complain)"
    assert audit.unit_of("0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
                         "app-gnome-org.gnome.Calls-4711.scope\n") == "app-gnome-org.gnome.Calls.scope"
    assert audit.unit_of("0::/system.slice/ModemManager.service") == "ModemManager.service"
    assert audit.unit_of("0::/\n") == "-"
    assert audit.unit_of("1:name=systemd:/x\n") == "-"


def test_wayland_key():
    assert audit.wayland_key("Privileged globals: mode log") is None
    assert audit.wayland_key("Client not on the list binds zwlr_data_control_manager_v1: pid -1, "
                             "exe unknown, label unknown\n") == \
        "wayland phoc zwlr_data_control_manager_v1 exe=unknown label=unknown"


def test_process_identity_from_proc(tmp_path):
    proc = tmp_path / "proc"
    p = proc / "42"
    (p / "attr").mkdir(parents=True)
    os.symlink("/home/someone/.local/bin/app", p / "exe")
    (p / "cgroup").write_text("0::/system.slice/foo.service\n")
    (p / "attr" / "current").write_bytes(b"plinius.chatty (enforce)\n")
    assert audit.process_identity(42, 1000, None, str(proc)) == \
        "uid=1000 label=plinius.chatty(enforce) exe=~/.local/bin/app unit=foo.service"
    assert audit.process_identity(42, 1000, b"plinius.ssh (complain)\0", str(proc)) == \
        "uid=1000 label=plinius.ssh(complain) exe=~/.local/bin/app unit=foo.service"
    assert audit.process_identity(7, 0, None, str(proc)) == "uid=0 label=- exe=gone unit=-"


def test_owner_changes_and_forgetting_callers():
    a = audit.Audit.__new__(audit.Audit)
    a.owners, a.who, a.pending = {":1.5": "org.ofono"}, {":1.9": "x", ":1.7": "y"}, {":1.7": [1]}

    def changed(*params):
        a.owner_changed(None, None, None, None, None, GLib.Variant("(sss)", params))
    changed("org.ofono", ":1.5", ":1.8")
    assert a.owners == {":1.8": "org.ofono"}
    changed("org.ofono", ":1.8", "")
    assert a.owners == {}
    changed(":1.9", ":1.9", "")
    changed(":1.7", ":1.7", "")   # an answer about it is still due: kept
    changed("org.other", "", ":1.3")
    assert a.who == {":1.7": "y"}


# --- report ---

def log_file(tmp_path, name, lines):
    p = tmp_path / name
    p.write_text("".join(ln + "\n" for ln in lines))
    return p


def test_report_sums_per_caller(tmp_path):
    who = "uid=1000 label=unconfined exe=/usr/bin/x unit=app.scope"
    a = log_file(tmp_path, "a.txt", [
        "# start 2026-12-10T19:00:00+0100 names=org.ofono",
        f"N 2026-12-10T19:00:01+0100 bus org.ofono org.ofono.Manager.GetModems {who}",
        f"C 2026-12-10T20:00:00+0100 3 bus org.ofono org.ofono.Manager.GetModems {who}",
        "N 2026-12-10T19:00:02+0100 wayland phoc zwlr_screencopy_manager_v1 exe=/usr/bin/grim label=unconfined",
        "# end 2026-12-10T20:00:00+0100 stopped",
        "C broken line",
    ])
    b = log_file(tmp_path, "b.txt", [
        "# start 2026-12-11T08:00:00+0100 names=org.ofono",
        f"N 2026-12-11T08:00:01+0100 bus org.ofono org.ofono.Manager.GetModems {who}",
        f"C 2026-12-11T09:00:00+0100 4 bus org.ofono org.ofono.Manager.GetModems {who}",
        f"C 2026-12-11T09:00:00+0100 1 bus org.ofono org.ofono.VoiceCallManager.Dial {who}",
    ])
    import io
    out = io.StringIO()
    assert audit.report([a, b], out) == 0
    text = out.getvalue()
    assert text.startswith("2 files, 2 runs, 3 callers and methods")
    assert f"bus org.ofono  {who}" in text
    assert "       7  org.ofono.Manager.GetModems  (first 2026-12-10T19:00:01+0100)" in text
    assert text.index("bus org.ofono") < text.index("wayland phoc")  # most calls first
    assert "       1  org.ofono.VoiceCallManager.Dial  (first -)" in text
    # Seen, but the run ended before its first count: still listed, with 0
    assert ("wayland phoc  exe=/usr/bin/grim label=unconfined\n"
            "         0  zwlr_screencopy_manager_v1  (first 2026-12-10T19:00:02+0100)") in text


def test_report_from_the_command_line(tmp_path):
    a = log_file(tmp_path, "a.txt", ["# start x names=org.ofono"])
    r = subprocess.run([sys.executable, "-I", str(LOGGER), "--report", str(a)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "1 files, 1 runs, 0 callers" in r.stdout


# --- bus-audit.sh against a fake ssh ---

STAGING = "/var/tmp/busaudit-fetch.Ab12"

# The phone has no root login: what needs root comes as "echo BASE64 | base64 -d | sudo sh -eu"
FAKE_SSH = r"""
cmd=${@: -1}
case $cmd in
	"echo "*" | base64 -d | sudo sh -eu")
		script=$(sed 's/^echo \([^ ]*\) .*/\1/' <<< "$cmd" | base64 -d)
		case $script in
			*busaudit-fetch*)
				[ -z "${NO_LOG:-}" ] || { echo 'busaudit-fetch none'; exit 0; }
				printf '[sudo] password for plinius: \r\nbusaudit-fetch %s %s\r\n' \
					"${FETCH_DIR:-STAGING}" "${ACTIVE:-0}" ;;
			*"systemctl restart"*) echo active ;;
		esac
		exit "${ROOT_RC:-0}" ;;
	"ls STAGING") printf '%s\n' "${LOG_NAME:-busaudit-20261210-190000.txt}" ;;
	"cat STAGING/"*) cat "$AUDIT_FILE" ;;
	"sha256sum < STAGING/"*) sha256sum < "$AUDIT_FILE" ;;
esac
""".replace("STAGING", STAGING)


def control(fake_bin, tmp_path, *args, **extra):
    env = fake_bin.env(BUSAUDIT_LOCAL_DIR=tmp_path / "fetched", **extra)
    return subprocess.run(["bash", str(CONTROL), *args], env=env, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=30)


def ssh_commands(fake_bin):
    return [c[-1] for c in fake_bin.calls("ssh")]


def root_scripts(fake_bin):
    """The scripts that ran through sudo, decoded; every one of them with a terminal for the PIN"""
    scripts = []
    for call in fake_bin.calls("ssh"):
        head, sep, tail = call[-1].partition(" | base64 -d | ")
        if sep:
            assert tail == "sudo sh -eu" and "-t" in call
            scripts.append(base64.b64decode(head.removeprefix("echo ")).decode())
    return scripts


def audit_log(tmp_path):
    return log_file(tmp_path, "audit.txt", [
        "# start 2026-12-10T19:00:00+0100 names=org.ofono",
        "C 2026-12-10T20:00:00+0100 2 bus org.ofono org.ofono.Manager.GetModems uid=0 label=- exe=/x unit=-",
    ])


def test_control_start_installs_a_unit_that_survives_updates_and_restarts(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "start", "10")
    assert r.returncode == 0, r.stderr
    assert fake_bin.calls("ssh")[0][-2] == "plinius@10.15.19.82"
    [install] = root_scripts(fake_bin)
    assert "install -d -m 0700 -o root -g root /var/lib/plinius-busaudit" in install
    assert "'0:0:700:directory'" in install
    # The logger travels inside the script, never through a file plinius could change
    [logger] = [w for w in install.split() if len(w) > 1000]
    assert base64.b64decode(logger) == LOGGER.read_bytes()
    assert "base64 -d > /var/lib/plinius-busaudit/busaudit.py.new" in install
    assert "+ 10 * 86400" in install
    assert "/etc/systemd/system/plinius-busaudit.service" in install
    assert "WantedBy=multi-user.target" in install and "systemctl enable -q" in install
    assert "Restart=on-failure" in install and "StartLimitIntervalSec=0" in install
    assert "ExecStart=/usr/bin/python3 -I /var/lib/plinius-busaudit/busaudit.py" in install
    assert "systemctl restart plinius-busaudit.service" in install
    assert "10 days" in r.stderr


def test_control_start_default_is_a_week(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    assert control(fake_bin, tmp_path, "start").returncode == 0
    assert "+ 7 * 86400" in root_scripts(fake_bin)[0]


def test_control_as_root_on_a_root_login_needs_no_sudo(tmp_path, fake_bin):
    fake_bin.stub("ssh")
    assert control(fake_bin, tmp_path, "status", PHONE="root@192.0.2.7").returncode == 0
    [call] = fake_bin.calls("ssh")
    assert call[-2] == "root@192.0.2.7" and call[-1].endswith("| base64 -d |  sh -eu")


@pytest.mark.parametrize("days", ["0", "32", "x"])
def test_control_start_refuses_odd_days(tmp_path, fake_bin, days):
    fake_bin.stub("ssh")
    r = control(fake_bin, tmp_path, "start", days)
    assert r.returncode == 1 and "DAYS must be 1 to 31" in r.stderr
    assert fake_bin.calls("ssh") == []


def test_control_start_stops_when_root_refuses(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "start", ROOT_RC="1")
    assert r.returncode == 1 and "not installed" in r.stderr
    assert "logger runs" not in r.stderr


def test_control_fetch_copies_checks_removes_and_reports(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    log = audit_log(tmp_path)
    r = control(fake_bin, tmp_path, "fetch", AUDIT_FILE=log)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "fetched/busaudit-20261210-190000.txt").read_text() == log.read_text()
    assert "copied and removed from the phone" in r.stderr
    # sudo's question reaches the terminal although the answer is read
    assert "[sudo] password for plinius" in r.stderr
    assert "2  org.ofono.Manager.GetModems" in r.stdout
    cmds = ssh_commands(fake_bin)
    assert f"rm -f {STAGING}/busaudit-20261210-190000.txt" in cmds
    assert cmds[-1] == f"rmdir {STAGING}"


def test_control_fetch_leaves_a_log_still_written(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "fetch", AUDIT_FILE=audit_log(tmp_path), ACTIVE="1")
    assert r.returncode == 0, r.stderr
    assert "it stays on the phone" in r.stderr


def test_control_fetch_keeps_a_copy_that_differs(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH.replace('sha256sum < "$AUDIT_FILE"', "echo 0000 -"))
    r = control(fake_bin, tmp_path, "fetch", AUDIT_FILE=audit_log(tmp_path))
    assert r.returncode == 1 and "copy differs, left on the phone in " + STAGING in r.stderr
    assert not any(c.startswith("rm") for c in ssh_commands(fake_bin))


def test_control_fetch_refuses_odd_file_names_and_directories(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "fetch", AUDIT_FILE=audit_log(tmp_path),
                LOG_NAME="../../etc/shadow.txt")
    assert r.returncode == 1 and "unexpected file" in r.stderr
    r = control(fake_bin, tmp_path, "fetch", FETCH_DIR="/home/plinius/x")
    assert r.returncode == 1 and "unexpected directory /home/plinius/x" in r.stderr


def test_control_fetch_without_a_log_or_without_sudo(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "fetch", NO_LOG="1")
    assert r.returncode == 1 and "no log on the phone" in r.stderr
    r = control(fake_bin, tmp_path, "fetch", ROOT_RC="1")
    assert r.returncode == 1 and "nothing fetched" in r.stderr


@pytest.mark.parametrize("active", [False, True])
def test_the_fetch_script_hands_the_logs_to_the_user(tmp_path, fake_bin, active):
    """The root half of fetch, run here with its paths moved into the test's directory"""
    fake_bin.stub("ssh", FAKE_SSH)
    control(fake_bin, tmp_path, "fetch", NO_LOG="1")
    [script] = root_scripts(fake_bin)
    var = tmp_path / "var"
    logs = var / "lib/plinius-busaudit"
    logs.mkdir(parents=True)
    (var / "tmp").mkdir()
    (logs / "busaudit-20261210-190000.txt").write_text("log\n")
    (logs / "busaudit.py").write_text("")
    script = script.replace("/var/", f"{var}/")
    fake_bin.stub("systemctl", f"exit {0 if active else 3}")
    fake_bin.stub("chown")
    r = subprocess.run(["sh", "-eu"], input=script, env=fake_bin.env(SUDO_UID="1", SUDO_GID="1"),
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    _, staging, flag = r.stdout.split()
    assert flag == ("1" if active else "0") and staging.startswith(f"{var}/tmp/busaudit-fetch.")
    assert (Path(staging) / "busaudit-20261210-190000.txt").read_text() == "log\n"
    assert (logs / "busaudit-20261210-190000.txt").exists() == active
    assert fake_bin.calls("chown") == [["-R", "1:1", staging]]
    # Without logs: no directory left behind
    (logs / "busaudit-20261210-190000.txt").unlink(missing_ok=True)
    for f in Path(staging).iterdir():
        f.unlink()
    Path(staging).rmdir()
    r = subprocess.run(["sh", "-eu"], input=script, env=fake_bin.env(),
                       capture_output=True, text=True, timeout=30)
    assert r.stdout == f"busaudit-fetch none {int(active)}\n"
    assert list((var / "tmp").iterdir()) == []


def test_control_stop_status_and_usage(tmp_path, fake_bin):
    fake_bin.stub("ssh")
    assert control(fake_bin, tmp_path, "stop").returncode == 0
    [stop] = root_scripts(fake_bin)
    assert "systemctl disable --now plinius-busaudit.service" in stop
    assert "rm -f /etc/systemd/system/plinius-busaudit.service" in stop
    assert control(fake_bin, tmp_path, "status").returncode == 0
    assert "systemctl is-active plinius-busaudit.service" in root_scripts(fake_bin)[1]
    r = control(fake_bin, tmp_path)
    assert r.returncode == 2 and "Usage" in r.stderr
