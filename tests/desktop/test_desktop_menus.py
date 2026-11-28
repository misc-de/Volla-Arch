# The bar's menus of plinius-desktop: the network and battery cards (nmcli/oFono/upower parsing),
# the app menu's categories and search, the settings menu's handlers, the sound card's volume,
# the Bluetooth card's devices, the notifications the daemon keeps. GTK is faked (see
# desktop_fakes), the menus' windows are never built.

import locale
import sys
import types

import pytest
from gi.repository import GLib

import desktop_fakes as fakes
from desk_fake_gtk3 import spawn_marked
from conftest import PKG, load_script

DESK = PKG / "plinius-desktop"


@pytest.fixture(scope="module")
def mods():
    with pytest.MonkeyPatch.context() as mp:
        mp.syspath_prepend(str(DESK))
        common = load_script(DESK / "desk_common.py", "desk_common")
        # desk-battery sets the process locale from the environment when it starts
        mp.setattr(locale, "setlocale", lambda *a: "C")
        battery = load_script(DESK / "desk-battery.py", "desk_battery_under_test")
        network = load_script(DESK / "desk-network.py", "desk_network_under_test")
        apps = fakes.load_gui(DESK / "desk-apps.py", "desk_apps_under_test")
        settings = fakes.load_gui(DESK / "desk-settings.py", "desk_settings_under_test")
        sound = load_script(DESK / "desk-sound.py", "desk_sound_under_test")
        bluetooth = load_script(DESK / "desk-bluetooth.py", "desk_bluetooth_under_test")
        notes = load_script(DESK / "desk-notifications.py", "desk_notifications_under_test")
    return types.SimpleNamespace(common=common, battery=battery, network=network, apps=apps,
                                 settings=settings, sound=sound, bluetooth=bluetooth, notes=notes)


# ----- desk-network.py -----

@pytest.mark.parametrize("line, fields", [
    ("*:Home:72", ["*", "Home", "72"]),
    (r"*:My\:Net:5", ["*", "My:Net", "5"]),
    (r"a\\b:c", ["a\\b", "c"]),
    (":::", ["", "", "", ""]),
    ("", [""]),
])
def test_nmcli_split(mods, line, fields):
    assert mods.network.split(line) == fields


def nmcli_answers(answers):
    def nmcli(*args):
        return answers[args[1]] if args[0] == "-f" else pytest.fail(args)
    return nmcli


def test_network_details_none_when_not_connected(mods, monkeypatch):
    monkeypatch.setattr(mods.network, "nmcli", nmcli_answers(
        {"IN-USE,SSID,SIGNAL,FREQ,SECURITY,RATE": [" :Other:40:2412 MHz:WPA2:130 Mbit/s"]}))
    assert mods.network.details() is None


CONNECTED = {
    "IN-USE,SSID,SIGNAL,FREQ,SECURITY,RATE": [
        " :Neighbour:40:2437 MHz:WPA2:130 Mbit/s",
        r"*:Home\:5G:78:5180 MHz:WPA2 WPA3:866 Mbit/s"],
    "DEVICE,TYPE,STATE": ["ap0:wifi:connected (externally)", "wlan0:wifi:connected",
                          "ccmni0:gsm:connected"],
    "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS": ["IP4.ADDRESS[1]:192.0.2.20/24",
                                        "IP4.GATEWAY:192.0.2.1",
                                        "IP4.DNS[1]:192.0.2.1", "IP4.DNS[2]:9.9.9.9"],
}


def test_network_details_of_the_connection(mods, monkeypatch):
    monkeypatch.setattr(mods.network, "nmcli", nmcli_answers(CONNECTED))
    assert mods.network.details() == [
        ("Network", "Home:5G"), ("Signal", "78 %"), ("Band", "5 GHz (5180 MHz)"),
        ("Security", "WPA2 WPA3"), ("Rate", "866 Mbit/s"),
        ("IP address", "192.0.2.20/24"), ("Gateway", "192.0.2.1"),
        ("DNS", "192.0.2.1, 9.9.9.9")]


def test_nmcli_runs_terse(mods, fake_bin, monkeypatch):
    fake_bin.stub("nmcli", r"printf 'a:b\n\nc:d\n'")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    assert mods.network.nmcli("-f", "DEVICE", "dev") == ["a:b", "c:d"]
    assert fake_bin.calls("nmcli") == [["-t", "-f", "DEVICE", "dev"]]


# ----- desk-battery.py -----

UPOWER_I = """\
  native-path:          battery
  power supply:         yes
  updated:              Sa 14 Nov 2026 10:00:00 CET (5 seconds ago)
  battery
    present:             yes
    state:               discharging
    energy-rate:         4,417 W
    voltage:             3,953 V
    charge-cycles:       312
    time to empty:       2,4 hours
    percentage:          57%
    capacity:            92,5%
    technology:          lithium-polymer
    temperature:         31,6 degrees C
  History (charge):
    1700000000	57,000	discharging
"""


def upower_stub(fake_bin, monkeypatch, info, devices="/org/freedesktop/UPower/devices/battery_battery"):
    fake_bin.stub("upower", f"""[ "$1" = -e ] && {{ echo /org/freedesktop/UPower/devices/DisplayDevice; echo {devices}; exit 0; }}
cat <<'EOF'
{info}EOF""")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])


@pytest.fixture
def numeric_locale():
    """Sets LC_NUMERIC for one test and puts it back: other tests in this process may have
    loaded programs that set the locale from the environment."""
    real = sys.modules["locale"]
    old = real.setlocale(real.LC_NUMERIC)

    def use(name):
        try:
            real.setlocale(real.LC_NUMERIC, name)
        except real.Error:
            pytest.skip(f"no {name} locale on this host")
    yield use
    real.setlocale(real.LC_NUMERIC, old)


def test_battery_details(numeric_locale, mods, fake_bin, monkeypatch):
    upower_stub(fake_bin, monkeypatch, UPOWER_I)
    numeric_locale("C")
    assert mods.battery.details() == [
        ("Level", "57 %"), ("State", "On battery"), ("Time left", "2,4 hours"),
        ("Power", "4.42 W"), ("Voltage", "3.95 V"), ("Temperature", "32 °C"),
        ("Health", "92 %"), ("Charge cycles", "312"), ("Technology", "Lithium Polymer")]


def test_battery_details_leave_out_what_upower_lacks(mods, fake_bin, monkeypatch):
    upower_stub(fake_bin, monkeypatch, "  state:  pending-charge\n  percentage:  80%\n"
                "  time to full:  1,0 hours\n  energy-rate:  n/a\n")
    assert mods.battery.details() == [("Level", "80 %"), ("State", "Plugged in, not charging"),
                                      ("Full in", "1,0 hours")]


def test_battery_details_unknown_state_is_shown_as_is(mods, fake_bin, monkeypatch):
    upower_stub(fake_bin, monkeypatch, "  state:  weird\n")
    assert mods.battery.details() == [("State", "weird")]


def test_no_battery(mods, fake_bin, monkeypatch):
    upower_stub(fake_bin, monkeypatch, "", devices="/org/freedesktop/UPower/devices/line_power_ac")
    assert mods.battery.details() == "No battery"


def test_battery_numbers_in_the_phones_language(numeric_locale, mods, fake_bin, monkeypatch):
    upower_stub(fake_bin, monkeypatch, UPOWER_I)
    numeric_locale("de_DE.UTF-8")
    rows = dict(mods.battery.details())
    assert rows["Power"] == "4,42 W" and rows["Voltage"] == "3,95 V"


# ----- desk-apps.py -----

class App:
    def __init__(self, app_id, name, categories="", show=True, description=None, keywords=()):
        self.app_id, self.name, self.categories, self.show = app_id, name, categories, show
        self.description, self.keywords = description, list(keywords)

    def get_id(self):
        return self.app_id

    def get_display_name(self):
        return self.name

    def get_name(self):
        return self.name

    def should_show(self):
        return self.show

    def get_categories(self):
        return self.categories

    def get_description(self):
        return self.description

    def get_keywords(self):
        return self.keywords

    def __repr__(self):
        return self.app_id


APPS = [App("org.gnome.Calls.desktop", "Calls", "GTK;Telephony;"),
        App("firefox.desktop", "Firefox", "Network;WebBrowser;", keywords=["internet", "web"]),
        App("org.gnome.Settings.desktop", "Settings", "GNOME;Settings;"),
        App("emilia.desktop", "Émilia", "AudioVideo;Audio;"),
        App("ark.desktop", "ark", "Utility;Archiving;", description="Archive tool"),
        App("hidden.desktop", "Hidden", "Utility;", show=False)]


class FolderSettings:
    db = {}

    def __init__(self, values):
        self.values = values

    @classmethod
    def new(cls, schema):
        return cls(cls.db[schema])

    @classmethod
    def new_with_path(cls, schema, path):
        assert schema == "org.gnome.desktop.app-folders.folder"
        return cls(cls.db[path])

    def get_strv(self, key):
        return self.values.get(key, [])

    def get_string(self, key):
        return self.values.get(key, "")

    def get_boolean(self, key):
        return self.values.get(key, False)


@pytest.fixture
def fake_apps(mods, monkeypatch):
    FolderSettings.db = {
        "mobi.phosh.shell": {"favorites": ["firefox.desktop", "gone.desktop",
                                           "org.gnome.Calls.desktop"]},
        "org.gnome.desktop.app-folders": {"folder-children": ["Tools", "Media"]},
        "/org/gnome/desktop/app-folders/folders/Tools/": {
            "name": "Tools", "apps": ["org.gnome.Settings.desktop", "hidden.desktop"],
            "categories": ["Utility"]},
        "/org/gnome/desktop/app-folders/folders/Media/": {
            "name": "Media", "categories": ["Audio", "Video"]},
    }
    gio = fakes.Proxy(mods.apps.Gio, AppInfo=types.SimpleNamespace(get_all=lambda: APPS),
                      Settings=FolderSettings)
    monkeypatch.setattr(mods.apps, "Gio", gio)
    monkeypatch.setattr(mods.apps, "phosh_schema", lambda: "mobi.phosh.shell")
    return mods.apps


def ids(apps):
    return [a.get_id() for a in apps]


def test_categories_favorites_folders_and_the_rest(fake_apps):
    categories, all_apps = fake_apps.load_categories()
    names = [(name, icon) for name, icon, _ in categories]
    assert names == [("Favorites", "starred-symbolic"), ("Tools", "folder-symbolic"),
                     ("Media", "folder-symbolic"), ("Other", "view-app-grid-symbolic")]
    # Favorites keep Phosh's order and skip apps that are gone or hidden
    assert ids(categories[0][2]) == ["firefox.desktop", "org.gnome.Calls.desktop"]
    # A folder takes its listed apps and those of its categories, sorted by name
    assert ids(categories[1][2]) == ["ark.desktop", "org.gnome.Settings.desktop"]
    assert ids(categories[2][2]) == ["emilia.desktop"]
    # "Other": in no folder (favorites are no folder)
    assert ids(categories[3][2]) == ["org.gnome.Calls.desktop", "firefox.desktop"]
    # All apps sorted by name, ignoring case (collation of accents depends on the locale)
    assert [i for i in ids(all_apps) if i != "emilia.desktop"] == [
        "ark.desktop", "org.gnome.Calls.desktop", "firefox.desktop", "org.gnome.Settings.desktop"]


def test_folder_name_from_a_directory_file(mods, tmp_path, monkeypatch):
    d = tmp_path / "share" / "desktop-directories"
    d.mkdir(parents=True)
    (d / "X-GNOME-Utilities.directory").write_text(
        "[Desktop Entry]\nName=Utilities\nType=Directory\n")
    monkeypatch.setattr(mods.apps, "GLib", fakes.Proxy(
        GLib, get_system_data_dirs=lambda: [str(tmp_path / "nothing"), str(tmp_path / "share")]))
    assert mods.apps.folder_name("X-GNOME-Utilities.directory", True) == "Utilities"
    # Without translate the stored name is shown as it is
    assert mods.apps.folder_name("X-GNOME-Utilities.directory", False) == \
        "X-GNOME-Utilities.directory"
    assert mods.apps.folder_name("Missing.directory", True) == "Missing.directory"


class Entry:
    def __init__(self, text):
        self.text = text

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text


class Row:
    def __init__(self, index):
        self.index = index

    def get_index(self):
        return self.index


def menu(fake_apps, text="", selected=0):
    categories, all_apps = fake_apps.load_categories()
    shown = []
    return types.SimpleNamespace(
        categories=categories, all_apps=all_apps, search=Entry(text),
        category_list=types.SimpleNamespace(get_selected_row=lambda: Row(selected)
                                            if selected is not None else None),
        show_apps=lambda apps: shown.append(ids(apps)), shown=shown)


@pytest.mark.parametrize("text, found", [
    ("fire", ["firefox.desktop"]),
    ("WEB", ["firefox.desktop"]),               # keywords, any case
    ("archive", ["ark.desktop"]),               # description
    ("gnome.calls", ["org.gnome.Calls.desktop"]),  # the id
    ("émil", ["emilia.desktop"]),
    ("nothing like it", []),
])
def test_search_looks_through_all_apps(fake_apps, text, found):
    m = menu(fake_apps, text)
    fake_apps.Menu.on_search(m, m.search)
    assert m.shown == [found]


@pytest.mark.parametrize("selected, shown", [(2, ["emilia.desktop"]),
                                             (None, ["firefox.desktop", "org.gnome.Calls.desktop"])])
def test_empty_search_shows_the_category_again(fake_apps, selected, shown):
    m = menu(fake_apps, "  ", selected)
    fake_apps.Menu.on_search(m, m.search)
    assert m.shown == [shown]


def test_picking_a_category_clears_the_search(fake_apps):
    m = menu(fake_apps, "fire")
    fake_apps.Menu.on_category(m, None, Row(1))
    assert m.search.text == "" and m.shown == [["ark.desktop", "org.gnome.Settings.desktop"]]
    fake_apps.Menu.on_category(m, None, None)
    assert len(m.shown) == 1


@pytest.fixture
def own_process():
    procs = []

    def spawn(marker):
        p = spawn_marked(marker)
        procs.append(p)
        return p
    yield spawn
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()


@pytest.mark.parametrize("module, marker", [("apps", "desk-apps.py"),
                                            ("settings", "desk-settings.py")])
def test_toggle_running_closes_the_open_menu(mods, tmp_path, monkeypatch, own_process, module,
                                             marker):
    mod = getattr(mods, module)
    pidfile = tmp_path / "menu.pid"
    monkeypatch.setattr(mod, "PIDFILE", str(pidfile))
    assert mod.toggle_running() is False
    other = own_process("unrelated")
    pidfile.write_text(str(other.pid))
    assert mod.toggle_running() is False and other.poll() is None
    open_menu = own_process(marker)
    pidfile.write_text(str(open_menu.pid))
    assert mod.toggle_running() is True
    assert open_menu.wait(timeout=10) == -15


# ----- desk-settings.py -----

class Toggle:
    def __init__(self, active):
        self.active = active
        self.sets = []

    def get_active(self):
        return self.active

    def set_active(self, active):
        self.active = active
        self.sets.append(active)


@pytest.fixture
def settings_menu(mods, monkeypatch):
    common = mods.settings.common
    saved, sounds, sizes = [], [], []
    monkeypatch.setattr(common, "save", lambda values: saved.append(dict(values)))
    monkeypatch.setattr(common, "set_resolution", sizes.append)
    m = types.SimpleNamespace(settings={"resolution": "1920x1080", "scale": "1.5",
                                        "sound": "phone", "keyboard": "us"},
                              saved=saved, sounds=sounds, sizes=sizes)
    m.store = lambda key, value: mods.settings.Menu.store(m, key, value)
    return m


def test_resolution_is_stored_and_applied(mods, settings_menu):
    m = settings_menu
    combo = types.SimpleNamespace(get_active_id=lambda: "2560x1600")
    mods.settings.Menu.on_resolution(m, combo)
    assert m.sizes == ["2560x1600"] and m.saved[-1]["resolution"] == "2560x1600"
    mods.settings.Menu.on_scale(m, types.SimpleNamespace(get_active_id=lambda: "1.75"))
    assert m.saved[-1] == {"resolution": "2560x1600", "scale": "1.75", "sound": "phone",
                           "keyboard": "us"}


def test_resolutions_and_scales_are_well_formed(mods):
    common = mods.common
    for key, _label in common.RESOLUTIONS:
        w, h = key.split("x")
        assert int(w) > int(h) > 0
    assert all(float(k) >= 1 for k, _ in common.SCALES)
    assert common.DEFAULTS["resolution"] in dict(common.RESOLUTIONS)
    assert common.DEFAULTS["scale"] in dict(common.SCALES)
    assert len({k for k, _ in common.LAYOUTS}) == len(common.LAYOUTS)


def test_the_settings_menu_has_no_sound_any_more():
    # Sound has an icon of its own on the bar
    text = (DESK / "desk-settings.py").read_text()
    assert "on_sound" not in text and "set_sound" not in text


# ----- desk-network.py: the mobile network -----

MODEM = {"Online": True, "Interfaces": ["org.ofono.NetworkRegistration", "org.ofono.NetworkMonitor",
                                        "org.ofono.ConnectionManager"]}


def ofono_answers(modems, reg=None, cell=None, data=None):
    def ofono(path, interface, method):
        if method == "GetModems":
            return modems
        return {"org.ofono.NetworkRegistration": reg, "org.ofono.NetworkMonitor": cell,
                "org.ofono.ConnectionManager": data}[interface].get(path, {})
    return ofono


def test_mobile_network_of_one_sim(mods, monkeypatch):
    monkeypatch.setattr(mods.network, "ofono", ofono_answers(
        [("/ril_0", MODEM), ("/ril_1", {"Online": False})],
        reg={"/ril_0": {"Status": "registered", "Name": "Operator X", "Technology": "lte",
                        "Strength": 62}},
        cell={"/ril_0": {"ReferenceSignalReceivedPower": 45,
                         "ReferenceSignalReceivedQuality": 44}},
        data={"/ril_0": {"Attached": True, "Powered": True}}))
    # RSRQ 44 lies outside 3GPP's range: left out rather than shown wrong
    assert mods.network.mobile() == [
        ("Mobile network", None), ("Operator", "Operator X"), ("Network", "4G (LTE)"),
        ("Signal", "62 %"), ("RSRP", "-95 dBm"), ("Registration", "Home network"),
        ("Mobile data", "Connected")]


def test_mobile_network_of_two_sims(mods, monkeypatch):
    monkeypatch.setattr(mods.network, "ofono", ofono_answers(
        [("/ril_0", MODEM), ("/ril_1", {"Online": True,
                                         "Interfaces": ["org.ofono.NetworkRegistration"]})],
        reg={"/ril_0": {"Status": "roaming", "Technology": "umts"},
             "/ril_1": {"Status": "busy", "Technology": "x"}},
        cell={}, data={"/ril_0": {"Attached": False, "Powered": True},
                       "/ril_1": {"Powered": False}}))
    assert mods.network.mobile() == [
        ("SIM 1", None), ("Network", "3G (UMTS)"), ("Registration", "Roaming"),
        ("Mobile data", "Not connected"),
        ("SIM 2", None), ("Network", "X"), ("Registration", "busy"), ("Mobile data", "Off")]


def test_no_mobile_network_without_ofono(mods, monkeypatch):
    monkeypatch.setattr(mods.network, "ofono", lambda *a: {})
    assert mods.network.mobile() == []


@pytest.mark.parametrize("value, power", [(0, "-140 dBm"), (97, "-43 dBm"), (98, None),
                                          (-1, None), (None, None)])
def test_rsrp_from_its_index(mods, value, power):
    assert mods.network.rsrp(value) == power


@pytest.mark.parametrize("value, quality", [(0, "-20 dB"), (34, "-3 dB"), (13, "-13.5 dB"),
                                            (35, None), (None, None)])
def test_rsrq_from_its_index(mods, value, quality):
    assert mods.network.rsrq(value) == quality


@pytest.mark.parametrize("wifi, mobile, expected", [
    (None, [], "Not connected"),
    ([("Network", "Home")], [], [("Network", "Home")]),
    ([("Network", "Home")], [("Mobile network", None), ("Signal", "5 %")],
     [("Wi-Fi", None), ("Network", "Home"), ("Mobile network", None), ("Signal", "5 %")]),
    (None, [("Mobile network", None)], [("Mobile network", None)]),
])
def test_network_card_content(mods, monkeypatch, wifi, mobile, expected):
    monkeypatch.setattr(mods.network, "details", lambda: wifi)
    monkeypatch.setattr(mods.network, "mobile", lambda: mobile)
    assert mods.network.content() == expected


def test_ofono_answers_and_errors(mods, monkeypatch):
    calls = []

    class Bus:
        def call_sync(self, *args):
            calls.append(args[:4])
            if args[3] == "Broken":
                raise GLib.Error("no oFono")
            return GLib.Variant("(a{sv})", ({"Strength": GLib.Variant("y", 7)},))
    gio = sys.modules["gi.repository"].Gio
    monkeypatch.setattr(gio, "bus_get_sync", lambda *a: Bus())
    assert mods.network.ofono("/ril_0", "org.ofono.NetworkRegistration", "GetProperties") == {
        "Strength": 7}
    assert mods.network.ofono("/ril_0", "org.ofono.X", "Broken") == {}
    assert calls[0] == ("org.ofono", "/ril_0", "org.ofono.NetworkRegistration", "GetProperties")


# ----- desk-sound.py -----

def pactl_answers(mods, monkeypatch, volume_out, mute_out):
    ran = []

    def run(cmd):
        ran.append(cmd)
        out = {"get-sink-volume": volume_out, "get-sink-mute": mute_out}.get(cmd[1], "")
        return types.SimpleNamespace(stdout=out, returncode=0)
    monkeypatch.setattr(mods.sound.common, "run", run)
    return ran


def test_volume_of_the_output_in_use(mods, monkeypatch):
    pactl_answers(mods, monkeypatch, "Volume: front-left: 1 /  42% / -1 dB,   front-right: 1 /  40%\n",
                  "Mute: yes\n")
    assert mods.sound.volume() == (42, True)
    pactl_answers(mods, monkeypatch, "", "Mute: no\n")
    assert mods.sound.volume() == (0, False)


def test_set_volume_and_mute_refresh_the_bar(mods, monkeypatch):
    ran = pactl_answers(mods, monkeypatch, "", "")
    mods.sound.set_volume(55.4)
    mods.sound.set_mute(True)
    mods.sound.set_mute(False)
    assert ran == [["pactl", "set-sink-volume", "@DEFAULT_SINK@", "55%"],
                   ["pkill", "-RTMIN+8", "-x", "waybar"],
                   ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"],
                   ["pkill", "-RTMIN+8", "-x", "waybar"],
                   ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
                   ["pkill", "-RTMIN+8", "-x", "waybar"]]


@pytest.mark.parametrize("percent, muted, icon", [
    (50, True, "muted"), (0, False, "muted"), (20, False, "low"), (50, False, "medium"),
    (90, False, "high")])
def test_sound_icon(mods, percent, muted, icon):
    assert mods.sound.icon_name(percent, muted) == f"audio-volume-{icon}-symbolic"


# ----- desk-bluetooth.py -----

def bt_objects():
    return {
        "/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": True}},
        "/org/bluez/hci0/dev_1": {"org.bluez.Device1": {"Paired": True, "Alias": "zebra phones",
                                                         "Icon": "audio-headphones"}},
        "/org/bluez/hci0/dev_2": {"org.bluez.Device1": {"Bonded": True, "Name": "Car",
                                                         "Connected": True},
                                  "org.bluez.Battery1": {"Percentage": 80}},
        "/org/bluez/hci0/dev_3": {"org.bluez.Device1": {"Paired": True,
                                                         "Address": "AA:BB:CC:DD:EE:FF"}},
        "/org/bluez/hci0/dev_4": {"org.bluez.Device1": {"Name": "Stranger"}},
    }


def test_known_devices_connected_first_then_by_name(mods):
    assert mods.bluetooth.known_devices(bt_objects()) == [
        ("/org/bluez/hci0/dev_2", "Car", "bluetooth-active-symbolic", True, 80),
        ("/org/bluez/hci0/dev_3", "AA:BB:CC:DD:EE:FF", "bluetooth-active-symbolic", False, None),
        ("/org/bluez/hci0/dev_1", "zebra phones", "audio-headphones-symbolic", False, None)]


def test_the_first_adapter(mods):
    assert mods.bluetooth.adapter(bt_objects()) == ("/org/bluez/hci0", {"Powered": True})
    assert mods.bluetooth.adapter({}) == (None, {})


@pytest.mark.parametrize("args, text", [
    ((True, 80), "Connected · battery 80 %"), ((True, None), "Connected"),
    ((False, None), "Not connected"), ((False, None, "Connecting…"), "Connecting…"),
    ((False, None, None, True), "Could not connect")])
def test_bluetooth_status_line(mods, args, text):
    assert mods.bluetooth.status(*args) == text


# ----- desk-notifications.py: what the daemon keeps -----

def test_store_keeps_newest_first_and_counts_the_unread(mods):
    changes = []
    store = mods.notes.Store(lambda: changes.append(1))
    store.add(1, "Chats", "", "Hi", "Text", {"desktop-entry": "org.example.Chats"}, now=10)
    store.add(2, "", "mail", "Mail", "", {"desktop-entry": "org.example.Mail"}, now=20)
    assert [i["id"] for i in store.newest_first()] == [2, 1]
    assert store.newest_first()[0]["app"] == "org.example.Mail"  # no name: its desktop entry
    assert store.unread() == 2 and len(changes) == 2
    store.mark_read(1)
    store.mark_read(1)
    store.mark_read(9)
    assert store.unread() == 1 and len(changes) == 3
    store.mark_all_read()
    store.mark_all_read()
    assert store.unread() == 0 and len(changes) == 4
    # A replacement comes to the top again, unread
    store.add(1, "Chats", "", "Hi again", "", {}, now=30)
    assert [i["id"] for i in store.newest_first()] == [1, 2] and store.unread() == 1
    store.remove(2)
    store.remove(2)
    assert list(store.items) == [1] and len(changes) == 6


def test_store_skips_transient_ones_and_forgets_the_oldest(mods, monkeypatch):
    store = mods.notes.Store(lambda: None)
    store.add(1, "App", "", "Gone soon", "", {"transient": True})
    assert store.items == {}
    monkeypatch.setattr(mods.notes, "KEEP", 3)
    for nid in range(1, 6):
        store.add(nid, "App", "", f"#{nid}", "", {}, now=nid)
    assert list(store.items) == [3, 4, 5]
    assert store.items[5]["time"] == 5 and store.items[5]["read"] is False


def test_watcher_pairs_each_notify_with_its_answer(mods):
    store = mods.notes.Store(lambda: None)
    watcher = mods.notes.Watcher(store)
    watcher.call(":1.5", 7, ("Chats", 0, "icon", "Hi", "Body", [], {"desktop-entry": "x"}, -1))
    watcher.answer(":1.6", 7, (41,))     # someone else's answer with the same serial
    watcher.answer(":1.5", 8, (42,))     # another call's answer
    assert store.items == {}
    watcher.answer(":1.5", 7, (43,))
    assert store.items[43]["summary"] == "Hi" and store.items[43]["entry"] == "x"
    watcher.answer(":1.5", 7, (43,))     # only once
    watcher.call(":1.5", 9, ("A", 0, "", "S", "", [], {}, -1))
    watcher.answer(":1.5", 9, ())        # an error has no id
    assert list(store.items) == [43]
    watcher.closed(43)
    assert store.items == {}


def test_watcher_forgets_calls_never_answered(mods):
    watcher = mods.notes.Watcher(mods.notes.Store(lambda: None))
    for serial in range(60):
        watcher.call(":1.5", serial, ("A", 0, "", "S", "", [], {}, -1))
    assert len(watcher.pending) == 50 and (":1.5", 59) in watcher.pending


def test_when_today_and_before(mods):
    import time
    now = time.mktime((2026, 11, 28, 19, 0, 0, 0, 0, -1))
    assert mods.notes.when(now - 3600, now) == "18:00"
    assert mods.notes.when(now - 86400, now).endswith("19:00")
    assert mods.notes.when(now - 86400, now) != "19:00"
    assert ":" in mods.notes.when(time.time())


def test_count_file_is_replaced_whole(mods, tmp_path):
    path = tmp_path / "screen" / "notifications-unread"
    mods.notes.write_count(4, str(path))
    assert path.read_text() == "4\n" and not (tmp_path / "screen" / "notifications-unread.new").exists()
