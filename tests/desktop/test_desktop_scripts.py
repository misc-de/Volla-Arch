# The shell scripts of plinius-desktop: the firewall switch (plinius-desktop-set, as a copy with
# its paths in tmp_path), the bar's network, battery, sound, Bluetooth and notification status,
# the volume on scrolling, the TV's tick, the VNC keys.

import json
import os
import stat
import subprocess

import pytest

from conftest import PKG

DESK = PKG / "plinius-desktop"


# ----- plinius-desktop-set -----

@pytest.fixture
def dset(tmp_path, fake_bin):
    """plinius-desktop-set with conf and marker in tmp_path; iptables stubs log their rules."""
    conf = tmp_path / "etc" / "plinius-desktop.conf"
    conf.parent.mkdir()
    marker = tmp_path / "run" / "plinius-desktop-firewall"
    marker.parent.mkdir()
    text = (DESK / "plinius-desktop-set").read_text()
    assert "conf=/etc/plinius-desktop.conf\n" in text and "firewall_ok=/run/" in text
    text = text.replace("conf=/etc/plinius-desktop.conf", f"conf={conf}")
    text = text.replace("firewall_ok=/run/plinius-desktop-firewall", f"firewall_ok={marker}")
    script = tmp_path / "plinius-desktop-set"
    script.write_text(text)
    rules = tmp_path / "rules"
    rules.mkdir()
    for tool in ("iptables-legacy", "ip6tables-legacy"):
        fake_bin.stub(tool + "-restore", f'cat > "{rules}/{tool}"; exit "${{RESTORE_FAIL:-0}}"')
        # -C answers "jump exists" when JUMP_EXISTS is set
        fake_bin.stub(tool, '[ "$2" = -C ] && { [ -n "$JUMP_EXISTS" ]; exit; }; exit 0')

    def run(*args, **env):
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True,
                              env=fake_bin.env(isolated=True, **env))
    run.conf, run.marker, run.rules, run.bin = conf, marker, rules, fake_bin
    return run


def rules_of(dset, tool):
    return (dset.rules / tool).read_text().splitlines()


def test_status_defaults_without_a_file(dset):
    r = dset("status")
    assert (r.returncode, r.stdout) == (0, "usb=yes\nlocal=no\n")


def test_status_reads_the_file(dset):
    dset.conf.write_text("# comment\n  usb = no  # off\nlocal=maybe\nlocal=yes\n")
    assert dset("status").stdout == "usb=no\nlocal=yes\n"


def test_apply_defaults_usb_only(dset):
    r = dset("apply")
    assert r.returncode == 0, r.stderr
    v4 = rules_of(dset, "iptables-legacy")
    assert v4 == ["*filter", ":plinius-desktop - [0:0]", "-A plinius-desktop -i lo -j RETURN",
                  "-A plinius-desktop -i usb0 -j RETURN", "-A plinius-desktop -j DROP", "COMMIT"]
    assert rules_of(dset, "ip6tables-legacy") == v4
    assert dset.marker.exists()
    # The jump from INPUT is checked and, missing, inserted for both families
    for tool in ("iptables-legacy", "ip6tables-legacy"):
        assert dset.bin.calls(tool) == [
            ["-w", "-C", "INPUT", "-p", "tcp", "--dport", "5900", "-j", "plinius-desktop"],
            ["-w", "-I", "INPUT", "1", "-p", "tcp", "--dport", "5900", "-j", "plinius-desktop"]]
        assert dset.bin.calls(tool + "-restore") == [["-w", "--noflush"]]


def test_apply_keeps_an_existing_jump(dset):
    assert dset("apply", JUMP_EXISTS="1").returncode == 0
    assert [c[1] for c in dset.bin.calls("iptables-legacy")] == ["-C"]


def test_allow_local_writes_the_file_and_opens_local_networks(dset):
    dset.conf.write_text((DESK / "plinius-desktop.conf").read_text())
    r = dset("allow", "local")
    assert r.returncode == 0, r.stderr
    text = dset.conf.read_text()
    # Comments and the other key stay, the key changes in place
    assert text.startswith("# The networks")
    assert "usb=yes\n" in text and "local=yes\n" in text and "local=no" not in text
    assert stat.S_IMODE(dset.conf.stat().st_mode) == 0o644
    v4 = rules_of(dset, "iptables-legacy")
    v6 = rules_of(dset, "ip6tables-legacy")
    for iface in ("wlan+", "ap+", "p2p+", "eth+", "enx+"):
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"):
            assert f"-A plinius-desktop -i {iface} -s {net} -j RETURN" in v4
        for net in ("fe80::/10", "fc00::/7"):
            assert f"-A plinius-desktop -i {iface} -s {net} -j RETURN" in v6
        assert not any("fe80" in rule for rule in v4)
    # Never mobile data, and everything else is dropped last
    assert not any("ccmni" in rule or "rmnet" in rule for rule in v4 + v6)
    assert v4[-2:] == ["-A plinius-desktop -j DROP", "COMMIT"]


def test_deny_usb_without_a_file(dset):
    assert dset("deny", "usb").returncode == 0
    assert dset.conf.read_text() == "usb=no\n"
    assert "-A plinius-desktop -i usb0 -j RETURN" not in rules_of(dset, "iptables-legacy")
    assert dset("status").stdout == "usb=no\nlocal=no\n"


def test_no_marker_when_the_rules_fail(dset):
    r = dset("apply", RESTORE_FAIL="1")
    assert r.returncode != 0
    assert not dset.marker.exists()


@pytest.mark.parametrize("args", [(), ("allow",), ("allow", "mobile"), ("open", "usb")])
def test_usage_errors(dset, args):
    r = dset(*args)
    assert r.returncode == 2 and "Usage" in r.stderr
    assert not dset.conf.exists() and dset.bin.calls("iptables-legacy-restore") == []


# ----- plinius-desktop.socket (its install script: tests/system/test_system_install_scriptlets.py) -----

def test_the_socket_cannot_be_enabled():
    # On for the running boot only: without [Install], "systemctl enable" has nothing to link
    socket = (DESK / "plinius-desktop.socket").read_text()
    sections = [line.strip() for line in socket.splitlines() if line.startswith("[")]
    assert sections == ["[Unit]", "[Socket]"] and "\nWantedBy=" not in socket
    assert "ListenStream=5900" in socket and "ConditionPathExists=/run/plinius-desktop-firewall" in socket


# ----- wifi-status.sh -----

def nmcli_stub(fake_bin, wifi, devices=""):
    """nmcli answering the Wi-Fi list and the device states."""
    fake_bin.stub("nmcli", f"""
case "$*" in
  *IN-USE,SIGNAL*) printf '{wifi}' ;;
  *TYPE,STATE*) printf '{devices}' ;;
esac""")


def run_wifi(fake_bin):
    r = subprocess.run(["sh", str(DESK / "wifi-status.sh")], capture_output=True, text=True,
                       env=fake_bin.env(isolated=True))
    return json.loads(r.stdout)["class"]


@pytest.mark.parametrize("listing, cls", [
    ("", "offline"), (" :70\n", "offline"),
    ("*:92\n", "excellent"), ("*:80\n", "excellent"), (" :99\n*:79\n", "good"),
    ("*:55\n", "good"), ("*:30\n", "ok"), ("*:5\n", "weak"), ("*:4\n", "none"),
])
def test_wifi_status(fake_bin, listing, cls):
    nmcli_stub(fake_bin, listing)
    fake_bin.stub("busctl", "exit 1")
    r = subprocess.run(["sh", str(DESK / "wifi-status.sh")], capture_output=True, text=True,
                       env=fake_bin.env(isolated=True))
    assert json.loads(r.stdout) == {"text": "▣", "class": cls}
    assert fake_bin.calls("nmcli")[0] == ["-t", "-f", "IN-USE,SIGNAL", "dev", "wifi", "list",
                                          "--rescan", "no"]


# oFono's answers as busctl prints them: two SIMs, data on the second one
BUSCTL = r"""
case "$*" in
  *GetModems*) echo 'a(oa{sv}) 2 "/ril_0" 1 "Online" b true "/ril_1" 1 "Online" b true' ;;
  *"/ril_0 org.ofono.ConnectionManager"*) echo 'a{sv} 2 "Attached" b false "Powered" b true' ;;
  *"/ril_1 org.ofono.ConnectionManager"*) echo 'a{sv} 2 "Attached" b true "Powered" b true' ;;
  *"/ril_1 org.ofono.NetworkRegistration"*)
    echo 'a{sv} 3 "Status" s "registered" "Technology" s "lte" "Strength" y '"$STRENGTH" ;;
  *) exit 1 ;;
esac"""


@pytest.mark.parametrize("strength, cls", [("85", "cell-excellent"), ("40", "cell-ok"),
                                           ("4", "cell-none")])
def test_without_wifi_the_mobile_signal_of_the_sim_with_data(fake_bin, strength, cls):
    nmcli_stub(fake_bin, " :70\n", "wifi:disconnected\ngsm:connected\n")
    fake_bin.stub("busctl", f"STRENGTH={strength}\n" + BUSCTL)
    assert run_wifi(fake_bin) == cls
    asked = [c[3] for c in fake_bin.calls("busctl")]
    assert "/ril_0" in asked and asked[-1] == "/ril_1"


def test_mobile_data_without_an_answer_from_ofono(fake_bin):
    nmcli_stub(fake_bin, "", "gsm:connected\n")
    fake_bin.stub("busctl", "exit 1")
    assert run_wifi(fake_bin) == "cell-none"


def test_a_modem_not_connected_is_offline(fake_bin):
    nmcli_stub(fake_bin, "", "gsm:unavailable\nwifi:disconnected\n")
    fake_bin.stub("busctl", "exit 1")
    assert run_wifi(fake_bin) == "offline"
    assert fake_bin.calls("busctl") == []


# ----- battery-status.sh -----

UPOWER = """\
  native-path:          battery
  battery
    present:             yes
    state:               {state}
    energy-rate:         4,417 W
    percentage:          {pct}
"""


@pytest.mark.parametrize("pct, state, cls", [
    ("57%", "discharging", "l60"), ("54%", "discharging", "l50"), ("4%", "discharging", "l0"),
    ("100%", "discharging", "l100"), ("45%", "charging", "l50-charging"),
    # The theme has no 100 % charging icon
    ("96%", "charging", "l100-charged"), ("88%", "fully-charged", "l100-charged"),
    ("50%", "pending-charge", "l50-plugged-in"), ("31%", "pending-discharge", "l30-plugged-in"),
    ("", "unknown", "l0"),
])
def test_battery_status(fake_bin, pct, state, cls):
    fake_bin.stub("upower", f"""
if [ "$1" = -e ]; then
  echo /org/freedesktop/UPower/devices/line_power_ac
  echo /org/freedesktop/UPower/devices/battery_battery
  exit 0
fi
cat <<'EOF'
{UPOWER.format(state=state, pct=pct)}EOF""")
    r = subprocess.run(["sh", str(DESK / "battery-status.sh")], capture_output=True, text=True,
                       env=fake_bin.env(isolated=True))
    assert json.loads(r.stdout) == {"text": "▣", "class": cls}
    assert fake_bin.calls("upower")[1] == ["-i", "/org/freedesktop/UPower/devices/battery_battery"]


# ----- sound-status.sh and volume.sh -----

def pactl_stub(fake_bin, volume, mute="no"):
    fake_bin.stub("pactl", f"""
case "$1" in
  get-sink-volume) echo "Volume: front-left: 32768 /  {volume}% / -18.06 dB,   front-right: 1 /   1% / 0 dB" ;;
  get-sink-mute) echo "Mute: {mute}" ;;
esac""")


@pytest.mark.parametrize("volume, mute, cls", [
    ("50", "no", "medium"), ("0", "no", "muted"), ("80", "yes", "muted"), ("33", "no", "low"),
    ("34", "no", "medium"), ("67", "no", "high"), ("100", "no", "high"),
    ("120", "no", "overamplified"),
])
def test_sound_status(fake_bin, volume, mute, cls):
    pactl_stub(fake_bin, volume, mute)
    r = subprocess.run(["sh", str(DESK / "sound-status.sh")], capture_output=True, text=True,
                       env=fake_bin.env(isolated=True))
    # The first channel counts
    assert json.loads(r.stdout) == {"text": "▣", "class": cls}


def test_sound_status_without_pactl_answers(fake_bin):
    fake_bin.stub("pactl", "exit 1")
    r = subprocess.run(["sh", str(DESK / "sound-status.sh")], capture_output=True, text=True,
                       env=fake_bin.env(isolated=True))
    assert json.loads(r.stdout)["class"] == "muted"


@pytest.mark.parametrize("direction, volume, result", [
    ("up", "50", "55%"), ("up", "98", "100%"), ("up", "130", "100%"),
    ("down", "50", "45%"), ("down", "3", "0%"),
])
def test_scrolling_changes_the_volume_by_steps_up_to_100(fake_bin, direction, volume, result):
    pactl_stub(fake_bin, volume)
    fake_bin.stub("pkill")
    r = subprocess.run(["sh", str(DESK / "volume.sh"), direction], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True))
    assert r.returncode == 0
    calls = fake_bin.calls("pactl")
    assert calls[1:] == [["set-sink-mute", "@DEFAULT_SINK@", "0"],
                         ["set-sink-volume", "@DEFAULT_SINK@", result]]
    # The bar's icon at once, through the module's signal
    assert fake_bin.calls("pkill") == [["-RTMIN+8", "-x", "waybar"]]


def test_volume_needs_a_direction(fake_bin):
    pactl_stub(fake_bin, "50")
    r = subprocess.run(["sh", str(DESK / "volume.sh"), "sideways"], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True))
    assert r.returncode == 2 and "usage" in r.stderr
    assert [c[0] for c in fake_bin.calls("pactl")] == ["get-sink-volume"]


# ----- bluetooth-status.sh -----

@pytest.mark.parametrize("show, connected, cls", [
    ("Controller 00:00 phone\n\tPowered: yes\n", "Device AA:BB Headset\n", "connected"),
    ("\tPowered: yes\n", "", "on"),
    ("\tPowered: no\n", "Device AA:BB Headset\n", "off"),
    ("", "", "off"),
])
def test_bluetooth_status(fake_bin, show, connected, cls):
    fake_bin.stub("timeout", 'shift; exec "$@"')
    fake_bin.stub("bluetoothctl", f"""
case "$*" in
  show) printf '{show}' ;;
  "devices Connected") printf '{connected}' ;;
esac""")
    r = subprocess.run(["sh", str(DESK / "bluetooth-status.sh")], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True))
    assert json.loads(r.stdout) == {"text": "▣", "class": cls}
    # bluetoothctl waits forever for a bluetoothd that is not there
    assert all(c[0] == "3" for c in fake_bin.calls("timeout"))


# ----- notifications-status.sh -----

@pytest.mark.parametrize("content, expected", [
    ("3\n", {"text": "3", "class": "unread"}),
    ("0\n", {"text": "▣", "class": "none"}),
    ("x\n", {"text": "▣", "class": "none"}),
    (None, {"text": "▣", "class": "none"}),
])
def test_notifications_status(tmp_path, fake_bin, content, expected):
    if content is not None:
        (tmp_path / "plinius-desktop-screen").mkdir()
        (tmp_path / "plinius-desktop-screen" / "notifications-unread").write_text(content)
    r = subprocess.run(["sh", str(DESK / "notifications-status.sh")], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True, XDG_RUNTIME_DIR=tmp_path))
    assert json.loads(r.stdout) == expected


# ----- tick.sh -----

def test_tick_changes_every_second(tmp_path, fake_bin):
    """On a TV the screencast needs a change on the screen for each frame."""
    count = tmp_path / "sleeps"
    # The third second ends the loop
    fake_bin.stub("sleep", f'echo "$1" >> "{count}"; [ $(wc -l < "{count}") -lt 3 ] || kill $PPID')
    r = subprocess.run(["sh", str(DESK / "tick.sh")], capture_output=True, text=True,
                       env=fake_bin.env(isolated=True))
    lines = [json.loads(l) for l in r.stdout.splitlines()]
    assert [l["class"] for l in lines] == ["a", "b", "a"]
    assert count.read_text().split() == ["1", "1", "1"]


# ----- plinius-desktop-keys -----

OPENSSL = r"""
out=; keyout=
while [ $# -gt 0 ]; do
  case $1 in -out) out=$2; shift ;; -keyout) keyout=$2; shift ;; esac
  shift
done
[ -n "$keyout" ] && echo key > "$keyout"
[ -n "$out" ] && echo pem > "$out"
[ -z "$out$keyout" ] && echo "sha256 Fingerprint=AB:CD:EF"
exit 0
"""


def test_keys_are_made_once_and_kept_private(tmp_path, fake_bin):
    fake_bin.stub("openssl", OPENSSL)
    state = tmp_path / "state"
    env = fake_bin.env(isolated=True, HOME=tmp_path / "home", XDG_STATE_HOME=state)
    r = subprocess.run(["sh", str(DESK / "plinius-desktop-keys")], capture_output=True,
                       text=True, env=env)
    assert (r.returncode, r.stdout) == (0, "AB:CD:EF\n"), r.stderr
    d = state / "plinius-desktop"
    assert sorted(os.listdir(d)) == ["rsa_key.pem", "tls_cert.pem", "tls_key.pem"]
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    for name in os.listdir(d):
        assert stat.S_IMODE((d / name).stat().st_mode) == 0o600
    kinds = [c[0] for c in fake_bin.calls("openssl")]
    assert kinds == ["req", "genrsa", "x509"]
    req = fake_bin.calls("openssl")[0]
    assert "ec_paramgen_curve:prime256v1" in req and "-nodes" in req
    # A second run keeps the keys: the viewer has learnt this fingerprint
    r = subprocess.run(["sh", str(DESK / "plinius-desktop-keys")], capture_output=True,
                       text=True, env=env)
    assert r.stdout == "AB:CD:EF\n"
    assert [c[0] for c in fake_bin.calls("openssl")] == ["req", "genrsa", "x509", "x509"]


def test_keys_redo_an_empty_certificate(tmp_path, fake_bin):
    fake_bin.stub("openssl", OPENSSL)
    d = tmp_path / "state" / "plinius-desktop"
    d.mkdir(parents=True)
    for name in ("tls_key.pem", "rsa_key.pem"):
        (d / name).write_text("old\n")
    (d / "tls_cert.pem").write_text("")
    subprocess.run(["sh", str(DESK / "plinius-desktop-keys")], check=True, capture_output=True,
                   env=fake_bin.env(isolated=True, HOME=tmp_path, XDG_STATE_HOME=tmp_path / "state"))
    assert [c[0] for c in fake_bin.calls("openssl")] == ["req", "x509"]
    assert (d / "tls_cert.pem").read_text() == "pem\n"
    assert (d / "rsa_key.pem").read_text() == "old\n"
