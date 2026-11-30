# The Android panel (cc-android-panel.c): Android in Waydroid's container (waydroid-plinius).
# Waydroid's container manager is a fake on the test's system bus (id.waydro.Container, its
# interface written out below: Waydroid is Python, its methods are in container_manager.py).
# plinius-android-image, waydroid-plinius-manage and waydroid-plinius-usage are scripts in the
# program's root that answer from files the test writes and log their arguments; pkexec runs
# what it is given. Setting up, resetting and removing run on a page that lists the steps.

import json

import pytest

from gcc_harness import (back, build_panel, call, click, dump, gcc_session, gcc_world,  # noqa: F401
                         set_active, settle, wait, wait_for)

CONTAINER = "id.waydro.Container"
CONTAINER_PATH = "/ContainerManager"
CONTAINER_XML = """<node>
  <interface name='id.waydro.ContainerManager'>
    <method name='Start'><arg type='a{ss}' name='session' direction='in'/></method>
    <method name='Stop'><arg type='b' name='quit_session' direction='in'/></method>
    <method name='Freeze'/>
    <method name='Unfreeze'/>
    <method name='GetSession'><arg type='a{ss}' name='session' direction='out'/></method>
  </interface>
</node>"""

POLICY_DIR = "/usr/share/polkit-1/actions"
POLICY = POLICY_DIR + "/org.plinius.waydroid.policy"
IMAGE = "/usr/lib/waydroid-plinius/plinius-android-image"
MANAGE = "/usr/lib/waydroid-plinius/waydroid-plinius-manage"
USAGE = "/usr/lib/waydroid-plinius/waydroid-plinius-usage"
CFG = "/var/lib/waydroid/waydroid.cfg"
STATE = "/var/lib/waydroid/plinius-android.json"

GLUE = r'''
#include <glib/gstdio.h>
#include "gcc_driver.h"
#include "cc-android-panel.h"

CcPanel *
gcc_test_create_panel (GccTest *t)
{
    return g_object_new (CC_TYPE_ANDROID_PANEL, "window", t->window, NULL);
}

void
gcc_test_setup (GccTest *t)
{
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "static_init")) {
        cc_android_panel_static_init_func ();
        json_builder_add_null_value (result);
        return TRUE;
    }
    /* A file appears while the program runs (a helper's go, a package installed) */
    if (g_str_equal (name, "touch")) {
        g_file_set_contents (json_array_get_string_element (args, 0), "x", -1, NULL);
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "unlink")) {
        g_unlink (json_array_get_string_element (args, 0));
        json_builder_add_null_value (result);
        return TRUE;
    }
    return FALSE;
}
'''

IMAGE_INFO = {"version": "23.2-20261206.1000", "lineage": "23.2", "android": "16",
              "security_patch": "2026-12-01", "built": 1796500000}
SETUP_TEXT = ("Android apps start from the app grid. Android itself starts with the first one, "
              "which takes a little longer.")


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    reps = [(f'"{p}"', f'"{{root}}{p}"') for p in (POLICY_DIR, POLICY, IMAGE, MANAGE, USAGE, CFG, STATE)]
    # Looks every second instead of every three
    reps.append(("#define POLL_SECONDS 3", "#define POLL_SECONDS 1"))
    return build_panel(gcc_session, tmp_path_factory.mktemp("android"), "android", ["cc-android-panel.c"], GLUE,
                       replacements={"cc-android-panel.c": reps}, pkgs=("json-glib-1.0",))


class Android:
    """The phone as the panel finds it: Waydroid's files and the helpers in the program's root."""

    def __init__(self, program, world):
        import shutil
        self.root = program.root
        for d in list(self.root.iterdir()):
            shutil.rmtree(d) if d.is_dir() else d.unlink()
        self.world = world
        self.tmp = world.tmp
        for p in (IMAGE, CFG, POLICY):
            self.path(p).parent.mkdir(parents=True, exist_ok=True)
        # waydroid-plinius is installed
        self.path(POLICY).write_text("<policyconfig/>\n")
        log = self.tmp / "calls"
        # Each helper: its arguments to the log; stdout from <name>.out, the exit code from
        # <name>.code; with <name>.hold it prints <name>.first, waits for <name>.go, then the rest
        for p, name in ((IMAGE, "image"), (MANAGE, "manage"), (USAGE, "usage")):
            t = self.tmp / name
            self.path(p).write_text(f"""#!/bin/bash
echo "{name} $*" >> "{log}"
[ "{name}" = image ] && [ -e "{t}-$1.out" ] && {{ cat "{t}-$1.out"; exit $(cat "{t}-$1.code" 2>/dev/null || echo 0); }}
if [ -e "{t}.hold" ]; then
	cat "{t}.first"
	for i in $(seq 400); do [ -e "{t}.go" ] && break; sleep 0.05; done
fi
[ -e "{t}.sleep" ] && sleep "$(cat "{t}.sleep")"
[ -e "{t}.out" ] && cat "{t}.out"
[ -e "{t}.after" ] && bash "{t}.after"
exit $(cat "{t}.code" 2>/dev/null || echo 0)
""")
            self.path(p).chmod(0o755)
        world.fake_bin.stub("pkexec", 'exec "$@"')

    def path(self, p):
        return self.root / p.lstrip("/")

    def set_up(self, installed=IMAGE_INFO):
        self.path(CFG).write_text("[waydroid]\n")
        if installed is not None:
            self.path(STATE).write_text(json.dumps({"images": {}, "installed": installed}))

    def answer(self, name, out, code=0, sub=None):
        """What helper name prints (sub: plinius-android-image's subcommand)."""
        base = self.tmp / (f"{name}-{sub}" if sub else name)
        (base.parent / (base.name + ".out")).write_text(out if isinstance(out, str) else json.dumps(out))
        (base.parent / (base.name + ".code")).write_text(str(code))

    def hold(self, name, first):
        (self.tmp / f"{name}.hold").write_text("")
        (self.tmp / f"{name}.first").write_text(first)
        return str(self.tmp / f"{name}.go")

    def after(self, name, script):
        (self.tmp / f"{name}.after").write_text(script)

    def calls(self):
        f = self.tmp / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def session(self, state=None, own=True, error=None):
        if error:
            reply = {"error": "org.freedesktop.DBus.Python.RuntimeError", "message": error}
        elif state is None:
            reply = "(@a{ss} {},)"
        else:
            reply = f"({{'state': '{state}', 'user_id': '32011'}},)"
        self.world.service("system", CONTAINER, CONTAINER_PATH, CONTAINER_XML,
                           replies={"GetSession": reply}, own=own)


@pytest.fixture
def android(program, gcc_world):
    return Android(program, gcc_world)


def available(android, **extra):
    android.answer("image", {"result": "ok", "available": dict(IMAGE_INFO, download=1200000000, size=3400000000, **extra)},
                   sub="available")


def up_to_date(android):
    android.answer("image", {"result": "ok", "update": False, "installed": IMAGE_INFO, "available": IMAGE_INFO},
                   code=6, sub="check")


def usage(android, apps=1500000000, files=250000000, system=3400000000):
    android.answer("usage", {"apps": apps, "files": files, "system": system})


def status(screen):
    return screen.one(type="AdwActionRow", text="Android", within=None)["subtitle"] if False else \
        [r for r in screen.find(type="AdwActionRow", text="Android") if r.get("subtitle")][0]["subtitle"]


def values(screen, group):
    """{title: value} of the rows of a group with a value label."""
    g = screen.one(type="AdwPreferencesGroup", text=group)
    out = {}
    for row in g.walk():
        if row.get("type") == "AdwActionRow":
            labels = [n["text"] for n in row.walk() if n.get("type") == "GtkLabel" and n.get("text")]
            out[row["text"]] = labels[0] if labels else row.get("subtitle")
    return out


def groups(screen):
    return [g.get("text") for g in screen.find(type="AdwPreferencesGroup")]


# --- before the set-up -----------------------------------------------------------------------------

def test_not_set_up_shows_the_image_of_the_channel(program, gcc_world, android):
    available(android)
    android.session()
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), dump("page")])
    s = r.dump("page")
    assert status(s) == "Not set up"
    row = s.one(type="AdwActionRow", text="16 (LineageOS 23.2)")
    assert row["subtitle"] == "Security update from 12/01/26. Download 1.2\xa0GB, 3.4\xa0GB on the phone."
    button = s.one(type="GtkButton", text="Set Up Android")
    assert button.get("sensitive", True) and "suggested-action" in button["classes"]
    assert groups(s) == [None, "Set Up"]
    assert not s.has(text="Stop") and not s.has(text="Reset Android…")
    # Nothing about Android runs while it is not set up: only the channel was asked
    assert android.calls() == ["image available --json"]
    assert not gcc_world.calls(CONTAINER, "GetSession")
    assert not r.warnings()


@pytest.mark.parametrize("answer, code, text", [
    ({"result": "noandroid", "available": None}, 6, "The update channel has no Android image yet"),
    ({"result": "android_unreachable", "available": None}, 4, "The update server cannot be reached"),
    ({"result": "unsigned", "available": None}, 1, "The Android image of the update channel cannot be checked"),
    ("not json", 1, "The Android image of the update channel cannot be checked"),
    ("[1, 2]", 0, "The Android image of the update channel cannot be checked"),
])
def test_not_set_up_without_an_image(program, gcc_world, android, answer, code, text):
    android.answer("image", answer, code=code, sub="available")
    android.session()
    r = gcc_world.run(program, [wait_for(subtitle=text), dump("page")])
    s = r.dump("page")
    assert s.one(type="AdwActionRow", text="Android Image")["subtitle"] == text
    assert s.one(type="GtkButton", text="Set Up Android").get("sensitive") is False


def test_without_the_helper(program, gcc_world, android):
    android.path(IMAGE).unlink()
    android.session()
    r = gcc_world.run(program, [wait_for(subtitle="The Android image of the update channel cannot be checked")],
                      check=True)
    assert any("Cannot run" in w["message"] for w in r.warnings())


# --- set up ----------------------------------------------------------------------------------------

def test_set_up_and_running(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.session("RUNNING")
    r = gcc_world.run(program, [wait_for(text="Running", type="AdwActionRow") if False else
                                wait_for(subtitle="Running"),
                                wait_for(subtitle="Android is up to date"), wait_for(text="1.5\xa0GB"), dump("page")])
    s = r.dump("page")
    assert status(s) == "Running"
    assert s.one(type="GtkButton", text="Stop")["tooltip"] == "Ends Android and its apps until the next Android app starts"
    assert groups(s) == [None, "Version", "Storage", None]
    assert values(s, "Version") == {"Android": "16 (LineageOS 23.2)", "Security Update": "12/01/26",
                                    "Image": "23.2-20261206.1000", "Updates": "Android is up to date"}
    assert values(s, "Storage") == {"Apps and Data": "1.5\xa0GB", "Files": "250.0\xa0MB", "System": "3.4\xa0GB"}
    assert s.one(type="AdwActionRow", text="Files")["subtitle"] == (
        "The Android folder in your home: photos, downloads and other files of Android's apps")
    assert s.has(type="AdwButtonRow", text="Reset Android…")
    assert "destructive-action" in s.one(type="AdwButtonRow", text="Remove Android…")["classes"]
    assert not s.has(type="GtkButton", text="Updates")
    assert sorted(android.calls()) == ["image check --json", "usage "]
    assert not r.warnings()


@pytest.mark.parametrize("state, kwargs, text, stop", [
    ("FROZEN", {}, "Paused while no Android app is in use", True),
    ("STOPPED", {}, "Not running. It starts with the first Android app.", False),
    (None, {}, "Not running. It starts with the first Android app.", False),
    (None, {"error": "Waydroid is not initialized"}, "Not running. It starts with the first Android app.", False),
    ("RUNNING", {"own": False}, "Android's service is not running", False),
])
def test_whether_android_runs(program, gcc_world, android, state, kwargs, text, stop):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.session(state, **kwargs)
    r = gcc_world.run(program, [wait_for(subtitle=text), dump("page")])
    s = r.dump("page")
    assert status(s) == text
    assert s.has(type="GtkButton", text="Stop") is stop


def test_without_the_system_bus(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    r = gcc_world.run(program, [wait_for(subtitle="Android's service is not running")], system_bus=False)
    assert any("Cannot watch Waydroid" in w["message"] for w in r.warnings())


def test_stop_ends_android(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.session("RUNNING")
    ctl = gcc_world.control()
    r = gcc_world.run(program, [
        wait_for(subtitle="Running"),
        ctl.set_reply(CONTAINER_PATH, "id.waydro.ContainerManager", "GetSession", "(@a{ss} {},)"),
        click(type="GtkButton", text="Stop"),
        wait_for(subtitle="Not running. It starts with the first Android app."), dump("after")])
    assert [c["args"] for c in gcc_world.calls(CONTAINER, "Stop")] == [[True]]
    assert not r.dump("after").has(type="GtkButton", text="Stop")


def test_a_stop_that_fails_says_so(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.world.service("system", CONTAINER, CONTAINER_PATH, CONTAINER_XML,
                          replies={"GetSession": "({'state': 'RUNNING'},)",
                                   "Stop": {"error": "org.freedesktop.DBus.Python.RuntimeError",
                                            "message": "lxc-stop failed"}})
    r = gcc_world.run(program, [wait_for(subtitle="Running"), click(type="GtkButton", text="Stop"),
                                wait_for(text="Android could not be stopped"), dump("after")])
    s = r.dump("after")
    assert s.one(type="GtkButton", text="Stop").get("sensitive", True)
    assert any("lxc-stop failed" in w["message"] for w in r.warnings())


def test_an_update_leads_to_the_updates_page(program, gcc_world, android):
    android.set_up(installed={"version": "23.2-20261122.1000", "lineage": "23.2", "android": "16",
                              "security_patch": "2026-11-01"})
    android.answer("image", {"result": "ok", "update": True, "installed": {"version": "23.2-20261122.1000"},
                             "available": dict(IMAGE_INFO, download=1)}, sub="check")
    usage(android)
    android.session("STOPPED")
    r = gcc_world.run(program, [wait_for(text="Update Available"), dump("page"),
                                click(type="GtkButton", text="Updates"), settle()])
    s = r.dump("page")
    row = s.one(type="AdwActionRow", text="Update Available")
    assert row["subtitle"] == ("Android 16 (LineageOS 23.2), version 23.2-20261206.1000. "
                               "It is installed with the system updates.")
    # The versions stay those of the image Android has
    assert values(s, "Version")["Image"] == "23.2-20261122.1000"
    assert values(s, "Version")["Security Update"] == "11/01/26"
    assert r.app_actions == [{"action": "launch-panel", "parameter": "('updates', @av [])"}]


def test_versions_from_the_channel_when_no_state_says_them(program, gcc_world, android):
    android.set_up(installed=None)
    up_to_date(android)
    usage(android)
    android.session()
    r = gcc_world.run(program, [wait_for(subtitle="Android is up to date"), dump("page")])
    assert values(r.dump("page"), "Version")["Image"] == "23.2-20261206.1000"


@pytest.mark.parametrize("answer, code, text", [
    ({"result": "noandroid", "update": False, "installed": None, "available": None}, 6,
     "The update channel has no Android image"),
    ({"result": "android_unreachable", "update": False, "installed": None, "available": None}, 4,
     "The update server cannot be reached"),
    ({"result": "malformed", "update": False, "installed": None, "available": None}, 1,
     "The Android image of the update channel cannot be checked"),
])
def test_unknown_versions_and_what_the_check_found(program, gcc_world, android, answer, code, text):
    android.set_up(installed=None)
    android.answer("image", answer, code=code, sub="check")
    usage(android)
    android.session()
    r = gcc_world.run(program, [wait_for(subtitle=text), dump("page")])
    s = r.dump("page")
    rows = values(s, "Version")
    assert rows == {"Image": "Not known yet. It shows once Android has an image from the update channel.",
                    "Updates": text}


def test_a_state_file_without_versions(program, gcc_world, android):
    android.set_up(installed=None)
    android.path(STATE).write_text(json.dumps({"images": {}, "installed": "23.2"}))
    android.answer("image", "", code=1, sub="check")
    usage(android)
    android.session()
    r = gcc_world.run(program, [wait_for(subtitle="The Android image of the update channel cannot be checked"),
                                dump("page")])
    assert "Not known yet" in values(r.dump("page"), "Version")["Image"]


def test_no_storage_without_sizes(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    android.answer("usage", "", code=1)
    android.session()
    r = gcc_world.run(program, [wait_for(subtitle="Android is up to date"), settle(200), dump("page")])
    assert "Storage" not in groups(r.dump("page"))


def test_the_page_follows_a_set_up_made_elsewhere(program, gcc_world, android):
    available(android)
    up_to_date(android)
    usage(android)
    android.session("STOPPED")
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"),
                                call("touch", str(android.path(CFG))),
                                wait_for(text="Version", type="AdwPreferencesGroup", timeout=4000),
                                wait_for(subtitle="Not running. It starts with the first Android app."),
                                dump("page")])
    assert groups(r.dump("page")) == [None, "Version", "Storage", None]


def test_the_page_going_while_the_helpers_run(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    (android.tmp / "usage.sleep").write_text("1")
    android.session("RUNNING")
    r = gcc_world.run(program, [settle(100)])
    assert not r.warnings()


# --- set up, reset, remove -------------------------------------------------------------------------

def step_rows(screen):
    """[(title, icon, dimmed)] of the steps."""
    out = []
    for row in screen.find(type="AdwActionRow"):
        icons = [n.get("icon") for n in row.walk() if n.get("type") == "GtkImage"]
        if icons:
            out.append((row["text"], icons[0], "dim-label" in row.get("classes", ())))
    return out


def test_set_up_lists_its_steps_and_shows_the_download(program, gcc_world, android):
    available(android)
    android.session()
    go = android.hold("manage", "step download\nbytes 0 1000000\n")
    (android.tmp / "manage.out").write_text("bytes 999000 1000000\nbytes 1000000 1000000\n"
                                            "step unpack\nstep setup\nstep start\n")
    android.after("manage", f"echo '[waydroid]' > '{android.path(CFG)}'")
    up_to_date(android)
    usage(android)
    r = gcc_world.run(program, [
        wait_for(contains="Download 1.2\xa0GB"),
        click(type="GtkButton", text="Set Up Android"),
        wait_for(text="0 bytes of 1.0\xa0MB"), dump("download"),
        call("touch", go),
        wait_for(text="Android Is Set Up"), dump("done"),
        click(type="GtkButton", text="Done"),
        wait_for(text="Version", type="AdwPreferencesGroup"), dump("panel")])
    s = r.dump("download")
    assert s.has(type="GtkLabel", text="Setting Up Android")
    assert step_rows(s) == [("Downloading Android", "media-playback-start-symbolic", False),
                            ("Unpacking and checking the image", "content-loading-symbolic", True),
                            ("Setting up Android", "content-loading-symbolic", True),
                            ("Starting Android's service", "content-loading-symbolic", True)]
    assert s.one(type="GtkProgressBar")["fraction"] == 0
    d = r.dump("done")
    assert d.has(type="GtkLabel", text=SETUP_TEXT)
    assert [icon for _, icon, _ in step_rows(d)] == ["object-select-symbolic"] * 4
    assert not d.has(type="GtkProgressBar") and not d.has(type="GtkLabel", text="Details")
    assert android.calls()[1] == "manage setup"
    assert not r.warnings()


def test_rate_and_time_left_only_while_bytes_come(program, gcc_world, android):
    available(android)
    android.session()
    go = android.hold("manage", "step download\nbytes 0 1000000\n")
    (android.tmp / "manage.sleep").write_text("2.1")
    (android.tmp / "manage.out").write_text("bytes 1000 1000000\n")
    go2 = str(android.tmp / "manage2.go")
    android.after("manage", f"""printf 'bytes 999000 1000000\\n'
for i in $(seq 200); do [ -e '{go2}' ] && break; sleep 0.05; done
printf 'bytes 1000000 1000000\\n'
for i in $(seq 200); do [ -e '{go2}.2' ] && break; sleep 0.05; done""")
    (android.tmp / "manage.code").write_text("1")
    r = gcc_world.run(program, [
        wait_for(contains="Download 1.2\xa0GB"),
        click(type="GtkButton", text="Set Up Android"),
        wait_for(text="0 bytes of 1.0\xa0MB"),
        call("touch", go),
        wait_for(contains="less than a minute left", timeout=8000), dump("fast"),
        call("touch", go2),
        wait_for(text="1.0\xa0MB of 1.0\xa0MB"), dump("full"),
        call("touch", go2 + ".2"),
        wait_for(text="Android Was Not Set Up")])
    assert r.dump("fast").has(type="GtkLabel", contains="999.0\xa0kB of 1.0\xa0MB · ")
    # At the end no rate and no time left
    assert not r.dump("full").has(type="GtkLabel", contains="left")


def test_a_slow_download_says_minutes(program, gcc_world, android):
    available(android)
    android.session()
    go = android.hold("manage", "step download\nbytes 0 1000000000\n")
    (android.tmp / "manage.sleep").write_text("2.1")
    (android.tmp / "manage.out").write_text("bytes 1000000 1000000000\n")
    android.after("manage", "sleep 1")
    (android.tmp / "manage.code").write_text("4")
    r = gcc_world.run(program, [
        wait_for(contains="Download 1.2\xa0GB"),
        click(type="GtkButton", text="Set Up Android"),
        wait_for(contains="of 1.0\xa0GB"),
        call("touch", go),
        wait_for(contains="minutes left", timeout=8000), dump("slow"),
        wait_for(text="Android Was Not Set Up"), dump("end")])
    assert r.dump("slow").has(type="GtkLabel", contains="1.0\xa0MB of 1.0\xa0GB · ")
    assert r.dump("end").has(type="GtkLabel", text="The update server cannot be reached. Nothing was changed.")


@pytest.mark.parametrize("code, text", [
    (6, "The update channel has no Android image."),
    (4, "The update server cannot be reached. Nothing was changed."),
    (1, "Something went wrong. See the details below."),
])
def test_a_set_up_that_fails(program, gcc_world, android, code, text):
    available(android)
    android.session()
    android.answer("manage", "step download\nwaydroid-plinius-manage: waydroid init failed\nbytes x y\n", code=code)
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), click(type="GtkButton", text="Set Up Android"),
                                wait_for(text="Android Was Not Set Up"), dump("end")])
    s = r.dump("end")
    assert s.has(type="GtkLabel", text=text)
    assert s.has(type="GtkLabel", text="Details")
    assert not s.has(type="GtkProgressBar")
    assert step_rows(s)[0] == ("Downloading Android", "media-playback-start-symbolic", False)


def test_no_pin_given_changes_nothing(program, gcc_world, android):
    available(android)
    android.session()
    android.answer("manage", "", code=126)
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), click(type="GtkButton", text="Set Up Android"),
                                wait_for(text="Set Up", type="AdwPreferencesGroup"), settle(200), dump("back")])
    assert not r.dump("back").has(type="GtkLabel", text="Setting Up Android")
    assert r.dump("back").one(type="GtkButton", text="Set Up Android").get("sensitive", True)


def test_without_pkexec(program, gcc_world, android, tmp_path):
    available(android)
    android.session()
    (gcc_world.fake_bin.path / "pkexec").unlink()
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), click(type="GtkButton", text="Set Up Android"),
                                wait_for(text="Android Was Not Set Up"), dump("end")])
    assert r.dump("end").has(type="GtkLabel", text="Details")


def test_reset_asks_first(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.session("RUNNING")
    android.answer("manage", "step stop\nstep delete\n")
    r = gcc_world.run(program, [
        wait_for(subtitle="Running"),
        click(type="AdwButtonRow", text="Reset Android…"),
        wait_for(type="AdwSwitchRow", text="Also Delete Android's Files"), dump("ask"),
        set_active(True, type="AdwSwitchRow", text="Also Delete Android's Files"),
        click(type="AdwButtonRow", text="Reset Android"),
        wait_for(text="Android Has Been Reset"), dump("done"),
        back(), wait_for(subtitle="Running"), dump("panel")])
    ask = r.dump("ask")
    assert ask.one(type="AdwSwitchRow", text="Also Delete Android's Files")["active"] is False
    assert "destructive-action" in ask.one(type="AdwButtonRow", text="Reset Android")["classes"]
    assert any("Android starts as new, as on its first start." in (n.get("subtitle") or "") for n in ask.all())
    assert "manage reset --files" in android.calls()
    d = r.dump("done")
    assert d.has(type="GtkLabel", text="Android starts as new with the next Android app.")
    assert step_rows(d) == [("Stopping Android", "object-select-symbolic", False),
                            ("Deleting your Android data", "object-select-symbolic", False)]
    # Back leads to the panel, not to the page that asked
    assert r.dump("panel").has(type="AdwButtonRow", text="Reset Android…")


def test_reset_that_fails(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.session("RUNNING")
    android.answer("manage", "step stop\nwaydroid-plinius-manage: Android does not stop\n", code=1)
    r = gcc_world.run(program, [wait_for(subtitle="Running"), click(type="AdwButtonRow", text="Reset Android…"),
                                click(type="AdwButtonRow", text="Reset Android"),
                                wait_for(text="Android Was Not Reset"), dump("end")])
    assert "manage reset" in android.calls()
    assert r.dump("end").has(type="GtkLabel", text="Details")


def test_remove_takes_android_off_and_the_page_offers_the_set_up(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    available(android)
    android.session("STOPPED")
    android.answer("manage", "step stop\nstep delete\n")
    android.after("manage", f"rm -f '{android.path(CFG)}'")
    r = gcc_world.run(program, [
        wait_for(subtitle="Android is up to date"),
        click(type="AdwButtonRow", text="Remove Android…"),
        wait_for(type="AdwButtonRow", text="Remove Android"), dump("ask"),
        click(type="AdwButtonRow", text="Remove Android"),
        wait_for(text="Android Has Been Removed"), dump("done"),
        click(type="GtkButton", text="Done"),
        wait_for(contains="Download 1.2\xa0GB"), dump("panel")])
    assert any("Android can be set up again here." in (n.get("subtitle") or "") for n in r.dump("ask").all())
    assert "manage remove" in android.calls()
    assert r.dump("done").has(type="GtkLabel", text="Android can be set up again on this page.")
    assert step_rows(r.dump("done"))[1] == ("Removing Android", "object-select-symbolic", False)
    assert status(r.dump("panel")) == "Not set up"


def test_remove_that_fails(program, gcc_world, android):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.session("STOPPED")
    android.answer("manage", "step stop\n", code=1)
    r = gcc_world.run(program, [wait_for(subtitle="Android is up to date"),
                                click(type="AdwButtonRow", text="Remove Android…"),
                                click(type="AdwButtonRow", text="Remove Android"),
                                wait_for(text="Android Was Not Removed")])
    assert not r.warnings()


# --- listed only with waydroid-plinius -------------------------------------------------------------

def test_listed_only_with_waydroid_plinius(program, gcc_world, android):
    policy = android.path(POLICY)
    android.session()
    available(android)
    r = gcc_world.run(program, [call("static_init")])
    assert r.visibility == {"android": "visible"}
    policy.unlink()
    r = gcc_world.run(program, [call("static_init")])
    assert r.visibility == {"android": "hidden"}


def test_the_entry_comes_and_goes_with_the_package(program, gcc_world, android):
    policy = android.path(POLICY)
    policy.unlink()
    android.session()
    available(android)
    r = gcc_world.run(program, [call("static_init"), call("touch", str(policy)), wait(600),
                                call("unlink", str(policy)), wait(600)])
    log = [v for v in r.data.get("visibility", []) if v["id"] == "android"]
    assert [v["visibility"] for v in log][:2] == ["hidden", "visible"]
    assert log[-1]["visibility"] == "hidden"
