# waydroid-plinius-app: the permissions of an Android app as Settings shows and switches
# them, and its removal (pkexec). waydroid is a stand-in: its status comes from FAKE_STATE/FAKE_UID, and a small
# Android behind "waydroid shell" keeps the app's runtime permissions in a JSON file, answers
# dumpsys package as Android 16 does (measured on the phone) and changes them on pm grant/revoke.

import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, load_script

DIR = PKG / "waydroid-plinius"
SCRIPT = DIR / "waydroid-plinius-app"
HELPER = "/usr/lib/waydroid-plinius/waydroid-plinius-app"
A = "android.permission."
UID = "32011"

ANDROID = r'''
import json, os, sys

args = sys.argv[1:]
env = os.environ
if args == ["status"]:
    if env.get("FAKE_STATE"):
        print("Session:\tRUNNING\nContainer:\t%s\nVendor type:\tHALIUM_14" % env["FAKE_STATE"])
        if env.get("FAKE_UID"):
            print("Session user:\tplinius(%s)" % env["FAKE_UID"])
    sys.exit(0)
if args[:2] == ["container", "unfreeze"]:
    sys.exit(1 if env.get("FAKE_UNFREEZE_FAILS") else 0)
assert args[:2] == ["shell", "--"], args
cmd = args[2:]
path = env["FAKE_PERMS"]
perms = json.load(open(path))
if cmd[:2] == ["dumpsys", "package"]:
    if env.get("FAKE_DUMPSYS_FAILS"):
        sys.exit(1)
    if cmd[2] != env.get("FAKE_PACKAGE", "org.example.maps") or os.path.exists(path + ".removed"):
        print("Unable to find package: " + cmd[2])
        sys.exit(0)
    flags = "SYSTEM HAS_CODE" if env.get("FAKE_SYSTEM") else "HAS_CODE ALLOW_CLEAR_USER_DATA"
    out = ["Packages:", "  Package [%s] (1a2b3c):" % cmd[2], "    flags=[ HAS_CODE ]",
           "    privatePkgFlags=[ SYSTEM PRIVILEGED ]", "    pkgFlags=[ %s ]" % flags, "    requested permissions:"]
    out += ["      " + p for p in perms]
    # Install permissions look alike but are not the user's to change
    out += ["    install permissions:", "      android.permission.INTERNET: granted=true",
            "    User 0: ceDataInode=10517717 installed=true hidden=false", "      gids=[3003]",
            "      runtime permissions:"]
    for p, (granted, flags) in perms.items():
        out.append("        %s: granted=%s%s" % (p, "true" if granted else "false",
                                                 ", flags=[ %s]" % "|".join(flags) if flags else ""))
    out += ["      disabledComponents:", "        org.example.Receiver", "",
            "  Queries:", "    User 0:", "      runtime permissions:",
            "        android.permission.CAMERA: granted=true"]
    print("\n".join(out))
    sys.exit(0)
assert cmd[0] == "pm", cmd
if env.get("FAKE_PM_FAILS"):
    sys.exit(1)
if env.get("FAKE_PM_IGNORES"):
    # pm answers 0 also when Android refused
    sys.exit(0)
if cmd[1] == "uninstall":
    open(path + ".removed", "w").close()
    print("Success")
    sys.exit(0)
assert cmd[2:4] == ["--user", "0"], cmd
perm = cmd[5]
if perm not in perms:
    print("Exception occurred while executing: Unknown permission " + perm)
    sys.exit(0)
granted, flags = perms[perm]
names = {"user-set": "USER_SET", "user-fixed": "USER_FIXED"}
if cmd[1] == "grant":
    granted = True
elif cmd[1] == "revoke":
    granted = False
elif cmd[1] == "set-permission-flags":
    flags = sorted(set(flags) | {names[cmd[6]]})
elif cmd[1] == "clear-permission-flags":
    flags = [f for f in flags if f != names[cmd[6]]]
perms[perm] = [granted, flags]
json.dump(perms, open(path, "w"))
'''


@pytest.fixture
def android(tmp_path, fake_bin, monkeypatch):
    """The app's runtime permissions: {permission: [granted, [flags]]}, written for the stand-in."""
    script = tmp_path / "android.py"
    script.write_text(ANDROID)
    fake_bin.stub("waydroid", f'exec "{sys.executable}" "{script}" "$@"')
    perms_file = tmp_path / "perms.json"

    class Android:
        def set(self, perms):
            perms_file.write_text(json.dumps(perms))

        def get(self):
            return json.loads(perms_file.read_text())

        def calls(self):
            return [c for c in fake_bin.calls("waydroid") if c != ["status"]]

        def pm(self):
            return [c[3:] for c in self.calls() if c[:3] == ["shell", "--", "pm"]]

    a = Android()
    a.set({})
    monkeypatch.setenv("FAKE_PERMS", str(perms_file))
    monkeypatch.setenv("FAKE_STATE", "RUNNING")
    monkeypatch.setenv("FAKE_UID", UID)
    monkeypatch.setenv("PKEXEC_UID", UID)
    return a


@pytest.fixture
def tool(fake_bin, monkeypatch, android):
    mod = load_script(SCRIPT)
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    return mod


def listed(tool, capsys, package="org.example.maps"):
    assert tool.main(["x", "list", package]) == 0
    return json.loads(capsys.readouterr().out)


SENSITIVE = ["USER_SENSITIVE_WHEN_GRANTED", "USER_SENSITIVE_WHEN_DENIED"]


def test_lists_the_groups_the_app_asks_for_in_androids_order(tool, android, capsys):
    android.set({
        A + "ACCESS_FINE_LOCATION": [False, SENSITIVE],
        A + "ACCESS_COARSE_LOCATION": [True, SENSITIVE],
        A + "CAMERA": [True, ["GRANTED_BY_DEFAULT"] + SENSITIVE],
        A + "RECORD_AUDIO": [False, []],
        A + "READ_PHONE_STATE": [False, ["SYSTEM_FIXED"]],
        "org.example.maps.OWN_PERMISSION": [True, []],
    })
    assert listed(tool, capsys) == {"state": "running", "removable": True, "groups": [
        {"group": "camera", "granted": True, "fixed": False},
        {"group": "microphone", "granted": False, "fixed": False},
        # Coarse alone counts: the app knows where the phone is
        {"group": "location", "granted": True, "fixed": False},
        {"group": "phone", "granted": False, "fixed": True},
    ]}
    # Only reading
    assert android.pm() == []


def test_background_permissions_alone_make_no_group(tool, android, capsys):
    android.set({A + "ACCESS_BACKGROUND_LOCATION": [True, []], A + "BODY_SENSORS_BACKGROUND": [False, []]})
    assert listed(tool, capsys)["groups"] == []


def test_a_group_is_fixed_only_when_none_of_it_can_be_changed(tool, android, capsys):
    android.set({A + "SEND_SMS": [False, ["APPLY_RESTRICTION"]], A + "READ_SMS": [False, []],
                 A + "READ_CALL_LOG": [False, ["POLICY_FIXED"]]})
    assert listed(tool, capsys)["groups"] == [{"group": "call_log", "granted": False, "fixed": True},
                                              {"group": "sms", "granted": False, "fixed": False}]


def test_an_app_android_does_not_know_has_no_groups(tool, android, capsys):
    android.set({A + "CAMERA": [True, []]})
    assert listed(tool, capsys, "org.example.other") == {"state": "running", "removable": False, "groups": []}


@pytest.mark.parametrize("state", ["STOPPED", "STARTING"])
def test_without_android_running_nothing_is_read(tool, android, capsys, monkeypatch, state):
    monkeypatch.setenv("FAKE_STATE", state)
    assert listed(tool, capsys) == {"state": "stopped", "removable": False, "groups": []}
    assert android.calls() == []


@pytest.mark.parametrize("uid", ["1000", ""])
def test_another_users_android_is_not_read(tool, android, capsys, monkeypatch, uid):
    # Another user's session, or none that Waydroid names
    monkeypatch.setenv("FAKE_UID", uid)
    android.set({A + "CAMERA": [True, []]})
    assert listed(tool, capsys) == {"state": "other-user", "removable": False, "groups": []}
    assert android.calls() == []
    assert tool.main(["x", "set", "org.example.maps", "camera", "off"]) == 3
    assert "does not run (other-user)" in capsys.readouterr().err
    assert android.get()[A + "CAMERA"][0] is True


def test_a_frozen_android_is_thawed_first(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "FROZEN")
    android.set({A + "CAMERA": [True, []]})
    assert listed(tool, capsys)["groups"] == [{"group": "camera", "granted": True, "fixed": False}]
    assert android.calls()[0] == ["container", "unfreeze"]


def test_a_thaw_that_fails_reads_nothing(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "FROZEN")
    monkeypatch.setenv("FAKE_UNFREEZE_FAILS", "1")
    assert tool.main(["x", "list", "org.example.maps"]) == 1
    assert "cannot thaw" in capsys.readouterr().err
    assert android.calls() == [["container", "unfreeze"]]


def test_waydroid_not_answering_fails(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "")
    assert tool.main(["x", "list", "org.example.maps"]) == 1
    assert "does not answer" in capsys.readouterr().err


def test_waydroid_missing_or_hanging_fails(tool, fake_bin, monkeypatch, capsys):
    monkeypatch.setenv("PATH", "/nonexistent")
    assert tool.main(["x", "list", "org.example.maps"]) == 1
    fake_bin.stub("waydroid", "exec sleep 5")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setattr(tool, "TIMEOUT", 0.2)
    assert tool.main(["x", "list", "org.example.maps"]) == 1
    assert "does not answer" in capsys.readouterr().err


def test_dumpsys_failing_fails(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_DUMPSYS_FAILS", "1")
    assert tool.main(["x", "list", "org.example.maps"]) == 1
    assert "cannot read the permissions of org.example.maps" in capsys.readouterr().err


def test_on_grants_the_foreground_permissions_as_set_by_the_user(tool, android):
    android.set({
        A + "ACCESS_FINE_LOCATION": [False, ["USER_FIXED"] + SENSITIVE],
        A + "ACCESS_COARSE_LOCATION": [False, SENSITIVE],
        A + "ACCESS_BACKGROUND_LOCATION": [False, []],
    })
    assert tool.main(["x", "set", "org.example.maps", "location", "on"]) == 0
    perms = android.get()
    # Denied twice in Android (user fixed): granted again all the same
    assert perms[A + "ACCESS_FINE_LOCATION"] == [True, sorted(["USER_SET"] + SENSITIVE)]
    assert perms[A + "ACCESS_COARSE_LOCATION"] == [True, sorted(["USER_SET"] + SENSITIVE)]
    # In the background only by the user's own step in Android
    assert perms[A + "ACCESS_BACKGROUND_LOCATION"] == [False, []]
    fine = A + "ACCESS_FINE_LOCATION"
    assert android.pm()[:3] == [["clear-permission-flags", "--user", "0", "org.example.maps", fine, "user-fixed"],
                                ["grant", "--user", "0", "org.example.maps", fine],
                                ["set-permission-flags", "--user", "0", "org.example.maps", fine, "user-set"]]


def test_off_revokes_all_of_the_group_background_too(tool, android):
    android.set({A + "ACCESS_FINE_LOCATION": [True, []], A + "ACCESS_BACKGROUND_LOCATION": [True, []],
                 A + "CAMERA": [True, []]})
    assert tool.main(["x", "set", "org.example.maps", "location", "off"]) == 0
    perms = android.get()
    assert perms[A + "ACCESS_FINE_LOCATION"] == [False, ["USER_SET"]]
    assert perms[A + "ACCESS_BACKGROUND_LOCATION"] == [False, ["USER_SET"]]
    # Another group stays
    assert perms[A + "CAMERA"] == [True, []]
    assert [c[0] for c in android.pm()] == ["revoke", "set-permission-flags"] * 2


def test_fixed_permissions_are_left_alone(tool, android):
    android.set({A + "SEND_SMS": [False, ["APPLY_RESTRICTION"]], A + "READ_SMS": [False, []]})
    assert tool.main(["x", "set", "org.example.maps", "sms", "on"]) == 0
    assert android.get()[A + "SEND_SMS"] == [False, ["APPLY_RESTRICTION"]]
    assert android.get()[A + "READ_SMS"][0] is True
    assert {c[4] for c in android.pm()} == {A + "READ_SMS"}


@pytest.mark.parametrize("perms", [{}, {A + "CAMERA": [True, ["SYSTEM_FIXED"]]},
                                   {A + "ACCESS_BACKGROUND_LOCATION": [False, []]}])
def test_nothing_to_change_fails(tool, android, capsys, perms):
    android.set(perms)
    group = "location" if A + "ACCESS_BACKGROUND_LOCATION" in perms else "camera"
    assert tool.main(["x", "set", "org.example.maps", group, "on"]) == 1
    assert f"no permission of {group} that can be changed" in capsys.readouterr().err
    assert android.pm() == []


def test_android_refusing_quietly_is_noticed(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_PM_IGNORES", "1")
    android.set({A + "CAMERA": [False, []]})
    assert tool.main(["x", "set", "org.example.maps", "camera", "on"]) == 1
    assert "Android did not grant camera for org.example.maps" in capsys.readouterr().err


def test_a_permission_gone_meanwhile_counts_as_not_done(tool, android, capsys, monkeypatch):
    android.set({A + "CAMERA": [True, []]})
    # The app was removed while switching: no runtime permissions afterwards
    monkeypatch.setenv("FAKE_PM_IGNORES", "1")
    real = tool.runtime
    answers = iter([real("org.example.maps"), {}])
    monkeypatch.setattr(tool, "runtime", lambda package: next(answers))
    assert tool.main(["x", "set", "org.example.maps", "camera", "on"]) == 1
    assert "did not grant" in capsys.readouterr().err


def test_pm_failing_fails(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_PM_FAILS", "1")
    android.set({A + "CAMERA": [False, []]})
    assert tool.main(["x", "set", "org.example.maps", "camera", "on"]) == 1
    assert "pm clear-permission-flags --user 0 org.example.maps android.permission.CAMERA user-fixed failed" in \
        capsys.readouterr().err


def test_without_android_running_nothing_is_set(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "STOPPED")
    assert tool.main(["x", "set", "org.example.maps", "camera", "on"]) == 3
    assert "does not run (stopped)" in capsys.readouterr().err


@pytest.mark.parametrize("pkexec_uid", [None, "plinius"])
def test_only_through_pkexec(tool, android, capsys, monkeypatch, pkexec_uid):
    if pkexec_uid is None:
        monkeypatch.delenv("PKEXEC_UID")
    else:
        monkeypatch.setenv("PKEXEC_UID", pkexec_uid)
    assert tool.main(["x", "list", "org.example.maps"]) == 1
    assert "through pkexec" in capsys.readouterr().err
    assert android.calls() == []


@pytest.mark.parametrize("argv", [
    [],
    ["list"],
    ["list", "org.example.maps", "more"],
    ["show", "org.example.maps"],
    ["list", "chrome"],
    ["list", "--user"],
    ["list", "com.example.app;reboot"],
    ["list", "c." + "a" * 254],
    ["set", "org.example.maps", "camera"],
    ["set", "org.example.maps", "camera", "yes"],
    ["set", "org.example.maps", "android.permission.CAMERA", "on"],
    ["set", "-g", "camera", "on"],
    ["remove"],
    ["remove", "org.example.maps", "now"],
    ["remove", "--user"],
])
def test_bad_arguments_are_refused(tool, android, argv, capsys):
    assert tool.main(["x"] + argv) == 2
    assert "usage:" in capsys.readouterr().err
    assert android.calls() == []


def test_every_group_is_one_settings_shows():
    gcc = (PKG / "gnome-control-center-plinius" / "cc-plinius-appaccess.c").read_text()
    tool = load_script(SCRIPT)
    for group, _ in tool.GROUPS:
        assert f'{{ "{group}", N_(' in gcc


def test_policy_lets_the_active_user_run_only_this_helper():
    actions = {a.get("id"): a for a in ET.parse(DIR / "org.plinius.waydroid.policy").getroot().findall("action")}
    action = actions["org.plinius.waydroid.app"]
    d = action.find("defaults")
    assert (d.findtext("allow_any"), d.findtext("allow_inactive"), d.findtext("allow_active")) == ("no", "no", "yes")
    assert action.find("annotate[@key='org.freedesktop.policykit.exec.path']").text == HELPER


def test_settings_calls_this_helper_through_pkexec():
    gcc = (PKG / "gnome-control-center-plinius" / "cc-plinius-appaccess.c").read_text()
    assert re.search(r'#define ANDROID_APP_HELPER +"%s"' % re.escape(HELPER), gcc)
    assert '"pkexec", ANDROID_APP_HELPER, "list"' in gcc
    assert '"pkexec", ANDROID_APP_HELPER, "set"' in gcc
    assert '"pkexec", ANDROID_APP_HELPER, "remove"' in gcc


def test_runs_as_a_program(android, fake_bin):
    env = fake_bin.env(isolated=True)
    r = subprocess.run([str(SCRIPT), "list", "org.example.maps"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and json.loads(r.stdout)["state"] == "running"
    assert subprocess.run([str(SCRIPT), "-a"], env=env, capture_output=True).returncode == 2


def test_an_app_of_androids_system_is_not_removable(tool, android, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_SYSTEM", "1")
    android.set({A + "CAMERA": [True, []]})
    assert listed(tool, capsys)["removable"] is False
    assert tool.main(["x", "remove", "org.example.maps"]) == 1
    assert "org.example.maps is part of Android and is not removed" in capsys.readouterr().err
    assert android.pm() == []


def test_remove_uninstalls_the_app_and_checks_it_is_gone(tool, android, capsys):
    android.set({A + "CAMERA": [True, []]})
    assert tool.main(["x", "remove", "org.example.maps"]) == 0
    assert android.pm() == [["uninstall", "org.example.maps"]]
    assert listed(tool, capsys) == {"state": "running", "removable": False, "groups": []}


def test_an_app_already_gone_counts_as_removed(tool, android):
    assert tool.main(["x", "remove", "org.example.other"]) == 0
    assert android.pm() == []


@pytest.mark.parametrize("fault", ["FAKE_PM_IGNORES", "FAKE_PM_FAILS"])
def test_an_app_android_keeps_is_reported(tool, android, capsys, monkeypatch, fault):
    monkeypatch.setenv(fault, "1")
    assert tool.main(["x", "remove", "org.example.maps"]) == 1
    assert "Android did not remove org.example.maps" in capsys.readouterr().err


@pytest.mark.parametrize("state, uid, code", [("STOPPED", UID, 3), ("RUNNING", "1000", 3)])
def test_remove_only_in_the_callers_running_android(tool, android, monkeypatch, state, uid, code):
    monkeypatch.setenv("FAKE_STATE", state)
    monkeypatch.setenv("FAKE_UID", uid)
    assert tool.main(["x", "remove", "org.example.maps"]) == code
    assert android.calls() == []
