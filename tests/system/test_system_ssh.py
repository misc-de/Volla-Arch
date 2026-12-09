# plinius-ssh-set: which networks the SSH server answers on (firewall chain + sshd Match blocks)
# and whether it takes passwords there (with plinius-pinguard's line in /etc/pam.d/sshd);
# plinius-ssh-hostkeys: host keys neither RSA nor ECDSA; and the install script of
# plinius-ssh. The iptables tools, sshd and systemctl are stubs; the configuration files live in
# tmp_path. The files sshd reads together (30-, 40-, 50-, 99-) are also checked with the real
# sshd -T for single connections, and the host keys are made by the real ssh-keygen.

import shutil
import subprocess

import pytest

from conftest import PKG
from system_helpers import call_scriptlet, rewritten_copy, run, scriptlet

SRC = PKG / "plinius-ssh" / "plinius-ssh-set"
HOSTKEYS = PKG / "plinius-ssh" / "plinius-ssh-hostkeys"
SHIPPED_CONF = (PKG / "plinius-ssh" / "plinius-ssh.conf").read_text()
HOSTKEYS_CONF = (PKG / "plinius-ssh" / "30-plinius-hostkeys.conf").read_text()
CRYPTO_CONF = (PKG / "plinius-ssh" / "20-plinius-crypto.conf").read_text()
DEVICE_CONF = (PKG / "device-volla-ansuz" / "50-plinius.conf").read_text()
# /etc/pam.d/sshd and /etc/ssh/sshd_config.d/99-archlinux.conf as openssh ships them
ARCH_PAM = ("#%PAM-1.0\n\nauth      include   system-remote-login\n"
            "account   include   system-remote-login\npassword  include   system-remote-login\n"
            "session   include   system-remote-login\n")
ARCH_99 = ("# sshd_config defaults on Arch Linux\nKbdInteractiveAuthentication no\nUsePAM yes\n"
           "PrintMotd no\n")
PAM_LINE = "auth      [success=done default=die]  pam_plinius_pinguard.so network"
PAM_NOTE = "# plinius-ssh: passwords are counted by plinius-pinguard (removed with the package)"


class Ssh:
    def __init__(self, tmp_path, fake_bin):
        self.tmp = tmp_path
        self.bin = fake_bin
        self.conf = tmp_path / "etc" / "plinius-ssh.conf"
        self.sshd_dir = tmp_path / "etc" / "ssh"
        self.sshd_conf = self.sshd_dir / "sshd_config.d" / "40-plinius-ssh.conf"
        self.pam = tmp_path / "etc" / "pam.d" / "sshd"
        self.sshd_conf.parent.mkdir(parents=True)
        self.pam.parent.mkdir(parents=True)
        self.pam.write_text(ARCH_PAM)
        self.conf.write_text(SHIPPED_CONF)
        self.script = rewritten_copy(SRC, tmp_path / "plinius-ssh-set", {
            "/etc/plinius-ssh.conf": self.conf,
            "/etc/ssh/sshd_config.d/40-plinius-ssh.conf": self.sshd_conf,
            "/etc/ssh/ssh_host_*_key": f"{self.sshd_dir}/ssh_host_*_key",
            "/etc/pam.d/sshd": self.pam,
        }, check_left=("/etc/",))
        for tool in ("iptables-legacy", "ip6tables-legacy"):
            # The rules on stdin are kept per family; -C fails until -I added the jump
            fake_bin.stub(tool + "-restore", f'cat > "{tmp_path}/{tool}.rules"')
            fake_bin.stub(tool, 'port=; prev=; for a; do [ "$prev" = --dport ] && port=$a; '
                          'prev=$a; done\n'
                          f'case "$*" in *" -C "*) [ -e "{tmp_path}/{tool}.jump.$port" ] ;; '
                          f'*" -I "*) touch "{tmp_path}/{tool}.jump.$port" ;; esac')
        fake_bin.stub("sshd", '[ "$1" = -T ] && printf "port 22\\nlistenaddress 0.0.0.0\\n"; '
                      'exit 0')
        fake_bin.stub("systemctl", 'case "$*" in *is-active*) exit "${SSHD_ACTIVE:-0}" ;; esac')
        self.env = fake_bin.env(isolated=True, TMPDIR=tmp_path)

    def run(self, *args, **extra):
        env = dict(self.env, **{k: str(v) for k, v in extra.items()})
        return run([self.script, *args], env)

    def rules(self, family=4):
        tool = "iptables-legacy" if family == 4 else "ip6tables-legacy"
        return (self.tmp / f"{tool}.rules").read_text().splitlines()


@pytest.fixture
def ssh(tmp_path, fake_bin):
    return Ssh(tmp_path, fake_bin)


@pytest.mark.parametrize("args", [[], ["allow"], ["allow", "wan"], ["deny", "../x"],
                                  ["allow", "usb; reboot"], ["allow", "USB"], ["open", "usb"],
                                  ["allow", ""], ["allow", "passwords"], ["allow", "Password"]])
def test_bad_arguments_change_nothing(ssh, args):
    r = ssh.run(*args)
    assert r.returncode == 2 and "Usage" in r.stderr
    assert ssh.conf.read_text() == SHIPPED_CONF
    assert ssh.bin.calls("iptables-legacy-restore") == []
    assert not ssh.sshd_conf.exists()


def test_status_of_the_shipped_file(ssh):
    r = ssh.run("status")
    assert r.stdout == "usb=yes\nlocal=no\nall=no\npassword=no\n"


def test_status_defaults_without_file_and_with_garbage(ssh):
    ssh.conf.unlink()
    assert ssh.run("status").stdout == "usb=yes\nlocal=no\nall=no\npassword=no\n"
    # Anything but yes/no is the default, so a typo never opens a network or passwords
    ssh.conf.write_text("usb=maybe\nlocal=YES\nall=yesplease\npassword=Yes\n")
    assert ssh.run("status").stdout == "usb=yes\nlocal=no\nall=no\npassword=no\n"


def test_default_rules_only_usb(ssh):
    r = ssh.run("apply")
    assert r.returncode == 0, r.stderr
    assert ssh.rules(4) == ["*filter", ":plinius-ssh - [0:0]", "-A plinius-ssh -i lo -j RETURN",
                            "-A plinius-ssh -i usb0 -j RETURN", "-A plinius-ssh -j DROP",
                            "COMMIT"]
    assert ssh.rules(6) == ssh.rules(4)
    # Applied in one step, without flushing the other chains
    assert ssh.bin.calls("iptables-legacy-restore") == [["-w", "--noflush"]]
    sshd = ssh.sshd_conf.read_text()
    assert ("Match LocalAddress 10.15.19.82\n\tPubkeyAuthentication yes\n"
            "\tPasswordAuthentication no\n") in sshd
    assert "Match Address" not in sshd and "Match all" not in sshd
    assert "PasswordAuthentication yes" not in sshd


def test_deny_usb_drops_everything_but_loopback(ssh):
    r = ssh.run("deny", "usb")
    assert r.returncode == 0, r.stderr
    assert "usb=no" in ssh.conf.read_text().splitlines()
    rules = ssh.rules(4)
    assert "-A plinius-ssh -i usb0 -j RETURN" not in rules
    assert rules[-2:] == ["-A plinius-ssh -j DROP", "COMMIT"]
    # The USB block still comes first and says no, so no later block can allow it
    assert ssh.sshd_conf.read_text().split("\n")[2:5] == ["Match LocalAddress 10.15.19.82",
                                                        "\tPubkeyAuthentication no",
                                                        "\tPasswordAuthentication no"]


def test_allow_local_only_from_local_addresses(ssh):
    assert ssh.run("allow", "local").returncode == 0
    v4, v6 = ssh.rules(4), ssh.rules(6)
    assert "-A plinius-ssh -i wlan+ -s 192.168.0.0/16 -j RETURN" in v4
    assert "-A plinius-ssh -i enx+ -s 10.0.0.0/8 -j RETURN" in v4
    assert "-A plinius-ssh -i wlan+ -s fe80::/10 -j RETURN" in v6
    assert not any("fe80" in r for r in v4) and not any("192.168" in r for r in v6)
    # Never the mobile data interfaces
    assert not any("ccmni" in r or "rmnet" in r for r in v4 + v6)
    # Every RETURN rule names an interface (except loopback handling), the end is DROP
    returns = [r for r in v4 if r.endswith("RETURN")]
    assert all(" -i " in r for r in returns)
    assert v4[-2] == "-A plinius-ssh -j DROP"
    sshd = ssh.sshd_conf.read_text()
    assert ("Match Address 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,"
            "fe80::/10,fc00::/7\n") in sshd


def test_allow_all_returns_for_everything(ssh):
    assert ssh.run("allow", "all").returncode == 0
    assert ssh.rules(4) == ["*filter", ":plinius-ssh - [0:0]", "-A plinius-ssh -i lo -j RETURN",
                            "-A plinius-ssh -j RETURN", "COMMIT"]
    assert "Match all\n\tPubkeyAuthentication yes\n" in ssh.sshd_conf.read_text()


def test_put_keeps_comments_and_other_keys(ssh):
    assert ssh.run("allow", "local").returncode == 0
    lines = ssh.conf.read_text().splitlines()
    assert lines.count("local=yes") == 1 and "local=no" not in lines
    assert "usb=yes" in lines and "all=no" in lines
    assert lines[0].startswith("# Networks")
    assert oct(ssh.conf.stat().st_mode & 0o777) == "0o644"


def test_put_adds_a_missing_key(ssh):
    ssh.conf.write_text("# only a comment\n")
    assert ssh.run("allow", "all").returncode == 0
    assert ssh.conf.read_text() == "# only a comment\nall=yes\n"


def test_jump_added_once_per_port(ssh, fake_bin):
    fake_bin.stub("sshd", '[ "$1" = -T ] && printf "port 22\\nport 2222\\n"; exit 0')
    assert ssh.run("apply").returncode == 0
    assert ssh.run("apply").returncode == 0
    # The second run finds both jumps with -C and adds none
    inserts = [c for c in fake_bin.calls("iptables-legacy") if "-I" in c]
    assert ["-w", "-I", "INPUT", "1", "-p", "tcp", "--dport", "22", "-j", "plinius-ssh"] in inserts
    assert ["-w", "-I", "INPUT", "1", "-p", "tcp", "--dport", "2222", "-j",
            "plinius-ssh"] in inserts
    assert len(inserts) == 2


def test_sshd_rejecting_the_file_restores_the_old_one(ssh, fake_bin):
    (ssh.sshd_dir / "ssh_host_ed25519_key").write_text("key")
    ssh.sshd_conf.write_text("# old file\n")
    fake_bin.stub("sshd", 'case $1 in -t) exit 1 ;; -T) echo "port 22" ;; esac')
    r = ssh.run("allow", "all")
    assert r.returncode == 1 and "kept the old one" in r.stderr
    assert ssh.sshd_conf.read_text() == "# old file\n"
    # No temporary file left next to it
    assert sorted(p.name for p in ssh.sshd_conf.parent.iterdir()) == ["40-plinius-ssh.conf"]
    assert not [c for c in fake_bin.calls("systemctl") if "kill" in c]


def test_sshd_rejecting_a_first_file_removes_it(ssh, fake_bin):
    (ssh.sshd_dir / "ssh_host_ed25519_key").write_text("key")
    fake_bin.stub("sshd", 'case $1 in -t) exit 1 ;; -T) echo "port 22" ;; esac')
    assert ssh.run("apply").returncode == 1
    assert not ssh.sshd_conf.exists()


def test_without_host_keys_sshd_is_not_asked(ssh, fake_bin):
    fake_bin.stub("sshd", 'case $1 in -t) exit 1 ;; -T) echo "port 22" ;; esac')
    assert ssh.run("apply").returncode == 0
    assert ["-t"] not in fake_bin.calls("sshd")
    assert ssh.sshd_conf.exists()


def test_running_sshd_gets_hup(ssh, fake_bin):
    assert ssh.run("apply").returncode == 0
    assert ["kill", "--kill-whom=main", "-s", "HUP", "sshd.service"] in fake_bin.calls("systemctl")


def test_stopped_sshd_is_not_signalled(ssh, fake_bin):
    assert ssh.run("apply", SSHD_ACTIVE=3).returncode == 0
    assert not [c for c in fake_bin.calls("systemctl") if "kill" in c]


def test_firewall_failure_stops_before_sshd(ssh, fake_bin):
    fake_bin.stub("iptables-legacy-restore", "cat >/dev/null; exit 1")
    r = ssh.run("allow", "all")
    assert r.returncode != 0
    assert not ssh.sshd_conf.exists()


# --- install script ---

def test_pre_remove_deletes_every_jump_and_the_chain(tmp_path, fake_bin):
    sshd_conf = tmp_path / "40-plinius-ssh.conf"
    sshd_conf.write_text("x")
    pam = tmp_path / "pam.sshd"
    pam.write_text(ARCH_PAM.replace("\nauth ", f"\n{PAM_NOTE}\n{PAM_LINE}\nauth ", 1))
    script = scriptlet("plinius-ssh", tmp_path, scriptlet_paths(tmp_path, fake_bin, {
        "/etc/ssh/sshd_config.d/40-plinius-ssh.conf": sshd_conf, "/etc/pam.d/sshd": pam}),
        check_left=("rm -f /etc/", "/etc/pam.d"))
    for tool in ("iptables-legacy", "ip6tables-legacy"):
        # Two jumps (ports 22 and 2222) and an unrelated rule; -D removes one per call
        state = tmp_path / f"{tool}.S"
        state.write_text("-P INPUT ACCEPT\n-A INPUT -p tcp --dport 22 -j plinius-ssh\n"
                         "-A INPUT -p tcp --dport 80 -j plinius-ssh-other\n"
                         "-A INPUT -p tcp --dport 2222 -j plinius-ssh\n")
        fake_bin.stub(tool, f'case $2 in -S) cat "{state}" ;; -D) shift 2; '
                      f'grep -vxF -- "-A $*" "{state}" > "{state}.n"; mv "{state}.n" "{state}" ;; '
                      'esac')
    fake_bin.stub("systemctl", "exit 3")
    r = call_scriptlet(script, "pre_remove", fake_bin.env(isolated=True))
    assert r.returncode == 0, r.stderr
    assert not sshd_conf.exists()
    # The PIN count line and its note go, openssh's own lines stay
    assert pam.read_text() == ARCH_PAM
    for tool in ("iptables-legacy", "ip6tables-legacy"):
        calls = fake_bin.calls(tool)
        assert ["-w", "-D", "INPUT", "-p", "tcp", "--dport", "22", "-j", "plinius-ssh"] in calls
        assert ["-w", "-D", "INPUT", "-p", "tcp", "--dport", "2222", "-j", "plinius-ssh"] in calls
        assert calls[-2:] == [["-w", "-F", "plinius-ssh"], ["-w", "-X", "plinius-ssh"]]
        # The other chain's jump stays
        assert "plinius-ssh-other" in (tmp_path / f"{tool}.S").read_text()


def test_pre_remove_stops_if_a_jump_cannot_be_deleted(tmp_path, fake_bin):
    script = scriptlet("plinius-ssh", tmp_path, scriptlet_paths(tmp_path, fake_bin))
    for tool in ("iptables-legacy", "ip6tables-legacy"):
        fake_bin.stub(tool, 'case $2 in -S) echo "-A INPUT -p tcp --dport 22 -j plinius-ssh" ;; '
                      '-D) exit 1 ;; esac')
    fake_bin.stub("systemctl", "exit 3")
    # Without the break this would loop forever; the timeout of run() catches that
    r = call_scriptlet(script, "pre_remove", fake_bin.env(isolated=True))
    assert r.returncode == 0


def scriptlet_paths(tmp_path, fake_bin, extra=None):
    """Every path of plinius-ssh.install, in tmp_path or as stubs."""
    (tmp_path / "ssh").mkdir(exist_ok=True)
    return {"/etc/ssh/sshd_config.d/40-plinius-ssh.conf": tmp_path / "none.conf",
            "/etc/pam.d/sshd": tmp_path / "none.pam",
            "/etc/ssh/ssh_host_*_key": f"{tmp_path}/ssh/ssh_host_*_key",
            "/usr/lib/plinius-ssh/plinius-ssh-hostkeys": fake_bin.stub("plinius-ssh-hostkeys"),
            "/usr/lib/plinius-ssh/plinius-ssh-set": fake_bin.stub("plinius-ssh-set"),
            **(extra or {})}


@pytest.mark.parametrize("func", ["post_install", "post_upgrade"])
def test_post_install_applies_and_stops_the_local_socket(tmp_path, fake_bin, func):
    paths = scriptlet_paths(tmp_path, fake_bin)
    fake_bin.stub("plinius-ssh-set", "exit 1")
    script = scriptlet("plinius-ssh", tmp_path, paths)
    fake_bin.stub("systemctl")
    r = call_scriptlet(script, func, fake_bin.env(isolated=True))
    assert r.returncode == 0
    assert fake_bin.calls("plinius-ssh-set") == [["apply"]]
    assert ["stop", "sshd-unix-local.socket"] in fake_bin.calls("systemctl")
    # An image being built has no host keys: none are made there
    assert fake_bin.calls("plinius-ssh-hostkeys") == []


def test_post_upgrade_brings_existing_host_keys_in_line(tmp_path, fake_bin):
    paths = scriptlet_paths(tmp_path, fake_bin)
    (tmp_path / "ssh" / "ssh_host_rsa_key").write_text("key")
    order = tmp_path / "order"
    # A failing key tool does not stop the update
    fake_bin.stub("plinius-ssh-hostkeys", f'echo hostkeys >> "{order}"; exit 1')
    fake_bin.stub("plinius-ssh-set", f'echo set >> "{order}"')
    script = scriptlet("plinius-ssh", tmp_path, paths)
    fake_bin.stub("systemctl")
    r = call_scriptlet(script, "post_upgrade", fake_bin.env(isolated=True))
    assert r.returncode == 0
    # Before the apply, whose HUP makes sshd load the new keys
    assert order.read_text().split() == ["hostkeys", "set"]
    assert fake_bin.calls("plinius-ssh-set") == [["apply"]]


# --- password login ---

def test_password_only_where_keys_are_allowed(ssh):
    assert ssh.run("allow", "password").returncode == 0
    assert "password=yes" in ssh.conf.read_text().splitlines()
    # Firewall unchanged: passwords open no network
    assert ssh.rules(4)[-3:] == ["-A plinius-ssh -i usb0 -j RETURN", "-A plinius-ssh -j DROP",
                                 "COMMIT"]
    assert ssh.sshd_conf.read_text().splitlines()[2:] == [
        "Match LocalAddress 10.15.19.82", "\tPubkeyAuthentication yes",
        "\tPasswordAuthentication yes"]
    # USB closed: its block says no to both, so no later block opens it
    assert ssh.run("deny", "usb").returncode == 0
    assert ssh.sshd_conf.read_text().splitlines()[2:] == [
        "Match LocalAddress 10.15.19.82", "\tPubkeyAuthentication no",
        "\tPasswordAuthentication no"]
    assert ssh.run("allow", "local").returncode == 0
    assert ssh.sshd_conf.read_text().splitlines()[4:] == [
        "\tPasswordAuthentication no", "Match Address 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,"
        "169.254.0.0/16,fe80::/10,fc00::/7", "\tPubkeyAuthentication yes",
        "\tPasswordAuthentication yes"]
    assert ssh.run("allow", "all").returncode == 0
    assert ssh.sshd_conf.read_text().splitlines()[2:] == [
        "Match all", "\tPubkeyAuthentication yes", "\tPasswordAuthentication yes"]
    assert ssh.run("deny", "password").returncode == 0
    assert ssh.sshd_conf.read_text().splitlines()[2:] == [
        "Match all", "\tPubkeyAuthentication yes", "\tPasswordAuthentication no"]


def test_pam_line_comes_first_and_once(ssh):
    assert ssh.run("apply").returncode == 0
    assert ssh.run("allow", "password").returncode == 0
    assert ssh.pam.read_text() == ARCH_PAM.replace(
        "\nauth ", f"\n{PAM_NOTE}\n{PAM_LINE}\nauth ", 1)
    assert oct(ssh.pam.stat().st_mode & 0o777) == "0o644"
    assert sorted(p.name for p in ssh.pam.parent.iterdir()) == ["sshd"]


def test_pam_line_also_while_passwords_are_off(ssh):
    # Key logins never use the auth stack; the line is there before a password can be allowed
    assert ssh.run("apply").returncode == 0
    assert PAM_LINE in ssh.pam.read_text().splitlines()


def test_pam_line_already_there_is_kept(ssh):
    text = f"#%PAM-1.0\nauth required pam_plinius_pinguard.so network\n{ARCH_PAM[10:]}"
    ssh.pam.write_text(text)
    assert ssh.run("apply").returncode == 0
    assert ssh.pam.read_text() == text


def test_pam_file_without_auth_or_missing(ssh):
    ssh.pam.write_text("#%PAM-1.0\naccount include system-remote-login\n")
    r = ssh.run("apply")
    assert r.returncode == 0 and "has no auth line" in r.stderr
    assert ssh.pam.read_text() == "#%PAM-1.0\naccount include system-remote-login\n"
    ssh.pam.unlink()
    assert ssh.run("apply").returncode == 0
    assert not ssh.pam.exists()


# --- what the real sshd makes of the files ---

def sshd_for(conf_dir, **conn):
    """{keyword: [values]} of sshd -T for one connection (lowercase keywords)."""
    spec = ",".join(f"{k}={v}" for k, v in {"user": "plinius", "host": "pc", "lport": 22,
                                              **conn}.items())
    r = subprocess.run([shutil.which("sshd"), "-T", "-f", str(conf_dir / "sshd_config"), "-C", spec],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = {}
    for line in r.stdout.splitlines():
        k, _, v = line.partition(" ")
        out.setdefault(k.lower(), []).append(v)
    return out


@pytest.fixture
def real_sshd(ssh, tmp_path, fake_bin):
    if shutil.which("sshd") is None or shutil.which("ssh-keygen") is None:
        pytest.skip("no sshd/ssh-keygen on the host")
    keys = Hostkeys(tmp_path / "keys", fake_bin)
    if keys.run().returncode != 0:
        pytest.skip("ssh-keygen of the host cannot make both host keys")
    d = ssh.sshd_conf.parent
    (d / "20-plinius-crypto.conf").write_text(CRYPTO_CONF)
    (d / "30-plinius-hostkeys.conf").write_text(HOSTKEYS_CONF.replace("/etc/ssh/", f"{keys.dir}/"))
    (d / "50-plinius.conf").write_text(DEVICE_CONF)
    (d / "99-archlinux.conf").write_text(ARCH_99)
    (d.parent / "sshd_config").write_text(f"Include {d}/*.conf\n")
    return d.parent


USB = {"laddr": "10.15.19.82", "addr": "10.15.19.100"}
WLAN = {"laddr": "192.168.1.20", "addr": "192.168.1.30"}
MOBILE = {"laddr": "100.64.7.1", "addr": "198.51.100.7"}


@pytest.mark.parametrize("changes, expect", [
    # (key, password) per connection: USB, Wi-Fi, mobile data from the internet
    ([], {"usb": ("yes", "no"), "wlan": ("no", "no"), "mobile": ("no", "no")}),
    ([("allow", "password")], {"usb": ("yes", "yes"), "wlan": ("no", "no"), "mobile": ("no", "no")}),
    ([("allow", "password"), ("allow", "local")],
     {"usb": ("yes", "yes"), "wlan": ("yes", "yes"), "mobile": ("no", "no")}),
    ([("allow", "password"), ("deny", "usb")],
     {"usb": ("no", "no"), "wlan": ("no", "no"), "mobile": ("no", "no")}),
    ([("allow", "password"), ("allow", "all")],
     {"usb": ("yes", "yes"), "wlan": ("yes", "yes"), "mobile": ("yes", "yes")}),
    ([("allow", "all")], {"usb": ("yes", "no"), "wlan": ("yes", "no"), "mobile": ("yes", "no")}),
])
def test_real_sshd_takes_the_files(ssh, real_sshd, changes, expect):
    for change in changes or [("apply",)]:
        assert ssh.run(*change).returncode == 0
    for name, conn in (("usb", USB), ("wlan", WLAN), ("mobile", MOBILE)):
        t = sshd_for(real_sshd, **conn)
        assert (t["pubkeyauthentication"], t["passwordauthentication"]) == (
            [expect[name][0]], [expect[name][1]]), name
        # Never another way in: no keyboard-interactive, root only with a key
        assert t["kbdinteractiveauthentication"] == ["no"]
        assert t["permitrootlogin"] == ["without-password"] or t["permitrootlogin"] == [
            "prohibit-password"]


def test_real_sshd_offers_neither_rsa_nor_ecdsa(ssh, real_sshd):
    assert ssh.run("apply").returncode == 0
    for conn in (USB, WLAN, MOBILE):
        t = sshd_for(real_sshd, **conn)
        assert sorted(p.rsplit("/", 1)[1] for p in t["hostkey"]) == [
            "ssh_host_ed25519_key", "ssh_host_mldsa44_ed25519_key"]
        assert t["hostkeyalgorithms"] == ["ssh-ed25519,ssh-mldsa44-ed25519"]
        # Logins: Ed25519, also on a FIDO stick, and the post-quantum hybrid; no certificates
        assert t["pubkeyacceptedalgorithms"] == [
            "ssh-ed25519,sk-ssh-ed25519@openssh.com,ssh-mldsa44-ed25519"]
        # Key exchange only with a post-quantum part, ML-KEM first
        assert t["kexalgorithms"] == [
            "mlkem768x25519-sha256,sntrup761x25519-sha512,sntrup761x25519-sha512@openssh.com"]


def test_real_sshd_keeps_the_algorithms_when_the_host_key_file_was_changed(ssh, real_sshd):
    # The host key file is the user's (a backup file): even weakened by hand, the algorithms of
    # 20-plinius-crypto.conf come first and win
    hostkeys = real_sshd / "sshd_config.d" / "30-plinius-hostkeys.conf"
    hostkeys.write_text(hostkeys.read_text().replace("HostKey ", "#HostKey ", 1)
                        + "KexAlgorithms curve25519-sha256\nHostKeyAlgorithms ssh-ed25519,rsa-sha2-512\n"
                        "PubkeyAcceptedAlgorithms +rsa-sha2-512,ecdsa-sha2-nistp256\n")
    assert ssh.run("apply").returncode == 0
    t = sshd_for(real_sshd, **USB)
    assert [p.rsplit("/", 1)[1] for p in t["hostkey"]] == ["ssh_host_mldsa44_ed25519_key"]
    assert t["kexalgorithms"] == [
        "mlkem768x25519-sha256,sntrup761x25519-sha512,sntrup761x25519-sha512@openssh.com"]
    assert t["hostkeyalgorithms"] == ["ssh-ed25519,ssh-mldsa44-ed25519"]
    assert t["pubkeyacceptedalgorithms"] == ["ssh-ed25519,sk-ssh-ed25519@openssh.com,ssh-mldsa44-ed25519"]


def test_the_algorithms_are_no_backup_file_and_come_first():
    import re
    pkgbuild = (PKG / "plinius-ssh" / "PKGBUILD").read_text()
    backup = re.search(r"^backup=\(([^)]*)\)", pkgbuild, re.M).group(1).split()
    assert "etc/ssh/sshd_config.d/30-plinius-hostkeys.conf" in backup
    assert not [f for f in backup if "crypto" in f]
    assert re.search(r"install -Dm644 20-plinius-crypto\.conf .*-t \"\$pkgdir/etc/ssh/sshd_config\.d\"", pkgbuild)
    # sshd reads the drop-ins in the order of their names; the first value of a keyword counts
    others = ["30-plinius-hostkeys.conf", "40-plinius-ssh.conf", "50-plinius.conf", "99-archlinux.conf"]
    assert sorted(others + ["20-plinius-crypto.conf"])[0] == "20-plinius-crypto.conf"
    keywords = {line.split()[0] for line in CRYPTO_CONF.splitlines() if line and not line.startswith("#")}
    assert keywords == {"HostKeyAlgorithms", "PubkeyAcceptedAlgorithms", "KexAlgorithms"}
    # The host key file names only the keys, nothing the user could weaken there that counts
    assert {line.split()[0] for line in HOSTKEYS_CONF.splitlines() if line and not line.startswith("#")} == {
        "HostKey"}


# --- host keys ---

class Hostkeys:
    def __init__(self, path, fake_bin):
        self.dir = path / "ssh"
        self.dir.mkdir(parents=True)
        self.bin = fake_bin
        self.script = rewritten_copy(HOSTKEYS, path / "plinius-ssh-hostkeys",
                                     {"/etc/ssh": self.dir}, check_left=("/etc/",))
        real = shutil.which("ssh-keygen")
        if real and not (fake_bin.path / "ssh-keygen").exists():
            (fake_bin.path / "ssh-keygen").symlink_to(real)
        self.env = fake_bin.env(isolated=True)

    def run(self):
        return run([self.script], self.env)

    def keygen(self, name, *args):
        subprocess.run(["ssh-keygen", "-q", *args, "-N", "", "-f", str(self.dir / name)], check=True)

    def info(self, name):
        """(bits, type) of a public key."""
        out = subprocess.run(["ssh-keygen", "-l", "-f", str(self.dir / (name + ".pub"))],
                             capture_output=True, text=True, check=True).stdout.split()
        return int(out[0]), out[-1]

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())


@pytest.fixture
def hostkeys(tmp_path, fake_bin):
    if shutil.which("ssh-keygen") is None:
        pytest.skip("no ssh-keygen on the host")
    keys = Hostkeys(tmp_path, fake_bin)
    probe = subprocess.run(["ssh-keygen", "-q", "-t", "mldsa44-ed25519", "-N", "", "-f",
                            str(tmp_path / "probe")], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("ssh-keygen of the host knows no ML-DSA keys")
    return keys


KEYFILES = ["ssh_host_ed25519_key", "ssh_host_ed25519_key.pub", "ssh_host_mldsa44_ed25519_key",
            "ssh_host_mldsa44_ed25519_key.pub"]


def test_hostkeys_made_neither_rsa_nor_ecdsa(hostkeys):
    r = hostkeys.run()
    assert r.returncode == 0, r.stderr
    assert hostkeys.files() == KEYFILES
    assert hostkeys.info("ssh_host_ed25519_key") == (256, "(ED25519)")
    assert hostkeys.info("ssh_host_mldsa44_ed25519_key")[1] == "(MLDSA44-ED25519)"
    for name in KEYFILES:
        mode = (hostkeys.dir / name).stat().st_mode & 0o777
        assert mode == (0o644 if name.endswith(".pub") else 0o600), name
    assert r.stdout.count("made ") == 2
    assert "removed" not in r.stdout


def test_hostkeys_that_are_right_stay(hostkeys):
    assert hostkeys.run().returncode == 0
    before = {n: (hostkeys.dir / n).read_bytes() for n in KEYFILES}
    r = hostkeys.run()
    assert r.returncode == 0 and r.stdout == ""
    assert {n: (hostkeys.dir / n).read_bytes() for n in KEYFILES} == before


@pytest.mark.parametrize("ecdsa_bits", ["256", "521"])
def test_hostkeys_of_earlier_versions_are_brought_in_line(hostkeys, ecdsa_bits):
    # "ssh-keygen -A" left RSA and ECDSA P-256, plinius-ssh before 0.1-5 ECDSA P-521; DSA of old
    hostkeys.keygen("ssh_host_rsa_key", "-t", "rsa", "-b", "2048")
    hostkeys.keygen("ssh_host_ecdsa_key", "-t", "ecdsa", "-b", ecdsa_bits)
    (hostkeys.dir / "ssh_host_dsa_key.pub").write_text("ssh-dss AAAA\n")
    hostkeys.keygen("ssh_host_ed25519_key", "-t", "ed25519")
    ed25519 = (hostkeys.dir / "ssh_host_ed25519_key").read_bytes()
    r = hostkeys.run()
    assert r.returncode == 0, r.stderr
    assert hostkeys.files() == KEYFILES
    # The phone keeps its Ed25519 identity
    assert (hostkeys.dir / "ssh_host_ed25519_key").read_bytes() == ed25519
    for kind in ("RSA", "ECDSA", "DSA"):
        assert f"removed the {kind} host key" in r.stdout
    assert r.stdout.count("made ") == 1


@pytest.mark.parametrize("broken", ["no_pub", "empty", "only_rsa_pub"])
def test_hostkeys_incomplete_are_made_again(hostkeys, broken):
    if broken == "no_pub":
        hostkeys.keygen("ssh_host_ed25519_key", "-t", "ed25519")
        (hostkeys.dir / "ssh_host_ed25519_key.pub").unlink()
    elif broken == "empty":
        (hostkeys.dir / "ssh_host_mldsa44_ed25519_key").write_text("")
        (hostkeys.dir / "ssh_host_mldsa44_ed25519_key.pub").write_text("")
    else:
        hostkeys.keygen("ssh_host_rsa_key", "-t", "rsa", "-b", "2048")
        (hostkeys.dir / "ssh_host_rsa_key").unlink()
    assert hostkeys.run().returncode == 0
    assert hostkeys.files() == KEYFILES


def test_hostkeys_failing_keygen_leaves_no_half_key(tmp_path, fake_bin):
    fake_bin.stub("ssh-keygen", 'for a; do [ "$prev" = -f ] && : > "$a"; prev=$a; done; exit 1')
    keys = Hostkeys(tmp_path, fake_bin)
    r = keys.run()
    assert r.returncode != 0
    # The temporary file stays under its own name; sshd only ever sees complete keys
    assert not [n for n in keys.files() if not n.startswith("ssh_host_ed25519_key.new.")]


def test_sshdgenkeys_dropin_runs_the_script_every_start():
    unit = unit_settings((PKG / "plinius-ssh" / "sshdgenkeys.conf").read_text())
    # Empty first: the lists of openssh's unit are reset (its conditions ask for missing files only)
    assert unit["Unit"]["ConditionPathExists"] == [""]
    assert unit["Service"]["ExecStart"] == ["", "/usr/lib/plinius-ssh/plinius-ssh-hostkeys"]
    pkgbuild = (PKG / "plinius-ssh" / "PKGBUILD").read_text()
    assert ('"$pkgdir/usr/lib/systemd/system/sshdgenkeys.service.d/plinius-ssh.conf"'
            in pkgbuild)
    assert ("plinius-ssh-set plinius-ssh-hostkeys plinius-ssh-userkey"
            " -t \"$pkgdir/usr/lib/plinius-ssh\"" in pkgbuild)


def test_hostkey_file_names_what_the_script_makes():
    names = [line.split()[1] for line in HOSTKEYS_CONF.splitlines() if line.startswith("HostKey ")]
    script = HOSTKEYS.read_text()
    assert sorted(n.rsplit("/", 1)[1] for n in names) == [
        "ssh_host_ed25519_key", "ssh_host_mldsa44_ed25519_key"]
    for n in names:
        kind = n.rsplit("/", 1)[1][len("ssh_host_"):-len("_key")]
        assert f" {kind}" in script
    settings = [line for line in HOSTKEYS_CONF.lower().splitlines() if not line.startswith("#")]
    assert not [line for line in settings if "rsa" in line or "ecdsa" in line]


def unit_settings(text):
    """{section: {key: [values in order]}} of a unit file, as systemd reads repeated keys."""
    out, section = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = out.setdefault(line.strip("[]"), {})
            continue
        key, _, value = line.partition("=")
        section.setdefault(key.strip(), []).append(value.strip())
    return out


# ---- plinius-ssh-userkey: ~/.ssh/authorized_keys and an Ed25519 key for every user ----

USERKEY = PKG / "plinius-ssh" / "plinius-ssh-userkey"
USERKEY_UNIT = PKG / "plinius-ssh" / "plinius-ssh-userkey.service"


@pytest.fixture
def home(tmp_path):
    if shutil.which("ssh-keygen") is None:
        pytest.skip("no ssh-keygen on the host")
    h = tmp_path / "home"
    h.mkdir()
    return h


def userkey(home):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    return subprocess.run(["bash", str(USERKEY)], env=env, capture_output=True, text=True)


def mode(path):
    return path.stat().st_mode & 0o777


def test_userkey_makes_folder_authorized_keys_and_key(home):
    r = userkey(home)
    assert r.returncode == 0, r.stderr
    ssh = home / ".ssh"
    assert sorted(p.name for p in ssh.iterdir()) == ["authorized_keys", "id_ed25519",
                                                     "id_ed25519.pub"]
    assert mode(ssh) == 0o700
    assert (ssh / "authorized_keys").read_bytes() == b""
    assert mode(ssh / "authorized_keys") == mode(ssh / "id_ed25519") == 0o600
    info = subprocess.run(["ssh-keygen", "-lf", str(ssh / "id_ed25519.pub")],
                          capture_output=True, text=True, check=True).stdout.split()
    assert info[0] == "256" and info[-1] == "(ED25519)"
    # The comment names user and phone, so a computer's authorized_keys shows where it came from
    assert "@" in info[2]
    # No passphrase: the key works without anyone typing one on the phone
    check = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(ssh / "id_ed25519")],
                           capture_output=True, text=True)
    assert check.returncode == 0, check.stderr


def test_userkey_keeps_what_is_there(home):
    assert userkey(home).returncode == 0
    ssh = home / ".ssh"
    (ssh / "authorized_keys").write_text("ssh-ed25519 AAAA computer\n")
    before = {p.name: p.read_bytes() for p in ssh.iterdir()}
    assert userkey(home).returncode == 0
    assert {p.name: p.read_bytes() for p in ssh.iterdir()} == before


def test_userkey_fills_in_only_what_is_missing(home):
    ssh = home / ".ssh"
    ssh.mkdir(mode=0o775)
    ssh.chmod(0o775)
    (ssh / "id_ed25519.pub").write_text("ssh-ed25519 AAAA own\n")
    assert userkey(home).returncode == 0
    # A public key of its own name is kept, no second key is made next to it
    assert sorted(p.name for p in ssh.iterdir()) == ["authorized_keys", "id_ed25519.pub"]
    assert (ssh / "id_ed25519.pub").read_text() == "ssh-ed25519 AAAA own\n"
    # sshd ignores authorized_keys in a folder others may write to
    assert mode(ssh) == 0o700


def test_userkey_needs_a_home(tmp_path):
    r = subprocess.run(["bash", str(USERKEY)], env={"PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True)
    assert r.returncode != 0
    assert not (tmp_path / ".ssh").exists()


def test_userkey_unit_runs_for_people_only_and_while_something_is_missing():
    unit = unit_settings(USERKEY_UNIT.read_text())
    assert unit["Unit"]["ConditionUser"] == ["!@system"]
    # Triggering conditions: one missing file is enough
    assert sorted(unit["Unit"]["ConditionPathExists"]) == ["|!%h/.ssh/authorized_keys",
                                                           "|!%h/.ssh/id_ed25519"]
    assert unit["Service"] == {"Type": ["oneshot"],
                               "ExecStart": ["/usr/lib/plinius-ssh/plinius-ssh-userkey"]}
    assert unit["Install"]["WantedBy"] == ["default.target"]
    pkgbuild = (PKG / "plinius-ssh" / "PKGBUILD").read_text()
    assert ('install -Dm644 plinius-ssh-userkey.service -t "$pkgdir/usr/lib/systemd/user"'
            in pkgbuild)
    # Enabled by the package, for every user at once
    assert ('ln -s ../plinius-ssh-userkey.service '
            '"$pkgdir/usr/lib/systemd/user/default.target.wants/"' in pkgbuild)
