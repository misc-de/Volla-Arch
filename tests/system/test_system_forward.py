# plinius-forward-set: whether the phone forwards between its networks (the firewall's FORWARD
# policy, IPv4 forwarding), and the install script of plinius-forward. The iptables tools are
# stubs; the configuration file and ip_forward live in tmp_path.

import pytest

from conftest import PKG
from system_helpers import call_scriptlet, rewritten_copy, run, scriptlet

SRC = PKG / "plinius-forward" / "plinius-forward-set"
SHIPPED_CONF = (PKG / "plinius-forward" / "plinius-forward.conf").read_text()
TOOLS = ("iptables-legacy", "ip6tables-legacy")


class Forward:
    def __init__(self, tmp_path, fake_bin):
        self.bin = fake_bin
        self.conf = tmp_path / "etc" / "plinius-forward.conf"
        self.conf.parent.mkdir()
        self.conf.write_text(SHIPPED_CONF)
        self.ip_forward = tmp_path / "ip_forward"
        self.ip_forward.write_text("0\n")
        self.script = rewritten_copy(SRC, tmp_path / "plinius-forward-set", {
            "/etc/plinius-forward.conf": self.conf,
            "/proc/sys/net/ipv4/ip_forward": self.ip_forward,
        }, check_left=("/etc/", "/proc/"))
        for tool in TOOLS:
            fake_bin.stub(tool)
        self.env = fake_bin.env(isolated=True, TMPDIR=tmp_path)

    def run(self, *args):
        return run([self.script, *args], self.env)

    def policies(self):
        return {tool: [c[-1] for c in self.bin.calls(tool) if c[:3] == ["-w", "-P", "FORWARD"]]
                for tool in TOOLS}


@pytest.fixture
def fwd(tmp_path, fake_bin):
    return Forward(tmp_path, fake_bin)


@pytest.mark.parametrize("args", [[], ["open"], ["allow", "all"], ["ALLOW"], [""]])
def test_bad_arguments_change_nothing(fwd, args):
    r = fwd.run(*args)
    assert r.returncode == 2 and "Usage" in r.stderr
    assert fwd.conf.read_text() == SHIPPED_CONF
    assert fwd.policies() == {t: [] for t in TOOLS}


def test_off_by_default(fwd):
    assert fwd.run("status").stdout == "forward=no\n"
    r = fwd.run("apply")
    assert r.returncode == 0, r.stderr
    # Both families drop what nothing allowed; IPv4 forwarding is left as the others set it
    assert fwd.policies() == {t: ["DROP"] for t in TOOLS}
    assert fwd.ip_forward.read_text() == "0\n"


def test_status_defaults_without_file_and_with_garbage(fwd):
    fwd.conf.unlink()
    assert fwd.run("status").stdout == "forward=no\n"
    # Anything but yes is no, so a typo never opens the phone's networks to each other
    for text in ("forward=YES\n", "forward=yesplease\n", "forward=maybe\n", "forward=\n"):
        fwd.conf.write_text(text)
        assert fwd.run("status").stdout == "forward=no\n", text
    fwd.conf.write_text("forward=no\n# changed by hand\nforward=yes\n")
    assert fwd.run("status").stdout == "forward=yes\n"


def test_allow_forwards_everything(fwd):
    r = fwd.run("allow")
    assert r.returncode == 0, r.stderr
    assert fwd.policies() == {t: ["ACCEPT"] for t in TOOLS}
    assert fwd.ip_forward.read_text() == "1\n"
    assert fwd.run("status").stdout == "forward=yes\n"
    # The comments of the file stay, the key is changed in place
    text = fwd.conf.read_text()
    assert text.startswith("# Whether the phone forwards") and text.count("forward=") == 1
    assert (fwd.conf.stat().st_mode & 0o777) == 0o644


def test_deny_drops_again_and_leaves_ip_forward(fwd):
    assert fwd.run("allow").returncode == 0
    assert fwd.run("deny").returncode == 0
    assert fwd.policies() == {t: ["ACCEPT", "DROP"] for t in TOOLS}
    # The hotspot, the USB network and Android need IPv4 forwarding: it stays on
    assert fwd.ip_forward.read_text() == "1\n"
    assert fwd.run("status").stdout == "forward=no\n"


def test_allow_without_the_key_appends_it(fwd):
    fwd.conf.write_text("# only a comment\n")
    assert fwd.run("allow").returncode == 0
    assert fwd.conf.read_text() == "# only a comment\nforward=yes\n"
    fwd.conf.unlink()
    assert fwd.run("deny").returncode == 0
    assert fwd.conf.read_text() == "forward=no\n"


def test_firewall_failure_fails_before_forwarding(fwd, fake_bin):
    fwd.conf.write_text("forward=yes\n")
    fake_bin.stub("iptables-legacy", "exit 4")
    r = fwd.run("apply")
    assert r.returncode != 0
    # The policy could not be set: forwarding is not switched on either
    assert fwd.ip_forward.read_text() == "0\n"


def test_install_applies_and_never_fails(tmp_path, fake_bin):
    tool = fake_bin.stub("plinius-forward-set", "exit 1")
    script = scriptlet("plinius-forward", tmp_path, {"/usr/lib/plinius-forward/plinius-forward-set": tool})
    for func in ("post_install", "post_upgrade"):
        r = call_scriptlet(script, func, fake_bin.env(isolated=True))
        assert r.returncode == 0, r.stderr
    assert fake_bin.calls("plinius-forward-set") == [["apply"], ["apply"]]


def test_remove_accepts_again(tmp_path, fake_bin):
    script = scriptlet("plinius-forward", tmp_path, {
        "/usr/lib/plinius-forward/plinius-forward-set": fake_bin.stub("plinius-forward-set")})
    for tool in TOOLS:
        fake_bin.stub(tool, "exit 1")
    r = call_scriptlet(script, "pre_remove", fake_bin.env(isolated=True))
    assert r.returncode == 0, r.stderr
    for tool in TOOLS:
        assert fake_bin.calls(tool) == [["-w", "-P", "FORWARD", "ACCEPT"]]


def test_remove_without_the_tools(tmp_path, fake_bin):
    script = scriptlet("plinius-forward", tmp_path, {
        "/usr/lib/plinius-forward/plinius-forward-set": fake_bin.stub("plinius-forward-set")})
    r = call_scriptlet(script, "pre_remove", fake_bin.env(isolated=True))
    assert r.returncode == 0, r.stderr


def test_applied_at_boot_before_any_network():
    unit = (PKG / "plinius-forward" / "plinius-forward.service").read_text()
    assert "Before=network-pre.target" in unit and "DefaultDependencies=no" in unit
    assert "ExecStart=/usr/lib/plinius-forward/plinius-forward-set apply" in unit
    pkgbuild = (PKG / "plinius-forward" / "PKGBUILD").read_text()
    assert 'ln -s ../plinius-forward.service "$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"' in pkgbuild


def test_polkit_asks_only_to_open():
    policy = (PKG / "plinius-forward" / "org.plinius.forward.policy").read_text()
    allow = policy.split('id="org.plinius.forward.allow"')[1].split("</action>")[0]
    deny = policy.split('id="org.plinius.forward.deny"')[1].split("</action>")[0]
    assert "<allow_active>auth_admin</allow_active>" in allow and ">allow</annotate>" in allow
    assert "<allow_active>yes</allow_active>" in deny and ">deny</annotate>" in deny
