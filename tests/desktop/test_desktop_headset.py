# plinius-headset: the settings of Bluetooth headphones for the device page. Codec from pactl's
# cards, battery from BlueZ, the phone's equalizer (state file, PipeWire drop-in, live values
# through pw-cli), Soundcore's settings through openscq30 with its translations, and the D-Bus
# methods with their errors. Programs are stubs, BlueZ is a fake system bus, files live in
# tmp_path; nothing reaches PipeWire, BlueZ or headphones.

import json
import os
import re

import pytest
from gi.repository import GLib

from conftest import PKG, load_script

HEADSET = PKG / "plinius-headset" / "plinius-headset.py"
ADDR = "F4:9D:8A:7C:5C:66"
SINK = "0000110b-0000-1000-8000-00805f9b34fb"
SOUNDCORE = "0cf12d31-fac3-4553-bd80-d6832e7b3954"


@pytest.fixture
def hs(monkeypatch, fake_bin, tmp_path):
    m = load_script(HEADSET)
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(m, "_", lambda s: s)
    return m


def unpack(settings):
    """[{key: python value}] of an aa{sv} list built by the service."""
    return [GLib.Variant("a{sv}", s).unpack() for s in settings]


def by_id(settings):
    return {s["id"]: s for s in unpack(settings)}


def wait_until(cond, timeout=10):
    ctx = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + timeout * 1_000_000
    while not cond():
        if GLib.get_monotonic_time() > end:
            raise AssertionError("timed out")
        ctx.iteration(True)


# ----- translations of openscq30 -----

@pytest.mark.parametrize("env, expect", [
    ({"LANG": "de_DE.UTF-8"}, ["de-DE", "de", "en"]),
    ({"LANGUAGE": "pt_BR:fr", "LANG": "de_DE.UTF-8"}, ["pt-BR", "pt", "fr", "de-DE", "de", "en"]),
    ({"LC_ALL": "pt_PT.UTF-8"}, ["pt-PT", "pt", "pt-BR", "en"]),
    ({"LANG": "C.UTF-8"}, ["en"]),
    ({}, ["en"]),
])
def test_ui_languages(hs, monkeypatch, env, expect):
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert hs.ui_languages() == expect


def test_parse_ftl_keeps_plain_messages(hs):
    text = ("# comment\nsound-modes = Sound Modes\nbattery-level = Battery Level\n"
            "with-arg = { $count } items\n  .attr = skipped\nbroken line\n")
    assert hs.parse_ftl(text) == {"sound-modes": "Sound Modes", "battery-level": "Battery Level"}


def test_vendor_names_most_wanted_language_wins(hs, tmp_path):
    for lang, body in (("en", "ambient-sound-mode = Ambient Sound Mode\nnone = None\n"),
                       ("de", "ambient-sound-mode = Umgebungsgeräusch-Modus\n")):
        (tmp_path / lang).mkdir()
        (tmp_path / lang / "openscq30-lib.ftl").write_text(body)
    names = hs.VendorNames(root=str(tmp_path), languages=["de", "fr", "en"])
    assert names.name("ambientSoundMode") == "Umgebungsgeräusch-Modus"
    assert names.name("none") == "None"
    # Unknown: the id spelled out
    assert names.name("lowBatteryPrompt") == "Low battery prompt"


def write_ftl(root, lang, body):
    (root / lang).mkdir(parents=True, exist_ok=True)
    (root / lang / "openscq30-lib.ftl").write_text(body)


def test_vendor_names_ours_only_fill_the_gaps(hs, tmp_path):
    write_ftl(tmp_path / "i18n", "en", "volume-up = Volume Up\nnext-song = Next Song\n")
    write_ftl(tmp_path / "i18n", "de", "volume-up = Lautstärke erhöhen\n")
    (tmp_path / "extra").mkdir()
    (tmp_path / "extra" / "de.ftl").write_text("volume-up = Lauter\nnext-song = Nächstes Lied\n")
    names = hs.VendorNames(root=str(tmp_path / "i18n"), languages=["de", "en"],
                           extra=str(tmp_path / "extra"))
    assert names.name("volumeUp") == "Lautstärke erhöhen"  # openscq30's own wins
    assert names.name("nextSong") == "Nächstes Lied"


def test_vendor_names_of_settings_with_another_message(hs, tmp_path):
    write_ftl(tmp_path / "i18n", "en", "preset-profile = Preset Profile\ndb-limit = DB Limit\n")
    names = hs.VendorNames(root=str(tmp_path / "i18n"), languages=["en"],
                           extra=str(tmp_path / "none"))
    assert names.name("presetEqualizerProfile") == "Preset Profile"
    assert names.name("limitHighVolumeDbLimit") == "DB Limit"


def test_vendor_names_translate_options(hs, tmp_path):
    write_ftl(tmp_path / "i18n", "en", "noise-canceling = Noise Canceling\nrnb = RnB\n"
              "normal = Normal\nhip-hop = Hip Hop\n")
    write_ftl(tmp_path / "i18n", "de", "noise-canceling = Geräuschunterdrückung\nrnb = R&B\n"
              "normal = Normal\nhip-hop = Hip-Hop\n")
    names = hs.VendorNames(root=str(tmp_path / "i18n"), languages=["de", "en"],
                           extra=str(tmp_path / "none"))
    assert names.option("NoiseCanceling", "Noise Canceling") == "Geräuschunterdrückung"
    # Without a label of its own the id still finds its message
    assert names.option("NoiseCanceling", "NoiseCanceling") == "Geräuschunterdrückung"
    # rn-b is no message: the English label names it
    assert names.option("RnB", "RnB") == "R&B"
    assert names.option("HipHop", "Hip Hop") == "Hip-Hop"
    # A label that is none of the messages stays as openscq30 gave it
    assert names.option("English", "English") == "English"
    assert names.option("Japanese", "日本語") == "日本語"
    # Addresses of paired phones keep their names, even one called like a message
    assert names.option("56:7F:AB:C6:9E:58", "Normal") == "Normal"
    assert names.option("A7:9C:AA:46:1B:FE", "printer.local") == "printer.local"


@pytest.mark.parametrize("ident, expect", [
    ("1s", "1 second"), ("10s", "10 seconds"), ("1m", "1 minute"), ("60m", "60 minutes"),
    ("1h", "1 hour"), ("2h", "2 hours"),
])
def test_vendor_names_durations(hs, ident, expect):
    names = hs.VendorNames(root="/nonexistent", languages=["en"], extra="/nonexistent")
    assert names.option(ident, "\u2068" + ident + "\u2069") == expect


def test_vendor_settings_translates_option_labels(hs, tmp_path):
    write_ftl(tmp_path / "i18n", "en", "none = None\nvolume-up = Volume Up\n")
    write_ftl(tmp_path / "i18n", "de", "none = Nichts\nvolume-up = Lautstärke erhöhen\n")
    names = hs.VendorNames(root=str(tmp_path / "i18n"), languages=["de", "en"],
                           extra=str(tmp_path / "none"))
    listing = [{"categoryId": "buttons", "settings": [
        {"settingId": "leftSinglePress", "type": "optionalSelect",
         "setting": {"options": ["VolumeUp", "10s"], "localizedOptions": ["Volume Up", "10 seconds"]}}]}]
    s = unpack(hs.vendor_settings(listing, [], names))[0]
    assert s["options"] == ["", "VolumeUp", "10s"]
    assert s["option-labels"] == ["Nichts", "Lautstärke erhöhen", "10 seconds"]


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it", "nl", "pl", "pt", "ru"])
def test_shipped_openscq30_translations_are_plain_messages(hs, lang):
    path = PKG / "plinius-headset" / f"openscq30-{lang}.ftl"
    lines = [x for x in path.read_text(encoding="utf-8").splitlines()
             if x and not x.startswith("#")]
    messages = hs.parse_ftl(path.read_text(encoding="utf-8"))
    # Every line is one plain message, none of them twice
    assert len(messages) == len(lines) > 0
    assert all("{" not in v for v in messages.values())


# ----- running programs -----

def test_run_reports_failures(hs, fake_bin, capsys):
    fake_bin.stub("ok", "echo out")
    fake_bin.stub("bad", "echo oops >&2; exit 3")
    fake_bin.stub("slow", "sleep 5")
    assert hs.run(["ok"]) == "out\n"
    assert hs.run(["bad"]) is None
    assert hs.run(["missing-program"]) is None
    assert hs.run(["slow"], timeout=0.2) is None
    err = capsys.readouterr().err
    assert "exit 3: oops" in err


def test_run_async(hs, fake_bin):
    fake_bin.stub("ok", "echo out")
    fake_bin.stub("bad", "echo oops >&2; exit 1")
    fake_bin.stub("slow", "exec sleep 30")
    got = []
    for argv, timeout in ((["ok"], 5), (["bad"], 5), (["missing-program"], 5), (["slow"], 1)):
        hs.run_async(argv, timeout, lambda out, err: got.append((out, err)))
    wait_until(lambda: len(got) == 4)
    assert ("out\n", "") in got
    assert (None, "oops") in got
    assert sum(1 for out, _err in got if out is None) == 3


# ----- codec -----

CARD = {
    "name": "bluez_card.F4_9D_8A_7C_5C_66",
    "properties": {"api.bluez5.address": ADDR},
    "active_profile": "a2dp-sink",
    "profiles": {
        "off": {"description": "Off", "priority": 0, "available": True},
        "a2dp-sink-sbc": {"description": "High Fidelity Playback (A2DP Sink, codec SBC)",
                          "priority": 132, "available": True},
        "a2dp-sink": {"description": "High Fidelity Playback (A2DP Sink, codec AAC)",
                      "priority": 133, "available": True},
        "a2dp-sink-ldac": {"description": "High Fidelity Playback (A2DP Sink, codec LDAC)",
                           "priority": 131, "available": False},
        "a2dp-sink-odd": {"description": "No codec named", "priority": 1},
        "headset-head-unit": {"description": "Headset Head Unit (HSP/HFP, codec mSBC)",
                              "priority": 6, "available": True},
    },
}


def test_codec_setting_lists_available_a2dp_profiles(hs):
    s = GLib.Variant("a{sv}", hs.codec_setting(CARD)).unpack()
    assert s["id"] == "audio.codec" and s["type"] == "select" and s["category"] == "audio"
    assert s["options"] == ["a2dp-sink", "a2dp-sink-sbc", "a2dp-sink-odd"]
    assert s["option-labels"] == ["Automatic (AAC)", "SBC", "a2dp-sink-odd"]
    assert s["value"] == "a2dp-sink" and s["sensitive"] is True and s["subtitle"] == ""


def test_codec_during_a_call_is_not_changeable(hs):
    card = dict(CARD, active_profile="headset-head-unit")
    card["profiles"] = {**CARD["profiles"], "a2dp-sink": {"description": "A2DP"}}
    s = GLib.Variant("a{sv}", hs.codec_setting(card)).unpack()
    assert s["value"] == "" and s["sensitive"] is False
    assert s["subtitle"] == "Not while a call uses the headset"
    assert s["option-labels"][s["options"].index("a2dp-sink")] == "Automatic"


def test_codec_without_a2dp(hs):
    assert hs.codec_setting({"profiles": {"off": {}}}) is None


def test_list_cards(hs, fake_bin):
    fake_bin.stub("pactl", f"echo '{json.dumps([CARD])}'")
    assert hs.find_card(hs.list_cards(), ADDR)["name"] == CARD["name"]
    assert hs.find_card(hs.list_cards(), "00:00:00:00:00:00") is None
    assert fake_bin.calls("pactl")[0] == ["-f", "json", "list", "cards"]
    fake_bin.stub("pactl", "echo 'not json'")
    assert hs.list_cards() == []
    fake_bin.stub("pactl", "echo '{}'")
    assert hs.list_cards() == []
    fake_bin.stub("pactl", "exit 1")
    assert hs.list_cards() == []


# ----- the phone's equalizer -----

def test_the_filter_host_writes_the_drop_ins_anew_before_it_starts(hs, tmp_path):
    # A drop-in an older plinius-headset wrote, without plinius.hidden
    eq = hs.Equalizers()
    eq.set(ADDR, "eq.enabled", True, "Car")
    eq.set("00:11:22:33:44:55", "eq.enabled", False, "Off")
    path = tmp_path / "config/pipewire/plinius-eq.conf.d/F4_9D_8A_7C_5C_66.conf"
    path.write_text(path.read_text().replace("        plinius.hidden = true\n", ""))
    assert hs.write_equalizers(["--write-equalizers"]) is True
    assert "plinius.hidden = true" in path.read_text()
    # Only the devices switched on have one
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    # Anything else is the D-Bus service
    assert hs.write_equalizers([]) is False
    assert hs.write_equalizers(["--other"]) is False


def test_the_filter_host_service_writes_them_first():
    unit = (PKG / "plinius-headset" / "plinius-eq.service").read_text()
    assert unit.index("ExecStartPre=/usr/bin/plinius-headset --write-equalizers") < unit.index("ExecStart=")

def test_equalizer_switched_on_writes_a_smart_filter(hs, tmp_path):
    eq = hs.Equalizers()
    assert eq.set(ADDR, "eq.enabled", True, "Liberty \"4\" Pro") is True
    path = tmp_path / "config/pipewire/plinius-eq.conf.d/F4_9D_8A_7C_5C_66.conf"
    text = path.read_text()
    assert 'filter.smart.target = { api.bluez5.address = "F4:9D:8A:7C:5C:66" media.class = "Audio/Sink" }' in text
    assert 'node.name = "plinius_eq.F4_9D_8A_7C_5C_66"' in text
    # Part of the device, no output to choose in Settings or Phosh (gvc skips plinius.hidden)
    assert re.search(r'media.class = Audio/Sink\n\s+plinius.hidden = true\n', text)
    assert 'node.description = "Equalizer for Liberty \\"4\\" Pro"' in text
    assert text.count("bq_peaking") == 8 and "bq_lowshelf" in text and "bq_highshelf" in text
    assert '{ output = "pre:Out" input = "eq_1:In" }' in text
    assert '{ output = "eq_9:Out" input = "eq_10:In" }' in text
    state = json.loads((tmp_path / "config/plinius-headset/equalizers.json").read_text())
    assert state[ADDR] == {"enabled": True, "bands": [0] * 10, "name": 'Liberty "4" Pro'}
    # Bands change without a restart, and the file follows
    assert eq.set(ADDR, "eq.preset", "bass", None) is False
    assert '"Gain" = 6.0' in path.read_text()
    assert eq.set(ADDR, "eq.bands", [500, -500, 0, 0, 0, 0, 0, 0, 0, 3], "") is False
    assert eq.entry(ADDR)["bands"][:2] == [120, -120]
    assert eq.entry(ADDR)["name"] == 'Liberty "4" Pro'
    # Off: the drop-in goes, the settings stay
    assert eq.set(ADDR, "eq.enabled", False, None) is True
    assert not path.exists()
    assert eq.set(ADDR, "eq.enabled", False, None) is True
    assert hs.Equalizers().entry(ADDR)["bands"][0] == 120


def test_equalizer_rejects_wrong_values(hs):
    eq = hs.Equalizers()
    with pytest.raises(hs.HeadsetError) as e:
        eq.set(ADDR, "eq.preset", "nightcore", None)
    assert e.value.name == "InvalidValue"
    with pytest.raises(hs.HeadsetError):
        eq.set(ADDR, "eq.bands", [1, 2, 3], None)
    with pytest.raises(hs.HeadsetError) as e:
        eq.set(ADDR, "eq.other", 1, None)
    assert e.value.name == "NoSuchSetting"


def test_equalizer_state_file_is_checked(hs, tmp_path):
    f = tmp_path / "config/plinius-headset/equalizers.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({
        ADDR: {"enabled": 1, "bands": [10] * 10},
        "11:22:33:44:55:66": {"bands": [1, 2]},
        "not an address": {"enabled": True},
        "AA:BB:CC:DD:EE:FF": "broken",
    }))
    eq = hs.Equalizers()
    assert list(eq.state) == [ADDR]
    assert eq.state[ADDR] == {"enabled": True, "bands": [10] * 10, "name": ADDR}
    f.write_text("[1, 2]")
    assert hs.Equalizers().state == {}
    f.write_text("{broken")
    assert hs.Equalizers().state == {}


def test_equalizer_settings_and_presets(hs):
    eq = hs.Equalizers()
    s = by_id(eq.settings(ADDR))
    assert s["eq.enabled"]["value"] is False
    assert s["eq.preset"]["value"] == "flat" and s["eq.preset"]["sensitive"] is False
    assert "custom" not in s["eq.preset"]["options"]
    assert s["eq.bands"]["bands"] == [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
    assert (s["eq.bands"]["min"], s["eq.bands"]["max"], s["eq.bands"]["fraction-digits"]) == (-120, 120, 1)
    eq.set(ADDR, "eq.enabled", True, "X")
    eq.set(ADDR, "eq.bands", [1] * 10, None)
    s = by_id(eq.settings(ADDR))
    assert s["eq.preset"]["value"] == "custom" and s["eq.preset"]["options"][-1] == "custom"
    assert s["eq.preset"]["option-labels"][-1] == "Custom"
    assert s["eq.bands"]["sensitive"] is True


def test_eq_controls_keep_headroom(hs):
    c = hs.eq_controls([60, 0, -30, 0, 0, 0, 0, 0, 0, 0])
    assert c["eq_1:Gain"] == 6.0 and c["eq_3:Gain"] == -3.0
    assert c["pre:Mult"] == pytest.approx(0.5012, abs=1e-4)
    assert hs.eq_controls([-10] * 10)["pre:Mult"] == 1.0


def test_apply_live_sets_the_running_filter(hs, fake_bin):
    eq = hs.Equalizers()
    eq.set(ADDR, "eq.enabled", True, "X")
    eq.set(ADDR, "eq.bands", [30, 0, 0, 0, 0, 0, 0, 0, 0, -60], None)
    dump = [{"id": 5, "info": {"props": {"node.name": "other"}}}, {"id": 7},
            {"id": 111, "info": {"props": {"node.name": "plinius_eq.F4_9D_8A_7C_5C_66"}}}]
    fake_bin.stub("pw-dump", f"echo '{json.dumps(dump)}'")
    fake_bin.stub("pw-cli")
    assert eq.apply_live(ADDR) is True
    args = fake_bin.calls("pw-cli")[0]
    assert args[:3] == ["set-param", "111", "Props"]
    assert '"eq_1:Gain" 3.0' in args[3] and '"eq_10:Gain" -6.0' in args[3]
    assert '"pre:Mult" 0.7079' in args[3]
    # The filter host not running: nothing to set
    fake_bin.stub("pw-dump", "echo '[]'")
    assert eq.apply_live(ADDR) is False
    fake_bin.stub("pw-dump", "echo nonsense")
    assert hs.find_node_id("x") is None
    fake_bin.stub("pw-dump", "exit 1")
    assert hs.find_node_id("x") is None


# ----- Soundcore -----

MODELS = [{"model": "SoundcoreA3028", "name": "Q30"}, {"model": "SoundcoreA3954", "name": "Liberty 4 Pro"}]
LISTING = [
    {"categoryId": "soundModes", "settings": [
        {"settingId": "ambientSoundMode", "type": "select",
         "setting": {"options": ["Normal", "NoiseCanceling"], "localizedOptions": ["Normal", "Noise Canceling"]}},
        {"settingId": "windNoiseReduction", "type": "toggle"},
    ]},
    {"categoryId": "equalizer", "settings": [
        {"settingId": "presetEqualizerProfile", "type": "optionalSelect",
         "setting": {"options": ["SoundcoreSignature"], "localizedOptions": []}},
        {"settingId": "volumeAdjustments", "type": "equalizer",
         "setting": {"bandHz": [100, 200], "fractionDigits": 1, "min": -120, "max": 134}},
        {"settingId": "customEqualizerProfile", "type": "modifiableSelect", "setting": {}},
    ]},
    {"categoryId": "general", "settings": [
        {"settingId": "autoPowerOff", "type": "i32Range", "setting": {"start": 0, "end": 60, "step": 10}},
        {"settingId": "ldac", "type": "toggle"},
        {"settingId": "resetButtons", "type": "action"},
    ]},
    {"categoryId": "deviceInformation", "settings": [
        {"settingId": "firmwareVersion", "type": "information"},
        {"settingId": "batteryLevel", "type": "information"},
        {"settingId": "dualBattery", "type": "information"},
        {"type": "toggle"},
    ]},
]
VALUES = [
    {"settingId": "ambientSoundMode", "value": {"type": "string", "value": "NoiseCanceling"}},
    {"settingId": "windNoiseReduction", "value": {"type": "bool", "value": True}},
    {"settingId": "presetEqualizerProfile", "value": {"type": "optionalString", "value": None}},
    {"settingId": "volumeAdjustments", "value": {"type": "i16Vec", "value": [-10, 25]}},
    {"settingId": "autoPowerOff", "value": {"type": "i32", "value": 30}},
    {"settingId": "ldac", "value": {"type": "bool", "value": False}},
    {"settingId": "firmwareVersion", "value": {"type": "string", "value": "02.44"}},
    {"settingId": "dualBattery", "value": {"type": "stringVec", "value": ["80", "90"]}},
]


@pytest.fixture
def scq(fake_bin, tmp_path):
    """openscq30 answering from files in tmp_path/scq; FAIL_<what> files make a call fail."""
    d = tmp_path / "scq"
    d.mkdir()
    (d / "models.json").write_text(json.dumps(MODELS))
    (d / "paired.json").write_text("[]")
    (d / "listing.json").write_text(json.dumps(LISTING))
    (d / "values.json").write_text(json.dumps(VALUES))
    fake_bin.stub("openscq30", f"""D={d}
case "$*" in
  "list-models --json") cat $D/models.json ;;
  "paired-devices list --json") cat $D/paired.json ;;
  paired-devices\\ add*) [ -e $D/FAIL_add ] && exit 1; exit 0 ;;
  paired-devices\\ remove*) exit 0 ;;
  *list-settings*) [ -e $D/FAIL_list ] && exit 1; cat $D/listing.json ;;
  *" setting "*) [ -e $D/FAIL_setting ] && exit 1; cat $D/values.json ;;
  *) exit 9 ;;
esac""")
    return d


def get_vendor(sc, model="SoundcoreA3954"):
    got = []
    sc.get(ADDR, model, lambda settings, error=None: got.append((settings, error)))
    wait_until(lambda: got)
    return got[0]


def set_vendor(sc, sid, value):
    got = []
    sc.set(ADDR, "SoundcoreA3954", sid, value, lambda settings, error=None: got.append((settings, error)))
    wait_until(lambda: got)
    return got[0]


def test_soundcore_model_from_its_service_uuid(hs, scq):
    sc = hs.Soundcore()
    assert sc.model([SINK, SOUNDCORE.upper()]) == "SoundcoreA3954"
    assert sc.model([SINK]) is None
    assert sc.model(["0cf12d31-fac3-4553-bd80-d6832e7b9999"]) is None
    assert hs.soundcore_model(["0cf12d31-fac3-4553-bd80-d6832e7a3028"], ["SoundcoreA3028"]) == "SoundcoreA3028"


def test_soundcore_without_model_list(hs, fake_bin):
    fake_bin.stub("openscq30", "echo broken")
    assert hs.Soundcore().model([SOUNDCORE]) is None


def test_soundcore_settings(hs, scq, fake_bin, monkeypatch, tmp_path):
    (tmp_path / "i18n/en").mkdir(parents=True)
    (tmp_path / "i18n/en/openscq30-lib.ftl").write_text(
        "sound-modes = Sound Modes\nambient-sound-mode = Ambient Sound Mode\nnone = None\nldac = LDAC\n")
    monkeypatch.setattr(hs, "OPENSCQ30_I18N", str(tmp_path / "i18n"))
    monkeypatch.setattr(hs.VendorNames.__init__, "__defaults__",
                        (str(tmp_path / "i18n"), ["en"], str(tmp_path / "extra")))
    sc = hs.Soundcore()
    settings, error = get_vendor(sc)
    assert error is None
    s = by_id(settings)
    assert list(s) == ["vendor.ambientSoundMode", "vendor.windNoiseReduction",
                       "vendor.presetEqualizerProfile", "vendor.volumeAdjustments",
                       "vendor.autoPowerOff", "vendor.ldac", "vendor.resetButtons",
                       "vendor.firmwareVersion", "vendor.batteryLevel", "vendor.dualBattery"]
    amb = s["vendor.ambientSoundMode"]
    assert (amb["category"], amb["category-label"], amb["label"]) == ("soundModes", "Sound Modes", "Ambient Sound Mode")
    assert amb["option-labels"] == ["Normal", "Noise Canceling"] and amb["value"] == "NoiseCanceling"
    preset = s["vendor.presetEqualizerProfile"]
    assert preset["options"] == ["", "SoundcoreSignature"]
    assert preset["option-labels"] == ["None", "SoundcoreSignature"] and preset["value"] == ""
    eq = s["vendor.volumeAdjustments"]
    assert (eq["bands"], eq["min"], eq["max"], eq["fraction-digits"], eq["value"]) == ([100, 200], -120, 134, 1, [-10, 25])
    assert (s["vendor.autoPowerOff"]["min"], s["vendor.autoPowerOff"]["max"],
            s["vendor.autoPowerOff"]["step"], s["vendor.autoPowerOff"]["value"]) == (0, 60, 10, 30)
    assert s["vendor.ldac"]["label"] == "LDAC" and s["vendor.ldac"]["value"] is False
    assert "value" not in s["vendor.resetButtons"]
    assert s["vendor.batteryLevel"]["value"] == ""
    assert s["vendor.dualBattery"]["value"] == "80, 90"
    # Registered with openscq30 once, the listing kept for the next time
    calls = fake_bin.calls("openscq30")
    assert ["paired-devices", "add", "-a", ADDR, "-m", "SoundcoreA3954"] in calls
    get = next(c for c in calls if "setting" in c)
    assert get[:5] == ["device", "-a", ADDR, "setting", "--json"]
    # Every readable setting (the action and the entry without an id are not)
    assert get.count("-g") == 9 and "resetButtons" not in get
    n = len(calls)
    get_vendor(sc)
    assert not any("list-settings" in c or "paired-devices" in c for c in fake_bin.calls("openscq30")[n:])


def test_soundcore_already_paired_and_other_model(hs, scq, fake_bin):
    (scq / "paired.json").write_text(json.dumps([{"macAddress": ADDR, "model": "SoundcoreA3954"}]))
    sc = hs.Soundcore()
    assert sc.ensure_paired(ADDR, "SoundcoreA3954")
    assert not any("add" in c for c in fake_bin.calls("openscq30"))
    assert sc.ensure_paired(ADDR, "SoundcoreA3028")
    calls = fake_bin.calls("openscq30")
    assert ["paired-devices", "remove", "-a", ADDR] in calls
    assert ["paired-devices", "add", "-a", ADDR, "-m", "SoundcoreA3028"] in calls


def test_soundcore_failures(hs, scq):
    (scq / "paired.json").write_text("broken")
    (scq / "FAIL_add").touch()
    assert get_vendor(hs.Soundcore()) == (None, "The headphones could not be registered")
    (scq / "FAIL_add").unlink()
    (scq / "FAIL_list").touch()
    assert get_vendor(hs.Soundcore()) == (None, "The headphones do not answer")
    (scq / "FAIL_list").unlink()
    (scq / "FAIL_setting").touch()
    sc = hs.Soundcore()
    assert get_vendor(sc) == (None, "The headphones do not answer")
    # The listing is asked again next time
    assert ADDR not in sc.listings


def test_soundcore_without_readable_settings(hs, scq):
    (scq / "listing.json").write_text(json.dumps([{"categoryId": "general", "settings": [
        {"settingId": "resetButtons", "type": "action"}]}]))
    settings, error = get_vendor(hs.Soundcore())
    assert [s["id"] for s in unpack(settings)] == ["vendor.resetButtons"]


def test_soundcore_set(hs, scq, fake_bin):
    sc = hs.Soundcore()
    get_vendor(sc)
    n = len(fake_bin.calls("openscq30"))
    settings, error = set_vendor(sc, "ldac", True)
    assert error is None and by_id(settings)["vendor.ldac"]["value"] is False  # what the stub says
    call = fake_bin.calls("openscq30")[n]
    assert call[:7] == ["device", "-a", ADDR, "setting", "--json", "-s", "ldac=true"]
    assert call.count("-g") == 9
    set_vendor(sc, "volumeAdjustments", [-10, 30])
    assert fake_bin.calls("openscq30")[-1][6] == "volumeAdjustments=-10,30"
    set_vendor(sc, "resetButtons", None)
    assert fake_bin.calls("openscq30")[-1][6] == "resetButtons"
    set_vendor(sc, "ambientSoundMode", "Normal")
    assert fake_bin.calls("openscq30")[-1][6] == "ambientSoundMode=Normal"
    assert set_vendor(sc, "nothing", 1) == (None, "Unknown setting")
    (scq / "FAIL_setting").touch()
    assert set_vendor(sc, "ldac", False) == (None, "The headphones did not take the setting")
    assert ADDR not in sc.listings


def test_vendor_value_and_arg(hs):
    assert hs.vendor_value("action", {}) is None
    assert hs.vendor_value("select", None).unpack() == ""
    assert hs.vendor_value("range", {"value": None}).unpack() == 0
    assert hs.vendor_value("equalizer", {"value": None}).unpack() == []
    assert hs.vendor_value("info", {"value": 3}).unpack() == "3"
    assert hs.vendor_arg("toggle", False) == "false"
    assert hs.vendor_arg("range", 20) == "20"


def test_vendor_settings_select_with_wrong_label_count(hs):
    listing = [{"categoryId": "c", "settings": [{"settingId": "s", "type": "select",
                                                 "setting": {"options": ["A", "B"], "localizedOptions": ["x"]}}]}]
    s = unpack(hs.vendor_settings(listing, [], hs.VendorNames(root="/nonexistent", languages=["en"])))[0]
    assert s["option-labels"] == ["A", "B"] and s["category-label"] == "C"


def test_parse_json_list(hs):
    assert hs.parse_json_list(None) is None
    assert hs.parse_json_list("{}") is None
    assert hs.parse_json_list("x") is None
    assert hs.parse_json_list("[1]") == [1]


# ----- the service -----

class FakeSystemBus:
    def __init__(self, props):
        self.props = props  # {(address, iface, name): GLib.Variant}

    def call_sync(self, name, path, iface, method, params, reply_type, flags, timeout, cancel):
        assert (name, iface, method) == ("org.bluez", "org.freedesktop.DBus.Properties", "Get")
        address = path.rsplit("dev_", 1)[1].replace("_", ":")
        value = self.props.get((address, *params.unpack()))
        if value is None:
            raise GLib.Error("org.freedesktop.DBus.Error.InvalidArgs")
        return GLib.Variant("(v)", (value,))


class Invocation:
    def __init__(self):
        self.value = self.error = None

    def return_value(self, value):
        self.value = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)


class FakeVendor:
    name = "Testmaker"

    def __init__(self):
        self.pending = []

    def model(self, uuids):
        return "M1" if "vendor" in uuids else None

    def get(self, address, model, done):
        self.pending.append(("get", address, model, None, None, done))

    def set(self, address, model, sid, value, done):
        self.pending.append(("set", address, model, sid, value, done))


def device(uuids=(SINK,), battery=90, name="Liberty"):
    props = {(ADDR, "org.bluez.Device1", "UUIDs"): GLib.Variant("as", list(uuids))}
    if name:
        props[(ADDR, "org.bluez.Device1", "Alias")] = GLib.Variant("s", name)
    if battery is not None:
        props[(ADDR, "org.bluez.Battery1", "Percentage")] = GLib.Variant("y", battery)
    return FakeSystemBus(props)


def call(service, method, *args, sig=None):
    inv = Invocation()
    sig = sig or {"GetSettings": "(ss)", "SetSetting": "(ssv)", "HasVendorSettings": "(s)"}[method]
    service.on_method_call(None, ":1.1", hs_path(), "org.plinius.Headset1", method, GLib.Variant(sig, args), inv)
    return inv


def hs_path():
    return "/org/plinius/Headset"


@pytest.fixture
def service(hs, fake_bin):
    fake_bin.stub("pactl", f"""case "$1" in -f) echo '{json.dumps([CARD])}' ;; esac""")
    fake_bin.stub("systemctl")
    fake_bin.stub("pw-dump", "echo '[]'")
    vendor = FakeVendor()
    svc = hs.Headset(None, system=device(uuids=(SINK, "vendor")), vendors=[vendor])
    svc.fake_vendor = vendor
    return svc


def test_get_audio_settings(service):
    inv = call(service, "GetSettings", ADDR, "audio")
    (settings,) = inv.value.unpack()
    assert [s["id"] for s in settings] == ["audio.codec", "audio.battery", "eq.enabled", "eq.preset", "eq.bands"]
    assert settings[1]["value"] == "90 %"


def test_get_audio_settings_of_other_devices(hs, fake_bin):
    fake_bin.stub("pactl", "echo '[]'")
    svc = hs.Headset(None, system=device(uuids=("00001124-0000-1000-8000-00805f9b34fb",)), vendors=[])
    assert call(svc, "GetSettings", ADDR, "audio").value.unpack() == ([],)
    # Headphones not connected: no card, no battery; the equalizer stays
    svc = hs.Headset(None, system=device(battery=None), vendors=[])
    assert [s["id"] for s in call(svc, "GetSettings", ADDR, "audio").value.unpack()[0]] == \
        ["eq.enabled", "eq.preset", "eq.bands"]
    # A card without A2DP (only the hands-free profile)
    fake_bin.stub("pactl", f"echo '{json.dumps([{**CARD, 'profiles': {'off': {}}}])}'")
    assert [s["id"] for s in call(svc, "GetSettings", ADDR, "audio").value.unpack()[0]][0] == "eq.enabled"


def test_errors(service):
    assert call(service, "GetSettings", "nonsense", "audio").error[0] == "org.plinius.Headset.Error.InvalidAddress"
    assert call(service, "GetSettings", ADDR, "other").error[0] == "org.plinius.Headset.Error.InvalidGroup"
    inv = call(service, "SetSetting", ADDR, "audio.codec", GLib.Variant("s", "headset-head-unit"))
    assert inv.error[0] == "org.plinius.Headset.Error.InvalidValue"
    inv = call(service, "SetSetting", ADDR, "audio.codec", GLib.Variant("s", "a2dp-sink-aptx"))
    assert inv.error[0] == "org.plinius.Headset.Error.InvalidValue"


def test_set_codec(service, fake_bin):
    inv = call(service, "SetSetting", ADDR, "audio.codec", GLib.Variant("s", "a2dp-sink-sbc"))
    assert inv.error is None
    assert ["set-card-profile", CARD["name"], "a2dp-sink-sbc"] in fake_bin.calls("pactl")
    fake_bin.stub("pactl", f"""case "$1" in -f) echo '{json.dumps([CARD])}' ;; *) exit 1 ;; esac""")
    inv = call(service, "SetSetting", ADDR, "audio.codec", GLib.Variant("s", "a2dp-sink-sbc"))
    assert inv.error == ("org.plinius.Headset.Error.Failed", "The codec could not be changed")


def test_set_equalizer(service, fake_bin, tmp_path):
    inv = call(service, "SetSetting", ADDR, "eq.enabled", GLib.Variant("b", True))
    s = {x["id"]: x for x in inv.value.unpack()[0]}
    assert s["eq.enabled"]["value"] is True
    assert fake_bin.calls("systemctl") == [["--user", "restart", "plinius-eq.service"]]
    assert "Equalizer for Liberty" in next((tmp_path / "config/pipewire/plinius-eq.conf.d").iterdir()).read_text()
    call(service, "SetSetting", ADDR, "eq.preset", GLib.Variant("s", "voice"))
    assert len(fake_bin.calls("systemctl")) == 1
    assert fake_bin.calls("pw-dump")
    inv = call(service, "SetSetting", ADDR, "eq.bands", GLib.Variant("ai", [0] * 10))
    assert {x["id"]: x for x in inv.value.unpack()[0]}["eq.preset"]["value"] == "flat"


def test_device_name_falls_back(hs):
    svc = hs.Headset(None, system=device(name=None), vendors=[])
    assert svc.device_name(ADDR) == ADDR
    svc.system.props[(ADDR, "org.bluez.Device1", "Name")] = GLib.Variant("s", "Raw Name")
    assert svc.device_name(ADDR) == "Raw Name"


def test_vendor_calls(service):
    assert call(service, "HasVendorSettings", ADDR).value.unpack() == ("Testmaker",)
    inv = call(service, "GetSettings", ADDR, "vendor")
    assert inv.value is None and ADDR in service.busy
    # One call at a time per device
    assert call(service, "GetSettings", ADDR, "vendor").error[0] == "org.plinius.Headset.Error.Busy"
    kind, address, model, sid, value, done = service.fake_vendor.pending.pop()
    assert (kind, address, model) == ("get", ADDR, "M1")
    done([], None)
    assert inv.value.unpack() == ([],) and not service.busy
    inv = call(service, "SetSetting", ADDR, "vendor.ldac", GLib.Variant("b", True))
    kind, address, model, sid, value, done = service.fake_vendor.pending.pop()
    assert (kind, sid, value) == ("set", "ldac", True)
    done(None, "The headphones do not answer")
    assert inv.error == ("org.plinius.Headset.Error.Unreachable", "The headphones do not answer")
    inv = call(service, "SetSetting", ADDR, "vendor.ldac", GLib.Variant("b", True))
    service.fake_vendor.pending.pop()[-1]([])
    assert inv.value.unpack() == ([],)


def test_no_vendor(hs, fake_bin):
    svc = hs.Headset(None, system=device(), vendors=[hs.Soundcore()])
    fake_bin.stub("openscq30", "exit 1")
    assert call(svc, "HasVendorSettings", ADDR).value.unpack() == ("",)
    assert call(svc, "GetSettings", ADDR, "vendor").value.unpack() == ([],)
    # BlueZ does not know the device
    svc = hs.Headset(None, system=FakeSystemBus({}), vendors=[])
    assert call(svc, "GetSettings", ADDR, "audio").value.unpack() == ([],)


class FakeConn:
    def __init__(self):
        self.registered = []
        self.signals = []

    def register_object(self, path, iface, method_call, get_property, set_property):
        self.registered.append((path, iface.name))
        return 1

    def emit_signal(self, dest, path, iface, name, params):
        self.signals.append((path, iface, name, params.unpack()))


def test_registers_and_signals_changes(hs, fake_bin):
    fake_bin.stub("pactl", "echo '[]'")
    fake_bin.stub("systemctl")
    conn = FakeConn()
    vendor = FakeVendor()
    svc = hs.Headset(conn, system=device(uuids=(SINK, "vendor")), vendors=[vendor])
    assert conn.registered == [("/org/plinius/Headset", "org.plinius.Headset1")]
    call(svc, "SetSetting", ADDR, "eq.enabled", GLib.Variant("b", True))
    call(svc, "SetSetting", ADDR, "vendor.ldac", GLib.Variant("b", True))
    vendor.pending.pop()[-1]([])
    call(svc, "GetSettings", ADDR, "vendor")
    vendor.pending.pop()[-1]([])
    assert conn.signals == [("/org/plinius/Headset", "org.plinius.Headset1", "Changed", (ADDR, "audio")),
                            ("/org/plinius/Headset", "org.plinius.Headset1", "Changed", (ADDR, "vendor"))]


def test_idle_exit(hs, monkeypatch):
    monkeypatch.setattr(hs, "IDLE_EXIT_SECONDS", 0)
    gone = []
    svc = hs.Headset(None, system=device(), vendors=[], on_idle=lambda: gone.append(1))
    svc.busy.add(ADDR)
    svc.idle_timeout()
    assert not gone and svc.idle_id
    svc.busy.clear()
    wait_until(lambda: gone)
    # Every call starts the wait anew
    svc.schedule_idle_exit()
    first = svc.idle_id
    call(svc, "HasVendorSettings", ADDR)
    assert svc.idle_id != first
    GLib.source_remove(svc.idle_id)


def test_valid_address(hs):
    assert hs.valid_address(ADDR)
    assert not hs.valid_address("f4:9d:8a:7c:5c:66")
    assert not hs.valid_address(None)
    assert hs.device_path(ADDR) == "/org/bluez/hci0/dev_F4_9D_8A_7C_5C_66"
    assert os.path.isabs(hs.config_dir())
