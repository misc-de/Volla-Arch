# tools/aa-denials.sh: sums up the AppArmor messages of the plinius profiles from the phone's
# journal. ssh is a stub that prints what journalctl -o json would; the summing runs for real.
# A record that reaches the journal through the audit socket and the kernel log counts once.

import json
import subprocess

from conftest import TOOLS

SCRIPT = TOOLS / "aa-denials.sh"
BOOT = "6e72f67808144498b8716c1603201c21"


def avc(serial, kind="ALLOWED", profile="plinius.nfcd", op="open", name="/etc/group",
        mask="r", kernel=False):
    body = (f'apparmor="{kind}" operation="{op}" profile="{profile}" name="{name}" pid=2774 '
            f'comm="nfcd" requested_mask="{mask}" denied_mask="{mask}" fsuid=960 ouid=0')
    if kernel:
        return {"MESSAGE": f"audit: type=1400 audit(1796159033.436:{serial}): {body}",
                "_BOOT_ID": BOOT, "_TRANSPORT": "stdout"}
    return {"MESSAGE": "AVC " + body, "_BOOT_ID": BOOT, "_AUDIT_ID": str(serial),
            "_TRANSPORT": "audit"}


def run(fake_bin, tmp_path, entries, *args, raw=()):
    journal = tmp_path / "journal.json"
    journal.write_text("".join(json.dumps(e) + "\n" for e in entries) + "".join(raw))
    fake_bin.stub("ssh", f'cat "{journal}"')
    r = subprocess.run(["bash", SCRIPT, *args], capture_output=True, text=True,
                       env=fake_bin.env(PHONE="root@192.0.2.10"))
    assert r.returncode == 0, r.stderr
    return r.stdout, fake_bin.calls("ssh")[0]


def test_reads_audit_socket_and_kernel_log(fake_bin, tmp_path):
    _, call = run(fake_bin, tmp_path, [])
    assert call[:3] == ["-o", "HostKeyAlias=10.15.19.82", "root@192.0.2.10"]
    remote = call[3]
    assert "--since '-7days'" in remote
    assert "_TRANSPORT=audit + SYSLOG_IDENTIFIER=kernel" in remote
    assert "-o json" in remote


def test_record_on_both_ways_counts_once(fake_bin, tmp_path):
    out, _ = run(fake_bin, tmp_path, [avc(24), avc(24, kernel=True), avc(25, kernel=True),
                                      avc(26)])
    assert "## plinius.nfcd" in out
    assert "     3  ALLOWED open           r      /etc/group" in out


def test_same_serial_of_another_boot_counts(fake_bin, tmp_path):
    other = dict(avc(24), _BOOT_ID="0" * 32)
    out, _ = run(fake_bin, tmp_path, [avc(24), other])
    assert "     2  ALLOWED" in out


def test_profile_filter_and_foreign_lines(fake_bin, tmp_path):
    entries = [avc(1, profile="plinius.cupsd", name="/etc/paperspecs"),
               avc(2, kind="DENIED", op="exec", name="/usr/bin/cat", mask="x"),
               avc(3, profile="lsb_release"),
               {"MESSAGE": 'AVC apparmor="STATUS" operation="profile_load" profile="unconfined" '
                           'name="plinius.nfcd"', "_AUDIT_ID": "4", "_BOOT_ID": BOOT}]
    out, call = run(fake_bin, tmp_path, entries, "-1day", "plinius.nfcd")
    assert "--since '-1day'" in call[3]
    assert out.split("\n")[1:] == ["## plinius.nfcd",
                                   "     1  DENIED  exec           x      /usr/bin/cat", ""]


def test_bytes_message_and_broken_lines(fake_bin, tmp_path):
    line = avc(7)["MESSAGE"].replace("/etc/group", "/tmp/\udcff")
    entry = dict(avc(7), MESSAGE=list(line.encode("utf-8", "surrogateescape")))
    out, _ = run(fake_bin, tmp_path, [entry], raw=["not json\n"])
    assert "/tmp/�" in out


def test_capability_and_network_objects(fake_bin, tmp_path):
    cap = {"MESSAGE": 'AVC apparmor="ALLOWED" operation="capable" profile="plinius.ofonod" '
                      'capability=2  capname="dac_read_search"', "_AUDIT_ID": "8",
           "_BOOT_ID": BOOT}
    net = {"MESSAGE": 'AVC apparmor="ALLOWED" operation="create" profile="plinius.bluetoothd" '
                      'family="alg" sock_type="seqpacket" requested="create"',
           "_AUDIT_ID": "9", "_BOOT_ID": BOOT}
    out, _ = run(fake_bin, tmp_path, [cap, net])
    assert "dac_read_search" in out
    assert "create alg seqpacket" in out


def test_nothing_found(fake_bin, tmp_path):
    out, _ = run(fake_bin, tmp_path, [])
    assert out == "no AppArmor messages of plinius profiles in this period\n"
