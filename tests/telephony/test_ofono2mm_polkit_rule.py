# ofono2mm's polkit rule, run in node against a stand-in for polkit: who in group radio may use
# which ModemManager action, inside and outside the active local session (an SSH session, as
# PhoneBridge's agent on the phone has, is neither active nor local).

import json
import shutil
import subprocess
from pathlib import Path

import pytest

RULE = Path(__file__).resolve().parents[2] / "pkgbuilds/ofono2mm/50-ofono2mm-radio.rules"
PREFIX = "org.freedesktop.ModemManager1."

HARNESS = """
const fs = require("fs");
const polkit = {Result: {YES: "yes", NO: "no", NOT_HANDLED: null}, rules: [],
                addRule(f) { this.rules.push(f); }};
eval(fs.readFileSync(process.argv[1], "utf8"));
const cases = JSON.parse(process.argv[2]);
const out = cases.map(c => {
    const subject = {active: c.active, local: c.local,
                     isInGroup: g => c.groups.includes(g)};
    for (const rule of polkit.rules) {
        const r = rule({id: c.action}, subject);
        if (r !== null && r !== undefined) return r;
    }
    return null;
});
console.log(JSON.stringify(out));
"""


def decide(*cases):
    if not shutil.which("node"):
        pytest.skip("node missing")
    r = subprocess.run(["node", "-e", HARNESS, str(RULE), json.dumps(list(cases))],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def case(action, groups=("radio",), active=True, local=True):
    return {"action": PREFIX + action, "groups": list(groups), "active": active, "local": local}


SESSIONS = [(True, True), (False, False), (True, False), (False, True)]


@pytest.mark.parametrize("active,local", SESSIONS)
def test_radio_may_send_sms_in_any_session(active, local):
    assert decide(case("Messaging", active=active, local=local)) == ["yes"]


@pytest.mark.parametrize("action", ["Device.Control", "Contacts", "Location"])
def test_other_actions_only_in_the_active_local_session(action):
    got = decide(*(case(action, active=a, local=l) for a, l in SESSIONS))
    assert got == ["yes", None, None, None]


@pytest.mark.parametrize("action", ["Messaging", "Device.Control", "Contacts", "Location"])
def test_outside_group_radio_nothing_is_decided(action):
    assert decide(case(action, groups=("users", "wheel"))) == [None]


@pytest.mark.parametrize("action", ["Modem3gpp.Ussd", "Voice", "Firmware", "Time"])
def test_actions_not_listed_are_left_to_the_policy(action):
    assert decide(case(action), case(action, active=False, local=False)) == [None, None]


def test_actions_of_other_services_are_left_alone():
    c = case("Messaging")
    c["action"] = "org.freedesktop.NetworkManager.Messaging"
    assert decide(c) == [None]
