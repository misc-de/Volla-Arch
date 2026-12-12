# plinius-auracast: the daemon behind Share Audio. Start writes the WirePlumber fragment (roles,
# broadcast settings, a new password unless public; 0600) and restarts WirePlumber, waits for the
# broadcast's output of the new WirePlumber and unmutes it; Stop removes the fragment, restarts
# WirePlumber and gives the output chosen before back. The broadcast ends after five minutes
# without playing, when its output goes away and when Bluetooth goes off. Leftover fragments go at
# the daemon's start and before WirePlumber's first start (the clean unit). The buses, pw-dump,
# wpctl and pw-metadata are fakes; the files live in tmp_path.

import configparser
import json
import os
import re
import stat

import pytest
from gi.repository import Gio, GLib

from conftest import PKG, load_script
from desktop_mainrun import run_as_main

DIR = PKG / "plinius-auracast"
DAEMON = DIR / "plinius-auracast-daemon.py"
ISO = "6fbaf188-05e0-496a-9885-d6ddfdb4e03e"


@pytest.fixture(scope="module")
def mod():
    return load_script(DAEMON, "plinius_auracast_daemon_under_test")


class Settings:
    def __init__(self, **values):
        self.values = dict({"public": False, "quality": "standard"}, **values)
        self.handlers = []

    def get_boolean(self, key):
        return self.values[key]

    get_string = get_boolean

    def set(self, key, value):
        self.values[key] = value
        for signal, handler in list(self.handlers):
            if signal == f"changed::{key}":
                handler(self, key)

    def connect(self, signal, handler):
        self.handlers.append((signal, handler))


class System:
    """BlueZ on the system bus: the adapter's properties."""

    def __init__(self, powered=True, features=(ISO,), fail=False):
        self.props = {"Powered": powered, "ExperimentalFeatures": list(features)}
        self.fail = fail
        self.subscriptions = []

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        assert (name, path, method) == ("org.bluez", "/org/bluez/hci0", "GetAll")
        if self.fail:
            raise GLib.Error("no BlueZ")
        return GLib.Variant("(a{sv})", ({
            "Powered": GLib.Variant("b", self.props["Powered"]),
            "ExperimentalFeatures": GLib.Variant("as", self.props["ExperimentalFeatures"]),
        },))

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)

    def changed(self, iface="org.bluez.Adapter1", **props):
        self.props.update(props)
        handler = self.subscriptions[0][-1]
        values = {k: GLib.Variant("b" if k == "Powered" else "as", v) for k, v in props.items()}
        handler(None, "org.bluez", "/org/bluez/hci0", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (iface, values, [])))


class Session:
    """The session bus: systemd's RestartUnit and the signals the daemon emits."""

    def __init__(self, world, fail=False):
        self.world, self.fail = world, fail
        self.restarts, self.signals, self.objects = 0, [], []

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        assert (name, method) == ("org.freedesktop.systemd1", "RestartUnit")
        assert params.unpack() == ("wireplumber.service", "replace")
        if self.fail:
            raise GLib.Error("no systemd")
        self.restarts += 1
        self.world.restart()
        return GLib.Variant("(o)", ("/org/freedesktop/systemd1/job/1",))

    def emit_signal(self, dest, path, iface, name, params):
        self.signals.append(params.unpack())

    def register_object(self, path, info, call, get, set_):
        self.objects.append((path, info.name, call, get))
        return 7


class World:
    """PipeWire as pw-dump shows it, and the commands the daemon ran."""

    def __init__(self, fragment, comes=True):
        self.fragment, self.comes = fragment, comes
        self.serial, self.state = 100, "suspended"
        self.node = None
        self.metadata = True
        self.commands = []

    def restart(self):
        self.serial += 1
        self.node = self.serial if self.comes and os.path.exists(self.fragment) else None

    def dump(self):
        objs = [{"id": 30, "type": "PipeWire:Interface:Node", "info": {"state": "running", "props": {
            "node.name": "hal_output", "object.serial": 5}}}]
        if self.metadata:
            objs.append({"id": 31, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}})
        if self.node:
            objs.append({"id": 40, "type": "PipeWire:Interface:Node", "info": {"state": self.state, "props": {
                "node.name": "bluez_output.00_00_00_00_00_00.2.1", "object.serial": self.node}}})
        return objs


@pytest.fixture
def env(mod, tmp_path, monkeypatch):
    fragment = tmp_path / "config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf"
    nodes = tmp_path / "state/wireplumber/default-nodes"
    nodes.parent.mkdir(parents=True)
    nodes.write_text("[default-nodes]\ndefault.configured.audio.sink=bluez_output.AA_BB.1\n"
                     "default.configured.audio.source=hal_headset_input\n")
    world = World(str(fragment))
    monkeypatch.setattr(mod, "FRAGMENT", str(fragment))
    monkeypatch.setattr(mod, "DEFAULT_NODES", str(nodes))
    monkeypatch.setattr(mod, "pw_dump", world.dump)
    monkeypatch.setattr(mod, "run", lambda *args: world.commands.append(args))
    monkeypatch.setattr(mod.GLib, "usleep", lambda us: None)
    timers = []
    monkeypatch.setattr(mod.GLib, "timeout_add_seconds", lambda s, f: timers.append((s, f)) or len(timers))
    removed = []
    monkeypatch.setattr(mod.GLib, "source_remove", removed.append)

    class Env:
        pass

    e = Env()
    e.mod, e.world, e.fragment, e.nodes, e.timers, e.removed = mod, world, fragment, nodes, timers, removed
    e.settings, e.system = Settings(), System()
    e.session = Session(world)

    def make():
        e.daemon = mod.Auracast(e.session, e.system, e.settings)
        return e.daemon
    e.make = make
    return e


def call(daemon, method):
    """A D-Bus call through the daemon's handler: None or the error's (name, text)."""
    out = {}

    class Invocation:
        def return_value(self, value):
            out["ok"] = value

        def return_dbus_error(self, name, text):
            out["error"] = (name, text)

    daemon.on_call(None, ":1.5", daemon_path(daemon), "org.plinius.Auracast", method, None, Invocation())
    return out.get("error")


def daemon_path(_daemon):
    return "/org/plinius/Auracast"


def fragment_props(path):
    text = path.read_text()
    assert text.startswith("# Written by plinius-auracast")
    return json.loads(text.split("monitor.bluez.properties = ", 1)[1])


# --- pure helpers ---------------------------------------------------------------------------------

def test_codes_are_eight_unambiguous_characters(mod):
    codes = {mod.new_code() for _ in range(50)}
    assert len(codes) == 50
    for code in codes:
        assert re.fullmatch(r"[A-HJKMNP-Z2-9]{8}", code)
    # PipeWire takes a broadcast_code of at most 15 bytes
    assert mod.CODE_LENGTH < 16


@pytest.mark.parametrize("quality,preset,allocation", [
    ("standard", "24_2_1", 0), ("high", "48_4_1", 3), ("odd", "24_2_1", 0)])
def test_fragment_text(mod, quality, preset, allocation):
    props = json.loads(mod.fragment_text("ABCD2345", quality).split(" = ", 1)[1])
    # The phone's roles stay (a fragment's array replaces the one of 50-plinius-audio.conf)
    assert props["bluez5.roles"] == ["a2dp_source", "hfp_ag", "hsp_ag", "bap_bcast_source"]
    big, = props["bluez5.bcast_source.config"]
    assert big == {"encryption": True, "broadcast_code": "ABCD2345", "sync_factor": 2,
                   "bis": [{"qos_preset": preset, "audio_channel_allocation": allocation}]}
    public = json.loads(mod.fragment_text("", quality).split(" = ", 1)[1])["bluez5.bcast_source.config"][0]
    assert public["encryption"] is False and public["broadcast_code"] == ""


def test_roles_are_the_device_roles_and_the_broadcast_source(mod):
    conf = (PKG / "device-volla-ansuz/50-plinius-audio.conf").read_text()
    roles = re.search(r"^\s*bluez5\.roles = \[ ([^\]]*) \]", conf, re.M).group(1).split()
    assert mod.ROLES == roles + ["bap_bcast_source"]


def test_write_private_and_remove(mod, tmp_path):
    path = tmp_path / "a/b/f.conf"
    mod.write_private(str(path), "x")
    assert path.read_text() == "x"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / "a/b/f.conf.tmp").exists()
    assert mod.remove(str(path)) is True
    assert mod.remove(str(path)) is False


def test_configured_sink(mod, tmp_path):
    f = tmp_path / "default-nodes"
    assert mod.configured_sink(str(f)) is None
    f.write_text("[default-nodes]\ndefault.configured.audio.sink.0=old\n")
    assert mod.configured_sink(str(f)) is None
    f.write_text("[default-nodes]\ndefault.configured.audio.sink=hal_output\n")
    assert mod.configured_sink(str(f)) == "hal_output"


def test_broadcast_node_and_metadata(mod):
    assert mod.broadcast_node([]) is None
    node = {"id": 9, "type": "PipeWire:Interface:Node", "info": {"state": "idle", "props": {
        "node.name": "bluez_output.00_00_00_00_00_00.3.1", "object.serial": 77}}}
    other = {"id": 8, "type": "PipeWire:Interface:Port", "info": {"props": {
        "node.name": "bluez_output.00_00_00_00_00_00.3.1"}}}
    assert mod.broadcast_node([other, {"id": 1, "info": None}, node]) == (9, "idle", 77)
    assert not mod.has_default_metadata([node])
    assert mod.has_default_metadata([{"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}}])
    assert not mod.has_default_metadata([{"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "x"}}])


def test_wait_until(mod, monkeypatch):
    monkeypatch.setattr(mod.GLib, "usleep", lambda us: None)
    values = iter([None, 0, "x"])
    assert mod.wait_until(lambda: next(values), 1) == "x"
    assert mod.wait_until(lambda: None, 1) is None


def test_pw_dump_and_run(mod, monkeypatch):
    class R:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out
    monkeypatch.setattr(mod, "run", lambda *a: R(0, '[{"id": 1}]'))
    assert mod.pw_dump() == [{"id": 1}]
    monkeypatch.setattr(mod, "run", lambda *a: R(1, ""))
    assert mod.pw_dump() == []
    monkeypatch.setattr(mod, "run", lambda *a: R(0, "not json"))
    assert mod.pw_dump() == []

    def missing(*a):
        raise FileNotFoundError("pw-dump")
    monkeypatch.setattr(mod, "run", missing)
    assert mod.pw_dump() == []


def test_run_has_a_timeout(mod, monkeypatch):
    seen = {}
    monkeypatch.setattr(mod.subprocess, "run", lambda args, **kw: seen.update(args=args, **kw) or "r")
    assert mod.run("wpctl", "status") == "r"
    assert seen == {"args": ("wpctl", "status"), "capture_output": True, "text": True, "timeout": 15}


# --- the daemon -----------------------------------------------------------------------------------

def test_available_needs_power_and_the_iso_socket(env):
    assert env.make().available is True
    env.system = System(powered=False)
    assert env.make().available is False
    env.system = System(features=())
    assert env.make().available is False
    env.system = System(fail=True)
    assert env.make().available is False


def test_start_writes_the_fragment_and_unmutes_the_output(env):
    d = env.make()
    assert call(d, "Start") is None
    assert d.active is True and re.fullmatch(r"[A-Z2-9]{8}", d.code)
    props = fragment_props(env.fragment)
    big = props["bluez5.bcast_source.config"][0]
    assert big["encryption"] is True and big["broadcast_code"] == d.code
    assert stat.S_IMODE(env.fragment.stat().st_mode) == 0o600
    assert env.session.restarts == 1
    assert ("wpctl", "set-mute", "40", "0") in env.world.commands
    assert env.timers and env.timers[0][0] == env.mod.CHECK
    assert d.previous_sink == "bluez_output.AA_BB.1"
    changed = env.session.signals[-1][1]
    assert changed["Active"] is True and changed["Code"] == d.code
    # A second Start changes nothing
    code = d.code
    assert call(d, "Start") is None
    assert env.session.restarts == 1 and d.code == code


def test_public_broadcast_has_no_password(env):
    env.settings.values["public"] = True
    d = env.make()
    call(d, "Start")
    assert d.active and d.code == ""
    big = fragment_props(env.fragment)["bluez5.bcast_source.config"][0]
    assert big["encryption"] is False
    # NewCode gives a public broadcast none
    call(d, "NewCode")
    assert env.session.restarts == 1


def test_stop_restores_the_chosen_output(env):
    d = env.make()
    call(d, "Start")
    assert call(d, "Stop") is None
    assert not env.fragment.exists()
    assert d.active is False and d.code == ""
    assert env.session.restarts == 2
    assert env.world.commands[-1] == ("pw-metadata", "-n", "default", "0", "default.configured.audio.sink",
                                      '{"name": "bluez_output.AA_BB.1"}', "Spa:String:JSON")
    assert env.removed == [1]
    # Stop again: nothing to do
    call(d, "Stop")
    assert env.session.restarts == 2


def test_stop_keeps_a_broadcast_as_chosen_output_out(env):
    env.nodes.write_text("[default-nodes]\ndefault.configured.audio.sink=bluez_output.00_00_00_00_00_00.2.1\n")
    d = env.make()
    call(d, "Start")
    n = len(env.world.commands)
    call(d, "Stop")
    assert not any(c[0] == "pw-metadata" for c in env.world.commands[n:])


def test_stop_without_wireplumber_back_sets_nothing(env):
    d = env.make()
    call(d, "Start")
    env.world.metadata = False
    n = len(env.world.commands)
    call(d, "Stop")
    assert not any(c[0] == "pw-metadata" for c in env.world.commands[n:])


def test_start_fails_without_bluetooth(env):
    env.system = System(powered=False)
    d = env.make()
    assert call(d, "Start") == ("org.plinius.Auracast.Error.Unavailable", "Bluetooth is off")
    assert not env.fragment.exists() and env.session.restarts == 0


def test_start_fails_when_no_output_comes(env):
    env.world.comes = False
    d = env.make()
    assert call(d, "Start") == ("org.plinius.Auracast.Error.Failed", "The broadcast did not start")
    assert not env.fragment.exists()
    assert d.active is False and d.code == ""
    # Started, then taken back
    assert env.session.restarts == 2


def test_start_fails_when_wireplumber_cannot_restart(env, capsys):
    env.session.fail = True
    d = env.make()
    assert call(d, "Start")[0] == "org.plinius.Auracast.Error.Failed"
    assert not env.fragment.exists()
    assert "Restarting WirePlumber failed" in capsys.readouterr().err


def test_new_code_restarts_with_another_password(env):
    d = env.make()
    call(d, "Start")
    first = d.code
    serial = env.world.node
    call(d, "NewCode")
    assert d.code != first and len(d.code) == 8
    assert fragment_props(env.fragment)["bluez5.bcast_source.config"][0]["broadcast_code"] == d.code
    assert env.world.node != serial
    # The output chosen before the first start stays the one to give back
    assert d.previous_sink == "bluez_output.AA_BB.1"
    # NewCode while off does nothing
    call(d, "Stop")
    call(d, "NewCode")
    assert not d.active


def test_restart_waits_for_the_new_output(env, monkeypatch):
    d = env.make()
    call(d, "Start")
    # The new WirePlumber brings no output: the old one must not count
    env.world.comes = False
    old_serial = env.world.node

    def restart():
        env.world.serial += 1
        env.world.node = old_serial      # pw-dump still shows the old output
    monkeypatch.setattr(env.world, "restart", restart)
    assert call(d, "NewCode") == ("org.plinius.Auracast.Error.Failed", "The broadcast did not start")
    assert d.active is False


def test_quality_change_restarts_a_running_broadcast(env):
    d = env.make()
    env.settings.set("quality", "high")
    assert env.session.restarts == 0
    assert env.session.signals[-1][1] == {"Quality": "high"}
    call(d, "Start")
    code = d.code
    env.settings.set("quality", "standard")
    assert env.session.restarts == 2 and d.code == code
    assert fragment_props(env.fragment)["bluez5.bcast_source.config"][0]["bis"][0]["qos_preset"] == "24_2_1"


def test_public_change_restarts_a_running_broadcast(env):
    d = env.make()
    env.settings.set("public", True)
    assert env.session.restarts == 0
    call(d, "Start")
    env.settings.set("public", False)
    assert d.active and len(d.code) == 8
    env.settings.set("public", True)
    assert d.code == ""


def test_quality_outside_the_choices_reads_standard(env):
    env.settings.values["quality"] = "loud"
    assert env.make().quality() == "standard"


def test_silence_ends_the_broadcast(env):
    d = env.make()
    call(d, "Start")
    check = env.timers[0][1]
    env.world.state = "running"
    assert check() == GLib.SOURCE_CONTINUE and d.silent == 0
    env.world.state = "suspended"
    for _ in range(env.mod.SILENCE // env.mod.CHECK - 1):
        assert check() == GLib.SOURCE_CONTINUE
    assert d.active
    assert check() == GLib.SOURCE_REMOVE
    assert d.active is False and not env.fragment.exists()
    # The timer ended itself: it is not removed again
    assert env.removed == []


def test_lost_output_ends_the_broadcast(env):
    d = env.make()
    call(d, "Start")
    env.world.node = None
    assert env.timers[0][1]() == GLib.SOURCE_REMOVE
    assert d.active is False


def test_bluetooth_off_ends_the_broadcast(env):
    d = env.make()
    call(d, "Start")
    env.system.changed(iface="org.bluez.Device1", Powered=False)
    assert d.active
    env.system.changed(Powered=False)
    assert d.available is False and d.active is False
    assert env.session.signals[-2][1] == {"Available": False}
    env.system.changed(Powered=True)
    assert d.available is True
    # Other properties of the adapter change nothing
    n = len(env.session.signals)
    env.system.changed(ExperimentalFeatures=[ISO])
    assert len(env.session.signals) == n


def test_leftover_fragment_goes_at_the_start(env):
    env.fragment.parent.mkdir(parents=True)
    env.fragment.write_text("old")
    env.make()
    assert not env.fragment.exists() and env.session.restarts == 1
    env.make()
    assert env.session.restarts == 1


def test_properties_and_registration(env):
    d = env.make()
    d.register(env.session)
    path, iface, handler, getter = env.session.objects[0]
    assert (path, iface) == ("/org/plinius/Auracast", "org.plinius.Auracast")
    get = lambda p: getter(None, None, None, None, p).unpack()
    assert (get("Available"), get("Active"), get("Code"), get("Quality")) == (True, False, "", "standard")
    assert getter(None, None, None, None, "Other") is None
    info = Gio.DBusNodeInfo.new_for_xml(env.mod.XML).interfaces[0]
    assert {m.name for m in info.methods} == {"Start", "Stop", "NewCode"}
    assert all(p.flags == Gio.DBusPropertyInfoFlags.READABLE for p in info.properties)


def test_main(mod, monkeypatch, tmp_path):
    # The module runs anew: its paths must not reach the real home
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    leftover = tmp_path / "config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf"
    leftover.parent.mkdir(parents=True)
    leftover.write_text("old")
    events = []

    class Loop:
        def run(self):
            events.append("run")

        def quit(self):
            events.append("quit")

    class Namespace:
        """GLib with the main loop and the signal handlers replaced (GLib's overrides use the
        module itself, so everything else stays the real thing)."""
        MainLoop = Loop
        handlers = []

        def __getattr__(self, name):
            return getattr(GLib, name)

        def unix_signal_add(self, prio, sig, handler):
            self.handlers.append(handler)

    FakeGLib = Namespace()

    class GioNamespace:
        """Gio with the buses, the settings and the name replaced; PyGObject looks its types up
        in the module, so everything else stays the real thing."""
        world = World("/nonexistent/fragment")
        buses = {Gio.BusType.SESSION: Session(world), Gio.BusType.SYSTEM: System()}

        def __getattr__(self, name):
            return getattr(Gio, name)

        def bus_get_sync(self, kind, cancel):
            return self.buses[kind]

        class Settings:
            @staticmethod
            def new(schema):
                assert schema == "org.plinius.auracast"
                return Settings()

        def bus_own_name_on_connection(self, conn, name, flags, acquired, lost):
            assert name == "org.plinius.Auracast"
            events.append("own")

    FakeGio = GioNamespace()

    assert run_as_main(DAEMON, GLib=FakeGLib, Gio=FakeGio) == 0
    assert not leftover.exists() and FakeGio.buses[Gio.BusType.SESSION].restarts == 1
    assert events == ["own", "run"]
    assert len(FakeGLib.handlers) == 2
    assert FakeGLib.handlers[0]() is False
    assert events[-1] == "quit"


# --- the package ----------------------------------------------------------------------------------

def unit(name):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read(DIR / name)
    return parser


def test_units():
    service = unit("plinius-auracast.service")
    assert service["Service"]["Type"] == "dbus"
    assert service["Service"]["BusName"] == "org.plinius.Auracast"
    assert service["Service"]["ExecStart"] == "/usr/bin/python3 -I /usr/lib/plinius-auracast/plinius-auracast-daemon"
    # Started on demand only
    assert "Install" not in service
    clean = unit("plinius-auracast-clean.service")
    assert clean["Unit"]["Before"] == "wireplumber.service"
    assert clean["Service"]["RemainAfterExit"] == "yes"
    assert clean["Service"]["ExecStart"] == (
        "/usr/bin/rm -f %h/.config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf")
    activation = unit("org.plinius.Auracast.service")["D-BUS Service"]
    assert activation["SystemdService"] == "plinius-auracast.service"
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assert "wireplumber.service.wants/plinius-auracast-clean.service" in pkgbuild


def test_schema_choices_match_the_daemon(mod):
    schema = (DIR / "org.plinius.auracast.gschema.xml").read_text()
    assert set(re.findall(r'<choice value="(\w+)"/>', schema)) == set(mod.QUALITIES)
    assert "<default>'standard'</default>" in schema and "<default>false</default>" in schema
