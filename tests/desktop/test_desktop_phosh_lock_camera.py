# phosh-plinius 0144: the camera button of the lock screen. lock-camera.c of the patch, taken as it
# is, is compiled into c/phosh_lock_camera_harness.c with stand-ins for the shell, the calls
# manager, the lock screen, the app tracker, the compositor's plinius_lock_camera_manager_v1
# (phoc-plinius 0053) and gnome_start_systemd_scope(); a fake permission store answers on a
# private session bus, a shell script stands in for Snapshot. Checked: when the action (and so
# the button) is there; the camera allowed for good opens over the lock screen in Snapshot's
# locked mode, named to the compositor; otherwise the PIN first and the camera as usual after
# unlocking; the camera ends on a dark screen, a call, unlocking and when Phosh ends, killed if
# it does not quit. Besides the lines of the patch that tie it into the shell and the lock
# screen (the button on the PIN and pattern page, in the emergency button's row), and their
# translation (0145).

import re
import subprocess
import xml.etree.ElementTree as ET
import time
from pathlib import Path

import pytest

from conftest import PKG, REPO, compile_c, load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0144-lockscreen-*.patch"))
PO_PATCH = next(PHOSH.glob("0145-po-*.patch"))
HARNESS = Path(__file__).parent / "c/phosh_lock_camera_harness.c"
DHW = REPO / "tests/daemons-hw/dhw_daemon_bus.py"
SCHEMA = PHOSH / "org.plinius.display.gschema.xml"

APP = "org.gnome.Snapshot"
KILL_MS = 400
STORE_NAME = "org.freedesktop.impl.portal.PermissionStore"
STORE_PATH = "/org/freedesktop/impl/portal/PermissionStore"
STORE_XML = f"""<node><interface name='{STORE_NAME}'>
  <method name='Lookup'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='out' type='a{{sas}}'/><arg direction='out' type='v'/></method>
</interface></node>"""

# Phosh's own headers need its whole tree; these declare what lock-camera.c uses of them
STANDINS = r"""
#pragma once
#include <gio/gio.h>

typedef enum {
  PHOSH_STATE_NONE    = 0,
  PHOSH_STATE_BLANKED = 1 << 3,
} PhoshShellStateFlags;

typedef enum {
  PHOSH_LOCKSCREEN_PAGE_INFO,
  PHOSH_LOCKSCREEN_PAGE_UNLOCK,
} PhoshLockscreenPage;

#define PHOSH_TYPE_SHELL (phosh_shell_get_type ())
G_DECLARE_FINAL_TYPE (PhoshShell, phosh_shell, PHOSH, SHELL, GSimpleActionGroup)
#define PHOSH_TYPE_CALLS_MANAGER (phosh_calls_manager_get_type ())
G_DECLARE_FINAL_TYPE (PhoshCallsManager, phosh_calls_manager, PHOSH, CALLS_MANAGER, GObject)

typedef struct _PhoshAppTracker PhoshAppTracker;
typedef struct _PhoshLockscreenManager PhoshLockscreenManager;
typedef struct _PhoshLockscreen PhoshLockscreen;
typedef struct _PhoshWayland PhoshWayland;
struct plinius_lock_camera_manager_v1;

gboolean                phosh_shell_get_locked (PhoshShell *self);
PhoshShellStateFlags    phosh_shell_get_state (PhoshShell *self);
PhoshCallsManager      *phosh_shell_get_calls_manager (PhoshShell *self);
PhoshAppTracker        *phosh_shell_get_app_tracker (PhoshShell *self);
PhoshLockscreenManager *phosh_shell_get_lockscreen_manager (PhoshShell *self);
const char             *phosh_calls_manager_get_active_call_handle (PhoshCallsManager *self);
PhoshLockscreen        *phosh_lockscreen_manager_get_lockscreen (PhoshLockscreenManager *self);
void                    phosh_lockscreen_set_page (PhoshLockscreen *self, PhoshLockscreenPage page);
void                    phosh_app_tracker_launch_app_info (PhoshAppTracker *self, GAppInfo *info);
PhoshWayland           *phosh_wayland_get_default (void);
struct plinius_lock_camera_manager_v1 *
                        phosh_wayland_get_plinius_lock_camera_manager_v1 (PhoshWayland *self);
void                    plinius_lock_camera_manager_v1_set_camera (struct plinius_lock_camera_manager_v1 *m,
                                                                   int32_t pid);
"""
SYSTEMD = r"""
#pragma once
#include <gio/gio.h>
void     gnome_start_systemd_scope (const char *name, gint32 pid, const char *description,
                                    GDBusConnection *connection, GCancellable *cancellable,
                                    GAsyncReadyCallback callback, gpointer user_data);
gboolean gnome_start_systemd_scope_finish (GAsyncResult *res, GError **error);
"""
HEADERS = ["phosh-config.h", "shell.h", "shell-priv.h", "app-tracker.h", "calls-manager.h",
           "lockscreen-manager.h", "lockscreen.h", "phosh-wayland.h"]

# Snapshot as far as Phosh sees it: what it was started with, then it waits for SIGTERM (or, as
# a stubborn one, ignores it)
FAKE_CAMERA = """#!/bin/sh
echo "$$ ${SNAPSHOT_LOCKED-unset} ${DESKTOP_STARTUP_ID-unset} ${XDG_ACTIVATION_TOKEN-unset}" >> "$CAMERA_LOG"
if [ -n "${CAMERA_STUBBORN-}" ]; then trap '' TERM; fi
exec sleep 30
"""


def new_file(name):
    """A file the patch adds, as it is after the patch"""
    part = PATCH.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]
    lines = part.splitlines()[1:]  # the hunk header
    assert all(line.startswith("+") for line in lines), name
    return "\n".join(line[1:] for line in lines) + "\n"


def added_lines(name):
    part = PATCH.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines() if line.startswith("+"))


def after_patch(name):
    """The lines of the patch's hunks for NAME as they are after it (context and added lines)"""
    part = PATCH.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines() if line[:1] in (" ", "+"))


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("lock-camera")
    inc = d / "include"
    (inc / "libgnome-desktop").mkdir(parents=True)
    (inc / "standins.h").write_text(STANDINS)
    for name in HEADERS:
        (inc / name).write_text('#pragma once\n#include "standins.h"\n')
    (inc / "libgnome-desktop/gnome-systemd.h").write_text(SYSTEMD)
    for name in ("lock-camera.c", "lock-camera.h"):
        (inc / name).write_text(new_file(f"src/{name}"))
    return compile_c(d / "harness", [HARNESS],
                     flags=[f"-I{inc}", f'-DLOCK_CAMERA_SOURCE="{inc / "lock-camera.c"}"',
                            f"-DLOCK_CAMERA_KILL_MS={KILL_MS}"],
                     pkgs=["gio-unix-2.0"])


@pytest.fixture(scope="module")
def schemas(tmp_path_factory):
    d = tmp_path_factory.mktemp("lock-camera-schemas")
    (d / SCHEMA.name).write_bytes(SCHEMA.read_bytes())
    subprocess.run(["glib-compile-schemas", str(d)], check=True, capture_output=True)
    return d


@pytest.fixture
def dhw():
    pytest.importorskip("gi")
    return load_script(DHW, "desk_lock_camera_dhw")


class World:
    """The harness on a bus of its own. `store`: the permission store's answer for the camera
    ({app: [permissions]}), None for no store on the bus; `slow`: seconds the store takes."""

    def __init__(self, dhw, harness, schemas, tmp, store=None, slow=0, desktop=True, stubborn=False,
                 exe=None, **env):
        from gi.repository import GLib
        self.dhw = dhw
        self.tmp = tmp
        (tmp / "bus").mkdir(parents=True)
        self.bus = dhw.PrivateBus(tmp / "bus")
        self.store = None
        if store is not None:
            def lookup(params):
                time.sleep(slow)
                return GLib.Variant("(a{sas}v)", (store, GLib.Variant("y", 0)))
            self.store = dhw.FakeService(self.bus, STORE_NAME, STORE_PATH, STORE_XML, {"Lookup": lookup})
        data = tmp / "share"
        if desktop:
            (data / "applications").mkdir(parents=True)
            (data / f"applications/{APP}.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Camera\nExec=true\n")
        camera = tmp / "snapshot"
        camera.write_text(FAKE_CAMERA)
        camera.chmod(0o755)
        self.log = tmp / "camera.log"
        extra = {"CAMERA_STUBBORN": "1"} if stubborn else {}
        settings = {"GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": schemas,
                    "DBUS_SESSION_BUS_ADDRESS": self.bus.address, **extra, **env}
        environ = dhw.sanitized_env(
            TEST_BUS=self.bus.address, G_MESSAGES_DEBUG="all",
            G_DEBUG="fatal-criticals", XDG_DATA_DIRS=data, XDG_DATA_HOME=tmp / "nothing",
            FAKE_CAMERA=exe or camera, CAMERA_LOG=self.log, DESKTOP_STARTUP_ID="from-the-app-grid",
            XDG_ACTIVATION_TOKEN="token-of-the-app-grid", **settings)
        self.harness = dhw.Daemon([harness], environ)
        dhw.poll(lambda: "ready\n" in self.harness.out, what="the harness")

    def call(self, method, params=None, reply="()"):
        return self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", method, params, reply)

    def enabled(self):
        return self.call("Enabled", reply="(b)")[0]

    def running(self):
        return self.call("Running", reply="(b)")[0]

    def set(self, method, value):
        from gi.repository import GLib
        self.call(method, GLib.Variant("(s)" if isinstance(value, str) else "(b)", (value,)))

    def lines(self, prefix=""):
        return [line.rstrip("\n") for line in self.harness.out
                if line.startswith(prefix) and line.rstrip("\n") != "ready"
                and not line.startswith(("(", "**"))]

    def wait(self, line, timeout=10):
        self.dhw.poll(lambda: line in self.lines(), timeout=timeout, what=line)

    def started(self):
        """The cameras started: (pid, SNAPSHOT_LOCKED, DESKTOP_STARTUP_ID, XDG_ACTIVATION_TOKEN)"""
        return [tuple(line.split()) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def open_camera(self):
        """Activates the button's action and waits for the camera; returns its pid"""
        self.call("Activate")
        self.dhw.poll(lambda: self.started(), what="the camera")
        pid = self.started()[0][0]
        self.wait(f"scope {APP} {pid}")
        return pid

    def close(self):
        code, stderr, stdout = self.harness.stop()
        if self.store:
            self.store.close()
        self.bus.close()
        assert code == 0 and "exit" in stdout, stderr
        return stderr


@pytest.fixture
def world(dhw, harness, schemas, tmp_path):
    worlds = []

    def make(**kw):
        w = World(dhw, harness, schemas, tmp_path / str(len(worlds)), **kw)
        worlds.append(w)
        return w

    yield make
    for w in worlds:
        if not getattr(w, "closed", False):
            w.close()


def alive(pid):
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except (FileNotFoundError, ProcessLookupError):  # gone, also between open and read
        return False
    return "State:\tZ" not in status


ALLOWED = {APP: ["yes"]}


# ---- when the button is there ----------------------------------------------------------------

def test_the_action_is_enabled_with_setting_camera_and_compositor(world):
    assert world().enabled() is True


@pytest.mark.parametrize("kw", [{"desktop": False}, {"LOCK_CAMERA_GLOBAL": "0"}])
def test_no_action_without_camera_app_or_compositor_global(world, kw):
    assert world(**kw).enabled() is False


def test_no_action_without_phosh_plinius_schema(world, tmp_path):
    empty = tmp_path / "no-schemas"
    empty.mkdir()
    w = world(GSETTINGS_SCHEMA_DIR=empty)
    assert w.enabled() is False
    w.call("Activate")
    time.sleep(0.2)
    assert w.lines() == [] and w.started() == []


def test_the_setting_switches_the_action(world):
    w = world()
    w.set("Setting", False)
    assert w.enabled() is False
    w.set("Setting", True)
    assert w.enabled() is True


# ---- opening -----------------------------------------------------------------------------------

def test_allowed_for_good_it_opens_over_the_lock_screen(world):
    w = world(store=ALLOWED)
    pid = w.open_camera()
    # Snapshot's locked mode, not a launch of the app grid
    assert w.started() == [(pid, "1", "unset", "unset")]
    # Named to the compositor before its first window, then moved into the app's scope
    assert w.lines() == [f"compositor {pid}", f"scope {APP} {pid}"]
    assert w.running() is True
    # The permission store as xdg-desktop-portal keeps the camera
    assert w.store.calls == [("Lookup", ("devices", "camera"))]


def test_a_second_tap_opens_no_second_camera(world):
    w = world(store=ALLOWED)
    w.open_camera()
    w.call("Activate")
    time.sleep(0.3)
    assert len(w.started()) == 1
    assert len(w.store.calls) == 1


def test_a_tap_while_the_store_answers_asks_once(world):
    w = world(store=ALLOWED, slow=0.4)
    w.call("Activate")
    w.call("Activate")
    w.dhw.poll(lambda: w.started(), what="the camera")
    time.sleep(0.3)
    assert len(w.started()) == 1
    assert len(w.store.calls) == 1


def test_without_session_bus_nothing_opens(world):
    w = world(store=ALLOWED, DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/session-bus")
    w.call("Activate")
    time.sleep(0.3)
    assert w.store.calls == [] and w.started() == [] and w.lines() == []
    assert w.running() is False


def test_a_failing_scope_leaves_the_camera_open(world):
    w = world(store=ALLOWED, LOCK_CAMERA_SCOPE_FAILS="1")
    pid = w.open_camera()
    w.harness.wait_for("Camera not moved into an app scope: No systemd")
    assert w.running() is True and alive(pid)


def test_a_camera_that_cannot_start(world, tmp_path):
    w = world(store=ALLOWED, exe=tmp_path / "missing")
    w.call("Activate")
    w.harness.wait_for("Cannot start the camera")
    assert w.running() is False
    assert w.lines() == []


@pytest.mark.parametrize("store", [{APP: ["no"]}, {APP: []}, {"org.example.Other": ["yes"]}, {}, None],
                         ids=["denied", "empty", "other-app", "nobody", "no-store"])
def test_not_allowed_for_good_the_pin_first_then_the_camera_as_usual(world, store):
    w = world(store=store)
    w.call("Activate")
    w.wait("page unlock")
    assert w.started() == [] and w.running() is False
    w.set("Lock", False)
    w.wait(f"launch {APP}.desktop")
    assert w.lines() == ["page unlock", f"launch {APP}.desktop"]
    # Only once: the next unlock opens nothing
    w.set("Lock", True)
    w.set("Lock", False)
    time.sleep(0.2)
    assert w.lines("launch") == [f"launch {APP}.desktop"]


def test_the_pin_asked_for_the_camera_is_forgotten_when_the_screen_goes_off(world):
    w = world(store={})
    w.call("Activate")
    w.wait("page unlock")
    w.set("Blank", True)
    w.set("Blank", False)
    w.set("Lock", False)
    time.sleep(0.2)
    assert w.lines("launch") == []


def test_without_lock_screen_nothing_asks_for_the_pin(world):
    w = world(store={}, LOCK_CAMERA_SCREEN="0")
    w.call("Activate")
    w.dhw.poll(lambda: w.store.calls, what="the lookup")
    time.sleep(0.2)
    assert w.lines() == []
    w.set("Lock", False)
    w.wait(f"launch {APP}.desktop")


def test_unlocked_it_launches_the_camera_as_any_app(world):
    w = world(store=ALLOWED)
    w.set("Lock", False)
    w.call("Activate")
    w.wait(f"launch {APP}.desktop")
    assert w.started() == [] and w.store.calls == []


def test_unlocked_without_camera_app_nothing(world):
    w = world(desktop=False)
    w.set("Lock", False)
    w.call("Activate")
    time.sleep(0.2)
    assert w.lines() == []


def test_with_the_screen_off_nothing_opens(world):
    w = world(store=ALLOWED)
    w.set("Blank", True)
    w.call("Activate")
    time.sleep(0.3)
    assert w.store.calls == [] and w.started() == []


@pytest.mark.parametrize("change", ["Blank", "Lock"])
def test_a_change_while_the_store_answers_opens_nothing(world, change):
    w = world(store=ALLOWED, slow=0.5)
    w.call("Activate")
    w.dhw.poll(lambda: w.store.calls, what="the lookup")
    w.set(change, change == "Blank")
    time.sleep(0.8)
    assert w.started() == [] and w.running() is False
    assert w.lines("page") == []


# ---- ending ------------------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["blank", "call", "unlock"])
def test_the_camera_ends(world, how):
    w = world(store=ALLOWED)
    pid = w.open_camera()
    if how == "blank":
        w.set("Blank", True)
    elif how == "call":
        w.set("Call", "/org/gnome/Calls/Call/1")
    else:
        w.set("Lock", False)
    # Back under the lock screen at once, the process asked to quit
    assert w.lines("compositor")[-1] == "compositor 0"
    w.dhw.poll(lambda: not alive(pid), what="the camera's end")
    w.dhw.poll(lambda: w.running() is False, what="running false")
    # Unlocking does not open it again as an app
    assert w.lines("launch") == []


def test_a_call_ending_does_not_end_it(world):
    w = world(store=ALLOWED)
    pid = w.open_camera()
    w.set("Call", "")
    time.sleep(0.2)
    assert w.running() is True and alive(pid)
    assert w.lines("compositor") == [f"compositor {pid}"]


def test_the_screen_coming_back_does_not_end_it(world):
    w = world(store=ALLOWED)
    pid = w.open_camera()
    w.set("Blank", False)
    time.sleep(0.2)
    assert w.running() is True and alive(pid)


def test_without_calls_manager_it_still_opens_and_ends(world):
    w = world(store=ALLOWED, LOCK_CAMERA_CALLS="0")
    pid = w.open_camera()
    w.set("Blank", True)
    w.dhw.poll(lambda: not alive(pid), what="the camera's end")


def test_closed_by_itself(world):
    w = world(store=ALLOWED)
    pid = w.open_camera()
    subprocess.run(["kill", "-TERM", pid], check=True)
    w.dhw.poll(lambda: w.running() is False, what="running false")
    assert w.lines("compositor") == [f"compositor {pid}", "compositor 0"]
    # And opens again
    w.call("Activate")
    w.dhw.poll(lambda: len(w.started()) == 2, what="the second camera")
    second = w.started()[1][0]
    w.wait(f"compositor {second}")


def test_a_camera_that_does_not_quit_is_killed(world):
    w = world(store=ALLOWED, stubborn=True)
    pid = w.open_camera()
    w.set("Blank", True)
    start = time.monotonic()
    time.sleep(KILL_MS / 1000 / 2)
    assert alive(pid)
    # Unlocking meanwhile asks nothing a second time
    w.set("Lock", False)
    w.harness.wait_for(f"Camera {pid} did not quit, killing it")
    w.dhw.poll(lambda: not alive(pid), what="the kill")
    assert time.monotonic() - start >= KILL_MS / 1000 * 0.9
    w.dhw.poll(lambda: w.running() is False, what="running false")
    # Asked once, killed once
    assert w.lines("compositor") == [f"compositor {pid}", "compositor 0", "compositor 0"]


def test_phosh_ending_ends_the_camera(world):
    w = world(store=ALLOWED)
    pid = w.open_camera()
    w.call("Dispose")
    assert w.lines("compositor")[-1] == "compositor 0"
    w.dhw.poll(lambda: not alive(pid), what="the camera's end")
    assert w.enabled() is False
    w.closed = True
    w.close()


def test_a_pending_lookup_is_dropped_with_phosh(world):
    w = world(store=ALLOWED, slow=0.4)
    w.call("Activate")
    w.dhw.poll(lambda: w.store.calls, what="the lookup")
    w.call("Dispose")
    time.sleep(0.6)
    assert w.started() == [] and w.lines("page") == []


# ---- the shell and the lock screen -------------------------------------------------------------

def test_the_shell_makes_it_with_the_lock_screen_and_drops_it_before():
    shell = added_lines("src/shell.c")
    assert "priv->lock_camera = phosh_lock_camera_new (self);" in shell
    assert "g_clear_object (&priv->lock_camera);" in shell
    part = PATCH.read_text().split("+++ b/src/shell.c\n", 1)[1].split("\ndiff --git", 1)[0]
    # Dropped before the lock screen manager, made right after the lock is bound to the shell
    assert re.search(r"\+  g_clear_object \(&priv->lock_camera\);\n   g_clear_object \(&priv->lockscreen_manager\);", part)
    assert re.search(r"G_BINDING_BIDIRECTIONAL \| G_BINDING_SYNC_CREATE\);\n\+.*\n\+  priv->lock_camera = ", part)
    assert "'lock-camera.c'," in added_lines("src/meson.build")


def test_the_lock_screen_button_follows_the_action():
    code = added_lines("src/lockscreen.c")
    assert '"lock-camera.open", NULL);' in code
    assert 'g_object_bind_property (action, "enabled", priv->btn_camera, "visible", G_BINDING_SYNC_CREATE);' in code
    assert "gtk_widget_class_bind_template_callback (widget_class, camera_clicked_cb);" in code
    assert "bind_camera_action (self);" in code
    camera = new_file("src/lock-camera.c")
    assert '#define ACTION_NAME      "lock-camera.open"' in camera
    ui = after_patch("src/ui/lockscreen.ui")
    button = ui[ui.index('<object class="GtkButton" id="btn_camera">'):]
    # Hidden until the action says so; lower right, a round camera icon with a name to read out
    assert '<property name="visible">0</property>' in button
    assert '<property name="halign">end</property>' in button
    assert '<property name="valign">end</property>' in button
    assert '<signal name="clicked" handler="camera_clicked_cb" swapped="yes"/>' in button
    assert '<property name="icon-name">camera-photo-symbolic</property>' in button
    assert '<property name="accessible-name" translatable="yes">Camera</property>' in button
    # The first page of the lock screen stays as it is: the button is on the PIN and pattern page
    assert "box_slide_hint" not in ui


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def overlays(page):
    """The ids of the buttons laid over a GtkOverlay"""
    return [c.find("object").get("id") for c in page.findall("child") if c.get("type") == "overlay"]


def test_the_button_is_on_the_unlock_page_in_the_emergency_button_s_row(prepared):
    root = ET.parse(prepared / "src/ui/lockscreen.ui").getroot()
    objects = {o.get("id"): o for o in root.iter("object") if o.get("id")}
    # Laid over the PIN and pattern page, beside the emergency button, not on the first page
    assert overlays(objects["unlock_page"]) == ["btn_emergency", "btn_camera"]
    assert [o.get("id") for o in objects["box_slide_hint"].iter("object")].count("btn_camera") == 0

    def props(name):
        return {p.get("name"): p.text for p in objects[name].findall("property")}

    camera, emergency = props("btn_camera"), props("btn_emergency")
    # Lower right corner, as far from the bottom edge as the emergency button is (lockscreen.c
    # sets the emergency button's margin again; it stays what the camera has)
    assert (camera["halign"], camera["valign"]) == ("end", "end")
    assert camera["margin-bottom"] == emergency["margin-bottom"]
    code = (prepared / "src/lockscreen.c").read_text()
    margin = re.search(r"#define EMERGENCY_BOTTOM_MARGIN (\d+)", code).group(1)
    assert camera["margin-bottom"] == margin
    assert "gtk_widget_set_margin_bottom (priv->btn_emergency, EMERGENCY_BOTTOM_MARGIN);" in code
    # As tall as the emergency button: 16 px padding above and below its 16 px bold label
    css = (prepared / "src/stylesheet/common.css").read_text()
    rule = block(css, "phosh-lockscreen button.phosh-lockscreen-camera {", "}")
    assert "min-height: 52px;" in rule and "min-width: 52px;" in rule and "padding: 0;" in rule
    assert "padding: 16px 20px;" in block(css, "phosh-lockscreen button.pin-emergency {", "}")


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def test_the_compositor_global_is_bound_by_phosh_wayland():
    wayland = added_lines("src/phosh-wayland.c")
    assert "plinius_lock_camera_manager_v1_interface" in wayland
    header = added_lines("src/phosh-wayland.h")
    assert "phosh_wayland_get_plinius_lock_camera_manager_v1" in header
    # The same protocol as phoc's
    phoc = next((PKG / "phoc-plinius").glob("0053-*.patch")).read_text()
    xml = new_file("protocol/plinius-lock-camera-v1.xml")
    phoc_xml = phoc.split("+++ b/protocols/plinius-lock-camera-v1.xml\n", 1)[1].split("\ndiff --git", 1)[0]
    phoc_xml = "\n".join(l[1:] for l in phoc_xml.splitlines()[1:] if l.startswith("+")) + "\n"
    assert xml == phoc_xml


LANGS = {"de": "Kamera", "es": "Cámara", "fr": "Appareil photo", "it": "Fotocamera", "nl": "Camera",
         "pl": "Aparat", "pt": "Câmara", "pt_BR": "Câmera", "ru": "Камера"}


@pytest.mark.parametrize("lang", sorted(LANGS))
def test_the_button_s_name_is_translated(lang, tmp_path):
    part = PO_PATCH.read_text().split(f"+++ b/po/{lang}.po\n", 1)[1].split("\ndiff --git", 1)[0]
    po = "\n".join(l[1:] for l in part.splitlines() if l.startswith("+"))
    entries = dict(re.findall(r'msgid "([^"]+)"\nmsgstr "([^"]*)"', po))
    assert entries == {"Camera": LANGS[lang]}
    head = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    (tmp_path / "x.po").write_text(head + po + "\n")
    subprocess.run(["msgfmt", "-c", "-o", "/dev/null", tmp_path / "x.po"], check=True)


def test_pkgbuild_applies_both_after_0143():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0143") + 1:applied.index("0143") + 3] == ["0144", "0145"]
    assert PATCH.name in pkgbuild and PO_PATCH.name in pkgbuild
