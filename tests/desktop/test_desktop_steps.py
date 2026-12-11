# plinius-steps: the daemon that counts the steps of each day from sensor-proxy-bridge's step
# counter (what the counter grew by, a new boot, a counter that fell, counting switched off and on,
# storing) and the Steps app (today against the goal, the last seven days, the pages without a
# counter or with counting off, clearing). The buses and the settings are fakes, the file lives in
# tmp_path; the drawing is real cairo on an image surface.

import datetime
import json
import locale
import os
import stat
import time

import cairo
import pytest
from gi.repository import Gio, GLib

from conftest import PKG, load_script
from desktop_fakes import FakeGLib, Proxy, load_gui, namespace
from desktop_mainrun import run_as_main

DIR = PKG / "plinius-steps"
DAEMON = DIR / "plinius-steps-daemon.py"
APP = DIR / "plinius-steps.py"
BOOT = "11111111-2222-3333-4444-555555555555"


class Settings:
    def __init__(self, **values):
        self.values = dict({"count": True, "goal": 8000}, **values)
        self.handlers, self.bound = [], []

    def get_boolean(self, key):
        return self.values[key]

    get_uint = get_boolean

    def set_boolean(self, key, value):
        self.values[key] = value
        for signal, handler in list(self.handlers):
            if signal in ("changed", f"changed::{key}"):
                handler(self, key)

    set_uint = set_boolean

    def connect(self, signal, handler):
        self.handlers.append((signal, handler))

    def bind(self, *args):
        self.bound.append(args)


# ---------------------------------------------------------------------------------------------------------------
# The daemon
# ---------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def dmod():
    return load_script(DAEMON, "plinius_steps_daemon_under_test")


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "share" / "plinius-steps" / "steps.json")


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def stored(path):
    with open(path) as f:
        return json.load(f)


def test_boot_id(dmod, tmp_path):
    (tmp_path / "boot_id").write_text(BOOT + "\n")
    assert dmod.boot_id(str(tmp_path / "boot_id")) == BOOT
    assert dmod.boot_id(str(tmp_path / "missing")) == ""


@pytest.mark.parametrize("key, ok", [("2026-12-11", True), ("2026-2-1", False), ("2026-02-30", False),
                                     ("today", False), (None, False)])
def test_valid_day(dmod, key, ok):
    assert dmod.valid_day(key) is ok


@pytest.mark.parametrize("value, ok", [(0, True), (12000, True), (-1, False), (True, False), (1.5, False),
                                       ("5", False)])
def test_valid_steps(dmod, value, ok):
    assert dmod.valid_steps(value) is ok


def test_today_is_iso(dmod):
    assert dmod.today() == datetime.date.today().isoformat()


@pytest.mark.parametrize("content", [None, "not json", "[1, 2]", {"days": [1]}])
def test_store_starts_empty_without_a_usable_file(dmod, path, content):
    if content is not None:
        write(path, content)
    s = dmod.Store(path, BOOT)
    assert s.days == {} and s.count is None


def test_store_keeps_the_good_days_and_the_count_of_this_boot(dmod, path):
    write(path, {"boot": BOOT, "count": 500,
                 "days": {"2026-12-10": 9000, "2026-12-11": 120, "bad": 5, "2026-12-09": -3, "2026-12-08": True}})
    s = dmod.Store(path, BOOT)
    assert s.days == {"2026-12-10": 9000, "2026-12-11": 120}
    assert s.count == 500
    # Another boot: the counter started anew, the old count means nothing
    assert dmod.Store(path, "another").count is None
    write(path, {"boot": BOOT, "count": "500", "days": {}})
    assert dmod.Store(path, BOOT).count is None


def test_store_adds_what_the_counter_grew_by(dmod, path):
    s = dmod.Store(path, BOOT)
    # The first count of a boot is all steps since the counter started
    assert s.add(40, "2026-12-11") == 40
    assert s.add(100, "2026-12-11") == 60
    assert s.add(100, "2026-12-11") == 0
    assert s.add(-1, "2026-12-11") == 0
    # Past midnight: to the new day
    assert s.add(130, "2026-12-12") == 30
    # The counter fell (the hub was reset): from nothing again
    assert s.add(7, "2026-12-12") == 7
    assert s.days == {"2026-12-11": 100, "2026-12-12": 37}
    assert s.count == 7


def test_store_sync_sets_the_start_only(dmod, path):
    s = dmod.Store(path, BOOT)
    s.sync(1000)
    assert s.count == 1000 and s.days == {}
    s.sync(-1)
    assert s.count == 1000
    assert s.add(1010, "2026-12-11") == 10


def test_store_keeps_a_year(dmod, path):
    s = dmod.Store(path, BOOT)
    start = datetime.date(2025, 1, 1)
    for i in range(dmod.KEEP_DAYS + 5):
        s.add(i + 1, (start + datetime.timedelta(i)).isoformat())
    assert len(s.days) == dmod.KEEP_DAYS
    assert min(s.days) == (start + datetime.timedelta(5)).isoformat()


def test_store_saves_privately_and_loads_again(dmod, path):
    s = dmod.Store(path, BOOT)
    s.add(250, "2026-12-11")
    s.save()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
    assert stored(path) == {"boot": BOOT, "count": 250, "days": {"2026-12-11": 250}}
    assert not os.path.exists(path + ".tmp")
    again = dmod.Store(path, BOOT)
    assert again.days == s.days and again.count == 250
    again.clear()
    assert again.days == {} and again.count == 250


class SystemBus:
    """The system bus with sensor-proxy-bridge on it."""

    def __init__(self, has=True, fail=()):
        self.calls, self.subs, self.has, self.fail = [], [], has, set(fail)

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, callback):
        self.subs.append((sender, iface, member, path, callback))
        return 1

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancellable):
        assert name == "net.hadess.SensorProxy" and path == "/net/hadess/SensorProxy/Steps"
        self.calls.append(("Get",) + params.unpack() if method == "Get" else method)
        if method in self.fail:
            raise GLib.Error(f"{method} failed")
        if method == "Get":
            return GLib.Variant("(v)", (GLib.Variant("b", self.has),))
        return None

    def steps(self, count):
        """The bridge sends a count."""
        for sender, iface, member, path, callback in self.subs:
            callback(self, ":1.9", path, iface, member, GLib.Variant("(x)", (count,)))


class SessionBus:
    def __init__(self):
        self.signals, self.objects = [], []

    def emit_signal(self, dest, path, iface, name, params):
        self.signals.append((dest, path, iface, name, params.unpack()))

    def register_object(self, path, info, call, get, set_):
        self.objects.append((path, info.name, call, get))
        return 1


class Loop:
    def __init__(self):
        self.quit_called = 0
        self.ran = 0

    def quit(self):
        self.quit_called += 1

    def run(self):
        self.ran += 1


class Invocation:
    def __init__(self):
        self.value = self.error = None

    def return_value(self, value):
        self.value = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)


@pytest.fixture
def daemon(dmod, path, monkeypatch):
    glib = FakeGLib()
    watches = []
    gio = Proxy(Gio, bus_watch_name_on_connection=lambda *a: watches.append(a) or 3)
    monkeypatch.setattr(dmod, "GLib", glib)
    monkeypatch.setattr(dmod, "Gio", gio)
    monkeypatch.setattr(dmod, "today", lambda: "2026-12-11")

    def make(settings=None, bus=None, store=None):
        bus = bus or SystemBus()
        d = dmod.Daemon(store or dmod.Store(path, BOOT), settings or Settings(), bus, Loop())
        d.glib, d.watches = glib, watches
        session = SessionBus()
        d.on_session(session, "org.plinius.Steps1")
        return d, bus, session
    return make


def appear(d, bus):
    """The bridge's name appears on the system bus."""
    appeared = d.watches[-1][3]
    appeared(bus, "net.hadess.SensorProxy", ":1.9")


def test_daemon_claims_when_the_bridge_appears(daemon):
    d, bus, session = daemon()
    assert d.watches[-1][1] == "net.hadess.SensorProxy"
    assert bus.subs[0][:4] == ("net.hadess.SensorProxy", "org.plinius.SensorProxyBridge.Steps", "Steps",
                               "/net/hadess/SensorProxy/Steps")
    assert session.objects[0][:2] == ("/org/plinius/Steps1", "org.plinius.Steps1")
    appear(d, bus)
    assert bus.calls == [("Get", "org.plinius.SensorProxyBridge.Steps", "HasSteps"), "ClaimSteps"]
    assert d.claimed and d.has_sensor
    assert session.signals == [(None, "/org/plinius/Steps1", "org.freedesktop.DBus.Properties",
                                "PropertiesChanged", ("org.plinius.Steps1", {"HasSensor": True}, []))]


def test_daemon_counts_signals_and_saves_a_minute_later(daemon, path):
    d, bus, session = daemon()
    bus.steps(5)            # before the claim: not ours
    assert d.store.days == {}
    appear(d, bus)
    bus.steps(120)
    bus.steps(150)
    bus.steps(150)          # no new step: nothing to tell
    changed = [s[4] for s in session.signals if s[3] == "Changed"]
    assert changed == [("2026-12-11", 120), ("2026-12-11", 150)]
    # One timer for both changes
    timers = d.glib.of_kind("seconds")
    assert len(timers) == 1 and d.glib.sources[timers[0]][1] == 60
    assert not os.path.exists(path)
    d.glib.fire(timers[0])
    assert stored(path)["days"] == {"2026-12-11": 150}
    assert d.save_id == 0 and not d.dirty


def test_daemon_without_a_counter(daemon):
    d, bus, session = daemon(bus=SystemBus(has=False))
    appear(d, bus)
    assert bus.calls == [("Get", "org.plinius.SensorProxyBridge.Steps", "HasSteps")]
    assert not d.claimed and not d.has_sensor
    assert session.signals == []


def test_daemon_bridge_that_cannot_be_asked(daemon, capsys):
    d, bus, session = daemon(bus=SystemBus(fail={"Get"}))
    appear(d, bus)
    assert not d.has_sensor and not d.claimed
    assert "no step counter: Get failed" in capsys.readouterr().err


def test_daemon_claim_that_fails(daemon, capsys):
    d, bus, session = daemon(bus=SystemBus(fail={"ClaimSteps"}))
    appear(d, bus)
    assert d.has_sensor and not d.claimed
    assert "ClaimSteps: ClaimSteps failed" in capsys.readouterr().err


def test_daemon_bridge_gone_and_back(daemon):
    d, bus, session = daemon()
    appear(d, bus)
    d.watches[-1][4](bus, "net.hadess.SensorProxy")
    assert not d.claimed and not d.has_sensor
    assert session.signals[-1][4] == ("org.plinius.Steps1", {"HasSensor": False}, [])
    bus.steps(50)
    assert d.store.days == {}
    appear(d, bus)
    assert bus.calls.count("ClaimSteps") == 2 and d.claimed


def test_daemon_switched_off_and_on(daemon):
    settings = Settings()
    d, bus, session = daemon(settings=settings)
    appear(d, bus)
    bus.steps(100)
    settings.set_boolean("count", False)
    assert bus.calls[-1] == "ReleaseSteps" and not d.claimed
    bus.steps(400)          # someone else kept it running: not ours
    settings.set_boolean("count", False)
    assert bus.calls.count("ReleaseSteps") == 1
    settings.set_boolean("count", True)
    assert bus.calls[-1] == "ClaimSteps"
    # The bridge's count at the claim only sets the start
    bus.steps(400)
    assert d.store.days == {"2026-12-11": 100} and d.store.count == 400
    bus.steps(430)
    assert d.store.days == {"2026-12-11": 130}


def test_daemon_off_from_the_start(daemon):
    d, bus, session = daemon(settings=Settings(count=False))
    appear(d, bus)
    assert "ClaimSteps" not in bus.calls and d.has_sensor


def test_daemon_session_methods(daemon, path):
    d, bus, session = daemon()
    appear(d, bus)
    bus.steps(300)
    call, get = session.objects[0][2], session.objects[0][3]
    inv = Invocation()
    call(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "GetDays", None, inv)
    assert inv.value.unpack() == ({"2026-12-11": 300},)
    inv = Invocation()
    call(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "Clear", None, inv)
    assert inv.value is None and inv.error is None
    assert stored(path)["days"] == {} and d.store.count == 300
    assert session.signals[-1][3:] == ("Changed", ("2026-12-11", 0))
    inv = Invocation()
    call(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "Reset", None, inv)
    assert inv.error == ("org.freedesktop.DBus.Error.UnknownMethod", "Reset")
    assert get(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "HasSensor").unpack() is True
    assert get(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "Other") is None


def test_daemon_save_failure_keeps_it_dirty(daemon, path, capsys):
    d, bus, session = daemon()
    appear(d, bus)
    bus.steps(10)
    os.makedirs(os.path.dirname(path))
    os.mkdir(path + ".tmp")     # the file cannot be written
    d.save()
    assert d.dirty and "cannot save" in capsys.readouterr().err
    d.dirty = False
    d.save()                    # nothing changed: nothing written


def test_daemon_stop_saves_and_releases(daemon, path):
    d, bus, session = daemon()
    appear(d, bus)
    bus.steps(77)
    timer = d.save_id
    d.stop()
    assert timer in d.glib.removed and d.save_id == 0
    assert stored(path)["count"] == 77
    assert bus.calls[-1] == "ReleaseSteps" and not d.claimed
    # Nothing claimed, nothing pending: stopping again does nothing
    d.stop()
    assert bus.calls.count("ReleaseSteps") == 1


def test_daemon_signals_wait_for_the_session(dmod, path, monkeypatch):
    monkeypatch.setattr(dmod, "Gio", Proxy(Gio, bus_watch_name_on_connection=lambda *a: 3))
    d = dmod.Daemon(dmod.Store(path, BOOT), Settings(), SystemBus(), Loop())
    d.set_has_sensor(True)
    d.emit_changed("2026-12-11")
    assert d.has_sensor


def test_daemon_name_lost_quits(daemon, capsys):
    d, bus, session = daemon()
    d.on_name_lost(session, "org.plinius.Steps1")
    assert d.loop.quit_called == 1
    assert "lost org.plinius.Steps1" in capsys.readouterr().err


class MainFakes:
    """Gio and GLib for main(): the buses, the settings, the loop."""

    def __init__(self, system_fails=False):
        self.system = SystemBus()
        self.owned, self.unowned, self.signals = [], [], []
        self.loop = Loop()
        fakes = self

        def bus_get_sync(kind):
            if system_fails:
                raise GLib.Error("no bus")
            assert kind == Gio.BusType.SYSTEM
            return fakes.system

        def own(kind, name, flags, acquired, name_acquired, lost):
            fakes.owned.append((kind, name))
            return 9

        self.gio = Proxy(Gio, bus_get_sync=bus_get_sync, bus_own_name=own,
                         bus_unown_name=lambda i: fakes.unowned.append(i),
                         bus_watch_name_on_connection=lambda *a: 3,
                         Settings=Proxy(Gio.Settings, new=lambda schema: Settings()))
        self.glib = Proxy(GLib, MainLoop=lambda: fakes.loop,
                          unix_signal_add=lambda prio, signum, fn: fakes.signals.append(fn))


def test_daemon_main(dmod, monkeypatch, tmp_path):
    f = MainFakes()
    monkeypatch.setattr(dmod, "Gio", f.gio)
    monkeypatch.setattr(dmod, "GLib", f.glib)
    monkeypatch.setattr(dmod, "FILE", str(tmp_path / "steps.json"))
    assert dmod.main() == 0
    assert f.owned == [(Gio.BusType.SESSION, "org.plinius.Steps1")] and f.unowned == [9]
    assert f.loop.ran == 1 and len(f.signals) == 2
    assert f.signals[0]() is False and f.loop.quit_called == 1


def test_daemon_main_without_system_bus(dmod, monkeypatch, capsys):
    f = MainFakes(system_fails=True)
    monkeypatch.setattr(dmod, "Gio", f.gio)
    assert dmod.main() == 1
    assert "no system bus: no bus" in capsys.readouterr().err


def test_daemon_runs_as_a_program(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    f = MainFakes()
    assert run_as_main(DAEMON, Gio=f.gio, GLib=f.glib) == 0
    assert f.loop.ran == 1


# ---------------------------------------------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------------------------------------------

class Widget:
    """A widget that keeps what it is given: properties (set_x/get_x), style classes, children."""

    def __init__(self, *args, **kw):
        self.props, self.classes, self.children, self.signals, self.draws = dict(kw), set(), [], {}, 0

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name.startswith("set_"):
            return lambda *v: self.props.__setitem__(name[4:], v[0] if len(v) == 1 else v)
        if name.startswith("get_"):
            return lambda *a: self.props.get(name[4:])
        return lambda *a, **k: None

    def add_css_class(self, c):
        self.classes.add(c)

    def connect(self, signal, cb, *a):
        self.signals[signal] = cb

    def append(self, w):
        self.children.append(w)

    def remove(self, w):
        self.children.remove(w)

    def get_first_child(self):
        return self.children[0] if self.children else None

    def queue_draw(self):
        self.draws += 1

    def add_named(self, w, name):
        self.props.setdefault("pages", {})[name] = w

    def get_color(self):
        return RGBA(0.1, 0.1, 0.1)


class RGBA:
    def __init__(self, r, g, b):
        self.red, self.green, self.blue = r, g, b


class SpinRow(Widget):
    @staticmethod
    def new_with_range(low, high, step):
        return SpinRow(range=(low, high, step))


class Dialog(Widget):
    def add_response(self, rid, label):
        self.props.setdefault("responses", []).append((rid, label))


@pytest.fixture(scope="module")
def amod():
    mod = load_gui(APP, "plinius_steps_app_under_test")
    for name in ("Label", "Box", "Stack", "DrawingArea", "Overlay", "Button", "MenuButton", "ScrolledWindow"):
        setattr(mod.Gtk, name, Widget)
    for name in ("ToolbarView", "HeaderBar", "StatusPage", "PreferencesGroup", "ActionRow", "Clamp",
                 "PreferencesDialog", "PreferencesPage", "SwitchRow", "AboutDialog"):
        setattr(mod.Adw, name, Widget)
    mod.Adw.SpinRow = SpinRow
    mod.Adw.AlertDialog = Dialog
    mod.Adw.StyleManager.get_default = staticmethod(lambda: Widget(accent_color_rgba=RGBA(0.2, 0.5, 0.9)))
    return mod


class AppBus:
    """The session bus with plinius-steps-daemon on it."""

    def __init__(self, days=None, has=True, fail=()):
        self.days, self.has, self.fail = dict(days or {}), has, set(fail)
        self.calls, self.subs = [], []

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, callback):
        self.subs.append((iface, member, callback))
        return len(self.subs)

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancellable):
        assert name == "org.plinius.Steps1" and path == "/org/plinius/Steps1"
        self.calls.append(method)
        if method in self.fail:
            raise GLib.Error(f"{method} failed")
        if method == "GetDays":
            return GLib.Variant("(a{su})", (self.days,))
        if method == "Get":
            assert params.unpack() == ("org.plinius.Steps1", "HasSensor")
            return GLib.Variant("(v)", (GLib.Variant("b", self.has),))
        if method == "Clear":
            self.days = {}
        return None

    def emit(self, member, params):
        for iface, m, callback in self.subs:
            if m == member:
                callback(self, ":1.30", "/org/plinius/Steps1", iface, member, params)


TODAY = datetime.date(2026, 12, 11)


class FixedDate(datetime.date):
    current = TODAY

    @classmethod
    def today(cls):
        return cls.current


@pytest.fixture
def window(amod, monkeypatch):
    glib = FakeGLib()
    monkeypatch.setattr(amod, "GLib", glib)
    monkeypatch.setattr(amod.datetime, "date", FixedDate)
    FixedDate.current = TODAY

    def make(days=None, settings=None, **bus_kw):
        settings = settings or Settings()
        bus = AppBus(days, **bus_kw)
        w = amod.Window(object(), settings, bus)
        w.glib = glib
        return w, bus, settings
    yield make
    FixedDate.current = TODAY


def page(w):
    return w.stack.props.get("visible_child_name")


def test_number_groups_digits(amod):
    sep = locale.localeconv()["thousands_sep"]
    assert amod.number(1234567).replace(sep, "") == "1234567" if sep else amod.number(1234567) == "1234567"


def test_week_is_the_last_seven_days(amod):
    days = {"2026-12-11": 500, "2026-12-05": 70, "2026-12-04": 9999}
    w = amod.week(days, TODAY)
    assert [d.isoformat() for d, _v in w] == [f"2026-12-{n:02d}" for n in range(5, 12)]
    assert [v for _d, v in w] == [70, 0, 0, 0, 0, 0, 500]


def test_weekday_in_the_users_language(amod):
    d = datetime.date(2026, 12, 7)
    assert amod.weekday(d) == time.strftime("%a", d.timetuple())


def test_remaining_text(amod):
    assert amod.remaining_text(8000, 8000) == "Goal reached"
    assert amod.remaining_text(7000, 8000) == "{} to go".format(amod.number(1000))


def pixel(surface, x, y):
    surface.flush()
    data = surface.get_data()
    i = y * surface.get_stride() + x * 4
    b, g, r, a = data[i], data[i + 1], data[i + 2], data[i + 3]
    return r, g, b, a


def surface(w, h):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    return s, cairo.Context(s)


@pytest.mark.parametrize("fraction, top_right, bottom_left", [
    (0.0, "track", "track"), (0.3, "accent", "track"), (1.5, "accent", "accent")])
def test_draw_ring(amod, fraction, top_right, bottom_left):
    s, cr = surface(200, 200)
    amod.draw_ring(cr, 200, 200, fraction, RGBA(0, 0, 0), RGBA(0, 0, 1))
    # The ring (radius 92) at the top right, an eighth round from the top, and at the bottom left
    for (x, y), want in (((165, 35), top_right), ((35, 165), bottom_left)):
        r, g, b, a = pixel(s, x, y)
        assert (b == 255 and a == 255) if want == "accent" else (b == 0 and 0 < a < 64), (x, y, (r, g, b, a))


def test_draw_bars(amod):
    s, cr = surface(140, 100)
    amod.draw_bars(cr, 140, 100, [0, 4000, 8000, 16000, 0, 0, 0], 8000, RGBA(0, 0, 0), RGBA(0, 0, 1))
    # Day 3 reached the goal (accent), day 2 did not (faint), day 1 has no bar
    assert pixel(s, 50, 95)[2:] == (255, 255)
    assert pixel(s, 30, 95)[2] == 0 and 0 < pixel(s, 30, 95)[3] < 128
    assert pixel(s, 10, 95)[3] == 0
    # The scale is the highest day: half the height for the goal, the dashed line there
    assert pixel(s, 70, 5)[2:] == (255, 255) and pixel(s, 50, 40)[3] == 0
    s2, cr2 = surface(10, 10)
    amod.draw_bars(cr2, 10, 10, [], 8000, RGBA(0, 0, 0), RGBA(0, 0, 1))
    assert pixel(s2, 5, 5)[3] == 0


def test_window_shows_today_and_the_week(window, amod):
    w, bus, settings = window({"2026-12-11": 6500, "2026-12-10": 9100})
    assert page(w) == "steps"
    assert w.count_label.props["label"] == amod.number(6500)
    assert w.goal_label.props["label"] == "of {}".format(amod.number(8000))
    assert w.remaining_label.props["label"] == "{} to go".format(amod.number(1500))
    assert w.total_label.props["label"] == amod.number(15600)
    assert w.average_label.props["label"] == amod.number(2229)
    labels = w.day_labels.children
    assert len(labels) == 7 and "heading" in labels[-1].classes and "heading" not in labels[0].classes
    assert labels[-1].props["label"] == amod.weekday(TODAY)
    assert w.ring.draws == 1 and w.bars.draws == 1
    # Shown again: the labels replaced, not added
    w.show_days()
    assert len(w.day_labels.children) == 7


def test_window_follows_new_counts(window, amod):
    w, bus, settings = window({"2026-12-11": 100})
    bus.emit("Changed", GLib.Variant("(su)", ("2026-12-11", 8200)))
    assert w.count_label.props["label"] == amod.number(8200)
    assert w.remaining_label.props["label"] == "Goal reached"


def test_window_counts_kept_while_another_page_shows(window, amod):
    w, bus, settings = window({"2026-12-11": 100}, has=False)
    assert page(w) == "none"
    bus.emit("Changed", GLib.Variant("(su)", ("2026-12-11", 300)))
    assert w.days["2026-12-11"] == 300 and "label" not in w.count_label.props


def test_window_counting_off(window):
    w, bus, settings = window(settings=Settings(count=False))
    assert page(w) == "off" and bus.calls == []
    off = w.stack.props["pages"]["off"]
    off.props["child"].signals["clicked"](None)
    assert settings.values["count"] is True and page(w) == "steps"


def test_window_daemon_unreachable(window, capsys):
    w, bus, settings = window(fail={"GetDays"})
    assert page(w) == "none"
    assert "GetDays failed" in capsys.readouterr().err


def test_window_sensor_appears(window):
    w, bus, settings = window(has=False)
    assert page(w) == "none"
    bus.has = True
    bus.emit("PropertiesChanged", GLib.Variant("(sa{sv}as)", ("org.plinius.Steps1", {}, [])))
    assert page(w) == "steps"


def test_window_goal_change(window, amod):
    w, bus, settings = window({"2026-12-11": 9000})
    settings.set_uint("goal", 10000)
    assert w.goal_label.props["label"] == "of {}".format(amod.number(10000))
    assert w.remaining_label.props["label"] == "{} to go".format(amod.number(1000))


def test_window_new_day(window, amod):
    w, bus, settings = window({"2026-12-11": 9000})
    minute = w.glib.of_kind("seconds")[0]
    assert w.glib.sources[minute][1] == 60
    calls = len(bus.calls)
    assert w.glib.fire(minute) is True
    assert len(bus.calls) == calls          # the same day: nothing asked
    FixedDate.current = datetime.date(2026, 12, 12)
    w.glib.fire(minute)
    assert w.count_label.props["label"] == amod.number(0)


class Cr:
    def __init__(self):
        self.ops = []

    def __getattr__(self, name):
        return lambda *a: self.ops.append((name, a))


def test_window_draw_funcs(window):
    w, bus, settings = window({"2026-12-11": 4000})
    cr = Cr()
    w.on_draw_ring(w.ring, cr, 200, 200)
    arcs = [a for n, a in cr.ops if n == "arc"]
    assert len(arcs) == 2 and arcs[1][4] == pytest.approx(-0.5 * 3.14159265 + 3.14159265, abs=1e-6)
    w.goal = 0
    cr = Cr()
    w.on_draw_ring(w.ring, cr, 200, 200)
    assert len([a for n, a in cr.ops if n == "arc"]) == 1
    cr = Cr()
    w.on_draw_bars(w.bars, cr, 140, 100)
    assert ("fill", ()) in cr.ops


@pytest.fixture
def app(amod, window, monkeypatch):
    settings = Settings()
    monkeypatch.setattr(amod, "Gio", Proxy(Gio, Settings=Proxy(Gio.Settings, new=lambda schema: settings)))
    a = amod.App()
    a.added = []
    a.add_action = lambda action: a.added.append(action)
    a.do_startup()
    a.settings_fake = settings
    return a


def test_app_actions_and_window(app, amod, monkeypatch):
    assert [act.get_name() for act in app.added] == ["preferences", "clear", "about"]
    bus = AppBus({"2026-12-11": 10})
    app.get_dbus_connection = lambda: bus
    app.get_active_window = lambda: None
    shown = []
    monkeypatch.setattr(amod.Window, "present", lambda self: shown.append(self), raising=False)
    app.do_activate()
    assert len(shown) == 1 and shown[0].bus is bus
    app.get_active_window = lambda: shown[0]
    app.do_activate()
    assert shown[1] is shown[0]


def test_app_preferences_switch_is_bound(app):
    app.get_active_window = lambda: None
    app.on_preferences(None, None)
    key, row, prop, flags = app.settings_fake.bound[0]
    assert key == "count" and prop == "active" and row.props["title"] == "Count Steps"


def test_app_goal_row_sets_the_goal(app, amod):
    rows = []
    real = amod.Adw.SpinRow.new_with_range
    amod.Adw.SpinRow.new_with_range = staticmethod(lambda *a: rows.append(SpinRow(range=a)) or rows[-1])
    try:
        app.get_active_window = lambda: None
        app.on_preferences(None, None)
    finally:
        amod.Adw.SpinRow.new_with_range = real
    row = rows[0]
    assert row.props["range"] == (1000, 50000, 500) and row.props["value"] == 8000
    row.props["value"] = 12000.0
    row.signals["notify::value"](row, None)
    assert app.settings_fake.values["goal"] == 12000


def test_app_clear(app, amod, window):
    w, bus, settings = window({"2026-12-11": 500})
    app.get_active_window = lambda: w
    made = []
    real = amod.Adw.AlertDialog
    amod.Adw.AlertDialog = lambda **k: made.append(Dialog(**k)) or made[-1]
    try:
        app.on_clear(None, None)
    finally:
        amod.Adw.AlertDialog = real
    dialog = made[0]
    assert [r for r, _l in dialog.props["responses"]] == ["cancel", "clear"]
    assert dialog.props["close_response"] == "cancel" and dialog.props["default_response"] == "cancel"
    dialog.signals["response"](dialog, "cancel")
    assert "Clear" not in bus.calls
    dialog.signals["response"](dialog, "clear")
    assert "Clear" in bus.calls and w.count_label.props["label"] == amod.number(0)


def test_app_clear_failure_is_reported(app, window, capsys):
    w, bus, settings = window({"2026-12-11": 500}, fail={"Clear"})
    app.get_active_window = lambda: w
    app.on_clear_response(None, "clear")
    assert "Clear failed" in capsys.readouterr().err


def test_app_about(app):
    app.get_active_window = lambda: None
    app.on_about(None, None)


def test_app_main(amod, monkeypatch):
    monkeypatch.setattr(amod.locale, "setlocale", lambda *a: (_ for _ in ()).throw(amod.locale.Error("x")))
    ran = []
    monkeypatch.setattr(amod.App, "run", lambda self, argv: ran.append(argv) or 0, raising=False)
    assert amod.main(["plinius-steps"]) == 0
    assert ran == [["plinius-steps"]]


def test_app_runs_as_a_program():
    code = run_as_main(APP, Gtk=namespace("Gtk"), Adw=namespace("Adw"))
    assert code is not None


# ---------------------------------------------------------------------------------------------------------------
# The package
# ---------------------------------------------------------------------------------------------------------------

def test_translations_complete():
    import subprocess
    pot = subprocess.run(["msgcat", "--no-wrap", str(DIR / "plinius-steps.pot")], capture_output=True, text=True,
                         check=True).stdout
    import re
    ids = set(re.findall(r'^msgid "(.+)"$', pot, re.M))
    for lang in ("de", "es", "fr", "it", "nl", "pl", "pt", "ru"):
        po = subprocess.run(["msgattrib", "--no-wrap", "--translated", "--no-fuzzy", str(DIR / f"{lang}.po")],
                            capture_output=True, text=True, check=True).stdout
        assert set(re.findall(r'^msgid "(.+)"$', po, re.M)) == ids, lang
        subprocess.run(["msgfmt", "--check", "-o", os.devnull, str(DIR / f"{lang}.po")], check=True)


def test_units_and_activation():
    unit = (DIR / "plinius-steps.service").read_text()
    assert "BusName=org.plinius.Steps1" in unit and "python3 -I /usr/lib/plinius-steps/plinius-steps-daemon" in unit
    activation = (DIR / "org.plinius.Steps1.service").read_text()
    assert "SystemdService=plinius-steps.service" in activation
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assert "default.target.wants/plinius-steps.service" in pkgbuild
    assert "X-Usage-Services=plinius-steps.service;" in (DIR / "org.plinius.Steps.desktop").read_text()
