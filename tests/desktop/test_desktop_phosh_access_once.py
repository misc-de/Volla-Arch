# phosh-plinius 0109: every access dialog asks with "Allow Once", "Always Allow" and "Don't Allow".
# access-once.c of the patch answers the dialog and, for "Allow Once" and a dialog swiped away,
# deletes the entry xdg-desktop-portal then writes into its permission store. 0138: the camera
# allowed once keeps its entry while the app has a window with exactly its app id
# (xdg-desktop-portal reads it again in OpenPipeWireRemote right after the answer), at least
# ACCESS_ONCE_KEEP_MS, also across a restart of Phosh (access-once-kept below XDG_STATE_HOME),
# and never past the lock of the phone. The file is taken from 0109 as it is,
# 0138's hunks applied, and compiled into c/phosh_access_once_harness.c, which serves the
# answers on a private session bus; a fake permission store on that bus answers Lookup and
# DeletePermission and emits Changed as xdg-permission-store does.

import subprocess
import threading
import time
import warnings
from pathlib import Path

import pytest

from conftest import PKG, REPO, compile_c, load_script

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0109-portal-access-manager-*.patch"))
KEEP_PATCH = next(PHOSH.glob("0138-access-once-*.patch"))
HARNESS = Path(__file__).parent / "c/phosh_access_once_harness.c"
DHW = REPO / "tests/daemons-hw/dhw_daemon_bus.py"

STORE_NAME = "org.freedesktop.impl.portal.PermissionStore"
STORE_PATH = "/org/freedesktop/impl/portal/PermissionStore"
STORE_XML = f"""<node><interface name='{STORE_NAME}'>
  <method name='Lookup'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='out' type='a{{sas}}'/><arg direction='out' type='v'/></method>
  <method name='DeletePermission'><arg direction='in' type='s'/><arg direction='in' type='s'/>
    <arg direction='in' type='s'/></method>
  <signal name='Changed'><arg type='s'/><arg type='s'/><arg type='b'/><arg type='v'/>
    <arg type='a{{sas}}'/></signal>
</interface></node>"""
# The tables xdg-desktop-portal 1.22 writes after its access dialog, in the order looked up
WATCHED = [("devices", "camera"), ("location", "location"), ("screenshot", "screenshot"),
           ("wallpaper", "wallpaper")]
APP = "org.gnome.Snapshot"
WINDOW_MS = 1500
KEEP_MS = 1200
CAMERA = ("devices", "camera")


def new_file(patch, name):
    """A file the patch adds, as it is after the patch"""
    part = patch.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]
    lines = part.splitlines()[1:]  # the hunk header
    assert all(line.startswith("+") for line in lines), name
    return "\n".join(line[1:] for line in lines) + "\n"


def hunks_of(patch, names):
    """The parts of a git patch for the files NAMES (others need Phosh's whole tree)"""
    parts = patch.read_text().split("\ndiff --git ")[1:]
    parts[-1] = parts[-1].split("\n-- \n", 1)[0] + "\n"
    keep = [p for p in parts if p.split(" ", 1)[0][2:] in names]
    assert len(keep) == len(names), names
    return "".join("diff --git " + p.rstrip("\n") + "\n" for p in keep)


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("access-once")
    names = ["src/access-once.c", "src/access-once.h"]
    (d / "src").mkdir()
    for name in names:
        (d / name).write_text(new_file(PATCH, name))
    subprocess.run(["patch", "-d", str(d), "-Np1", "--no-backup-if-mismatch", "-s"],
                   input=hunks_of(KEEP_PATCH, names), text=True, check=True)
    src = d / "src"
    return compile_c(d / "harness", [HARNESS],
                     flags=[f"-I{src}", f'-DACCESS_ONCE_SOURCE="{src / "access-once.c"}"',
                            f"-DACCESS_ONCE_WINDOW_MS={WINDOW_MS}", f"-DACCESS_ONCE_KEEP_MS={KEEP_MS}"],
                     pkgs=["gio-unix-2.0"])


@pytest.fixture
def dhw():
    pytest.importorskip("gi")
    return load_script(DHW, "desk_dhw_daemon_bus")


class Store:
    """xdg-permission-store as far as access-once.c uses it, in a thread of its own. `entries`:
    (table, id) -> {app: [permissions]}; an id without entry answers NotFound."""

    def __init__(self, bus, entries=None, on_lookup=None, delete_fails=False):
        from gi.repository import Gio, GLib
        self.GLib = GLib
        self.entries = entries or {}
        self.on_lookup = on_lookup or (lambda table, id_: None)
        self.delete_fails = delete_fails
        self.calls = []
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        ready = threading.Event()

        def thread():
            self.ctx.push_thread_default()
            self.conn = bus.connect()
            info = Gio.DBusNodeInfo.new_for_xml(STORE_XML).interfaces[0]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self.conn.register_object(STORE_PATH, info, self._call, None, None)
            self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                "RequestName", GLib.Variant("(su)", (STORE_NAME, 0)), GLib.VariantType("(u)"),
                                Gio.DBusCallFlags.NONE, 5000, None)
            ready.set()
            self.loop.run()
            self.ctx.pop_thread_default()

        self.thread = threading.Thread(target=thread, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def _call(self, conn, sender, path, iface, method, params, invocation):
        args = params.unpack()
        self.calls.append((method, args))
        if method == "Lookup":
            self.on_lookup(*args)
            perms = self.entries.get(args)
            if perms is None:
                invocation.return_dbus_error("org.freedesktop.portal.Error.NotFound", f"No entry for {args[1]}")
            else:
                invocation.return_value(self.GLib.Variant("(a{sas}v)", (perms, self.GLib.Variant("y", 0))))
        elif self.delete_fails:
            invocation.return_dbus_error("org.freedesktop.portal.Error.NotFound", "No entry")
        else:
            invocation.return_value(None)

    def signal(self, table, id_, perms, deleted=False, conn=None, body=None):
        """Changed as the store emits it (or another connection, `conn`)"""
        GLib = self.GLib
        params = body or GLib.Variant("(ssbva{sas})", (table, id_, deleted, GLib.Variant("y", 0), perms))
        done = threading.Event()

        def emit():
            (conn or self.conn).emit_signal(None, STORE_PATH, STORE_NAME, "Changed", params)
            (conn or self.conn).flush_sync(None)
            done.set()
            return False

        self.ctx.invoke_full(0, emit)
        assert done.wait(10)

    def emit_now(self, table, id_, perms):
        """Changed from within a call of the store's thread (before its reply)"""
        GLib = self.GLib
        self.conn.emit_signal(None, STORE_PATH, STORE_NAME, "Changed",
                              GLib.Variant("(ssbva{sas})", (table, id_, False, GLib.Variant("y", 0), perms)))

    def deleted(self):
        return [c[1] for c in self.calls if c[0] == "DeletePermission"]

    def lookups(self):
        return [c[1] for c in self.calls if c[0] == "Lookup"]

    def close(self):
        self.ctx.invoke_full(0, lambda: (self.conn.close_sync(None), self.loop.quit(), False)[-1])
        self.thread.join(10)


class World:
    def __init__(self, dhw, harness, tmp_path, state=None, kept=None, **store):
        self.dhw = dhw
        (tmp_path / "bus").mkdir(parents=True)
        self.bus = dhw.PrivateBus(tmp_path / "bus")
        self.store = Store(self.bus, **store) if store.get("entries", True) is not None else None
        # Phosh's state directory of the test, with the apps kept when Phosh last ended
        self.state = state or tmp_path / "state"
        self.kept_file = self.state / "phosh/access-once-kept"
        if kept is not None:
            self.kept_file.parent.mkdir(parents=True)
            self.kept_file.write_text(kept)
        env = dhw.sanitized_env(DBUS_SESSION_BUS_ADDRESS=self.bus.address, G_MESSAGES_DEBUG="all",
                                G_DEBUG="fatal-criticals", XDG_STATE_HOME=str(self.state))
        self.harness = dhw.Daemon([harness], env)
        dhw.poll(lambda: "ready\n" in self.harness.out, what="the harness")

    def debug(self, text, timeout=10):
        """Wait for a debug message (GLib writes them to stdout)"""
        self.dhw.poll(lambda: any(text in line for line in self.harness.out), timeout=timeout, what=text)

    def ask(self, choice, app=APP, **options):
        from gi.repository import GLib
        opts = {k.replace("_", "-"): v for k, v in options.items()}
        return self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", "Ask",
                             GLib.Variant("(sa{sv}s)", (app, opts, choice)), "(ua{sv})")

    def setup(self, *windows):
        from gi.repository import GLib
        self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", "Setup",
                      GLib.Variant("(as)", (list(windows),)))

    def windows(self, *apps):
        from gi.repository import GLib
        self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", "SetWindows",
                      GLib.Variant("(as)", (list(apps),)))

    def lock(self, locked):
        from gi.repository import GLib
        self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", "Lock", GLib.Variant("(b)", (locked,)))

    def matches(self, window, app):
        from gi.repository import GLib
        return self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", "Matches",
                             GLib.Variant("(ss)", (window, app)), "(b)")[0]

    def kept(self):
        """The apps in access-once-kept"""
        return self.kept_file.read_text().split() if self.kept_file.exists() else []

    def buttons(self, **options):
        from gi.repository import GLib
        opts = {k.replace("_", "-"): v for k, v in options.items()}
        return self.bus.call("org.plinius.Test", "/test", "org.plinius.Test", "Buttons",
                             GLib.Variant("(a{sv})", (opts,)), "(u)")[0]

    def close(self):
        code, stderr, stdout = self.harness.stop()
        if self.store:
            self.store.close()
        self.bus.close()
        assert code == 0 and "exit" in stdout, stderr
        return stderr


@pytest.fixture
def world(dhw, harness, tmp_path):
    worlds = []

    def make(**store):
        w = World(dhw, harness, tmp_path / str(len(worlds)), **store)
        worlds.append(w)
        return w

    yield make
    for w in worlds:
        w.stderr = w.close()


def variant(v):
    from gi.repository import GLib
    return GLib.Variant("as", v)


ONCE, ALWAYS, NEVER = 1, 2, 4


@pytest.mark.parametrize("names,buttons", [
    (None, ONCE | ALWAYS | NEVER),               # xdg-desktop-portal: all three
    (["once", "never"], ONCE | NEVER),           # the session of a user who is not an administrator
    (["always"], ALWAYS),
    (["never", "once", "once"], ONCE | NEVER),   # the order is the dialog's own
    (["maybe"], ONCE | ALWAYS | NEVER),          # nothing known: all three
    ([], ONCE | ALWAYS | NEVER),
])
def test_the_buttons_a_caller_names(world, names, buttons):
    w = world()
    assert w.buttons(**({} if names is None else {"plinius_buttons": variant(names)})) == buttons


def test_buttons_of_the_wrong_type_are_all_three(world):
    from gi.repository import GLib
    assert world().buttons(plinius_buttons=GLib.Variant("s", "once")) == ONCE | ALWAYS | NEVER


@pytest.mark.parametrize("choice,response", [("always", 0), ("never", 1)])
def test_always_and_never_are_kept_as_the_portal_stores_them(world, choice, response):
    w = world()
    assert w.ask(choice) == (response, {"choices": [], "plinius-choice": choice})
    w.store.signal("devices", "camera", {APP: ["yes" if response == 0 else "no"]})
    time.sleep(0.3)
    assert w.store.calls == []


@pytest.mark.parametrize("choice,response,table,value", [
    ("once", 0, ("location", "location"), ["EXACT", "123456"]),
    ("once", 0, ("screenshot", "screenshot"), ["yes"]),
    ("once", 0, ("wallpaper", "wallpaper"), ["yes"]),
    # Swiped away: denied this time, asked again next time
    ("cancel", 1, ("devices", "camera"), ["no"]),
    ("cancel", 1, ("location", "location"), ["NONE", "0"]),
])
def test_once_deletes_the_entry_the_portal_writes_for_it(world, choice, response, table, value):
    w = world(entries={("devices", "camera"): {"org.example.Other": ["yes"]}})
    assert w.ask(choice) == (response, {"choices": [], "plinius-choice": choice})
    # Looked up before the answer, every table once
    assert w.store.lookups() == WATCHED
    w.store.signal(*table, {APP: value, "org.example.Other": ["yes"]})
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    # Only the first; later changes are left alone
    w.store.signal(*table, {APP: value})
    time.sleep(0.3)
    assert w.store.deleted() == [(*table, APP)]
    w.debug(f"Allowed once, forgot {table[0]}/{table[1]} of {APP}")


def test_an_entry_the_app_had_already_stays(world):
    # The location's time of the last use is written anew on every start: not the dialog's answer
    w = world(entries={("location", "location"): {APP: ["EXACT", "1"]}})
    assert w.ask("once")[0] == 0
    w.store.signal("location", "location", {APP: ["EXACT", "2"]})
    w.store.signal("screenshot", "screenshot", {APP: ["yes"]})
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [("screenshot", "screenshot", APP)]


@pytest.mark.parametrize("change", [
    ("notifications", "notification", {APP: ["yes"]}, False),   # a table the dialog never writes
    ("devices", "microphone", {APP: ["yes"]}, False),
    ("devices", "camera", {"org.example.Other": ["yes"]}, False),  # another app
    ("devices", "camera", {}, True),                             # an entry deleted
])
def test_changes_that_are_not_the_answer(world, change):
    w = world()
    w.ask("once")
    table, id_, perms, deleted = change
    w.store.signal(table, id_, perms, deleted=deleted)
    time.sleep(0.3)
    assert w.store.deleted() == []
    w.store.signal("screenshot", "screenshot", {APP: ["yes"]})
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")


def test_a_changed_signal_with_another_body_is_ignored(world):
    from gi.repository import GLib
    w = world()
    w.ask("once")
    w.store.signal(None, None, None, body=GLib.Variant("(ss)", ("devices", "camera")))
    w.store.signal("screenshot", "screenshot", {APP: ["yes"]})
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [("screenshot", "screenshot", APP)]


def test_only_the_permission_store_s_own_signal_counts(world):
    w = world()
    w.ask("once")
    other = w.bus.connect()
    try:
        w.store.signal("devices", "camera", {APP: ["yes"]}, conn=other)
        time.sleep(0.3)
        assert w.store.deleted() == []
    finally:
        other.close_sync(None)


def test_a_change_while_looking_up_is_no_answer(world):
    # Changed before the reply of the first lookup: the entry is not the dialog's
    def on_lookup(table, id_):
        if table == "devices":
            w.store.emit_now("devices", "camera", {APP: ["yes"]})

    w = world(on_lookup=on_lookup)
    w.ask("once")
    w.store.signal("devices", "camera", {APP: ["yes"]})
    w.store.signal("screenshot", "screenshot", {APP: ["yes"]})
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [("screenshot", "screenshot", APP)]


def test_nothing_is_deleted_after_the_window(world):
    w = world()
    w.ask("once")
    w.debug(f"No new permission of {APP} to forget", timeout=WINDOW_MS / 1000 + 10)
    w.store.signal("devices", "camera", {APP: ["yes"]})
    time.sleep(0.3)
    assert w.store.deleted() == []


def test_a_caller_that_handles_once_itself_is_left_alone(world):
    from gi.repository import GLib
    w = world()
    assert w.ask("once", plinius_once=GLib.Variant("b", True)) == (0, {"choices": [], "plinius-choice": "once"})
    w.store.signal("devices", "camera", {APP: ["yes"]})
    time.sleep(0.3)
    assert w.store.calls == []


def test_without_a_permission_store_the_answer_still_comes(world):
    w = world(entries=None)
    assert w.ask("once") == (0, {"choices": [], "plinius-choice": "once"})


def test_a_deletion_the_store_refuses_is_reported(world):
    w = world(delete_fails=True)
    w.ask("once")
    w.store.signal("screenshot", "screenshot", {APP: ["yes"]})
    w.harness.wait_for(f"Could not forget screenshot/screenshot of {APP}: ")


def test_two_answers_wait_each_for_their_own_app(world):
    w = world()
    w.ask("once", app="org.example.A")
    w.ask("once", app="org.example.B")
    w.store.signal("screenshot", "screenshot", {"org.example.B": ["yes"]})
    w.store.signal("location", "location", {"org.example.A": ["EXACT", "5"], "org.example.B": ["EXACT", "5"]})
    w.dhw.poll(lambda: len(w.store.deleted()) == 2, what="both deletions")
    assert sorted(w.store.deleted()) == [("location", "location", "org.example.A"),
                                         ("screenshot", "screenshot", "org.example.B")]


# ----- 0138: the camera allowed once -----

def allow_camera_once(w, app=APP, others=None):
    """The dialog answered "Allow Once" and xdg-desktop-portal wrote its entry; the store's
    Changed names every app with an entry of the id (OTHERS besides)"""
    assert w.ask("once", app=app)[0] == 0
    w.store.signal(*CAMERA, {**(others or {}), app: ["yes"]})
    w.debug(f"Allowed once, kept devices/camera of {app} while it has a window")


def test_the_camera_allowed_once_stays_while_the_app_has_a_window(world):
    # Fractal's QR code scanner: OpenPipeWireRemote reads the entry right after the answer
    w = world()
    w.setup(APP)
    allow_camera_once(w)
    assert w.kept() == [APP]
    time.sleep(KEEP_MS / 1000 + 0.5)
    assert w.store.deleted() == []
    # Other windows come and go: still there
    w.windows(APP, "org.example.Other")
    w.windows(APP)
    time.sleep(0.2)
    assert w.store.deleted() == []
    # The app's last window closed
    w.windows("org.example.Other")
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]
    assert w.kept() == [] and not w.kept_file.exists()
    w.debug(f"Allowed once, forgot devices/camera of {APP}")


def test_an_app_without_a_window_keeps_it_for_the_minimum_time(world):
    w = world()
    w.setup()
    allow_camera_once(w)
    start = time.monotonic()
    w.windows()   # the number of windows changes meanwhile: too early
    time.sleep(0.3)
    assert w.store.deleted() == []
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert time.monotonic() - start >= KEEP_MS / 1000 - 0.2
    assert w.store.deleted() == [(*CAMERA, APP)]


def test_a_window_closed_early_ends_it_after_the_minimum_time(world):
    w = world()
    w.setup(APP)
    allow_camera_once(w)
    w.windows()
    time.sleep(0.3)
    assert w.store.deleted() == []
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]


def test_without_setup_it_goes_after_the_minimum_time(world):
    # No window check given: as an app without a window; the bus is the dialog's
    w = world()
    allow_camera_once(w)
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]


def test_a_dialog_swiped_away_still_deletes_the_camera_at_once(world):
    w = world()
    w.setup(APP)
    assert w.ask("cancel")[0] == 1
    w.store.signal(*CAMERA, {APP: ["no"]})
    w.dhw.poll(lambda: w.store.deleted(), timeout=KEEP_MS / 1000 - 0.3, what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]
    assert w.kept() == []


@pytest.mark.parametrize("perms,deleted", [
    ({APP: ["no"]}, False),                        # GNOME Settings: Don't Allow
    ({APP: ["yes", "extra"]}, False),              # not the portal's "yes"
    ({"org.example.Other": ["yes"]}, False),       # the app's entry gone
    ({APP: ["yes"]}, True),                        # deleted
])
def test_someone_else_s_change_ends_the_keeping(world, perms, deleted):
    w = world()
    w.setup(APP)
    allow_camera_once(w)
    w.store.signal(*CAMERA, perms, deleted=deleted)
    w.debug(f"Camera of {APP} no longer kept, the entry changed")
    assert w.kept() == []
    w.windows()
    time.sleep(KEEP_MS / 1000 + 0.3)
    assert w.store.deleted() == []


def test_changes_that_leave_the_kept_entry_alone(world):
    from gi.repository import GLib
    w = world()
    w.setup(APP, "org.example.Other")
    allow_camera_once(w)
    # Another app's entry of the camera, other tables, another body: still kept
    w.store.signal(*CAMERA, {APP: ["yes"], "org.example.Other": ["no"]})
    w.store.signal("location", "location", {})
    w.store.signal(None, None, None, body=GLib.Variant("(ss)", CAMERA))
    time.sleep(KEEP_MS / 1000 + 0.3)
    assert w.kept() == [APP] and w.store.deleted() == []
    w.windows("org.example.Other")
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]


def test_two_apps_are_kept_each_for_its_own_windows(world):
    w = world()
    w.setup("org.example.A", "org.example.B")
    allow_camera_once(w, "org.example.A")
    allow_camera_once(w, "org.example.B", others={"org.example.A": ["yes"]})
    assert sorted(w.kept()) == ["org.example.A", "org.example.B"]
    time.sleep(KEEP_MS / 1000 + 0.3)
    w.windows("org.example.A")
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, "org.example.B")]
    assert w.kept() == ["org.example.A"]
    # Someone else's change of A's entry after B was ended: A no longer kept either
    w.store.signal(*CAMERA, {}, deleted=True)
    w.debug("Camera of org.example.A no longer kept, the entry changed")
    assert w.kept() == []


def test_kept_entries_survive_a_restart_of_phosh(world):
    # Phosh ended while two apps were kept: the one without a window loses it after the
    # minimum time, the other one with its window; empty lines are no apps
    w = world(kept=f"\n{APP}\n  org.example.Open \n\n")
    w.setup("org.example.Open")
    assert sorted(w.kept()) == sorted([APP, "org.example.Open"])
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]
    w.windows()
    w.dhw.poll(lambda: len(w.store.deleted()) == 2, what="the second deletion")
    assert w.store.deleted()[1] == (*CAMERA, "org.example.Open")
    assert not w.kept_file.exists()


def test_allowed_again_while_kept_starts_the_minimum_time_anew(world):
    w = world(kept=f"{APP}\n")
    w.setup()
    time.sleep(KEEP_MS / 1000 * 0.6)
    allow_camera_once(w)
    time.sleep(KEEP_MS / 1000 * 0.6)
    assert w.store.deleted() == []
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]
    assert w.kept() == []


def test_a_state_directory_that_cannot_be_written_is_reported(world, tmp_path):
    # $XDG_STATE_HOME/phosh is a file: the list cannot be written, the keeping still works
    state = tmp_path / "blocked"
    state.mkdir()
    (state / "phosh").write_text("")
    w = world(state=state)
    w.setup(APP)
    allow_camera_once(w)
    w.harness.wait_for(f"Could not write {state}/phosh/access-once-kept: ")
    w.windows()
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")


def test_a_list_that_cannot_be_removed_is_reported(world, tmp_path):
    # access-once-kept is a directory with something in it: neither read nor removed
    state = tmp_path / "dir"
    (state / "phosh/access-once-kept/x").mkdir(parents=True)
    w = world(state=state)
    w.setup()
    allow_camera_once(w)
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    w.harness.wait_for(f"Could not remove {state}/phosh/access-once-kept: ")


def test_windows_that_change_with_nothing_kept(world):
    w = world()
    w.setup(APP)
    w.windows()
    w.windows(APP)
    assert w.store.calls == [] and w.kept() == []


# ----- 0138: whose window keeps it, and the lock -----

@pytest.mark.parametrize("window,app,same", [
    (APP, APP, True),
    (APP + ".desktop", APP, True),           # a ".desktop" at the end of either is left out
    (APP, APP + ".desktop", True),
    # A window's app id is the client's own word: nothing looser than the same id
    ("snapshot", APP, False),                # the last part
    ("Snapshot", APP, False),
    ("org.gnome.snapshot", APP, False),      # case
    ("org.example.Snapshot", APP, False),    # another app's id with the same last part
    (APP + "x", APP, False),
    (APP[:-1], APP, False),
    ("", APP, False), (".desktop", ".desktop", False), ("-", APP, False),   # none, empty, no app id
    ("", "", False),
])
def test_a_window_is_the_app_s_only_by_its_exact_id(world, window, app, same):
    assert world().matches(window, app) is same


def test_another_app_s_window_does_not_keep_the_camera(world):
    # Windows of other apps named like it, and one without an app id: the minimum time only
    w = world()
    w.setup("snapshot", "org.example.Snapshot", "ORG.GNOME.SNAPSHOT", "-")
    allow_camera_once(w)
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)]


def test_a_window_with_the_desktop_file_s_name_keeps_it(world):
    w = world()
    w.setup(APP + ".desktop")
    allow_camera_once(w)
    time.sleep(KEEP_MS / 1000 + 0.3)
    assert w.store.deleted() == []
    w.windows()
    w.dhw.poll(lambda: w.store.deleted(), what="the deletion")


def test_locking_the_phone_ends_it_at_once(world):
    w = world()
    w.setup(APP, "org.example.B")
    allow_camera_once(w)
    allow_camera_once(w, "org.example.B", others={APP: ["yes"]})
    w.lock(False)   # unlocked again: nothing to do
    time.sleep(0.2)
    assert w.store.deleted() == []
    # The windows stay open, the minimum time is not over: deleted with the lock all the same
    w.lock(True)
    w.dhw.poll(lambda: len(w.store.deleted()) == 2, timeout=KEEP_MS / 1000 - 0.3, what="the deletions")
    assert sorted(w.store.deleted()) == [(*CAMERA, "org.example.B"), (*CAMERA, APP)]
    assert w.kept() == [] and not w.kept_file.exists()
    w.debug(f"Phone locked, the camera of {APP} no longer kept")


def test_allowed_once_while_locked_is_not_kept(world):
    # An answer whose entry comes after the lock (the dialog answered, the phone locked at once)
    w = world()
    w.setup(APP)
    w.lock(True)
    assert w.ask("once")[0] == 0
    w.store.signal(*CAMERA, {APP: ["yes"]})
    w.dhw.poll(lambda: w.store.deleted(), timeout=KEEP_MS / 1000 - 0.3, what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)] and w.kept() == []
    # Unlocked: kept again while the app has its window
    w.lock(False)
    allow_camera_once(w)
    time.sleep(KEEP_MS / 1000 + 0.3)
    assert len(w.store.deleted()) == 1 and w.kept() == [APP]


def test_kept_entries_of_a_phosh_that_starts_locked_end(world):
    # Phosh restarted with the lock screen up: the entries it kept go at once
    w = world(kept=f"{APP}\n")
    w.setup(APP)
    w.lock(True)
    w.dhw.poll(lambda: w.store.deleted(), timeout=KEEP_MS / 1000 - 0.3, what="the deletion")
    assert w.store.deleted() == [(*CAMERA, APP)] and not w.kept_file.exists()


def test_the_lock_with_nothing_kept(world):
    w = world()
    w.setup(APP)
    w.lock(True)
    w.lock(False)
    assert w.store.calls == [] and w.kept() == []


def test_phosh_matches_windows_exactly_and_ends_with_the_lock():
    # portal-access-manager.c of 0138: Phosh's has_window() matches through
    # phosh_access_once_app_matches() alone, and the shell's lock reaches access-once.c
    text = KEEP_PATCH.read_text()
    pam = text.split("+++ b/src/portal-access-manager.c\n", 1)[1]
    added = "\n".join(line[1:] for line in pam.splitlines() if line.startswith("+"))
    assert "phosh_access_once_app_matches (phosh_toplevel_get_app_id (toplevel), app_id)" in added
    assert "strcasecmp" not in added and "last_part" not in added
    assert '"notify::locked"' in added
    assert "phosh_access_once_lock_changed (phosh_shell_get_locked (phosh_shell_get_default ()));" in added
    # Also once the bus is there, after the kept entries were taken up
    setup = added.index("phosh_access_once_setup (connection, has_window, self);")
    assert added.index("on_locked_changed (self);", setup) > setup
