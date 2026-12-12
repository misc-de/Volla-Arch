# plinius-ai: what the assistant switches and reads on the phone itself, not in its dry run. A system and a
# session bus answer as NetworkManager, gsd-rfkill, plinius-usb, gsd-sharing, logind, UPower, the screensaver
# and Emilia's MPRIS player would, and keep every call; GSettings, sysfs (torch, backlight), nmcli and wpctl
# are faked as well. The language model is replaced by its answer.

import datetime
import glob
import http.client
import io
import json
import threading
import os
import re
import subprocess
import time
import types

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, Stub, load_gui, namespace
from desktop_mainrun import run_as_main

DIR = PKG / "plinius-ai"
SCRIPT = DIR / "plinius-ai-assistant.py"
EVOLUTION = ("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib")
PROPS = "org.freedesktop.DBus.Properties"
NM = "org.freedesktop.NetworkManager"
RFKILL = "org.gnome.SettingsDaemon.Rfkill"
USB = "org.plinius.Usb"
SHARING = "org.gnome.SettingsDaemon.Sharing"
MPRIS = "org.mpris.MediaPlayer2.Player"


class Bus:
    """Answers like the services: properties from props[(interface, name)] (a GLib.Variant, or an exception
    to raise), methods from methods[name] (a Variant, a function of the arguments, or an exception). Every
    method call and property set lands in calls as (method, arguments, timeout)."""

    def __init__(self):
        self.props, self.methods, self.calls = {}, {}, []

    def call_sync(self, name, path, iface, method, args, rtype, flags, timeout, cancellable):
        a = args.unpack() if args is not None else None
        if iface == PROPS and method == "Get":
            v = self.props[tuple(a)]
            if isinstance(v, Exception):
                raise v
            return GLib.Variant("(v)", (v,))
        if iface == PROPS and method == "Set":
            inner = args.get_child_value(2).get_variant()
            self.props[(a[0], a[1])] = inner
            self.calls.append(("Set", (a[1], inner.unpack()), timeout))
            return None
        self.calls.append((method, a, timeout))
        r = self.methods.get(method)
        if isinstance(r, Exception):
            raise r
        return r(a) if callable(r) else r

    def made(self, method):
        return [c[1] for c in self.calls if c[0] == method]


class FakeSettings:
    def __init__(self, store, schema):
        self.store, self.schema = store, schema

    def get_value(self, key):
        return self.store[(self.schema, key)]

    def set_value(self, key, value):
        self.store[(self.schema, key)] = value


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mod = load_gui(SCRIPT, "plinius_ai_assistant", fakes=EVOLUTION, Gio=Proxy(Gio, bus_get_sync=lambda *a: Stub()))
    mod.first_weekday = lambda: 0  # weeks from Monday, whatever this computer's formats
    return mod


@pytest.fixture
def phone(ai, monkeypatch, tmp_path):
    """The phone as the assistant sees it. conns: NetworkManager's saved connections (name, uuid, type, active,
    timestamp), fields[(uuid, field)]: nmcli -g answers, exists: paths outside the test's directory."""
    w = types.SimpleNamespace(system=Bus(), session=Bus(), gs={}, synced=[], run=[], conns=[], fields={},
                              volume="Volume: 0.40", exists={"/usr/lib/plinius-desktop/plinius-desktop-set": True,
                                                             "/sys/class/net/ap0": False},
                              sys=tmp_path / "sys", pictures=tmp_path / "Bilder", logged=[])
    for d, value, top in (("leds/white:torch", 0, 255), ("backlight/panel", 60, 120)):
        p = w.sys / "class" / d
        p.mkdir(parents=True)
        (p / "brightness").write_text(f"{value}\n")
        (p / "max_brightness").write_text(f"{top}\n")

    real_open = open

    def fake_open(path, *a, **k):
        p = str(path)
        return real_open(str(w.sys) + p[4:] if p.startswith("/sys/") else p, *a, **k)

    def fake_glob(pattern):
        return sorted(glob.glob(str(w.sys) + pattern[4:])) if pattern.startswith("/sys/") else glob.glob(pattern)

    def run(argv, **kw):
        w.run.append(argv)
        out = ""
        if argv[:2] == ["nmcli", "-t"] and argv[2] == "-f":
            out = "".join(f"{n.replace(':', chr(92) + ':')}:{u}:{t}:{'yes' if act else 'no'}:{ts}\n"
                          for n, u, t, act, ts in w.conns)
        elif argv[:2] == ["nmcli", "-t"] and argv[2] == "-g":
            out = w.fields.get((argv[-1], argv[3]), "") + "\n"
        elif argv[:2] == ["wpctl", "get-volume"]:
            out = w.volume
        return types.SimpleNamespace(stdout=out, returncode=0)

    def exists(p):
        return w.exists[p] if p in w.exists else os.path.exists(p)

    buses = {Gio.BusType.SYSTEM: w.system, Gio.BusType.SESSION: w.session}
    monkeypatch.setattr(ai, "Gio", Proxy(Gio, bus_get_sync=lambda t: buses[t], Settings=types.SimpleNamespace(
        new=lambda schema: FakeSettings(w.gs, schema), sync=lambda: w.synced.append(1))))
    monkeypatch.setattr(ai, "GLib", FakeGLib(get_user_special_dir=lambda d: str(w.pictures)))
    monkeypatch.setattr(ai, "SESSION", w.session)
    monkeypatch.setattr(ai, "open", fake_open, raising=False)
    monkeypatch.setattr(ai, "glob", Proxy(glob, glob=fake_glob))
    monkeypatch.setattr(ai, "subprocess", Proxy(subprocess, run=run))
    monkeypatch.setattr(ai, "os", Proxy(os, path=Proxy(os.path, exists=exists)))
    monkeypatch.setattr(ai, "CAFFEINE", [])
    monkeypatch.setattr(ai, "TIMERS", [])
    monkeypatch.setattr(ai, "HOLD", 0)
    monkeypatch.setattr(ai, "log", w.logged.append)
    monkeypatch.setattr(ai, "record", lambda *a: None)
    w.session.methods["GetActive"] = GLib.Variant("(b)", (False,))  # the screen is unlocked
    w.torch = lambda: int((w.sys / "class/leds/white:torch/brightness").read_text())
    return w


class Rnd:
    def __init__(self):
        self.raw2, self.silent, self.listen = None, False, 0


def answer(ai, monkeypatch, raw):
    """The model's second stage answers raw."""
    monkeypatch.setattr(ai, "llm", lambda *a, **k: raw)


# --- the small helpers on the bus ---------------------------------------------------------------------------
def test_call_unpacks_and_gives_none_without_a_reply(ai, phone):
    phone.session.methods["Ping"] = GLib.Variant("(si)", ("pong", 3))
    assert ai.call(phone.session, "a.b", "/a", "a.b", "Ping", GLib.Variant("(s)", ("x",)), timeout=900) == ("pong", 3)
    assert ai.call(phone.session, "a.b", "/a", "a.b", "Quiet") is None
    assert phone.session.calls == [("Ping", ("x",), 900), ("Quiet", None, 5000)]


def test_properties_are_read_and_written(ai, phone):
    phone.system.props[(NM, "WirelessEnabled")] = GLib.Variant("b", True)
    assert ai.prop_get(phone.system, *ai.NM, "WirelessEnabled") is True
    ai.prop_set(phone.system, *ai.NM, "WirelessEnabled", GLib.Variant("b", False))
    assert phone.system.made("Set") == [("WirelessEnabled", False)]


def test_a_dry_run_writes_no_property_and_no_setting(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    ai.prop_set(phone.system, *ai.NM, "WirelessEnabled", GLib.Variant("b", False))
    ai.gset("org.gnome.system.location", "enabled", GLib.Variant("b", True))
    assert phone.system.calls == [] and phone.gs == {} and phone.synced == []


def test_settings_are_read_and_written_at_once(ai, phone):
    phone.gs[("org.gnome.system.location", "enabled")] = GLib.Variant("b", False)
    assert ai.gset("org.gnome.system.location", "enabled") is False
    ai.gset("org.gnome.system.location", "enabled", GLib.Variant("b", True))
    assert phone.gs[("org.gnome.system.location", "enabled")].unpack() is True and phone.synced == [1]


def test_locked_asks_the_screensaver(ai, phone):
    assert ai.locked() is False
    phone.session.methods["GetActive"] = GLib.Variant("(b)", (True,))
    assert ai.locked() is True
    phone.session.methods["GetActive"] = GLib.Error("no screensaver")
    assert ai.locked() is True  # Phosh restarting or hanging: the phone may be locked, nothing personal
    phone.session.methods["GetActive"] = None
    assert ai.locked() is True  # no reply at all


@pytest.mark.parametrize("state, charging", [(1, True), (4, True), (2, False), (5, False)])
def test_the_battery_from_upower(ai, phone, state, charging):
    phone.system.props[("org.freedesktop.UPower.Device", "Percentage")] = GLib.Variant("d", 81.6)
    phone.system.props[("org.freedesktop.UPower.Device", "State")] = GLib.Variant("u", state)
    assert ai.battery() == (82, charging)
    assert ai.reply_basic("battery", False, "de") == ("82 Prozent, lädt grad." if charging else "82 Prozent.")


def test_feedback_is_given_and_its_absence_ignored(ai, phone):
    ai.feedback("button-pressed")
    assert phone.session.made("TriggerFeedback") == [("org.plinius.AI", "button-pressed", {}, -1)]
    phone.session.methods["TriggerFeedback"] = GLib.Error("feedbackd gone")
    ai.feedback("button-pressed")  # no error


# --- reading a setting ------------------------------------------------------------------------------------------
def v(sig, value):
    return GLib.Variant(sig, value)


SWITCH_STATES = [
    ("silent", {"session": {("org.sigxcpu.Feedback", "Profile"): v("s", "silent")}}, True),
    ("silent", {"session": {("org.sigxcpu.Feedback", "Profile"): v("s", "full")}}, False),
    ("wifi", {"system": {(NM, "WirelessEnabled"): v("b", True)}}, True),
    ("bluetooth", {"session": {(RFKILL, "BluetoothHasAirplaneMode"): v("b", True),
                               (RFKILL, "BluetoothAirplaneMode"): v("b", False)}}, True),
    ("bluetooth", {"session": {(RFKILL, "BluetoothHasAirplaneMode"): v("b", True),
                               (RFKILL, "BluetoothAirplaneMode"): v("b", True)}}, False),
    ("bluetooth", {"session": {(RFKILL, "BluetoothHasAirplaneMode"): v("b", False)}}, False),  # no adapter
    ("dnd", {"gs": {("org.gnome.desktop.notifications", "show-banners"): v("b", False)}}, True),
    ("dark_mode", {"gs": {("org.gnome.desktop.interface", "color-scheme"): v("s", "prefer-dark")}}, True),
    ("dark_mode", {"gs": {("org.gnome.desktop.interface", "color-scheme"): v("s", "default")}}, False),
    ("night_light", {"gs": {("org.gnome.settings-daemon.plugins.color", "night-light-enabled"): v("b", True)}}, True),
    ("location", {"gs": {("org.gnome.system.location", "enabled"): v("b", False)}}, False),
    ("rotation", {"gs": {("org.gnome.settings-daemon.peripherals.touchscreen", "orientation-lock"): v("b", True)}},
     False),
    ("nfc", {"system": {"GetEnabled": v("(b)", (True,))}}, True),
    ("airplane", {"session": {(RFKILL, "AirplaneMode"): v("b", False), (RFKILL, "HardwareAirplaneMode"): v("b", True)}},
     True),
    ("airplane", {"session": {(RFKILL, "AirplaneMode"): v("b", False), (RFKILL, "HardwareAirplaneMode"): v("b", False)}},
     False),
    ("cellular", {"system": {(NM, "WwanEnabled"): v("b", True)}}, True),
    ("cardshare", {"session": {("org.plinius.CardShare", "State"): v("s", "sharing")}}, True),
    ("cardshare", {"session": {("org.plinius.CardShare", "State"): v("s", "idle")}}, False),
    ("cast", {"session": {("de.cais.Schwupp.Cast1", "State"): v("s", "playing"),
                          ("de.cais.Schwupp.Cast1", "ActiveDevice"): v("s", "Fernseher")}}, True),
    ("cast", {"session": {("de.cais.Schwupp.Cast1", "State"): v("s", "connecting"),
                          ("de.cais.Schwupp.Cast1", "ActiveDevice"): v("s", "")}}, False),
    ("cast", {"session": {("de.cais.Schwupp.Cast1", "State"): v("s", "idle")}}, False),
]


@pytest.mark.parametrize("name, given, on", SWITCH_STATES)
def test_a_switch_is_read_from_its_service(ai, phone, name, given, on):
    for where, values in given.items():
        for key, value in values.items():
            if where == "gs":
                phone.gs[key] = value
            elif isinstance(key, tuple):
                getattr(phone, where).props[key] = value
            else:
                getattr(phone, where).methods[key] = value
    assert ai.state(name) is on


def test_torch_brightness_and_volume_are_read(ai, phone):
    assert ai.state("torch") is False
    (phone.sys / "class/leds/white:torch/brightness").write_text("80\n")
    assert ai.state("torch") is True
    assert ai.backlight() == ("panel", 60, 120) and ai.state("brightness") == 50
    assert ai.state("volume") == 40 and ai.volume() == (40, False)
    phone.volume = "Volume: 0.25 [MUTED]"
    assert ai.volume() == (25, True)
    phone.volume = ""  # no sink
    assert ai.volume() == (0, False)


def test_saved_connections_from_nmcli(ai, phone):
    phone.conns = [("Home:Net", "u1", "802-11-wireless", True, 1700000000), ("Mobil", "u2", "gsm", False, "")]
    assert ai.nm_conns() == [{"name": "Home:Net", "uuid": "u1", "type": "802-11-wireless", "active": True,
                              "ts": 1700000000},
                             {"name": "Mobil", "uuid": "u2", "type": "gsm", "active": False, "ts": 0}]
    assert phone.run[0] == ["nmcli", "-t", "-f", "NAME,UUID,TYPE,ACTIVE,TIMESTAMP", "connection", "show"]


def test_a_broken_nmcli_line_is_skipped(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "nmcli", lambda *a: "only:three:fields\nA:u:vpn:no:5\n")
    assert [c["uuid"] for c in ai.nm_conns()] == ["u"]


def test_mobile_data_hotspot_and_vpn_from_the_connections(ai, phone):
    phone.conns = [("Home", "u1", "802-11-wireless", True, 1), ("Plinius", "u2", "802-11-wireless", False, 2),
                   ("Mobil", "u3", "gsm", True, 3), ("Büro", "u4", "wireguard", False, 4)]
    phone.fields = {("u1", "ipv4.method"): "auto", ("u1", "802-11-wireless.mode"): "infrastructure",
                    ("u2", "802-11-wireless.mode"): "ap"}
    assert ai.state("mobile_data") is True and ai.state("hotspot") is False and ai.state("vpn") is False
    assert ai.hotspot_conn(False)["uuid"] == "u2"
    phone.fields[("u1", "ipv4.method")] = "shared"  # the hotspot runs on it
    assert ai.state("hotspot") is True
    phone.conns[3] = ("Büro", "u4", "wireguard", True, 4)
    assert ai.state("vpn") is True


def test_usb_functions_only_with_a_computer(ai, phone):
    phone.system.props[(USB, "Connected")] = v("b", False)
    with pytest.raises(ai.Refuse) as e:
        ai.usb_functions()
    assert e.value.t["de"] == "Es ist kein Computer per USB angeschlossen." and str(e.value) == \
        "No computer is connected over USB."
    assert ai.state("usb_files") is False  # no computer: nothing runs over USB
    phone.system.props[(USB, "Connected")] = v("b", True)
    phone.system.props[(USB, "Functions")] = v("as", ["mtp", "ncm"])
    assert ai.state("usb_files") is True and ai.state("usb_network") is True and ai.state("usb_internet") is False


def test_file_sharing_runs_only_on_its_network(ai, phone):
    phone.session.props[(SHARING, "CurrentNetwork")] = v("s", "net-1")
    phone.session.methods["ListNetworks"] = v("(a(sss))", ([("net-1", "Home", "wifi")],))
    assert ai.state("file_sharing") is True and phone.session.made("ListNetworks") == [("gnome-user-share-webdav",)]
    phone.session.methods["ListNetworks"] = v("(a(sss))", ([("net-2", "Cafe", "wifi")],))
    assert ai.state("file_sharing") is False
    phone.session.props[(SHARING, "CurrentNetwork")] = v("s", "")
    assert ai.state("file_sharing") is False


def test_vnc_caffeine_and_unknown(ai, phone):
    # Whether its socket unit runs, asked from systemd: never an enable link (VNC is off after a reboot)
    phone.session.methods["GetUnit"] = GLib.Error("org.freedesktop.systemd1.NoSuchUnit")  # not loaded
    assert ai.state("vnc") is False
    phone.session.methods["GetUnit"] = v("(o)", ("/org/freedesktop/systemd1/unit/plinius_2ddesktop_2esocket",))
    phone.session.props[("org.freedesktop.systemd1.Unit", "ActiveState")] = v("s", "inactive")
    assert ai.state("vnc") is False
    phone.session.props[("org.freedesktop.systemd1.Unit", "ActiveState")] = v("s", "active")
    assert ai.state("vnc") is True
    assert phone.session.made("GetUnit")[-1] == ("plinius-desktop.socket",)
    assert ai.state("caffeine") is False
    ai.CAFFEINE.append(7)
    assert ai.state("caffeine") is True
    assert ai.state("screenshot") is None


# --- switching ---------------------------------------------------------------------------------------------------
def test_the_torch_goes_through_logind(ai, phone):
    ai.apply_setting("torch", True)
    ai.apply_setting("torch", False)
    assert phone.system.made("SetBrightness") == [("leds", "white:torch", 255), ("leds", "white:torch", 0)]


def test_a_dry_run_sets_no_brightness(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    ai.logind_brightness("leds", "white:torch", 255)
    assert phone.system.calls == []


@pytest.mark.parametrize("name, on, where, prop, value", [
    ("silent", True, "session", "Profile", "silent"),
    ("silent", False, "session", "Profile", "full"),
    ("wifi", False, "system", "WirelessEnabled", False),
    ("bluetooth", True, "session", "BluetoothAirplaneMode", False),
    ("airplane", True, "session", "AirplaneMode", True),
    ("cellular", False, "system", "WwanEnabled", False),
])
def test_a_switch_is_a_property(ai, phone, name, on, where, prop, value):
    ai.apply_setting(name, on)
    assert getattr(phone, where).made("Set") == [(prop, value)]


@pytest.mark.parametrize("name, on, schema, key, value", [
    ("dnd", True, "org.gnome.desktop.notifications", "show-banners", False),
    ("dark_mode", True, "org.gnome.desktop.interface", "color-scheme", "prefer-dark"),
    ("dark_mode", False, "org.gnome.desktop.interface", "color-scheme", "default"),
    ("night_light", True, "org.gnome.settings-daemon.plugins.color", "night-light-enabled", True),
    ("location", False, "org.gnome.system.location", "enabled", False),
    ("rotation", True, "org.gnome.settings-daemon.peripherals.touchscreen", "orientation-lock", False),
])
def test_a_switch_is_a_setting(ai, phone, name, on, schema, key, value):
    ai.apply_setting(name, on)
    assert phone.gs[(schema, key)].unpack() == value


def test_nfc_through_its_settings_service(ai, phone):
    ai.apply_setting("nfc", False)
    assert phone.system.made("SetEnabled") == [(False,)]


def test_mobile_data_on_takes_the_newest_off_takes_all_active(ai, phone):
    phone.conns = [("Alt", "u1", "gsm", True, 5), ("Neu", "u2", "gsm", False, 9), ("WLAN", "u3", "802-11-wireless", True, 1)]
    ai.apply_setting("mobile_data", True)
    assert phone.run[1:] == [["nmcli", "-t", "connection", "modify", "u2", "connection.autoconnect", "yes"],
                             ["nmcli", "-t", "connection", "up", "u2"]]
    del phone.run[:]
    ai.apply_setting("mobile_data", False)
    assert phone.run[1:] == [["nmcli", "-t", "connection", "modify", "u1", "connection.autoconnect", "no"],
                             ["nmcli", "-t", "connection", "down", "u1"]]


def test_mobile_data_without_a_connection_is_refused(ai, phone):
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("mobile_data", True)
    assert e.value.t["en"] == "No mobile connection is set up."


@pytest.fixture
def hotspot(phone):
    phone.system.props[(NM, "WirelessEnabled")] = v("b", True)
    phone.conns = [("Plinius", "u2", "802-11-wireless", False, 2)]
    phone.fields = {("u2", "802-11-wireless.mode"): "ap", ("u2", "ipv4.method"): "shared"}
    return phone


def test_the_hotspot_starts_on_ap0_when_there_is_one(ai, hotspot):
    ai.apply_setting("hotspot", True)
    assert hotspot.run[-1] == ["nmcli", "-t", "connection", "up", "u2"]
    hotspot.exists["/sys/class/net/ap0"] = True
    ai.apply_setting("hotspot", True)
    assert hotspot.run[-1] == ["nmcli", "-t", "connection", "up", "u2", "ifname", "ap0"]


def test_the_hotspot_stops_only_when_it_runs(ai, hotspot):
    ai.apply_setting("hotspot", False)
    assert not any("down" in r for r in hotspot.run)
    hotspot.conns = [("Plinius", "u2", "802-11-wireless", True, 2)]
    ai.apply_setting("hotspot", False)
    assert hotspot.run[-1] == ["nmcli", "-t", "connection", "down", "u2"]


def test_the_hotspot_needs_wifi_and_a_saved_one(ai, hotspot):
    hotspot.system.props[(NM, "WirelessEnabled")] = v("b", False)
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("hotspot", True)
    assert e.value.t["de"] == "Dafür muss das WLAN an sein."
    hotspot.system.props[(NM, "WirelessEnabled")] = v("b", True)
    hotspot.fields = {}
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("hotspot", True)
    assert e.value.t["en"] == "Please set up the hotspot in Settings once."


@pytest.mark.parametrize("name, on, before, after", [
    ("usb_files", True, ["webcam", "ncm"], ["mtp", "ncm"]),  # files and the webcam exclude each other
    ("usb_network", True, ["webcam"], ["ncm", "webcam"]),
    ("usb_network", False, ["ncm", "gateway", "mtp"], ["mtp"]),  # no internet sharing without the network
    ("usb_internet", False, ["ncm", "gateway"], ["ncm"]),
    ("usb", False, ["mtp", "ncm"], []),
])
def test_usb_functions_are_set_together(ai, phone, name, on, before, after):
    phone.system.props[(USB, "Connected")] = v("b", True)
    phone.system.props[(USB, "Functions")] = v("as", before)
    ai.apply_setting(name, on)
    (call,) = [c for c in phone.system.calls if c[0] == "SetFunctions"]
    assert call == ("SetFunctions", (after,), 10000)


def test_usb_on_alone_asks_what_for(ai, phone):
    phone.system.props[(USB, "Connected")] = v("b", True)
    phone.system.props[(USB, "Functions")] = v("as", [])
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("usb", True)
    assert e.value.t["en"] == "What should USB do: files, network or internet?"


def test_file_sharing_only_on_a_protected_network(ai, phone):
    phone.session.props[(SHARING, "SharingStatus")] = v("u", 2)
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("file_sharing", True)
    assert e.value.t["de"] == "Die Dateifreigabe geht nur in einem geschützten WLAN."
    phone.session.props[(SHARING, "SharingStatus")] = v("u", 3)
    ai.apply_setting("file_sharing", True)
    phone.session.props[(SHARING, "CurrentNetwork")] = v("s", "net-1")
    ai.apply_setting("file_sharing", False)
    assert phone.session.made("EnableService") == [("gnome-user-share-webdav",)]
    assert phone.session.made("DisableService") == [("gnome-user-share-webdav", "net-1")]


def test_vnc_switches_its_socket_when_installed(ai, phone):
    ai.apply_setting("vnc", True)
    ai.apply_setting("vnc", False)
    # Started and stopped, never enabled: VNC is off after every reboot
    assert phone.run == [["systemctl", "--user", "start", "plinius-desktop.socket"],
                         ["systemctl", "--user", "stop", "plinius-desktop.socket"]]
    phone.exists["/usr/lib/plinius-desktop/plinius-desktop-set"] = False
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("vnc", True)
    assert e.value.t["en"] == "The VNC desktop isn't installed."


def test_cardshare_and_cast(ai, phone):
    ai.apply_setting("cardshare", True)
    ai.apply_setting("cardshare", False)
    assert [c for c in phone.session.calls] == [("Share", None, 20000), ("Stop", None, 20000)]
    ai.apply_setting("cast", False)
    assert phone.session.calls[-1][0] == "Disconnect"
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("cast", True)  # the device is picked in the tile
    assert e.value.t["en"] == "Please pick the device in the streaming tile."


def test_vpn_on_takes_the_last_used_off_all_active(ai, phone):
    with pytest.raises(ai.Refuse) as e:
        ai.apply_setting("vpn", True)
    assert e.value.t["fr"] == "Aucun VPN n'est configuré."
    phone.conns = [("Alt", "u1", "vpn", True, 1), ("Büro", "u2", "wireguard", False, 8), ("Home", "u3", "802-11-wireless", True, 9)]
    ai.apply_setting("vpn", True)
    assert phone.run[-1] == ["nmcli", "-t", "connection", "up", "u2"]
    ai.apply_setting("vpn", False)
    assert phone.run[-1] == ["nmcli", "-t", "connection", "down", "u1"]


def test_caffeine_holds_one_inhibitor(ai, phone):
    phone.session.methods["Inhibit"] = v("(u)", (42,))
    ai.apply_setting("caffeine", True)
    ai.apply_setting("caffeine", True)  # already on: no second one
    assert phone.session.made("Inhibit") == [("org.plinius.AI", 0, "Assistant: keep the screen on", 12)]
    assert ai.CAFFEINE == [42]
    ai.apply_setting("caffeine", False)
    ai.apply_setting("caffeine", False)
    assert phone.session.made("Uninhibit") == [(42,)] and ai.CAFFEINE == []


def test_a_screenshot_lands_in_pictures(ai, phone, monkeypatch):
    ai.apply_setting("screenshot", True)
    ((flash, include, fn),) = phone.session.made("Screenshot")
    assert (flash, include) == (False, True)
    assert re.fullmatch(re.escape(str(phone.pictures / "Screenshots")) +
                        r"/Screenshot from \d{4}-\d\d-\d\d \d\d-\d\d-\d\d\.png", fn)
    assert (phone.pictures / "Screenshots").is_dir()
    monkeypatch.setattr(ai, "GLib", FakeGLib(get_user_special_dir=lambda d: None))
    ai.apply_setting("screenshot", True)  # no pictures folder: the home
    assert phone.session.made("Screenshot")[-1][2].startswith(os.path.expanduser("~/Screenshots/"))


# --- levels ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value, new", [("up", 70), ("down", 30), ("3", 5), ("250", 100), ("80", 80), ("on", 50)])
def test_brightness_level(ai, phone, value, new):
    assert ai.set_level("brightness", value) == new
    assert phone.system.made("SetBrightness") == [("backlight", "panel", round(new * 120 / 100))]


def test_brightness_never_goes_fully_dark(ai, phone):
    (phone.sys / "class/backlight/panel/brightness").write_text("12\n")  # 10 %
    assert ai.set_level("brightness", "down") == 5


@pytest.mark.parametrize("value, new, mute", [("up", 60, None), ("down", 20, None), ("0", 0, None),
                                              ("on", 40, "0"), ("off", 40, "1")])
def test_volume_level_and_mute(ai, phone, value, new, mute):
    assert ai.set_level("volume", value) == new
    assert phone.run[1] == ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{new}%"]
    assert phone.run[2:] == ([["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", mute]] if mute else [])


def test_a_dry_run_sets_no_volume(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    assert ai.set_level("volume", "up") == 60 and phone.run == [["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]]


# --- do_setting: the request as said ---------------------------------------------------------------------------
def test_a_plain_switch_is_done_without_a_word(ai, phone, monkeypatch):
    answer(ai, monkeypatch, "torch on")
    rnd = Rnd()
    assert ai.do_setting("Taschenlampe an", False, "de", rnd) == "Licht ist an."
    assert rnd.silent and rnd.raw2 == "torch on" and phone.torch() == 0  # logind sets it, not the file
    assert phone.system.made("SetBrightness") == [("leds", "white:torch", 255)]


@pytest.mark.parametrize("raw, f, lang, said", [
    ("dark_mode on", True, "de", "Dunkles Design ist jetzt an."),
    ("dark_mode off", False, "en", "Dark mode off."),
    ("night_light 1", True, "fr", "L'éclairage nocturne est activé."),
    ("location off", False, "es", "Desactivado: la ubicación."),
    ("silent on", True, "de", "Das Telefon ist jetzt lautlos."),
    ("silent off", False, "en", "Sound's on."),
    ("torch off", True, "es", "La linterna está apagada."),
])
def test_what_a_switch_says(ai, phone, monkeypatch, raw, f, lang, said):
    answer(ai, monkeypatch, raw)
    assert ai.do_setting("…", f, lang, Rnd()) == said


def test_a_level_is_said_with_its_percent(ai, phone, monkeypatch):
    answer(ai, monkeypatch, "brightness 30")
    rnd = Rnd()
    assert ai.do_setting("Helligkeit auf 30 Prozent", False, "de", rnd) == "Helligkeit: 30 Prozent."
    assert rnd.silent
    answer(ai, monkeypatch, "volume up")
    assert ai.do_setting("Lauter", False, "en", Rnd()) == "Volume is at 60 percent."
    answer(ai, monkeypatch, "brightness off")
    assert ai.do_setting("Bildschirm aus", False, "de", Rnd()) == "Ganz dunkel geht nicht."
    assert len(phone.system.made("SetBrightness")) == 1


def test_keep_the_screen_on_is_no_brightness(ai, phone, monkeypatch):
    phone.session.methods["Inhibit"] = v("(u)", (9,))
    answer(ai, monkeypatch, "brightness on")
    rnd = Rnd()
    ai.do_setting("Lass den Bildschirm an", False, "de", rnd)
    assert rnd.raw2 == "caffeine on (rule)" and ai.CAFFEINE == [9] and phone.system.made("SetBrightness") == []


def test_a_setting_it_does_not_know(ai, phone, monkeypatch):
    answer(ai, monkeypatch, "other")
    assert ai.do_setting("Stell den Klingelton auf Glocke", False, "en", Rnd()) == "I can't change that setting yet."


def test_a_dry_run_names_the_switch_and_whether_it_would_ask(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    answer(ai, monkeypatch, "wifi off")
    rnd = Rnd()
    assert ai.do_setting("WLAN aus", False, "de", rnd) == "[wifi off ?]" and not rnd.silent
    answer(ai, monkeypatch, "torch on")
    assert ai.do_setting("Licht an", False, "de", rnd) == "[torch on]" and rnd.silent
    assert phone.system.calls == []


def test_a_refused_switch_says_why(ai, phone, monkeypatch):
    answer(ai, monkeypatch, "mobile_data on")
    rnd = Rnd()
    assert ai.do_setting("Mobile Daten an", False, "fr", rnd) == "Aucune connexion mobile n'est configurée."
    assert not rnd.silent


def test_switches_that_cut_off_or_open_up_ask_first(ai, phone, monkeypatch):
    answer(ai, monkeypatch, "wifi off")
    q = ai.do_setting("WLAN aus", True, "de", Rnd())
    assert isinstance(q, ai.Confirm) and q.question == "Soll ich das WLAN wirklich ausschalten?"
    assert phone.system.calls == []  # nothing before the yes
    assert q.action() is None and phone.system.made("Set") == [("WirelessEnabled", False)]
    assert ai.do_setting("WLAN aus", False, "de", Rnd()).question == "WLAN echt aus?"


def test_a_question_whose_switch_is_refused_says_why_after_the_yes(ai, phone, monkeypatch):
    phone.system.props[(NM, "WirelessEnabled")] = v("b", False)
    answer(ai, monkeypatch, "hotspot on")
    q = ai.do_setting("Hotspot an", False, "en", Rnd())
    assert q.question == "Really turn hotspot on?" and q.action() == "Wi-Fi needs to be on for that."


def test_locked_only_the_harmless_switches(ai, phone, monkeypatch):
    phone.session.methods["GetActive"] = v("(b)", (True,))
    answer(ai, monkeypatch, "wifi on")
    assert ai.do_setting("WLAN an", False, "de", Rnd()) == "Entsperr erst mal das Handy."
    answer(ai, monkeypatch, "torch on")
    assert ai.do_setting("Licht an", False, "de", Rnd()) == "Licht ist an."


# --- a question about a setting is answered from the phone ------------------------------------------------------
def test_state_questions(ai, phone):
    phone.system.props[(NM, "WirelessEnabled")] = v("b", True)
    assert ai.state_answer("Ist das WLAN an?", False, "de") == "Ja, WLAN ist an."
    assert ai.state_answer("Is the torch on?", False, "en") == "No, torch is off."
    assert ai.state_answer("Est-ce que le Wi-Fi est activé ?", False, "fr") == "Oui, le Wi-Fi est activé."
    assert ai.state_answer("How bright is the brightness?", False, "en") == "Brightness is at 50 percent."
    assert ai.state_answer("Wie viel Uhr ist es?", False, "de") is None  # no setting named


def test_a_state_not_known_goes_to_the_model(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "state", lambda name: None)
    assert ai.state_answer("Ist Bluetooth an?", False, "de") is None


# --- timer -------------------------------------------------------------------------------------------------------
def test_a_timer_runs_and_tells_what_is_left(ai, phone, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(ai, "time", Proxy(time, monotonic=lambda: clock[0]))
    said = []
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append(text))
    rnd = Rnd()
    assert ai.do_timer("Timer acht Minuten", 8, True, "de", rnd) == "Gerne, der Timer läuft 8 Minuten."
    assert rnd.silent
    (sid,) = ai.GLib.of_kind("seconds")
    assert ai.GLib.sources[sid][1] == 480
    clock[0] += 200
    assert ai.do_timer("Wie lange noch?", None, False, "de", Rnd()) == "Noch 4 Minuten und 40 Sekunden."
    clock[0] += 250
    assert ai.do_timer("How long is left?", None, False, "en", Rnd()) == "30 seconds left."
    assert ai.GLib.fire(sid) is False
    assert said == ["Die 8 Minuten sind um."] and ai.TIMERS == []
    assert phone.session.made("TriggerFeedback")[-1][1] == "alarm-clock-elapsed"


@pytest.mark.parametrize("lang, minutes, said", [("en", 1, "Okay, 1 minute."), ("fr", 5, "Ok, 5 minutes."),
                                                 ("es", 1, "Vale, 1 minuto."), ("de", 1, "Okay, 1 Minute.")])
def test_timer_units(ai, phone, lang, minutes, said):
    assert ai.do_timer("timer", minutes, False, lang, Rnd()) == said


def test_cancelling_timers(ai, phone):
    assert ai.do_timer("Timer abbrechen", None, False, "de", Rnd()) == "Es läuft kein Timer."
    assert ai.do_timer("Wie lange noch?", None, False, "en", Rnd()) == "No timer is running."
    ai.do_timer("timer", 5, False, "de", Rnd())
    ai.do_timer("timer", 10, False, "de", Rnd())
    rnd = Rnd()
    assert ai.do_timer("Stopp den Timer", None, False, "de", rnd) == "Timer ist aus."
    assert rnd.silent and ai.TIMERS == [] and len(ai.GLib.removed) == 2


def test_a_timer_cancelled_before_it_rang(ai, phone, monkeypatch):
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: None)
    ai.timer_done([0, 0.0, 3, "es"])  # not in the list any more
    assert ai.TIMERS == []


# --- music: the player itself --------------------------------------------------------------------------------
@pytest.fixture
def player(phone):
    phone.session.props[(MPRIS, "PlaybackStatus")] = v("s", "Playing")
    phone.session.props[(MPRIS, "Metadata")] = v("a{sv}", {"mpris:trackid": v("o", "/org/mpris/Track/1"),
                                                           "xesam:title": v("s", "Song"),
                                                           "xesam:artist": v("as", ["Anna", "Ben"])})
    phone.session.methods["ListNames"] = v("(as)", (["org.freedesktop.DBus", "org.mpris.MediaPlayer2.Lollypop"],))
    return phone


def music(ai, monkeypatch, raw, f=False, lang="de"):
    answer(ai, monkeypatch, raw)
    rnd = Rnd()
    return ai.do_music("…", f, lang, rnd), rnd


def test_the_player_state(ai, player):
    assert ai.player() == "Playing"
    player.session.props[(MPRIS, "PlaybackStatus")] = GLib.Error("no player")
    assert ai.player() is None


@pytest.mark.parametrize("raw, method, said", [("pause", "Pause", "Pause."), ("resume", "Play", "Weiter geht's."),
                                               ("next", "Next", "Nächstes."), ("previous", "Previous", "Zurück.")])
def test_transport(ai, player, monkeypatch, raw, method, said):
    reply, rnd = music(ai, monkeypatch, raw)
    assert reply == said and rnd.silent and rnd.raw2 == f"{raw} {method} Playing"
    assert player.session.made(method) == [None]


def test_pause_in_english(ai, player, monkeypatch):
    assert music(ai, monkeypatch, "pause", lang="en")[0] == "Paused."


def test_emilia_is_stopped_and_held_stopped(ai, player, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(ai, "time", Proxy(time, monotonic=lambda: clock[0]))
    player.session.methods["ListNames"] = v("(as)", (["org.mpris.MediaPlayer2.Emilia.instance1"],))
    player.session.props[(MPRIS, "Metadata")] = v("a{sv}", {"mpris:trackid": v("o", "/de/cais/Emilia/Station/3")})
    reply, rnd = music(ai, monkeypatch, "pause")
    assert reply == "Pause." and rnd.raw2 == "pause Stop Playing" and player.session.made("Stop") == [None]
    (hold,) = ai.GLib.of_kind("timeout")
    assert ai.HOLD == hold and ai.GLib.sources[hold][1] == 500
    assert ai.GLib.fire(hold) is True  # she plays after all: stopped again
    assert len(player.session.made("Stop")) == 2 and player.logged[-1] == {"event": "stop again", "method": "Stop"}
    player.session.props[(MPRIS, "PlaybackStatus")] = v("s", "Stopped")
    assert ai.GLib.fire(hold) is True and len(player.session.made("Stop")) == 2
    player.session.methods["Stop"] = GLib.Error("gone")
    player.session.props[(MPRIS, "PlaybackStatus")] = v("s", "Playing")
    assert ai.GLib.fire(hold) is True  # a failing player is tried again
    clock[0] += 12
    assert ai.GLib.fire(hold) is False and ai.HOLD == 0


def test_hold_stopped_pauses_with_pause(ai, player):
    ai.hold_stopped("Pause")
    ai.GLib.fire(ai.HOLD)
    assert player.session.made("Pause") == [None]


def test_a_new_music_command_ends_the_hold(ai, player, monkeypatch):
    ai.hold_stopped("Stop")
    hold = ai.HOLD
    music(ai, monkeypatch, "next")
    assert hold in ai.GLib.removed and ai.HOLD == 0


@pytest.mark.parametrize("names, metadata, playing", [
    (["org.mpris.MediaPlayer2.Lollypop"], None, False),
    (["org.mpris.MediaPlayer2.Emilia"], {"mpris:trackid": v("o", "/org/mpris/Track/1")}, False),  # another player leads
    (["org.mpris.MediaPlayer2.Emilia"], {"mpris:trackid": v("o", "/de/cais/Emilia/Track/1")}, True),
    (["org.mpris.MediaPlayer2.Emilia"], GLib.Error("gone"), False),
])
def test_emilia_playing(ai, player, names, metadata, playing):
    player.session.methods["ListNames"] = v("(as)", (names,))
    if metadata is not None:
        player.session.props[(MPRIS, "Metadata")] = metadata if isinstance(metadata, Exception) else v("a{sv}", metadata)
    assert ai.emilia_playing() is playing


def test_now_playing(ai, player, monkeypatch):
    assert music(ai, monkeypatch, "now_playing")[0] == "Gerade läuft Song von Anna, Ben."
    player.session.props[(MPRIS, "Metadata")] = v("a{sv}", {"xesam:title": v("s", "Live")})
    assert music(ai, monkeypatch, "now_playing", lang="en")[0] == "This is Live."


def test_nothing_playing(ai, player, monkeypatch):
    player.session.props[(MPRIS, "PlaybackStatus")] = GLib.Error("no player")
    assert music(ai, monkeypatch, "next")[0] == "Gerade spielt nichts."


@pytest.mark.parametrize("raw, prop, value, said", [
    ("shuffle_on", "Shuffle", True, "Zufall an."), ("shuffle_off", "Shuffle", False, "Zufall aus."),
    ("repeat_on", "LoopStatus", "Playlist", "Wiederholen an."), ("repeat_off", "LoopStatus", "None", "Wiederholen aus."),
])
def test_shuffle_and_repeat(ai, player, monkeypatch, raw, prop, value, said):
    reply, rnd = music(ai, monkeypatch, raw)
    assert reply == said and rnd.silent and player.session.made("Set") == [(prop, value)]


def test_seek_and_sleep(ai, player, monkeypatch):
    reply, rnd = music(ai, monkeypatch, "seek | 30 seconds")
    assert reply == "30 Sekunden vor." and rnd.silent and player.session.made("Seek") == [(30_000_000,)]
    reply, rnd = music(ai, monkeypatch, "sleep | 15", lang="en")
    assert reply == "Music stops in 15 minutes." and rnd.silent
    (sid,) = ai.GLib.of_kind("seconds")
    assert ai.GLib.sources[sid][1] == 900 and ai.GLib.fire(sid) is False
    assert player.session.made("Pause") == [None]


def test_a_dry_run_moves_no_player(ai, player, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    assert music(ai, monkeypatch, "next")[0] == "Nächstes." and player.session.made("Next") == []
    assert music(ai, monkeypatch, "seek | 10")[0] == "10 Sekunden vor." and player.session.made("Seek") == []
    music(ai, monkeypatch, "sleep | 1")
    ai.GLib.fire(ai.GLib.of_kind("seconds")[0])
    assert player.session.made("Pause") == []


@pytest.mark.parametrize("raw", ["favorite", "seek | 0", "louder"])
def test_what_the_player_cannot(ai, player, monkeypatch, raw):
    assert music(ai, monkeypatch, raw)[0] == "Kann ich noch nicht."


def test_locked_only_the_plain_player(ai, player, monkeypatch):
    player.session.methods["GetActive"] = v("(b)", (True,))
    assert music(ai, monkeypatch, "shuffle_on")[0] == "Entsperr erst mal das Handy."
    assert music(ai, monkeypatch, "next")[0] == "Nächstes."


# --- Emilia's tools -----------------------------------------------------------------------------------------------
def test_mcp_tool_answers(ai, monkeypatch):
    answers = {}
    monkeypatch.setattr(ai, "emilia_mcp", lambda tool, args, timeout: answers.get("r"))
    assert ai.mcp_tool("list_stations", {}) is None  # her MCP is off
    answers["r"] = {"result": {"content": [{"text": '{"stations": []}'}]}}
    assert ai.mcp_tool("list_stations", {}) == {"stations": []}
    answers["r"] = {"result": {}}
    assert ai.mcp_tool("list_stations", {}) == {}
    answers["r"] = {"error": {"message": "unknown tool"}}
    with pytest.raises(RuntimeError, match="unknown tool"):
        ai.mcp_tool("x", {})
    answers["r"] = {"result": {"isError": True, "content": [{"text": "disabled"}]}}
    with pytest.raises(RuntimeError, match="disabled"):
        ai.mcp_tool("x", {})


@pytest.fixture
def library(ai, monkeypatch):
    lib = {"search_library": {"artists": ["Queen"], "albums": [{"album": "A Night at the Opera", "artist": "Queen"}],
                              "songs": [{"title": "Bohemian Rhapsody", "artist": "Queen", "path": "/m/bo.flac"},
                                        {"title": "Opera", "artist": "Someone", "path": "/m/op.flac"}]},
           "list_playlists": {"playlists": [{"id": 3, "name": "Sport"}]},
           "list_stations": {"stations": [{"id": 7, "name": "1LIVE"}, {"id": 8, "name": "Deutschlandfunk"}]}}
    played = []

    def tool(name, args, timeout=10):
        if name.startswith("play_"):
            played.append((name, args))
            return {}
        return lib[name]
    monkeypatch.setattr(ai, "mcp_tool", tool)
    return lib, played


@pytest.mark.parametrize("kind, query, hit, played", [
    ("any", "Queen", ("artist", "Queen", ""), ("play_artist", {"name": "Queen"})),
    ("any", "Queen up", ("artist", "Queen", ""), ("play_artist", {"name": "Queen"})),  # a word too many
    ("any", "Bohemian Rhapsody von Queen", ("song", "Bohemian Rhapsody", "Queen"),
     ("play_track", {"path": "/m/bo.flac"})),
    ("album", "A Night at the Opera", ("album", "A Night at the Opera", "Queen"),
     ("play_album", {"artist": "Queen", "album": "A Night at the Opera"})),
    ("playlist", "Sport", ("playlist", "Sport", ""), ("play_playlist", {"playlist_id": 3})),
    ("station", "Deutschlandfunk", ("station", "Deutschlandfunk", ""), ("play_station", {"station_id": 8})),
    ("station", "Eins Live", ("station", "1LIVE", ""), ("play_station", {"station_id": 7})),  # by its spelling
    ("station", "I'm live", ("station", "1LIVE", ""), ("play_station", {"station_id": 7})),  # by its sound
])
def test_play_by_name(ai, library, kind, query, hit, played):
    assert ai.play_by_name(kind, query) == hit
    assert library[1] == [played]


def test_of_two_albums_by_one_name_the_artist_named_plays(ai, library):
    library[0]["search_library"]["albums"] = [{"album": "Greatest Hits", "artist": "Queen"},
                                              {"album": "Greatest Hits", "artist": "ABBA"}]
    assert ai.play_by_name("album", "Greatest Hits von Abba") == ("album", "Greatest Hits", "ABBA")
    assert library[1] == [("play_album", {"artist": "ABBA", "album": "Greatest Hits"})]


def test_an_album_by_another_artist_does_not_play(ai, library):
    # Queen's album has the title, but Abba was named: dropping "von Abba" must not play it
    assert ai.play_by_name("album", "A Night at the Opera von Abba") is None
    assert library[1] == []


@pytest.mark.parametrize("query", ["Queen of the Night", "Queen of the Night up"])
def test_a_title_with_of_in_it_plays_as_one_name(ai, library, query):
    library[0]["search_library"]["songs"].append({"title": "Queen of the Night", "artist": "Whitney Houston",
                                                  "path": "/m/qn.flac"})
    assert ai.play_by_name("any", query) == ("song", "Queen of the Night", "Whitney Houston")
    assert library[1] == [("play_track", {"path": "/m/qn.flac"})]


def test_emilia_is_asked_once_for_each_list(ai, library, monkeypatch):
    asked = []
    tool = ai.mcp_tool
    monkeypatch.setattr(ai, "mcp_tool", lambda name, args, timeout=10: asked.append(name) or tool(name, args))
    assert ai.play_by_name("station", "Deutschlandfunk bitte jetzt") == ("station", "Deutschlandfunk", "")
    assert asked == ["list_stations", "play_station"]


def test_a_lone_short_word_left_matches_nothing(ai, library):
    assert ai.play_by_name("any", "Im Wald") is None and library[1] == []


@pytest.mark.parametrize("kind, off", [("any", "search_library"), ("playlist", "list_playlists"),
                                       ("station", "list_stations")])
def test_play_by_name_with_her_mcp_off(ai, library, monkeypatch, kind, off):
    real = ai.mcp_tool
    monkeypatch.setattr(ai, "mcp_tool", lambda name, args, timeout=10: None if name == off else real(name, args))
    assert ai.play_by_name(kind, "Sport") == "off"


# --- contacts and calendar edges ----------------------------------------------------------------------------------
def test_vcard_lines_without_a_value_are_skipped(ai):
    card = types.SimpleNamespace(to_string=lambda: "BEGIN:VCARD\r\nNOTE\r\nFN:Anna\r\nEND:VCARD")
    assert ai.vcard_fields(card) == [("BEGIN", "", "VCARD"), ("FN", "", "Anna"), ("END", "", "VCARD")]


def test_contact_fields_outside_the_list(ai, monkeypatch):
    answer(ai, monkeypatch, "other Anna")
    rnd = Rnd()
    assert ai.do_contact("Wann hat Anna Namenstag?", False, "de", rnd) == \
        "Dazu habe ich nur Nummer, Mail, Adresse und Geburtstag." and rnd.raw2 == "other"


@pytest.mark.parametrize("bday, lang, said", [
    ("1990-05-17", "de", "Anna hat am 17. Mai Geburtstag."),
    ("--0517", "en", "Anna's birthday is May 17."),
    ("19900517", "es", "El cumpleaños de Anna es el 17 de mayo."),
    (None, "fr", "Pas d'anniversaire enregistré pour Anna."),
])
def test_birthdays(ai, bday, lang, said):
    fields = [("FN", "", "Anna")] + ([("BDAY", "", bday)] if bday else [])
    assert ai.contact_reply(("Anna", fields), "birthday", False, lang, Rnd()) == said


def test_a_contact_without_the_field(ai):
    assert ai.contact_reply(("Anna", [("EMAIL", "", "a@example.org")]), "phone", False, "de", Rnd()) == \
        "Dazu ist bei Anna nichts eingetragen."


def test_several_contacts_without_a_follow_up_ask_for_the_full_name(ai, monkeypatch):
    found = [("Anna Beispiel", []), ("Anna Muster", [])]
    monkeypatch.setattr(ai, "lookup_contacts", lambda name: (name, found, "exact"))
    assert ai.pick_contact("Anna", False, "en", Rnd()) == \
        "I found 2: Anna Beispiel and Anna Muster. Please say the full name."


@pytest.mark.parametrize("text, clock", [("um 10:75", (10, 0)), ("Treffen um Mitternacht", None)])
def test_clock_edges(ai, text, clock):
    assert ai.parse_clock(text) == clock


def test_calendars_skip_one_that_does_not_open(ai, monkeypatch):
    srcs = ["privat", "kaputt", "arbeit"]
    monkeypatch.setattr(ai, "REG", types.SimpleNamespace(list_enabled=lambda ext: srcs))

    def client_for(src, kind):
        if src == "kaputt":
            raise GLib.Error("offline")
        return f"client:{src}"
    monkeypatch.setattr(ai, "client_for", client_for)
    assert list(ai.calendars()) == [("privat", "client:privat"), ("arbeit", "client:arbeit")]


@pytest.fixture
def calendar(ai, monkeypatch):
    made, created = [], []
    monkeypatch.setattr(ai, "ICalGLib", types.SimpleNamespace(Component=types.SimpleNamespace(
        new_from_string=lambda s: made.append(s) or ("event", s))))
    monkeypatch.setattr(ai, "REG", types.SimpleNamespace(ref_source=lambda uid: "local" if uid == "system-calendar" else None))
    client = types.SimpleNamespace(create_object_sync=lambda ev, flags, cancel: created.append(ev))
    monkeypatch.setattr(ai, "client_for", lambda src, kind: client)
    monkeypatch.setattr(ai, "events", lambda s, e: [])
    return made, created


def test_an_event_is_added_at_once_and_said_back(ai, calendar, monkeypatch):
    made, created = calendar
    answer(ai, monkeypatch, "add | morgen um 15 Uhr | Zahnarzt; Kontrolle, kurz")
    rnd = Rnd()
    assert ai.do_calendar("Trag morgen um 15 Uhr Zahnarzt ein", False, "de", rnd) == \
        "Zahnarzt; Kontrolle, kurz morgen um 15 Uhr eingetragen."
    assert rnd.listen == ai.FOLLOW_LISTEN and ai.context().kind == "events"  # "Lösch den wieder" can follow
    (ics,) = made
    assert "SUMMARY:Zahnarzt\\; Kontrolle\\, kurz\r\n" in ics and re.search(r"DTSTART:\d{8}T\d{6}Z\r\n", ics)
    start = re.search(r"DTSTART:(\S+)", ics)[1]
    end = re.search(r"DTEND:(\S+)", ics)[1]
    fmt = "%Y%m%dT%H%M%SZ"
    assert datetime.datetime.strptime(end, fmt) - datetime.datetime.strptime(start, fmt) == datetime.timedelta(hours=1)
    assert created == [("event", ics)]
    ai.forget()


def follow(ai, text, lang="de", f=False):
    rnd = Rnd()
    ctx = ai.context()
    return (ai.follow_up(ctx, text, f, lang, rnd) if ctx else None), rnd


def test_an_event_on_the_day_asked_about(ai, calendar, monkeypatch):
    made, created = calendar
    monkeypatch.setattr(ai, "events", lambda s, e: [])
    day = datetime.date.today() + datetime.timedelta(5)
    rnd = Rnd()
    assert ai.calendar_list((day, 1), False, "de", rnd).endswith("hast du nichts vor.")
    assert rnd.listen == ai.FOLLOW_LISTEN  # "Dann trag ..." needs no second press
    answer(ai, monkeypatch, "add | um 15 Uhr | Zahnarzt")
    said = ai.do_calendar("Dann trag um 15 Uhr Zahnarzt ein", False, "de", Rnd())
    assert said == f"Zahnarzt {ai.say_day(day, 'de', datetime.date.today())} um 15 Uhr eingetragen."
    assert re.search(r"DTSTART:\d{8}T\d{6}Z", made[-1])
    assert ai.context().kind == "events" and ai.context().day == (day, 1)  # the day can still be asked about
    ai.forget()


def test_an_event_asked_together_step_by_step(ai, calendar, monkeypatch):
    made, created = calendar
    ai.forget()
    answer(ai, monkeypatch, "add | - | -")
    assert ai.do_calendar("Trag einen Termin ein", False, "de", Rnd()) == "Was soll ich eintragen?"
    reply, rnd = follow(ai, "Zahnarzt Kontrolle.")
    assert reply == "An welchem Tag?" and rnd.listen == ai.FOLLOW_ASK
    name = ai.DAYS["de"][(datetime.date.today().weekday() + 3) % 7]  # named by its weekday, not "übermorgen"
    reply, rnd = follow(ai, f"Am {name}")
    assert reply == "Um wie viel Uhr? Oder ganztägig?" and rnd.listen == ai.FOLLOW_ASK
    said, _ = follow(ai, "15:30")
    assert said.startswith(f"Zahnarzt Kontrolle am {name}") and said.endswith("um 15:30 Uhr eingetragen.")
    assert ai.context().kind == "events" and len(created) == 1  # the draft is done
    ai.forget()


def test_a_title_that_is_only_the_word_for_an_event(ai, calendar, monkeypatch):
    ai.forget()
    answer(ai, monkeypatch, "add | - | Termin")  # measured: "Trag einen Termin ein" gives "Termin"
    assert ai.do_calendar("Trag einen Termin ein", False, "de", Rnd()) == "Was soll ich eintragen?"
    assert follow(ai, "Einen Termin")[0] is None and ai.context() is None


@pytest.mark.parametrize("answer_, question", [
    ("Um zehn", "Urlaub morgen um 10 Uhr eingetragen."),
    ("10", "Urlaub morgen um 10 Uhr eingetragen."),
    ("um 9:45", "Urlaub morgen um 9:45 Uhr eingetragen."),
    ("Ganztägig", "Urlaub morgen ganztägig eingetragen."),
    ("Den ganzen Tag bitte", "Urlaub morgen ganztägig eingetragen."),
])
def test_the_time_of_a_new_event(ai, calendar, monkeypatch, answer_, question):
    ai.forget()
    answer(ai, monkeypatch, "add | morgen | Urlaub")
    assert ai.do_calendar("Trag morgen Urlaub ein", False, "de", Rnd()) == "Um wie viel Uhr? Oder ganztägig?"
    assert follow(ai, answer_)[0] == question
    ai.forget()


def test_an_all_day_event_said_at_once(ai, calendar, monkeypatch):
    made, created = calendar
    answer(ai, monkeypatch, "add | morgen | Urlaub")
    assert ai.do_calendar("Trag morgen ganztägig Urlaub ein", False, "en", Rnd()) == "Added Urlaub tomorrow, all day."
    tomorrow = datetime.date.today() + datetime.timedelta(1)
    assert f"DTSTART;VALUE=DATE:{tomorrow:%Y%m%d}\r\nDTEND;VALUE=DATE:{tomorrow + datetime.timedelta(1):%Y%m%d}" in made[-1]
    for lang, said in (("de", "Urlaub morgen ganztägig eingetragen."), ("fr", "Urlaub noté demain, toute la journée."),
                       ("es", "Urlaub apuntado mañana, todo el día.")):
        assert ai.do_calendar("Trag morgen ganztägig Urlaub ein", False, lang, Rnd()) == said
    ai.forget()


def test_a_day_with_its_time_at_once(ai, calendar, monkeypatch):
    ai.forget()
    answer(ai, monkeypatch, "add | - | Zahnarzt")
    assert ai.do_calendar("Trag Zahnarzt ein", True, "de", Rnd()) == "An welchem Tag?"
    assert follow(ai, "Übermorgen um 8 Uhr", f=True)[0] == "Zahnarzt übermorgen um 8 Uhr eingetragen."
    ai.forget()


@pytest.mark.parametrize("raw, text", [
    ("add | - | -", "Spiel was von Queen"),       # asked for a title: another request
    ("add | - | -", "Wie spät ist es?"),
    ("add | - | Zahnarzt", "Mach das Licht an"),   # asked for the day
    ("add | morgen | Zahnarzt", "Wie wird das Wetter"),  # asked for the time
])
def test_a_draft_takes_no_other_request(ai, calendar, monkeypatch, raw, text):
    ai.forget()
    answer(ai, monkeypatch, raw)
    ai.do_calendar("Trag was ein", False, "de", Rnd())
    assert follow(ai, text)[0] is None and ai.context() is None


@pytest.mark.parametrize("text, lang, said", [("Abbrechen", "de", "Abgebrochen."), ("Nein.", "de", "Abgebrochen."),
                                              ("never mind", "en", "Cancelled."), ("non", "fr", "Annulé."),
                                              ("da igual", "es", "Cancelado.")])
def test_a_draft_cancelled(ai, calendar, monkeypatch, text, lang, said):
    ai.forget()
    answer(ai, monkeypatch, "add | - | Zahnarzt")
    ai.do_calendar("Trag Zahnarzt ein", False, lang, Rnd())
    assert follow(ai, text, lang)[0] == said and ai.context() is None


@pytest.mark.parametrize("lang, title, day, time", [
    ("en", "What should I add?", "On which day?", "At what time? Or all day?"),
    ("fr", "Qu'est-ce que je note ?", "Quel jour ?", "À quelle heure ? Ou toute la journée ?"),
    ("es", "¿Qué apunto?", "¿Qué día?", "¿A qué hora? ¿O todo el día?"),
])
def test_a_draft_asks_in_the_language(ai, calendar, monkeypatch, lang, title, day, time):
    for raw, said in (("add | - | -", title), ("add | - | x", day), ("add | morgen | x", time)):
        ai.forget()
        answer(ai, monkeypatch, raw)
        assert ai.do_calendar("…", False, lang, Rnd()) == said
    ai.forget()


def test_a_draft_follows_the_calendar_switch(ai, calendar, monkeypatch):
    assert ai.CONTEXT_AREA["draft"] == "calendar"


def test_a_dry_run_adds_nothing(ai, calendar, monkeypatch):
    monkeypatch.setattr(ai, "DRY", True)
    answer(ai, monkeypatch, "add | morgen um 15 Uhr | Zahnarzt")
    assert ai.do_calendar("…", False, "de", Rnd()) == "Zahnarzt morgen um 15 Uhr eingetragen." and calendar[1] == []
    ai.forget()


def test_an_event_the_calendar_refuses(ai, calendar, monkeypatch):
    def refuse(ev, flags, cancel):
        raise GLib.Error("read-only")
    monkeypatch.setattr(ai, "client_for", lambda src, kind: types.SimpleNamespace(create_object_sync=refuse))
    answer(ai, monkeypatch, "add | morgen um 15 Uhr | Zahnarzt")
    assert ai.do_calendar("…", False, "de", Rnd()) == "Das lässt der Kalender nicht zu."


@pytest.mark.parametrize("lang, said", [("en", "Added Zahnarzt tomorrow at 3 pm."),
                                        ("fr", "Zahnarzt noté demain à 15 h."),
                                        ("es", "Zahnarzt apuntado mañana a las 15:00.")])
def test_an_event_said_back_in_the_language(ai, calendar, monkeypatch, lang, said):
    answer(ai, monkeypatch, "add | morgen um 15 Uhr | Zahnarzt")
    assert ai.do_calendar("…", False, lang, Rnd()) == said
    ai.forget()


# --- a conversation about one day: "Habe ich am 4. Januar einen Termin?" ----------------------------------------
def ev(ai, day, h, title, allday=False):
    return ai.Event(datetime.datetime(day.year, day.month, day.day, h).astimezone(), allday, title)


@pytest.fixture
def jan4(ai, calendar, monkeypatch):
    """The 4th of January ahead and the events on it, added ones too."""
    today = datetime.date.today()
    day = datetime.date(today.year + 1, 1, 4)
    shown = []

    def created(ev_, flags, cancel):
        start = re.search(r"DTSTART:(\S+)", ev_[1])[1]
        st = datetime.datetime.strptime(start, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc).astimezone()
        shown.append(ai.Event(st, False, re.search(r"SUMMARY:(.*)\r", ev_[1])[1]))
    monkeypatch.setattr(ai, "client_for", lambda src, kind: types.SimpleNamespace(create_object_sync=created))
    monkeypatch.setattr(ai, "events", lambda s, e: sorted(x for x in shown if s <= x.start < e))
    ai.forget()
    yield day, shown
    ai.forget()


@pytest.mark.parametrize("text", ["habe ich am 4. Januar einen Termin.",  # measured: no "?", stage 2 said "add"
                                  "Hab ich am 4. Januar was vor?", "Gibt es am 4. Januar Termine?",
                                  "Und habe ich am 4. Januar einen Termin?", "Schau mal, ob ich am 4. Januar was vorhabe"])
def test_asked_whether_there_is_an_event_none(ai, jan4, monkeypatch, text):
    answer(ai, monkeypatch, "add | am 4. Januar | -")
    rnd = Rnd()
    said = ai.do_calendar(text, False, "de", rnd)
    assert said == "Nein, am Montag, 4. Januar hast du nichts vor." if jan4[0].weekday() == 0 else said.startswith("Nein, am ")
    assert rnd.raw2 == "list" and rnd.listen == ai.FOLLOW_LISTEN and ai.context().day == (jan4[0], 1)


def test_none_then_an_event_on_that_day_then_taken_back(ai, jan4, monkeypatch):
    day, shown = jan4
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    assert ai.do_calendar("Habe ich am 4. Januar einen Termin?", False, "de", Rnd()).startswith("Nein, ")
    assert follow(ai, "Bitte leg einen Termin Zahnarzt um 14 Uhr an")[0] is None  # a new request, on that day
    answer(ai, monkeypatch, "add | um 14 Uhr | Zahnarzt")
    said = ai.do_calendar("Bitte leg einen Termin Zahnarzt um 14 Uhr an", False, "de", Rnd())
    assert said == f"Zahnarzt {ai.say_day(day, 'de', datetime.date.today())} um 14 Uhr eingetragen."
    assert [(e.start.hour, e.summary) for e in shown] == [(14, "Zahnarzt")]
    q, _ = follow(ai, "Lösch den wieder")
    assert q.question.startswith("Zahnarzt ") and q.question.endswith("um 14 Uhr löschen?")


def test_yes_at_ten_and_five_then_which_ones(ai, jan4, monkeypatch):
    day, shown = jan4
    shown += [ev(ai, day, 10, "Zahnarzt"), ev(ai, day, 17, "Training")]
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    assert ai.do_calendar("Habe ich am 4. Januar einen Termin?", False, "de", Rnd()) == "Ja, um 10 Uhr und um 17 Uhr."
    reply, rnd = follow(ai, "Welcher Termin um 10 Uhr?")
    assert reply.endswith("um 10 Uhr Zahnarzt.") and rnd.listen == ai.FOLLOW_LISTEN
    for text in ("Welche Termine sind das?", "Was sind das für Termine?", "Welche?"):
        reply, rnd = follow(ai, text)
        assert reply == "Um 10 Uhr Zahnarzt und um 17 Uhr Training." and rnd.listen == ai.FOLLOW_LISTEN
    reply, _ = follow(ai, "Wo ist der um 10 Uhr?")  # not the list: a detail
    assert reply == "Bei Zahnarzt steht kein Ort."


def test_yes_then_another_event_then_one_deleted_by_its_time(ai, jan4, monkeypatch):
    day, shown = jan4
    shown += [ev(ai, day, 10, "Zahnarzt"), ev(ai, day, 17, "Training")]
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    ai.do_calendar("Habe ich am 4. Januar einen Termin?", False, "de", Rnd())
    answer(ai, monkeypatch, "add | um 14 Uhr | Friseur")
    assert ai.do_calendar("Bitte leg einen Termin Friseur um 14 Uhr an", False, "de", Rnd()).endswith("um 14 Uhr eingetragen.")
    reply, _ = follow(ai, "Welche Termine sind das?")
    assert reply == "Um 10 Uhr Zahnarzt, um 14 Uhr Friseur und um 17 Uhr Training."
    q, _ = follow(ai, "Termin um 14 Uhr löschen")
    assert q.question.startswith("Friseur ") and q.question.endswith("um 14 Uhr löschen?")


def test_another_day_after_an_event_was_added_is_asked_anew(ai, jan4, monkeypatch):
    """Measured: after "Zahnarzt" on the 4th, "habe ich am zweiten Januar einen Termin." read the second event of
    the 4th ("zweiten" counted), also to "Ich rede vom zweiten Januar."."""
    day, shown = jan4
    shown += [ev(ai, day, 9, "Vorgespräch")]
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    assert ai.do_calendar("habe ich am 4. Januar einen Termin.", False, "de", Rnd()) == "Ja, um 9 Uhr."
    answer(ai, monkeypatch, "add | um 11 Uhr | Zahnarzt")
    assert ai.do_calendar("Kannst du mir bitte um elf Uhr einen Termin eintragen, Zahnarzt?", False, "de",
                          Rnd()).endswith("um 11 Uhr eingetragen.")
    for text in ("habe ich am zweiten Januar einen Termin.", "Ich rede vom zweiten Januar.",
                 "Was ist am Montag, 2. Januar?"):
        assert follow(ai, text)[0] is None, text  # a new request, of the calendar
    said = follow(ai, "Und am 2. Januar?")[0]  # "und" and a day: that day's events at once
    assert said.startswith("Am ") and said.endswith(", 2. Januar hast du nichts vor.")  # not "2. januar"
    answer(ai, monkeypatch, "list | am zweiten Januar | -")
    said = ai.do_calendar("habe ich am zweiten Januar einen Termin.", False, "de", Rnd())
    assert said.startswith("Nein, am ") and "2. Januar" in said and ai.context().day == (day - datetime.timedelta(2), 1)


def test_the_same_day_asked_again_keeps_its_events(ai, jan4, monkeypatch):
    day, shown = jan4
    shown += [ev(ai, day, 10, "Zahnarzt"), ev(ai, day, 17, "Training")]
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    ai.do_calendar("Habe ich am 4. Januar einen Termin?", False, "de", Rnd())
    assert follow(ai, "Wo ist der Zahnarzt am 4. Januar?")[0] == "Bei Zahnarzt steht kein Ort."
    said = follow(ai, "Wann ist der zweite am vierten Januar?")[0]
    assert said == f"{ai.upper_first(ai.say_day(day, 'de', datetime.date.today()))} um 17 Uhr Training."
    assert said[3:].split()[0][0].isupper()  # "Am Montag", not "Am montag"


@pytest.mark.parametrize("text, n", [("am zweiten Januar", None), ("am dritten", None), ("Details zum zweiten", 1), ("January second", None),
                                     ("le deuxième mai", None), ("der zweite", 1), ("Lösch den dritten", 2),
                                     ("le deuxième", 1), ("der zweite am 4. Januar", 1), ("der letzte", 2)])
def test_an_ordinal_of_a_date_counts_no_event(ai, text, n):
    assert ai.ordinal(text, 3) == n


def test_a_time_two_events_share_names_both(ai, jan4, monkeypatch):
    day, shown = jan4
    shown += [ev(ai, day, 10, "Zahnarzt"), ev(ai, day, 10, "Paket")]
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    assert ai.do_calendar("Habe ich am 4. Januar was vor?", False, "de", Rnd()) == "Ja, um 10 Uhr und um 10 Uhr."
    assert follow(ai, "Was ist um 10 Uhr?")[0] == "Um 10 Uhr Paket und um 10 Uhr Zahnarzt."


def test_a_delete_said_anew_finds_the_event_by_its_time(ai, jan4, monkeypatch):
    day, shown = jan4
    shown += [ev(ai, day, 10, "Zahnarzt")]
    answer(ai, monkeypatch, "list | am 4. Januar | -")
    ai.do_calendar("Habe ich am 4. Januar einen Termin?", False, "de", Rnd())
    answer(ai, monkeypatch, "delete | um 10 Uhr | Termin")  # the model's title is only the word for an event
    q = ai.do_calendar("Lösch bitte den Termin um 10 Uhr", False, "de", Rnd())
    assert q.question.startswith("Zahnarzt ") and q.question.endswith("um 10 Uhr löschen?")


@pytest.mark.parametrize("lang, f, none, some", [
    ("de", True, "Nein, {d} haben Sie keine Termine.", "Ja, um 10 Uhr und ganztägig."),
    ("en", False, "No, nothing {d}.", "Yes, at 10 am and all day."),
    ("fr", False, "Non, rien {d}.", "Oui, à 10 h et toute la journée."),
    ("es", False, "No, {d} no tienes nada.", "Sí, a las 10:00 y todo el día."),
    ("es", True, "No, {d} no tiene citas.", "Sí, a las 10:00 y todo el día."),
])
def test_yes_or_no_in_the_language(ai, jan4, lang, f, none, some):
    day, shown = jan4
    d = ai.say_day(day, lang, datetime.date.today())
    assert ai.calendar_list((day, 1), f, lang, Rnd(), yes_no=True) == none.format(d=d)
    shown += [ev(ai, day, 10, "Zahnarzt"), ev(ai, day, 11, "Urlaub", allday=True)]
    assert ai.calendar_list((day, 1), f, lang, Rnd(), yes_no=True) == some


def test_yes_or_no_for_more_days_and_many_events(ai, jan4):
    day, shown = jan4
    span = ai.say_span((day, 7), "de", datetime.date.today())  # "von Montag, 4. Januar bis Sonntag, 10. Januar"
    assert ai.calendar_list((day, 7), False, "de", Rnd(), yes_no=True) == f"Nein, {span} hast du nichts vor."
    shown += [ev(ai, day, h, f"T{h}") for h in range(8, 14)]
    first3 = ai.say_dated(shown[:3], "de", datetime.date.today())
    assert ai.calendar_list((day, 7), False, "de", Rnd(), yes_no=True) == \
        f"Ja, {span} hast du 6 Termine: {first3}, und 3 weitere."
    assert ai.context().said == 3
    assert ai.calendar_list((day, 1), False, "en", Rnd(), yes_no=True) == \
        "Yes, at 8 am, at 9 am, at 10 am and at 11 am, and 2 more."


@pytest.mark.parametrize("text, yes_no", [
    ("habe ich am 4. Januar einen Termin.", True), ("Hast du morgen was für mich?", True),
    ("ob ich dort einen Termin habe.", True), ("Do I have anything tomorrow", True), ("Any meetings today?", True),
    ("Est-ce que j'ai un rendez-vous demain ?", True), ("¿Tengo citas mañana?", True), ("¿Hay algo hoy?", True),
    ("Was steht morgen an?", False), ("Wann ist mein nächster Termin?", False), ("Trag morgen Zahnarzt ein", False),
    ("Welche Termine habe ich morgen?", False),
])
def test_what_is_a_yes_or_no_question(ai, text, yes_no):
    assert bool(ai.YES_NO.search(text)) is yes_no


def test_an_add_that_is_a_question_is_listed(ai, jan4, monkeypatch):
    answer(ai, monkeypatch, "add | morgen | -")
    rnd = Rnd()
    assert ai.do_calendar("Hab ich morgen einen Termin", False, "de", rnd) == "Nein, morgen hast du nichts vor."
    assert rnd.raw2 == "list"
    answer(ai, monkeypatch, "add | morgen um 9 | Zahnarzt")  # an add said as a question stays one
    assert ai.do_calendar("Kannst du morgen um 9 Zahnarzt eintragen?", False, "de", Rnd()) == \
        "Zahnarzt morgen um 9 Uhr eingetragen."


def test_a_draft_answered_with_the_question_lists_its_day(ai, jan4, monkeypatch):
    day, shown = jan4
    shown += [ev(ai, day, 10, "Zahnarzt")]
    answer(ai, monkeypatch, "add | am 4. Januar | -")  # measured: the question taken for a new event
    assert ai.do_calendar("Trag am 4. Januar was ein", False, "de", Rnd()) == "Was soll ich eintragen?"
    reply, rnd = follow(ai, "ob ich dort einen Termin habe.")  # measured: was taken for the title
    assert reply == "Ja, um 10 Uhr." and ai.context().kind == "events" and rnd.listen == ai.FOLLOW_LISTEN
    answer(ai, monkeypatch, "add | - | -")
    assert ai.do_calendar("Trag was ein", False, "de", Rnd()) == "Was soll ich eintragen?"
    assert follow(ai, "Habe ich übermorgen einen Termin?")[0] == "Nein, übermorgen hast du nichts vor."
    ai.forget()  # else the day just asked about is the new event's
    answer(ai, monkeypatch, "add | - | -")
    ai.do_calendar("Trag was ein", False, "de", Rnd())
    assert follow(ai, "Habe ich einen Termin?")[0] is None  # no day to look at: a new request


@pytest.mark.parametrize("raw, said", [("add | morgen | Zahnarzt", "Um wie viel Uhr? Oder ganztägig?"),
                                       ("add | morgen um 15 Uhr | -", "Was soll ich eintragen?"),
                                       ("add | um 15 Uhr | Zahnarzt", "An welchem Tag?")])
def test_an_event_asks_for_what_is_missing(ai, calendar, monkeypatch, raw, said):
    ai.forget()
    answer(ai, monkeypatch, raw)
    rnd = Rnd()
    assert ai.do_calendar("Trag was ein", False, "de", rnd) == said
    assert rnd.listen == ai.FOLLOW_ASK and ai.context().kind == "draft"
    ai.forget()


def test_an_event_without_a_local_calendar_fails_loudly(ai, calendar, monkeypatch):
    monkeypatch.setattr(ai, "REG", types.SimpleNamespace(ref_source=lambda uid: None))
    answer(ai, monkeypatch, "add | morgen um 15 Uhr | Zahnarzt")
    with pytest.raises(RuntimeError):
        ai.do_calendar("…", False, "de", Rnd())


def test_next_appointment_said_as_a_list(ai, monkeypatch):
    monkeypatch.setattr(ai, "events", lambda s, e: [])
    answer(ai, monkeypatch, "list | - | -")
    rnd = Rnd()
    assert ai.do_calendar("Wann ist mein nächster Termin?", False, "en", rnd) == "Nothing in the next 30 days."
    assert rnd.raw2 == "next"


def test_a_plain_list_goes_to_the_day(ai, monkeypatch):
    days = []
    monkeypatch.setattr(ai, "calendar_list", lambda day, f, lang, rnd, count, yes_no, **kw: days.append((day, count)) or "Nichts.")
    answer(ai, monkeypatch, "list | - | -")
    assert ai.do_calendar("Was steht an?", False, "de", Rnd()) == "Nichts."
    assert ai.do_calendar("Wie viele Termine habe ich?", False, "de", Rnd()) == "Nichts."
    assert days == [((datetime.date.today(), 1), False), ((datetime.date.today(), 1), True)]


# --- the round: dispatch, failures, the yes/no ----------------------------------------------------------------------
@pytest.fixture
def dialog(ai, phone, monkeypatch):
    said, entries = [], []
    monkeypatch.setattr(ai, "speak", lambda text, lang, then=None: said.append((text, then)))
    monkeypatch.setattr(ai, "prefs", lambda: dict(ai.PREFS))
    monkeypatch.setattr(ai, "rules", lambda text, model: model)
    monkeypatch.setattr(ai, "duck", lambda: None)
    monkeypatch.setattr(ai, "default_source", lambda: "hal_input")
    monkeypatch.setattr(ai, "log", entries.append)

    def ask(text, stage1, stage2="other", **actions):
        monkeypatch.setattr(ai, "llm", lambda system, *a, **k: stage1 if system == ai.S1 else stage2)
        for name, fn in actions.items():
            monkeypatch.setattr(ai, name, fn)
        r = ai.Round.__new__(ai.Round)
        r.t, r.kind, r.kw, r.listening = {"press": 0.0}, "command", {}, True
        r.raw2, r.silent, r.listen, r.sub, r.timeout = None, False, 0, [], 0
        ai.CURRENT = r
        r.handle(text)
        return r
    ai.CURRENT = None
    return types.SimpleNamespace(ask=ask, said=said, entries=entries)


@pytest.mark.parametrize("intent, action", [
    ("timer", "do_timer"), ("alarm", "do_alarm"), ("weather", "do_weather"), ("translate", "do_translate"),
    ("files", "do_files"), ("setting", "do_setting"), ("contact", "do_contact"),
])
def test_each_intent_reaches_its_action(ai, dialog, intent, action):
    got = []
    dialog.ask("Mach das bitte jetzt", f"{intent} 5 casual de", **{action: lambda *a: got.append(a) or "Erledigt."})
    ((text, *rest),) = got
    assert text == "Mach das bitte jetzt" and rest[-2:] == ["de", rest[-1]]
    if intent == "timer":
        assert rest[0] == 5  # the minutes heard by the first stage
    assert dialog.said[-1][0] == "Erledigt." and dialog.entries[-1]["intent"] == intent


def test_a_question_about_a_setting_is_not_asked_of_the_model(ai, dialog, phone):
    phone.system.props[(NM, "WirelessEnabled")] = v("b", False)
    dialog.ask("Ist das WLAN an?", "question - casual de")
    assert dialog.said[-1][0] == "Nein, WLAN ist aus."


def test_a_failing_action_is_said_and_its_error_kept_short_when_personal(ai, dialog):
    def broken(*a):
        raise KeyError("Anna Beispiel")
    r = dialog.ask("Wie ist die Nummer von Anna?", "contact - casual de", do_contact=broken)
    assert dialog.said[-1][0] == "Das hat nicht geklappt." and r.error == "KeyError: 'Anna Beispiel'"
    assert dialog.entries[-1]["error"] == "KeyError" and "text" not in dialog.entries[-1]
    dialog.ask("Wie spät ist es?", "time - casual de", reply_basic=lambda *a: 1 / 0)
    assert dialog.entries[-1]["error"] == "ZeroDivisionError: division by zero"


def test_a_question_waits_for_yes_with_the_button_feedback(ai, dialog, phone, monkeypatch):
    phone.system.props[(NM, "WirelessEnabled")] = v("b", True)
    dialog.ask("WLAN aus", "setting - casual de", "wifi off")
    (question, listen), = dialog.said
    assert question == "WLAN echt aus?" and dialog.entries[-1]["asks"]
    assert phone.system.made("Set") == []  # nothing before the yes
    rounds = []
    monkeypatch.setattr(ai, "Round", lambda *a: rounds.append(a))
    listen()  # spoken: the microphone opens for the yes
    assert phone.session.made("TriggerFeedback")[-1][1] == "button-pressed"
    (args,) = rounds
    assert args[0] == "confirm" and args[1].question == "WLAN echt aus?" and args[2:] == ("de", "casual")


def test_a_dry_run_answers_no_and_prints(ai, dialog, monkeypatch, capsys):
    monkeypatch.setattr(ai, "DRY", True)
    ended = []
    monkeypatch.setattr(ai, "end_round", lambda: ended.append(1))
    r = dialog.ask("Wie spät ist es?", "time - casual de")
    r.reply("WLAN aus", "setting", "setting", False, "de", ai.Confirm("WLAN echt aus?", lambda: None))
    r.reply("Ruf Anna an", "call", "call", False, "de", ai.Confirm("Anna anrufen?", lambda: None))
    out = capsys.readouterr().out
    assert re.search(r"^  -> \[spoken\] \S", out, re.M)
    assert "  -> WLAN echt aus? (dry: answered no)" in out and "  -> [question] (dry: answered no)" in out
    assert len(ended) >= 2


def test_a_confirmed_action_that_fails_is_said(ai, dialog, monkeypatch):
    monkeypatch.setattr(ai, "end_round", lambda: None)
    r = ai.Round.__new__(ai.Round)
    r.t, r.lang, r.style = {"press": 0.0}, "en", "formal"
    r.confirm = ai.Confirm("Turn Wi-Fi off?", lambda: 1 / 0)
    r.finish_confirm("Yes")
    assert dialog.said[-1][0] == "That didn't work." and {"error": "ZeroDivisionError"} in dialog.entries


def test_stopping_survives_a_dictation_that_is_gone(ai, phone):
    phone.session.methods["Stop"] = GLib.Error("plinius-dictate gone")
    r = ai.Round.__new__(ai.Round)
    r.sub, r.timeout, r.listening = [], 0, True
    r.stop()
    assert r.listening is False and phone.session.made("Stop") == [None]


def test_an_empty_text_is_no_request(ai, phone, monkeypatch):
    r = ai.Round.__new__(ai.Round)
    r.t, r.kind = {"press": 0.0}, "command"
    monkeypatch.setattr(r, "stop", lambda: pytest.fail("nothing was said"), raising=False)
    ai.OWNERS["org.plinius.Dictate1"] = ":1.9"  # plinius-dictate's unique name
    assert r.on_signal(None, ":1.9", None, None, "Text", GLib.Variant("(s)", ("  ",)), None) is None
    assert "text" not in r.t


# --- the program: its start and its dry run ------------------------------------------------------------------------
class StartBus(Bus):
    """The session bus of a start: signal subscriptions and the exported object are kept too."""

    def __init__(self):
        super().__init__()
        self.subscribed, self.registered = [], []

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, callback, data):
        self.subscribed.append((iface, member, path))
        return len(self.subscribed)

    def register_object(self, path, iface, *callbacks):
        self.registered.append((path, iface.name))
        return 1

    def emit_signal(self, *a):
        pass


class Model:
    """The language model's HTTP server: every chat answer is the stage given."""
    answer = "time - casual de"
    asked = []

    def __init__(self, host, port=None, timeout=None):
        assert (host, port) == ("localhost", None)  # through the Unix socket (llm_connection)

    def request(self, method, path, body=None, headers=None):
        Model.asked.append((method, path))

    def getresponse(self):
        r = io.BytesIO(json.dumps({"choices": [{"message": {"content": Model.answer}}]}).encode())
        r.status = 200
        return r

    def close(self):
        pass


@pytest.fixture
def start(monkeypatch, tmp_path):
    """Runs the program as python3 would, on a bus of its own: nothing reaches the PC's session, its audio or a
    model. Returns run(*argv) -> (exit code, session bus, what was printed as lines)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    monkeypatch.setattr(http.client, "HTTPConnection", Model)
    Model.asked = []
    slept, owned = [], []
    monkeypatch.setattr(time, "sleep", slept.append)

    def run(*argv, glib=None, capsys):
        bus = StartBus()
        gio = Proxy(Gio, bus_get_sync=lambda *a: bus,
                    SettingsSchemaSource=types.SimpleNamespace(get_default=lambda: None),
                    bus_own_name_on_connection=lambda conn, name, *a: owned.append(name))
        extra = {"GLib": glib} if glib is not None else {}
        code = run_as_main(SCRIPT, argv, Gio=gio, **{n: namespace(n) for n in EVOLUTION}, **extra)
        return code, bus, capsys.readouterr().out.splitlines()
    run.slept, run.owned = slept, owned
    return run


def test_a_dry_run_from_the_command_line(start, capsys):
    code, bus, out = start("--dry", "Wie spät ist es?", glib=None, capsys=capsys)
    assert code == 0 and Model.asked == [("POST", "/v1/chat/completions")]
    spoken = [line for line in out if line.startswith("  -> ")]
    (entry,) = [json.loads(line) for line in out if line.startswith('{"intent"')]
    assert len(spoken) == 1 and re.fullmatch(r"  -> \[spoken\] .+", spoken[0])
    assert entry["intent"] == "time" and spoken[0].endswith(entry["reply"])
    assert bus.calls == []  # nothing called on the bus, not even the screensaver


def test_the_start_warms_up_and_waits_on_the_bus(start, monkeypatch, capsys, tmp_path):
    threads = []
    monkeypatch.setattr(threading, "Thread", lambda target, daemon: types.SimpleNamespace(
        start=lambda: threads.append((target.__name__, daemon))))
    glib = FakeGLib(MainLoop=lambda: types.SimpleNamespace(run=lambda: None))
    code, bus, out = start(glib=glib, capsys=capsys)
    assert code is None
    assert ("org.plinius.HandsFree1", "VoiceRecognition", "/org/plinius/HandsFree1") in bus.subscribed
    assert [c[0] for c in bus.calls] == ["Prepare", "Start", "Stop"] and start.slept == [1.5]
    assert bus.registered and start.owned and threads == [("warm_prompts", True)]
    (sid,) = glib.of_kind("seconds")
    assert glib.sources[sid][2].__name__ == "watch_messages"
    # The start goes into the log file, not to stdout (the journal)
    entry = json.loads((tmp_path / "state/plinius-ai/assistant.log").read_text().splitlines()[-1])
    assert entry["started"] is True and entry["syslang"] == "de" and not any(line.startswith("{") for line in out)


def test_a_start_without_dictation_still_comes_up(start, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(threading, "Thread", lambda target, daemon: types.SimpleNamespace(start=lambda: None))
    real = StartBus.call_sync

    def no_dictation(self, name, *a):
        if name == "org.plinius.Dictate1":
            raise GLib.Error("plinius-dictate not running")
        return real(self, name, *a)
    monkeypatch.setattr(StartBus, "call_sync", no_dictation)
    code, bus, out = start(glib=FakeGLib(MainLoop=lambda: types.SimpleNamespace(run=lambda: None)), capsys=capsys)
    entry = json.loads((tmp_path / "state/plinius-ai/assistant.log").read_text().splitlines()[-1])
    assert "warm-up: plinius-dictate not running" in out and entry["started"] is True
    assert start.slept == []
