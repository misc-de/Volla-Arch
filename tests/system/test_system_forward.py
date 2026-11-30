# plinius-forward-set: whether the phone forwards between its networks (the firewall's FORWARD
# policy, the isolating chain in the mangle table, IPv4 forwarding), and the install script of
# plinius-forward. The iptables tools are stubs: a small model of iptables-legacy keeps the mangle
# table of each family in tmp_path, so what the script leaves there is checked as rules, packet by
# packet. The configuration file and ip_forward live in tmp_path.

import json

import pytest

from conftest import PKG
from system_helpers import call_scriptlet, rewritten_copy, run, scriptlet

SRC = PKG / "plinius-forward" / "plinius-forward-set"
SHIPPED_CONF = (PKG / "plinius-forward" / "plinius-forward.conf").read_text()
TOOLS = ("iptables-legacy", "ip6tables-legacy")
CHAIN = "plinius-forward"

# iptables-legacy and its -restore as far as the script uses them, for mangle; the filter table
# only takes the policy. State: <dir>/<tool>.json. Errors exit as iptables does (1).
MODEL = r'''
import json, sys
from pathlib import Path

tool, args = sys.argv[1], sys.argv[2:]
restore = tool.endswith("-restore")
state_file = Path(sys.argv[0]).parent / (tool.removesuffix("-restore") + ".json")
state = json.loads(state_file.read_text()) if state_file.exists() else {}
state.setdefault("policy", "ACCEPT")
state.setdefault("forward", [])
state.setdefault("chains", {})


def save():
    state_file.write_text(json.dumps(state))


def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


if restore:
    assert "--noflush" in args, args
    table = None
    for line in sys.stdin.read().splitlines():
        if line.startswith("*"):
            table = line[1:]
        elif line.startswith(":"):
            assert table == "mangle", line
            state["chains"][line[1:].split()[0]] = []
        elif line.startswith("-A "):
            chain, rule = line[3:].split(" ", 1)
            if chain not in state["chains"]:
                fail(f"line: chain {chain} does not exist")
            state["chains"][chain].append(rule)
        elif line == "COMMIT":
            table = None
    save()
    sys.exit(0)

if args[:1] == ["-w"]:
    args = args[1:]
table = "filter"
if args[:1] == ["-t"]:
    table, args = args[1], args[2:]
op, args = args[0], args[1:]
if table == "filter":
    assert op == "-P" and args[0] == "FORWARD", args
    state["policy"] = args[1]
    save()
    sys.exit(0)
assert table == "mangle", table
if op == "-S":
    assert args == ["FORWARD"], args
    print("-P FORWARD ACCEPT")
    for rule in state["forward"]:
        print("-A FORWARD " + rule)
elif op in ("-I", "-A", "-D"):
    assert args[0] == "FORWARD", args
    pos, rest = (int(args[1]), args[2:]) if op == "-I" and args[1].isdigit() else (1, args[1:])
    rule = " ".join(rest)
    target = rest[rest.index("-j") + 1]
    if op == "-D":
        if rule not in state["forward"]:
            fail("Bad rule (does a matching rule exist in that chain?).")
        state["forward"].remove(rule)
    elif target not in ("ACCEPT", "DROP", "RETURN", "MARK") and target not in state["chains"]:
        fail(f"Couldn't load target `{target}'")
    elif op == "-I":
        state["forward"].insert(pos - 1, rule)
    else:
        state["forward"].append(rule)
elif op == "-F":
    if args[0] not in state["chains"]:
        fail("No chain/target/match by that name.")
    state["chains"][args[0]] = []
elif op == "-X":
    if args[0] not in state["chains"]:
        fail("No chain/target/match by that name.")
    if state["chains"][args[0]] or any(r.endswith("-j " + args[0]) for r in state["forward"]):
        fail("Too many links / directory not empty")
    del state["chains"][args[0]]
else:
    fail("unknown option " + op)
save()
'''

# The filter table's FORWARD on the phone with the hotspot (NetworkManager, firewall-backend
# iptables: its chain jumped to from the top) and the USB network (plinius-usb: -I FORWARD 1) up,
# both after plinius-forward.service ran, on top of Android's rules (waydroid-net.sh) and
# plinius-dnsfilter's chain. Source addresses are left out: every packet from ap0 here comes from
# the hotspot's own network.
FILTER = [
    "-o usb0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    "-i usb0 -j ACCEPT",
    "-j nm-sh-fw-ap0",
    "-o waydroid0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    "-i waydroid0 -j ACCEPT",
    "-o waydroid0 -j DROP",
]
NM_CHAIN = [
    "-o ap0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    "-i ap0 -j ACCEPT",
    "-i ap0 -o ap0 -j ACCEPT",
    "-o ap0 -j REJECT",
    "-i ap0 -j REJECT",
]


def _iface(pattern, name):
    return name.startswith(pattern[:-1]) if pattern.endswith("+") else name == pattern


def _verdict(rules, chains, packet):
    """The first terminal target of rules for packet (in, out, ctstate), None when none."""
    pin, pout, ct = packet
    for rule in rules:
        tok = rule.split()
        opt = dict(zip(tok[::2], tok[1::2]))
        if "-i" in opt and not _iface(opt["-i"], pin):
            continue
        if "-o" in opt and not _iface(opt["-o"], pout):
            continue
        if "--ctstate" in opt and ct not in opt["--ctstate"].split(","):
            continue
        target = opt["-j"]
        if target in chains:
            got = _verdict(chains[target], chains, packet)
            if got:
                return got
            continue
        return target
    return None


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
        model = fake_bin.path / "iptables-model.py"
        model.write_text(MODEL)
        for tool in TOOLS:
            fake_bin.stub(tool, f'exec python3 "{model}" {tool} "$@"')
            fake_bin.stub(tool + "-restore", f'exec python3 "{model}" {tool}-restore "$@"')
        self.env = fake_bin.env(isolated=True, TMPDIR=tmp_path)

    def run(self, *args):
        return run([self.script, *args], self.env)

    def policies(self):
        return {tool: [c[-1] for c in self.bin.calls(tool) if c[:3] == ["-w", "-P", "FORWARD"]]
                for tool in TOOLS}

    def mangle(self, tool="iptables-legacy"):
        f = self.bin.path / f"{tool}.json"
        return json.loads(f.read_text()) if f.exists() else {"forward": [], "chains": {}}

    def set_mangle(self, forward, chains, tool="iptables-legacy"):
        (self.bin.path / f"{tool}.json").write_text(
            json.dumps({"policy": "ACCEPT", "forward": forward, "chains": chains}))

    def mangle_drops(self, packet, tool="iptables-legacy"):
        m = self.mangle(tool)
        return _verdict(m["forward"], m["chains"], packet) == "DROP"

    def forwarded(self, packet, tool="iptables-legacy"):
        """Whether the phone forwards packet: mangle's FORWARD, then the filter table above."""
        if self.mangle_drops(packet, tool):
            return False
        verdict = _verdict(FILTER, {"nm-sh-fw-ap0": NM_CHAIN}, packet)
        return verdict == "ACCEPT" if verdict else self.mangle(tool)["policy"] == "ACCEPT"

    def mangle_calls(self, tool="iptables-legacy"):
        return [c[1:] for c in self.bin.calls(tool) if c[1:3] == ["-t", "mangle"]
                and c[3] != "-S"]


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
        assert fake_bin.calls(tool) == [["-w", "-P", "FORWARD", "ACCEPT"],
                                        ["-w", "-t", "mangle", "-D", "FORWARD", "-j", CHAIN],
                                        ["-w", "-t", "mangle", "-F", CHAIN],
                                        ["-w", "-t", "mangle", "-X", CHAIN]]


def test_remove_takes_the_chain_out_of_mangle(tmp_path, fake_bin):
    # Against the model: every jump (also a doubled one) goes, then the chain itself
    fwd = Forward(tmp_path, fake_bin)
    assert fwd.run("deny").returncode == 0
    fwd.set_mangle(["-j " + CHAIN, "-j MARK", "-j " + CHAIN], fwd.mangle()["chains"])
    script = scriptlet("plinius-forward", tmp_path, {
        "/usr/lib/plinius-forward/plinius-forward-set": fake_bin.stub("plinius-forward-set")})
    r = call_scriptlet(script, "pre_remove", fwd.env)
    assert r.returncode == 0, r.stderr
    assert fwd.mangle()["forward"] == ["-j MARK"] and fwd.mangle()["chains"] == {}
    assert fwd.mangle("ip6tables-legacy")["chains"] == {}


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


# ---- Off: the chain in the mangle table ----

# Packets as (in, out, conntrack state)
CROSSING = [
    ("ap0", "wg0"), ("ap0", "tun0"), ("ap0", "tap0"), ("ap0", "vpn0"), ("ap0", "ppp0"),
    ("ap0", "ipsec0"), ("ap0", "vti1"), ("ap0", "xfrm0"), ("ap0", "tailscale0"), ("ap0", "zt0"),
    ("ap0", "usb0"), ("usb0", "ap0"), ("usb0", "wg0"), ("usb0", "tun0"), ("usb0", "ppp0"),
    ("wg0", "ap0"), ("tun0", "usb0"), ("ap1", "usb1"),
]
UPLINK = [
    ("ap0", "wlan0"), ("ap0", "ccmni2"), ("ap0", "rmnet_data0"), ("usb0", "wlan0"),
    ("usb0", "ccmni1"),
]


def test_deny_puts_the_chain_first_in_mangle(fwd):
    r = fwd.run("deny")
    assert r.returncode == 0, r.stderr
    for tool in TOOLS:
        m = fwd.mangle(tool)
        assert m["forward"] == ["-j " + CHAIN]
        rules = m["chains"][CHAIN]
        # Only drops: what is not dropped goes on to the filter table's rules
        assert rules and all(r.endswith("-j DROP") for r in rules)
        assert fwd.bin.calls(tool + "-restore") == [["-w", "--noflush"]]
        assert fwd.mangle_calls(tool) == [["-t", "mangle", "-I", "FORWARD", "1", "-j", CHAIN]]
    # The same rules for IPv6
    assert fwd.mangle()["chains"] == fwd.mangle("ip6tables-legacy")["chains"]
    # The policy came first, then the chain
    assert fwd.policies() == {t: ["DROP"] for t in TOOLS}


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("pin,pout", CROSSING)
def test_deny_drops_what_crosses_into_tunnels_and_between_hotspot_and_usb(fwd, tool, pin, pout):
    # Without the chain the hotspot's or the USB network's ACCEPT lets it through (the finding)
    if pin in ("ap0", "usb0"):
        assert fwd.forwarded((pin, pout, "NEW"), tool)
    assert fwd.run("deny").returncode == 0
    for ct in ("NEW", "ESTABLISHED", "RELATED"):
        assert fwd.mangle_drops((pin, pout, ct), tool)
        assert not fwd.forwarded((pin, pout, ct), tool)


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("pin,pout", UPLINK)
def test_deny_keeps_the_hotspot_and_usb_on_the_internet(fwd, tool, pin, pout):
    assert fwd.run("deny").returncode == 0
    assert not fwd.mangle_drops((pin, pout, "NEW"), tool)
    assert fwd.forwarded((pin, pout, "NEW"), tool)
    # And the answers back
    assert fwd.forwarded((pout, pin, "ESTABLISHED"), tool)
    # The internet cannot open connections into either
    assert not fwd.forwarded((pout, pin, "NEW"), tool)


@pytest.mark.parametrize("pout", ["wlan0", "ccmni2", "wg0", "tun0", "ap0", "usb0"])
def test_deny_leaves_android_as_it_was(fwd, pout):
    before = fwd.forwarded(("waydroid0", pout, "NEW"))
    assert fwd.run("deny").returncode == 0
    assert not fwd.mangle_drops(("waydroid0", pout, "NEW"))
    assert fwd.forwarded(("waydroid0", pout, "NEW")) == before
    assert not fwd.mangle_drops((pout, "waydroid0", "ESTABLISHED"))


@pytest.mark.parametrize("pin", ["ap0", "usb0"])
def test_deny_keeps_hotspot_and_usb_out_of_android(fwd, pin):
    # waydroid-net.sh lets only answers into Android; the hotspot's ACCEPT comes before that
    assert fwd.forwarded((pin, "waydroid0", "NEW"))
    assert fwd.run("deny").returncode == 0
    assert not fwd.forwarded((pin, "waydroid0", "NEW"))
    # Answers to Android's own connections into the hotspot still reach it
    assert fwd.forwarded((pin, "waydroid0", "ESTABLISHED"))


def test_apply_again_changes_nothing(fwd):
    assert fwd.run("apply").returncode == 0
    first = {t: fwd.mangle(t) for t in TOOLS}
    for _ in range(2):
        assert fwd.run("apply").returncode == 0
        assert fwd.run("deny").returncode == 0
    assert {t: fwd.mangle(t) for t in TOOLS} == first
    # The chain is refilled each time (in one step), the jump inserted once
    for tool in TOOLS:
        assert len(fwd.bin.calls(tool + "-restore")) == 5
        assert fwd.mangle_calls(tool) == [["-t", "mangle", "-I", "FORWARD", "1", "-j", CHAIN]]


def test_apply_puts_a_displaced_jump_back_first(fwd):
    assert fwd.run("deny").returncode == 0
    chains = fwd.mangle()["chains"]
    # Something put a rule before the jump and the jump in twice
    fwd.set_mangle(["-j MARK", "-j " + CHAIN, "-j " + CHAIN], {**chains, CHAIN: ["-j DROP"]})
    assert fwd.run("apply").returncode == 0
    m = fwd.mangle()
    assert m["forward"] == ["-j " + CHAIN, "-j MARK"]
    # The chain itself is refilled with the script's rules
    assert m["chains"][CHAIN] == chains[CHAIN]


def test_apply_with_a_single_jump_further_down(fwd):
    fwd.set_mangle(["-j MARK", "-j " + CHAIN], {CHAIN: []})
    assert fwd.run("apply").returncode == 0
    assert fwd.mangle()["forward"] == ["-j " + CHAIN, "-j MARK"]
    assert fwd.mangle_calls() == [["-t", "mangle", "-D", "FORWARD", "-j", CHAIN],
                                  ["-t", "mangle", "-I", "FORWARD", "1", "-j", CHAIN]]


def test_allow_removes_the_chain(fwd):
    assert fwd.run("deny").returncode == 0
    fwd.set_mangle(["-j MARK", *fwd.mangle()["forward"]], fwd.mangle()["chains"])
    assert fwd.run("allow").returncode == 0
    for tool in TOOLS:
        assert CHAIN not in fwd.mangle(tool)["chains"]
        assert "-j " + CHAIN not in fwd.mangle(tool)["forward"]
    assert fwd.mangle()["forward"] == ["-j MARK"]
    # What the hotspot's and the USB network's rules accept is forwarded again, as chosen
    for pin, pout in CROSSING:
        assert not fwd.mangle_drops((pin, pout, "NEW"))
        if pin in ("ap0", "usb0"):
            assert fwd.forwarded((pin, pout, "NEW"))
    # Allowing again with nothing to remove is fine
    r = fwd.run("allow")
    assert r.returncode == 0, r.stderr
    assert fwd.bin.calls("iptables-legacy-restore") == [["-w", "--noflush"]]


def test_allow_then_deny_brings_the_chain_back(fwd):
    assert fwd.run("allow").returncode == 0
    assert fwd.mangle()["chains"] == {}
    assert fwd.run("deny").returncode == 0
    assert fwd.mangle()["forward"] == ["-j " + CHAIN]
    assert fwd.mangle_drops(("ap0", "wg0", "NEW"))


def test_deny_fails_when_the_chain_cannot_be_filled(fwd, fake_bin):
    fake_bin.stub("ip6tables-legacy-restore", "exit 2")
    r = fwd.run("deny")
    assert r.returncode != 0
    # The choice is written and the policy set; the failure is not hidden
    assert fwd.run("status").stdout == "forward=no\n"
    assert fwd.policies()["ip6tables-legacy"] == ["DROP"]


def test_deny_fails_when_the_jump_cannot_be_added(fwd, tmp_path, fake_bin):
    model = fake_bin.path / "iptables-model.py"
    fake_bin.stub("iptables-legacy", f'[ "$4" = -I ] && exit 1; exec python3 "{model}" iptables-legacy "$@"')
    r = fwd.run("apply")
    assert r.returncode != 0
    assert fwd.mangle()["forward"] == []
