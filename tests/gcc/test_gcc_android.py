# The Android panel (cc-android-panel.c): Android in Waydroid's container (waydroid-plinius).
# Waydroid's container manager is a fake on the test's system bus (id.waydro.Container, its
# interface written out below: Waydroid is Python, its methods are in container_manager.py).
# plinius-android-image, waydroid-plinius-manage and waydroid-plinius-usage are scripts in the
# program's root that answer from files the test writes and log their arguments; pkexec runs
# what it is given. Setting up, resetting and removing run on a page that lists the steps.
# waydroid-plinius-stores is such a script as well: the app stores' switches, and the stores that
# come in after a set-up or reset.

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
STORES = "/usr/lib/waydroid-plinius/waydroid-plinius-stores"
GOOGLE = "/usr/lib/waydroid-plinius/waydroid-plinius-google"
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
SETUP_TEXT = "Android apps start from the app grid. The app stores are there too, to install more apps."
STORES_FAILED = "The app stores could not be installed; turn them on below App Stores."


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    reps = [(f'"{p}"', f'"{{root}}{p}"') for p in (POLICY_DIR, POLICY, IMAGE, MANAGE, USAGE, STORES, GOOGLE, CFG,
                                                                  STATE)]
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
        for p, name in ((IMAGE, "image"), (MANAGE, "manage"), (USAGE, "usage"), (STORES, "stores"),
                        (GOOGLE, "google")):
            t = self.tmp / name
            self.path(p).write_text(f"""#!/bin/bash
echo "{name} $*" >> "{log}"
[ -e "{t}-$1.after" ] && bash "{t}-$1.after" "$@"
[ -e "{t}-$1.hold" ] && for i in $(seq 400); do [ -e "{t}-$1.go" ] && break; sleep 0.05; done
[ -e "{t}-$1.out" ] && {{ cat "{t}-$1.out"; exit $(cat "{t}-$1.code" 2>/dev/null || echo 0); }}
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
    assert sorted(android.calls()) == ["google status --json", "image check --json", "stores list --json", "usage "]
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
                            ("Starting Android's service", "content-loading-symbolic", True),
                            ("Installing the app stores", "content-loading-symbolic", True)]
    assert s.one(type="GtkProgressBar")["fraction"] == 0
    d = r.dump("done")
    assert d.has(type="GtkLabel", text=SETUP_TEXT)
    assert [icon for _, icon, _ in step_rows(d)] == ["object-select-symbolic"] * 5
    assert not d.has(type="GtkProgressBar") and not d.has(type="GtkLabel", text="Details")
    assert android.calls()[1:3] == ["manage setup", "stores defaults"]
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
    assert d.has(type="GtkLabel", text="Android has started as new. The app stores are in the app grid again.")
    assert step_rows(d) == [("Stopping Android", "object-select-symbolic", False),
                            ("Deleting your Android data", "object-select-symbolic", False),
                            ("Installing the app stores", "object-select-symbolic", False)]
    assert android.calls().index("stores defaults") > android.calls().index("manage reset --files")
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


# --- app stores ------------------------------------------------------------------------------------

def stores_answer(installed, running=True):
    """waydroid-plinius-stores list --json: F-Droid, Aurora Store, Droid-ify with installed[i]."""
    ids = (("fdroid", "F-Droid", True), ("aurora", "Aurora Store", True), ("droidify", "Droid-ify", False))
    return {"running": running, "stores": [{"id": i, "name": n, "package": f"pkg.{i}", "default": d, "installed": x}
                                           for (i, n, d), x in zip(ids, installed)]}


def stores(android, installed, running=True):
    android.answer("stores", stores_answer(installed, running), sub="list")


def switches(screen):
    """{store: (active, sensitive)} of the App Stores group."""
    g = screen.one(type="AdwPreferencesGroup", text="App Stores")
    out = {}
    for row in [n for n in g.walk() if n.get("type") == "AdwActionRow"]:
        sw = [n for n in row.walk() if n.get("type") == "GtkSwitch"]
        if sw:
            out[row["text"]] = (sw[0]["active"], sw[0].get("sensitive", True))
    return out


def set_up_running(android, installed=(True, False, None), state="RUNNING"):
    android.set_up()
    up_to_date(android)
    usage(android)
    stores(android, installed)
    android.session(state)


def test_the_app_stores_with_what_android_has(program, gcc_world, android):
    set_up_running(android)
    r = gcc_world.run(program, [wait_for(text="Aurora Store"), wait_for(subtitle="Android is up to date"),
                                wait_for(text="1.5\xa0GB"), dump("page")])
    s = r.dump("page")
    assert groups(s) == [None, "Version", "App Stores", "Storage", None]
    assert switches(s) == {"F-Droid": (True, True), "Aurora Store": (False, True), "Droid-ify": (False, True)}
    assert s.one(type="AdwActionRow", text="Aurora Store")["subtitle"] == "Apps from Google Play, without a Google account"
    assert s.one(type="AdwActionRow", text="F-Droid")["subtitle"] == (
        "Free apps, built from their source code and checked by F-Droid")
    # IzzyOnDroid comes with F-Droid, below the stores
    izzy = s.one(type="AdwActionRow", text="IzzyOnDroid")
    assert izzy["subtitle"] == "More apps for F-Droid, straight from their developers. F-Droid asks before it adds them."
    rows = [n["text"] for n in s.one(type="AdwPreferencesGroup", text="App Stores").walk()
            if n.get("type") == "AdwActionRow"]
    assert rows == ["F-Droid", "Aurora Store", "Droid-ify", "IzzyOnDroid"]
    assert not r.warnings()


def test_a_store_without_a_summary_and_entries_that_are_no_stores(program, gcc_world, android):
    set_up_running(android)
    answer = stores_answer((False, False, False))
    answer["stores"] += [{"id": "newstore", "name": "New Store", "installed": True}, {"id": "x"}, [1], "text"]
    android.answer("stores", answer, sub="list")
    r = gcc_world.run(program, [wait_for(text="New Store"), dump("page")])
    s = r.dump("page")
    assert s.one(type="AdwActionRow", text="New Store").get("subtitle") in (None, "")
    assert switches(s)["New Store"] == (True, True)
    # Without F-Droid in Android no catalog for it
    assert not s.has(type="AdwActionRow", text="IzzyOnDroid")


@pytest.mark.parametrize("answer, code", [("not json", 0), (json.dumps({"stores": "x"}), 0),
                                          (json.dumps(stores_answer((True, True, True))), 1)])
def test_no_app_stores_without_a_list(program, gcc_world, android, answer, code):
    android.set_up()
    up_to_date(android)
    usage(android)
    android.answer("stores", answer, code=code, sub="list")
    android.session("RUNNING")
    r = gcc_world.run(program, [wait_for(text="1.5\xa0GB"), settle(200), dump("page")])
    assert "App Stores" not in groups(r.dump("page"))


def test_stores_not_known_yet_are_off(program, gcc_world, android):
    set_up_running(android, (None, None, None), state="STOPPED")
    r = gcc_world.run(program, [wait_for(text="Aurora Store"), dump("page")])
    assert switches(r.dump("page")) == {"F-Droid": (False, True), "Aurora Store": (False, True),
                                        "Droid-ify": (False, True)}


def test_turning_a_store_on_installs_it(program, gcc_world, android):
    set_up_running(android)
    (android.tmp / "stores-install.hold").write_text("")
    # Once installed, Android has it
    android.after("stores-install", f"""cat > '{android.tmp}/stores-list.out' <<'X'
{json.dumps(stores_answer((True, True, None)))}
X""")
    go = str(android.tmp / "stores-install.go")
    r = gcc_world.run(program, [
        wait_for(text="Aurora Store"),
        set_active(True, type="GtkSwitch", within={"type": "AdwActionRow", "text": "Aurora Store"}),
        wait_for(type="AdwSpinner"), dump("busy"),
        # Another switch waits for this one
        set_active(True, type="GtkSwitch", within={"type": "AdwActionRow", "text": "Droid-ify"}), dump("other"),
        call("touch", go),
        wait(300), settle(), dump("done")])
    assert switches(r.dump("busy"))["Aurora Store"] == (True, False)
    assert switches(r.dump("other"))["Droid-ify"] == (False, True)
    assert switches(r.dump("done")) == {"F-Droid": (True, True), "Aurora Store": (True, True),
                                        "Droid-ify": (False, True)}
    assert "stores install aurora" in android.calls()
    assert "stores install droidify" not in android.calls()
    assert android.calls().count("stores list --json") >= 2
    assert not r.dump("done").has(type="AdwSpinner")


def test_turning_a_store_off_removes_it(program, gcc_world, android):
    set_up_running(android)
    android.answer("stores", "", code=0, sub="remove")
    android.after("stores-remove", f"""cat > '{android.tmp}/stores-list.out' <<'X'
{json.dumps(stores_answer((False, False, None)))}
X""")
    r = gcc_world.run(program, [
        wait_for(text="F-Droid"),
        set_active(False, type="GtkSwitch", within={"type": "AdwActionRow", "text": "F-Droid"}),
        wait(400), settle(), dump("done")])
    assert "stores remove fdroid" in android.calls()
    assert switches(r.dump("done"))["F-Droid"] == (False, True)


@pytest.mark.parametrize("sub, store, active, code, text", [
    ("install", "Aurora Store", True, 4, "The store could not be downloaded"),
    ("install", "Aurora Store", True, 5, "Android did not start"),
    ("install", "Aurora Store", True, 1, "The store could not be installed"),
    ("remove", "F-Droid", False, 1, "The store could not be removed"),
])
def test_a_store_change_that_fails_says_why(program, gcc_world, android, sub, store, active, code, text):
    set_up_running(android)
    android.answer("stores", "", code=code, sub=sub)
    r = gcc_world.run(program, [
        wait_for(text="Aurora Store"),
        set_active(active, type="GtkSwitch", within={"type": "AdwActionRow", "text": store}),
        wait_for(text=text), dump("after")])
    # The switch shows what Android has
    assert switches(r.dump("after"))[store] == (not active, True)


def test_a_store_change_without_the_helper(program, gcc_world, android):
    set_up_running(android)
    r = gcc_world.run(program, [
        wait_for(text="Aurora Store"),
        call("unlink", str(android.path(STORES))),
        set_active(True, type="GtkSwitch", within={"type": "AdwActionRow", "text": "Aurora Store"}),
        wait_for(text="The store could not be installed"), dump("after"),
        set_active(False, type="GtkSwitch", within={"type": "AdwActionRow", "text": "F-Droid"}),
        wait_for(text="The store could not be removed")], check=True)
    assert switches(r.dump("after"))["Aurora Store"] == (False, True)
    assert any("Cannot run" in w["message"] for w in r.warnings())


def test_the_stores_are_listed_again_when_android_starts(program, gcc_world, android):
    set_up_running(android, (None, None, None), state="STOPPED")
    ctl = gcc_world.control()
    r = gcc_world.run(program, [
        wait_for(subtitle="Not running. It starts with the first Android app."),
        wait_for(text="Aurora Store"),
        ctl.set_reply(CONTAINER_PATH, "id.waydro.ContainerManager", "GetSession", "({'state': 'RUNNING'},)"),
        wait_for(subtitle="Running", timeout=4000), wait(500), settle(), dump("running")])
    assert android.calls().count("stores list --json") >= 2


def test_izzyondroid_asks_f_droid(program, gcc_world, android):
    set_up_running(android)
    (android.tmp / "stores-repo.hold").write_text("")
    android.answer("stores", "", code=0, sub="repo")
    go = str(android.tmp / "stores-repo.go")
    r = gcc_world.run(program, [
        wait_for(text="IzzyOnDroid"),
        click(type="GtkButton", text="Add…"), wait_for(type="AdwSpinner"), dump("busy"),
        call("touch", go), wait(300), settle(), dump("done")])
    assert r.dump("busy").one(type="GtkButton", text="Add…").get("sensitive") is False
    assert r.dump("done").one(type="GtkButton", text="Add…").get("sensitive", True)
    assert "stores repo izzy" in android.calls()
    assert not r.warnings()


@pytest.mark.parametrize("code, text", [(5, "Android did not start"), (1, "F-Droid could not be asked")])
def test_izzyondroid_that_fails(program, gcc_world, android, code, text):
    set_up_running(android)
    android.answer("stores", "", code=code, sub="repo")
    gcc_world.run(program, [wait_for(text="IzzyOnDroid"), click(type="GtkButton", text="Add…"), wait_for(text=text)])


def test_izzyondroid_without_the_helper(program, gcc_world, android):
    set_up_running(android)
    r = gcc_world.run(program, [wait_for(text="IzzyOnDroid"), call("unlink", str(android.path(STORES))),
                                click(type="GtkButton", text="Add…"), wait_for(text="F-Droid could not be asked")],
                      check=True)
    assert any("Cannot run" in w["message"] for w in r.warnings())


@pytest.mark.parametrize("code", [4, 5, 1])
def test_a_set_up_whose_stores_do_not_come(program, gcc_world, android, code):
    available(android)
    android.session()
    android.answer("manage", "step download\nstep unpack\nstep setup\nstep start\n")
    android.after("manage", f"echo '[waydroid]' > '{android.path(CFG)}'")
    android.answer("stores", "step stores\nwaydroid-plinius-stores: Android did not start\n", code=code,
                   sub="defaults")
    up_to_date(android)
    usage(android)
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), click(type="GtkButton", text="Set Up Android"),
                                wait_for(text="Android Is Set Up"), dump("done")])
    d = r.dump("done")
    assert d.has(type="GtkLabel", text="Android apps start from the app grid. " + STORES_FAILED)
    assert step_rows(d)[-1] == ("Installing the app stores", "dialog-warning-symbolic", False)


def test_a_set_up_whose_stores_are_there_already(program, gcc_world, android):
    available(android)
    android.session()
    android.answer("manage", "step start\n")
    android.after("manage", f"echo '[waydroid]' > '{android.path(CFG)}'")
    android.answer("stores", "step stores\n", code=6, sub="defaults")
    up_to_date(android)
    usage(android)
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), click(type="GtkButton", text="Set Up Android"),
                                wait_for(text="Android Is Set Up"), dump("done")])
    assert r.dump("done").has(type="GtkLabel", text=SETUP_TEXT)


def test_a_set_up_without_the_stores_helper(program, gcc_world, android):
    available(android)
    android.session()
    android.answer("manage", "step start\n")
    android.after("manage", f"echo '[waydroid]' > '{android.path(CFG)}'; rm -f '{android.path(STORES)}'")
    up_to_date(android)
    usage(android)
    r = gcc_world.run(program, [wait_for(contains="Download 1.2\xa0GB"), click(type="GtkButton", text="Set Up Android"),
                                wait_for(text="Android Is Set Up"), dump("done")])
    assert r.dump("done").has(type="GtkLabel", text="Android apps start from the app grid. " + STORES_FAILED)


def test_a_reset_whose_stores_do_not_come(program, gcc_world, android):
    set_up_running(android)
    android.answer("manage", "step stop\nstep delete\n")
    android.answer("stores", "", code=5, sub="defaults")
    r = gcc_world.run(program, [wait_for(subtitle="Running"), click(type="AdwButtonRow", text="Reset Android…"),
                                click(type="AdwButtonRow", text="Reset Android"),
                                wait_for(text="Android Has Been Reset"), dump("done")])
    assert r.dump("done").has(type="GtkLabel", text="Android starts as new with the next Android app. " + STORES_FAILED)


def test_remove_does_not_bring_stores(program, gcc_world, android):
    set_up_running(android)
    android.answer("manage", "step stop\nstep delete\n")
    android.after("manage", f"rm -f '{android.path(CFG)}'")
    available(android)
    gcc_world.run(program, [wait_for(subtitle="Running"), click(type="AdwButtonRow", text="Remove Android…"),
                            click(type="AdwButtonRow", text="Remove Android"), wait_for(text="Android Has Been Removed")])
    assert "stores defaults" not in android.calls()


def test_the_page_going_while_a_store_changes(program, gcc_world, android):
    set_up_running(android)
    (android.tmp / "stores-install.hold").write_text("")
    (android.tmp / "stores-repo.hold").write_text("")
    r = gcc_world.run(program, [
        wait_for(text="IzzyOnDroid"),
        set_active(True, type="GtkSwitch", within={"type": "AdwActionRow", "text": "Aurora Store"}),
        click(type="GtkButton", text="Add…"), settle(100)])
    assert not r.warnings()


# --- Google's services -----------------------------------------------------------------------------

GOOGLE_VARIANTS = [{"id": "microg", "name": "microG", "version": "0.3.18", "download": 112732547},
                   {"id": "google", "name": "Google", "version": "MindTheGapps", "download": 293924456}]


def google(android, variant="none", last=None, code=0):
    android.answer("google", {"variant": variant, "last": last, "variants": GOOGLE_VARIANTS}, code=code, sub="status")


def checks(screen):
    """{choice: active} of the Google Services group."""
    g = screen.one(type="AdwPreferencesGroup", text="Google Services")
    out = {}
    for row in [n for n in g.walk() if n.get("type") == "AdwActionRow"]:
        c = [n for n in row.walk() if n.get("type") == "GtkCheckButton"]
        if c:
            out[row["text"]] = c[0]["active"]
    return out


def set_up_google(android, variant="none", last=None, gsf_id=None):
    android.set_up()
    up_to_date(android)
    android.answer("usage", {"apps": 1500000000, "files": 250000000, "system": 3400000000, "gsf_id": gsf_id})
    google(android, variant, last)
    android.session("STOPPED")


def choose(name):
    return set_active(True, type="GtkCheckButton", within={"type": "AdwActionRow", "text": name})


def test_the_google_choice_as_android_has_it(program, gcc_world, android):
    set_up_google(android, "microg", "microg")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"), wait_for(text="1.5\xa0GB"),
                                dump("page")])
    s = r.dump("page")
    assert groups(s) == [None, "Version", "Google Services", "Storage", None]
    assert checks(s) == {"None": False, "microG": True, "Google": False}
    assert s.one(type="AdwActionRow", text="microG")["subtitle"] == (
        "A free replacement for Google's services: signing in, notifications and location, without Google's own apps. "
        "Download 112.7\xa0MB.")
    assert "Download 293.9\xa0MB." in s.one(type="AdwActionRow", text="Google")["subtitle"]
    # The registration is only of use with Google's own services
    assert not s.has(type="AdwActionRow", text="Device Registration")
    assert "google status --json" in android.calls()
    assert not r.warnings()


@pytest.mark.parametrize("answer, code", [("not json", 0), (json.dumps({"variant": "other", "variants": []}), 0),
                                          (json.dumps({"variant": "none"}), 0),
                                          (json.dumps({"variant": "none", "variants": []}), 1)])
def test_no_google_choice_without_a_status(program, gcc_world, android, answer, code):
    set_up_google(android)
    android.answer("google", answer, code=code, sub="status")
    r = gcc_world.run(program, [wait_for(text="1.5\xa0GB"), settle(200), dump("page")])
    assert "Google Services" not in groups(r.dump("page"))


def test_odd_entries_of_the_status(program, gcc_world, android):
    set_up_google(android)
    android.answer("google", {"variant": "none", "last": 5, "variants": [1, {"id": "none"}, {"id": "x"},
                                                                         {"id": "microg", "download": 1000}]},
                   sub="status")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"), dump("page")])
    s = r.dump("page")
    assert checks(s)["None"] is True
    assert "Download 1.0\xa0kB." in s.one(type="AdwActionRow", text="microG")["subtitle"]


def test_google_asks_first_and_switches(program, gcc_world, android):
    set_up_google(android, "microg", "microg")
    android.answer("google", "step download\nbytes 0 100\nbytes 100 100\nstep stop\nstep install\nstep data\n",
                   sub="set")
    android.answer("stores", "step start\n", sub="start")
    # Once switched, the status says so
    android.after("google-set", f"""cat > '{android.tmp}/google-status.out' <<'X'
{json.dumps({"variant": "google", "last": "google", "variants": GOOGLE_VARIANTS})}
X""")
    r = gcc_world.run(program, [
        wait_for(text="Google Services", type="AdwPreferencesGroup"),
        choose("Google"), wait_for(type="AdwButtonRow", text="Switch"), dump("ask"),
        click(type="AdwButtonRow", text="Switch"),
        wait_for(text="Google Services Changed"), dump("done"),
        click(type="GtkButton", text="Done"), wait_for(text="Google Services", type="AdwPreferencesGroup"),
        wait(300), settle(), dump("panel")])
    ask = r.dump("ask")
    text = " ".join(n.get("subtitle") or "" for n in ask.all())
    assert "Google is downloaded (293.9\xa0MB) and checked, Android stops and starts again with Google" in text
    assert "The data of Google's services in Android goes, with the Google accounts there." in text
    assert "they come from MindTheGapps, and Google's terms apply to them." in text
    assert "suggested-action" in ask.one(type="AdwButtonRow", text="Switch")["classes"]
    d = r.dump("done")
    assert step_rows(d) == [("Downloading", "object-select-symbolic", False),
                            ("Stopping Android", "object-select-symbolic", False),
                            ("Changing Android's system", "object-select-symbolic", False),
                            ("Deleting the data of the old services", "object-select-symbolic", False),
                            ("Starting Android", "object-select-symbolic", False)]
    assert d.has(type="GtkLabel", contains="Register the phone with Google below Google Services")
    calls = android.calls()
    assert calls.index("google set google") < calls.index("stores start")
    assert checks(r.dump("panel")) == {"None": False, "microG": False, "Google": True}


def test_microg_without_data_of_another_and_back_without_switching(program, gcc_world, android):
    set_up_google(android)
    r = gcc_world.run(program, [
        wait_for(text="Google Services", type="AdwPreferencesGroup"),
        choose("microG"), wait_for(type="AdwButtonRow", text="Switch"), dump("ask"),
        back(), wait_for(text="Google Services", type="AdwPreferencesGroup"), dump("back")])
    text = " ".join(n.get("subtitle") or "" for n in r.dump("ask").all())
    assert "microG is downloaded (112.7\xa0MB)" in text
    assert "The data of Google's services" not in text and "MindTheGapps" not in text
    # Nothing was chosen: the choice is as Android has it
    assert checks(r.dump("back"))["None"] is True
    assert not any(c.startswith("google set") for c in android.calls())


def test_microg_steps_without_data(program, gcc_world, android):
    set_up_google(android)
    android.answer("google", "step download\nstep stop\nstep install\n", sub="set")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                                choose("microG"), click(type="AdwButtonRow", text="Switch"),
                                wait_for(text="Google Services Changed"), dump("done")])
    d = r.dump("done")
    assert [t for t, _, _ in step_rows(d)] == ["Downloading", "Stopping Android", "Changing Android's system",
                                               "Starting Android"]
    assert d.has(type="GtkLabel", text="Android has started with microG.")


def test_none_takes_googles_services_out(program, gcc_world, android):
    set_up_google(android, "google", "google")
    android.answer("google", "step stop\nstep install\n", sub="set")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                                choose("None"), wait_for(type="AdwButtonRow", text="Take Google's Services Out"),
                                dump("ask"), click(type="AdwButtonRow", text="Take Google's Services Out"),
                                wait_for(text="Google Services Changed"), dump("done")])
    assert "destructive-action" in r.dump("ask").one(type="AdwButtonRow", text="Take Google's Services Out")["classes"]
    d = r.dump("done")
    assert [t for t, _, _ in step_rows(d)] == ["Stopping Android", "Changing Android's system"]
    assert d.has(type="GtkLabel", text="Android starts without Google's services from now on.")
    assert "google set none" in android.calls() and "stores start" not in android.calls()


@pytest.mark.parametrize("code, title, text", [
    (4, "Google Services Not Changed", "The download could not be had. Nothing was changed."),
    (1, "Google Services Not Changed", "Something went wrong. See the details below."),
])
def test_a_switch_that_fails(program, gcc_world, android, code, title, text):
    set_up_google(android)
    android.answer("google", "step download\n", code=code, sub="set")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                                choose("Google"), click(type="AdwButtonRow", text="Switch"),
                                wait_for(text=title), dump("end")])
    assert r.dump("end").has(type="GtkLabel", text=text)
    assert "stores start" not in android.calls()


def test_a_switch_with_nothing_to_do_still_starts_android(program, gcc_world, android):
    set_up_google(android)
    android.answer("google", "", code=6, sub="set")
    gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                            choose("microG"), click(type="AdwButtonRow", text="Switch"),
                            wait_for(text="Android has started with microG.")])
    assert "stores start" in android.calls()


@pytest.mark.parametrize("undo_code, title, text", [
    (0, "Google Services Not Changed",
     "Android did not start with them, so they were taken out again. See the details below."),
    (1, "Android Did Not Start",
     "Android did not start with the new Google services, and they could not be taken out again. "
     "See the details below."),
])
def test_android_that_does_not_start_takes_them_out_again(program, gcc_world, android, undo_code, title, text):
    set_up_google(android)
    android.answer("google", "step download\nstep stop\nstep install\n", sub="set")
    android.after("google-set", f"[ \"$2\" = none ] && echo {undo_code} > '{android.tmp}/google-set.code'; true")
    android.answer("stores", "", code=5, sub="start")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                                choose("Google"), click(type="AdwButtonRow", text="Switch"),
                                wait_for(text=title), dump("end")])
    assert r.dump("end").has(type="GtkLabel", text=text)
    calls = android.calls()
    assert calls.index("stores start") < calls.index("google set none")


def test_a_start_that_cannot_run_takes_them_out_again(program, gcc_world, android):
    set_up_google(android)
    android.answer("google", "step install\n", sub="set")
    android.after("google-set", f"rm -f '{android.path(STORES)}'")
    gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                            choose("Google"), click(type="AdwButtonRow", text="Switch"),
                            wait_for(text="Google Services Not Changed")], check=True)
    assert "google set none" in android.calls()


def test_an_undo_that_cannot_run(program, gcc_world, android):
    set_up_google(android)
    android.answer("google", "step install\n", sub="set")
    android.answer("stores", "", code=5, sub="start")
    android.after("stores-start", f"rm -f '{android.path(GOOGLE)}'")
    gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                            choose("Google"), click(type="AdwButtonRow", text="Switch"),
                            wait_for(text="Android Did Not Start")], check=True)


def test_no_pin_given_for_google_changes_nothing(program, gcc_world, android):
    set_up_google(android)
    android.answer("google", "", code=126, sub="set")
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                                choose("Google"), click(type="AdwButtonRow", text="Switch"),
                                wait(500), settle(), dump("back")])
    assert not r.dump("back").has(type="GtkLabel", text="Changing Google Services")
    assert "stores start" not in android.calls()


def test_a_switch_without_the_helper(program, gcc_world, android):
    set_up_google(android)
    r = gcc_world.run(program, [wait_for(text="Google Services", type="AdwPreferencesGroup"),
                                choose("Google"), wait_for(type="AdwButtonRow", text="Switch"),
                                call("unlink", str(android.path(GOOGLE))),
                                call("unlink", str(gcc_world.fake_bin.path / "pkexec")),
                                click(type="AdwButtonRow", text="Switch"),
                                wait_for(text="Google Services Not Changed"), dump("end")])
    assert r.dump("end").has(type="GtkLabel", text="Details")


def test_the_device_registration_with_googles_services(program, gcc_world, android):
    set_up_google(android, "google", "google", gsf_id="4242424242424242424")
    r = gcc_world.run(program, [wait_for(text="4242424242424242424"), dump("page"),
                                click(type="GtkButton", tooltip="Copy"), wait_for(text="Copied")])
    row = r.dump("page").one(type="AdwActionRow", text="Device Registration")
    assert row["subtitle"] == ("Google lets the Play Store work on a phone it does not know only once this ID is "
                               "entered at google.com/android/uncertified.")


def test_the_device_registration_before_google_answered(program, gcc_world, android):
    set_up_google(android, "google", "google")
    r = gcc_world.run(program, [wait_for(text="Device Registration"), wait_for(text="1.5\xa0GB"), dump("page")])
    s = r.dump("page")
    assert s.one(type="AdwActionRow", text="Device Registration")["subtitle"] == (
        "The ID shows once Android has started with Google's services and reached Google.")
    assert not s.has(type="GtkButton", tooltip="Copy")
