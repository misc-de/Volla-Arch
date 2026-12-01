# The headphone settings on the Bluetooth device page (gnome-bluetooth-plinius,
# bluetooth-plinius-headset.c): the audio group (codec, battery, a row for the phone's
# equalizer), the maker's group with one row per category, the pages of the categories, what
# goes to plinius-headset (a fake org.plinius.Headset on the private session bus) and how the
# rows follow its answers. The file is GNOME Bluetooth's, not GNOME Settings': it is compiled
# into the panel test program as an extra source, its two groups live on the test panel's page.

import pytest
from gi.repository import GLib

from conftest import PKG, load_script
from gcc_harness import (back, build_panel, call, click, dump, gcc_session, gcc_world,  # noqa: F401
                         sandboxed_copy, select, set_active, settle, wait, wait_for)

GB = PKG / "gnome-bluetooth-plinius"
ADDR = "F4:9D:8A:7C:5C:66"
NAME, PATH = "org.plinius.Headset", "/org/plinius/Headset"
XML = load_script(PKG / "plinius-headset" / "plinius-headset.py", "headset_for_gcc").INTERFACE_XML

GLUE = r'''
#include "gcc_driver.h"
#include "bluetooth-plinius-headset.h"

static AdwPreferencesGroup *audio, *vendor;

void
gcc_test_setup (GccTest *t)
{
    audio = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    vendor = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    gtk_widget_add_css_class (GTK_WIDGET (audio), "plinius-test-audio");
    gtk_widget_add_css_class (GTK_WIDGET (vendor), "plinius-test-vendor");
    adw_preferences_page_add (t->page, audio);
    adw_preferences_page_add (t->page, vendor);
    bluetooth_plinius_headset_show (audio, vendor, t->nav, gcc_test_param (t, "address"));
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "clear"))
        bluetooth_plinius_headset_clear (audio);
    else if (g_str_equal (name, "show"))
        bluetooth_plinius_headset_show (audio, vendor, t->nav, json_array_get_string_element (args, 0));
    else
        return FALSE;
    json_builder_add_boolean_value (result, TRUE);
    return TRUE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    out = tmp_path_factory.mktemp("bt-headset")
    src = sandboxed_copy(GB / "bluetooth-plinius-headset.c", out)
    return build_panel(gcc_session, out, "bt_headset", [], GLUE, sources=[src],
                       flags=[f"-I{GB}"])


# ----- settings as plinius-headset sends them -----

def S(sid, category, clabel, kind, label, value=None, **extra):
    """One setting: value and extra as (signature, python value)."""
    d = {"id": GLib.Variant("s", sid), "category": GLib.Variant("s", category),
         "category-label": GLib.Variant("s", clabel), "type": GLib.Variant("s", kind),
         "label": GLib.Variant("s", label)}
    if value is not None:
        d["value"] = GLib.Variant("v", GLib.Variant(*value))
    for k, (sig, v) in extra.items():
        d[k.replace("_", "-")] = GLib.Variant(sig, v)
    return d


def reply(settings):
    return GLib.Variant("(aa{sv})", (settings,)).print_(True)


def audio(eq_on=False, preset="flat", bands=(0,) * 10, codec="a2dp-sink"):
    presets = ["flat", "bass"] + (["custom"] if preset == "custom" else [])
    labels = {"flat": "Flat", "bass": "More Bass", "custom": "Custom"}
    return [
        S("audio.codec", "audio", "Audio", "select", "Codec", ("s", codec),
          options=("as", ["a2dp-sink", "a2dp-sink-sbc", "a2dp-sink-ldac"]),
          option_labels=("as", ["Automatic (AAC)", "SBC", "LDAC"]), sensitive=("b", True),
          subtitle=("s", "")),
        S("audio.battery", "audio", "Audio", "info", "Battery", ("s", "90 %")),
        S("eq.enabled", "equalizer", "Equalizer", "toggle", "Equalizer on the Phone", ("b", eq_on),
          subtitle=("s", "Shapes the sound before it is sent")),
        S("eq.preset", "equalizer", "Equalizer", "select", "Preset", ("s", preset),
          options=("as", presets), option_labels=("as", [labels[p] for p in presets]),
          sensitive=("b", eq_on)),
        S("eq.bands", "equalizer", "Equalizer", "equalizer", "Bands", ("ai", list(bands)),
          bands=("ai", [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]),
          min=("i", -120), max=("i", 120), fraction_digits=("i", 1), sensitive=("b", eq_on)),
    ]


def vendor(ldac=False, extra=(), noise="NoiseCanceling"):
    return [
        S("vendor.ambientSoundMode", "soundModes", "Sound Modes", "select", "Ambient Sound Mode",
          ("s", noise), options=("as", ["Normal", "NoiseCanceling"]),
          option_labels=("as", ["Normal", "Noise Canceling"])),
        S("vendor.ldac", "general", "General", "toggle", "LDAC", ("b", ldac)),
        S("vendor.autoPowerOff", "general", "General", "range", "Auto Power Off", ("i", 30),
          min=("i", 0), max=("i", 60), step=("i", 10)),
        S("vendor.resetButtons", "general", "General", "action", "Reset Buttons"),
        S("vendor.timeOfDay", "general", "General", "timeOfDay", "Not shown"),
        *extra,
        S("vendor.firmwareVersion", "deviceInformation", "Device Information", "info",
          "Firmware Version", ("s", "02.44")),
    ]


def headset(world, audio_replies=None, vendor_name="Soundcore", get_vendor=None, set_replies=None,
            has_vendor=None):
    """The service; GetSettings answers audio first, then the vendor (in the order asked)."""
    gets = [reply(audio())] if audio_replies is None else audio_replies
    if get_vendor is not None:
        gets = [gets[0], *get_vendor, *gets[1:]]
    replies = {"GetSettings": gets,
               "HasVendorSettings": has_vendor if has_vendor is not None else f"({vendor_name!r},)"}
    if set_replies is not None:
        replies["SetSetting"] = set_replies
    world.service("session", NAME, PATH, XML, replies=replies)


def run(world, program, steps, address=ADDR):
    return world.run(program, [wait_for(type="AdwComboRow", text="Codec"), settle(), *steps],
                     params={"address": address})


def sets(world):
    return [(c["args"][1], c["args"][2]) for c in world.calls(NAME, "SetSetting")]


def group(screen, cls):
    return next(n for n in screen.all() if cls in (n.get("classes") or []))


# ----- the device page -----

def test_audio_and_maker_groups(program, gcc_world):
    headset(gcc_world, get_vendor=[reply(vendor())])
    r = run(gcc_world, program, [wait_for(type="AdwActionRow", text="Sound Modes"), dump("page")])
    page = r.dump("page")
    codec = page.one(type="AdwComboRow", text="Codec")
    assert codec["items"] == ["Automatic (AAC)", "SBC", "LDAC"] and codec["selected"] == 0
    assert page.one(type="AdwActionRow", text="Battery")["subtitle"] == "90 %"
    assert page.one(type="AdwActionRow", text="Equalizer")["subtitle"] == "Off"
    maker = group(page, "plinius-test-vendor")
    assert maker["text"] == "Soundcore"
    assert [n["text"] for n in maker["children"] if n.get("type") == "AdwActionRow"] == \
        ["Sound Modes", "General", "Device Information"]
    calls = gcc_world.calls(NAME)
    assert [(c["member"], c["args"]) for c in calls] == [
        ("GetSettings", [ADDR, "audio"]), ("HasVendorSettings", [ADDR]), ("GetSettings", [ADDR, "vendor"])]


def test_codec_goes_to_the_service(program, gcc_world):
    headset(gcc_world, vendor_name="", set_replies=[reply(audio(codec="a2dp-sink-ldac"))])
    r = run(gcc_world, program, [select(index=2, type="AdwComboRow", text="Codec"), settle(300),
                                 dump("after")])
    assert sets(gcc_world) == [("audio.codec", "a2dp-sink-ldac")]
    assert r.dump("after").one(type="AdwComboRow", text="Codec")["selected"] == 2
    # No maker settings: their group stays away, the service is not asked for them
    assert not gcc_world.calls(NAME, "GetSettings")[1:]
    assert not r.dump("after").has(type="AdwPreferencesGroup", text="Soundcore")


def test_equalizer_page(program, gcc_world):
    headset(gcc_world, vendor_name="",
            set_replies=[reply(audio(eq_on=True)), reply(audio(eq_on=True, preset="bass", bands=(60, 50) + (0,) * 8)),
                         reply(audio(eq_on=True, preset="custom", bands=(60, 50, 35) + (0,) * 7))])
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text="Equalizer"), wait_for(type="AdwSwitchRow", text="Equalizer on the Phone"),
        settle(), dump("off"),
        set_active(True, type="AdwSwitchRow", text="Equalizer on the Phone"), settle(300), dump("on"),
        select(index=1, type="AdwComboRow", text="Preset"), settle(300), dump("bass"),
        {"op": "set_value", "target": {"tooltip": "125 Hz"}, "value": 35}, settle(100), dump("moving"),
        wait(400), settle(), dump("custom"),
        back(), settle(300), dump("main"),
    ])
    off = r.dump("off")
    assert off.one(type="AdwSwitchRow", text="Equalizer on the Phone")["subtitle"] == \
        "Shapes the sound before it is sent"
    assert off.one(type="AdwComboRow", text="Preset").get("sensitive") is False
    assert [n["tooltip"] for n in off.find() if n.get("tooltip", "").endswith("Hz")] == [
        "31 Hz", "62 Hz", "125 Hz", "250 Hz", "500 Hz", "1000 Hz", "2000 Hz", "4000 Hz", "8000 Hz", "16000 Hz"]
    assert off.has(text="16k") and off.has(text="+0.0")
    on = r.dump("on")
    assert on.one(type="AdwComboRow", text="Preset").get("sensitive") is not False
    bass = r.dump("bass")
    assert bass.has(text="+6.0") and bass.has(text="+5.0")
    # The slider moves at once, the value goes out a moment after the last move
    assert r.dump("moving").has(text="+3.5")
    assert sets(gcc_world) == [("eq.enabled", True), ("eq.preset", "bass"),
                               ("eq.bands", [60, 50, 35, 0, 0, 0, 0, 0, 0, 0])]
    custom = r.dump("custom")
    assert custom.one(type="AdwComboRow", text="Preset")["items"][-1] == "Custom"
    assert custom.one(type="AdwComboRow", text="Preset")["selected"] == 2
    assert r.dump("main").one(type="AdwActionRow", text="Equalizer")["subtitle"] == "Custom"


def test_band_move_still_goes_out_when_leaving(program, gcc_world):
    headset(gcc_world, vendor_name="", audio_replies=[reply(audio(eq_on=True))],
            set_replies=[reply(audio(eq_on=True, preset="custom", bands=(0, 0, 0, 0, 0, 0, 0, 0, 0, -40)))])
    run(gcc_world, program, [
        click(type="AdwActionRow", text="Equalizer"), wait_for(tooltip="16000 Hz"),
        {"op": "set_value", "target": {"tooltip": "16000 Hz"}, "value": -40}, back(), settle(400)])
    assert sets(gcc_world) == [("eq.bands", [0, 0, 0, 0, 0, 0, 0, 0, 0, -40])]


def test_maker_settings_page(program, gcc_world):
    more = [S("vendor.windNoise", "general", "General", "toggle", "Wind Noise Reduction", ("b", True))]
    headset(gcc_world, get_vendor=[reply(vendor())],
            set_replies=[reply(vendor(ldac=True)), reply(vendor(ldac=True, extra=more)),
                         reply(vendor(ldac=True, extra=more)), reply(vendor(ldac=True, extra=more))])
    r = run(gcc_world, program, [
        wait_for(type="AdwActionRow", text="General"),
        click(type="AdwActionRow", text="General"), wait_for(type="AdwSwitchRow", text="LDAC"), settle(),
        dump("general"),
        set_active(True, type="AdwSwitchRow", text="LDAC"), settle(300), dump("ldac"),
        {"op": "set_value", "target": {"type": "AdwSpinRow", "text": "Auto Power Off"}, "value": 40},
        settle(300), dump("more"),
        click(type="AdwButtonRow", text="Reset Buttons"), settle(300),
        set_active(False, type="AdwSwitchRow", text="Wind Noise Reduction"), settle(300),
    ])
    general = r.dump("general")
    assert general.one(type="AdwSwitchRow", text="LDAC")["active"] is False
    assert general.one(type="AdwSpinRow", text="Auto Power Off")["value"] == 30
    assert general.has(type="AdwButtonRow", text="Reset Buttons")
    # A type the page does not know is left out
    assert not general.has(text="Not shown")
    assert r.dump("ldac").one(type="AdwSwitchRow", text="LDAC")["active"] is True
    # Another setting came with the answer: the rows are made anew
    assert r.dump("more").one(type="AdwSwitchRow", text="Wind Noise Reduction")["active"] is True
    assert sets(gcc_world) == [("vendor.ldac", True), ("vendor.autoPowerOff", 40),
                               ("vendor.resetButtons", True), ("vendor.windNoise", False)]


def test_maker_select_and_info(program, gcc_world):
    headset(gcc_world, get_vendor=[reply(vendor())], set_replies=[reply(vendor(noise="Normal"))])
    r = run(gcc_world, program, [
        wait_for(type="AdwActionRow", text="Device Information"),
        click(type="AdwActionRow", text="Device Information"), wait_for(type="AdwActionRow", text="Firmware Version"),
        dump("info"), back(), settle(300),
        click(type="AdwActionRow", text="Sound Modes"), wait_for(type="AdwComboRow", text="Ambient Sound Mode"),
        select(index=0, type="AdwComboRow", text="Ambient Sound Mode"), settle(300), dump("modes"),
    ])
    assert r.dump("info").one(type="AdwActionRow", text="Firmware Version")["subtitle"] == "02.44"
    assert r.dump("modes").one(type="AdwComboRow", text="Ambient Sound Mode")["selected"] == 0
    assert sets(gcc_world) == [("vendor.ambientSoundMode", "Normal")]


def test_category_gone_goes_back(program, gcc_world):
    only_modes = [s for s in vendor() if GLib.Variant("a{sv}", s).unpack()["category"] == "soundModes"]
    headset(gcc_world, get_vendor=[reply(vendor()), reply(only_modes)],
            set_replies=[{"error": "org.plinius.Headset.Error.Unreachable", "message": "Gone"}])
    r = run(gcc_world, program, [
        wait_for(type="AdwActionRow", text="General"),
        click(type="AdwActionRow", text="General"), wait_for(type="AdwSwitchRow", text="LDAC"),
        set_active(True, type="AdwSwitchRow", text="LDAC"), settle(800), dump("back"),
    ])
    page = r.dump("back")
    # The headphones offer the category no longer: its page closed, the main page lists the rest
    assert not page.has(type="AdwSwitchRow", text="LDAC")
    assert page.has(type="AdwComboRow", text="Codec")
    assert page.has(type="AdwActionRow", text="Sound Modes") and not page.has(type="AdwActionRow", text="General")
    assert page.one(type="AdwPreferencesGroup", text="Soundcore")["subtitle"] == "Gone"


def test_failed_setting_shows_why_and_reloads(program, gcc_world):
    without_info = [s for s in vendor() if GLib.Variant("a{sv}", s).unpack()["category"] != "deviceInformation"]
    headset(gcc_world, get_vendor=[reply(vendor()), reply(without_info)],
            set_replies=[{"error": "org.plinius.Headset.Error.Unreachable",
                          "message": "The headphones did not take the setting"}])
    r = run(gcc_world, program, [
        wait_for(type="AdwActionRow", text="General"),
        click(type="AdwActionRow", text="General"), wait_for(type="AdwSwitchRow", text="LDAC"),
        set_active(True, type="AdwSwitchRow", text="LDAC"), settle(500), dump("failed"),
        back(), settle(300), dump("main"),
    ])
    failed = r.dump("failed")
    # The switch goes back to what the headphones say, the reason is shown
    assert failed.one(type="AdwSwitchRow", text="LDAC")["active"] is False
    assert failed.has(subtitle="The headphones did not take the setting")
    assert [c["args"] for c in gcc_world.calls(NAME, "GetSettings")][-1] == [ADDR, "vendor"]
    main = r.dump("main")
    assert not main.has(type="AdwActionRow", text="Device Information")


def test_maker_loading_and_error(program, gcc_world):
    headset(gcc_world, get_vendor=[
        {"error": "org.plinius.Headset.Error.Unreachable", "message": "The headphones do not answer"},
        {"delay_ms": 1500, "reply": reply(vendor())}])
    r = run(gcc_world, program, [
        wait_for(type="AdwActionRow", text="The headphones do not answer"), dump("error"),
        # (wait, not settle: the spinner keeps the main loop busy)
        click(type="GtkButton", text="Try Again"), wait(100), dump("loading"),
        wait_for(type="AdwActionRow", text="General"), dump("ok"),
    ])
    assert r.dump("error").has(type="GtkButton", text="Try Again")
    assert r.dump("loading").has(type="AdwActionRow", text="Asking the headphones…")
    assert not r.dump("ok").has(text="The headphones do not answer")
    assert len(gcc_world.calls(NAME, "GetSettings")) == 3


def test_without_service_or_address(program, gcc_world):
    r = gcc_world.run(program, [settle(300), dump("none")], params={"address": ADDR})
    none = r.dump("none")
    assert not none.has(type="AdwComboRow") and not none.has(text="Soundcore")
    headset(gcc_world)
    r = gcc_world.run(program, [settle(300), dump("noaddr")], params={})
    assert not r.dump("noaddr").has(type="AdwComboRow")
    assert not gcc_world.calls(NAME)
    # No session bus at all
    r = gcc_world.run(program, [settle(100), dump("nobus")], params={"address": ADDR}, session_bus=False)
    assert not r.dump("nobus").has(type="AdwComboRow")


def test_audio_answer_with_error_and_empty(program, gcc_world):
    headset(gcc_world, audio_replies=[{"error": "org.plinius.Headset.Error.InvalidAddress", "message": "x"},
                                      reply([])], vendor_name="")
    r = gcc_world.run(program, [settle(300), dump("err"), call("show", ADDR), settle(300), dump("empty")],
                      params={"address": ADDR})
    for label in ("err", "empty"):
        assert not r.dump(label).has(type="AdwComboRow")


def test_clear_while_on_a_page(program, gcc_world):
    headset(gcc_world, vendor_name="")
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text="Equalizer"), wait_for(type="AdwSwitchRow", text="Equalizer on the Phone"),
        call("clear"), settle(500), dump("cleared"),
        call("show", ADDR), wait_for(type="AdwComboRow", text="Codec"), dump("again"),
    ])
    cleared = r.dump("cleared")
    assert not cleared.has(type="AdwSwitchRow", text="Equalizer on the Phone")
    assert not cleared.has(type="AdwComboRow", text="Codec")
    assert r.dump("again").has(type="AdwActionRow", text="Equalizer")


def test_answers_after_the_page_closed_are_dropped(program, gcc_world):
    headset(gcc_world, audio_replies=[{"delay_ms": 400, "reply": reply(audio())}],
            has_vendor={"delay_ms": 400, "reply": "('Soundcore',)"})
    r = gcc_world.run(program, [settle(50), call("clear"), wait(700), dump("gone")], params={"address": ADDR})
    assert not r.dump("gone").has(type="AdwComboRow") and not r.dump("gone").has(text="Soundcore")
    assert not gcc_world.calls(NAME, "GetSettings")[1:]


def test_change_answered_after_the_page_closed(program, gcc_world):
    headset(gcc_world, vendor_name="", set_replies=[{"delay_ms": 400, "reply": reply(audio(codec="a2dp-sink-sbc"))}])
    r = run(gcc_world, program, [select(index=1, type="AdwComboRow", text="Codec"), call("clear"), wait(700),
                                 dump("gone")])
    assert sets(gcc_world) == [("audio.codec", "a2dp-sink-sbc")]
    assert not r.dump("gone").has(type="AdwComboRow")


def test_odd_answers(program, gcc_world):
    # During a call: the codec's value is none of the choices, the row is greyed out and says why;
    # the equalizer switched on, but without its presets
    settings = [s for s in audio(eq_on=True) if GLib.Variant("a{sv}", s).unpack()["id"] not in ("eq.preset", "audio.codec")]
    settings.insert(0, S("audio.codec", "audio", "Audio", "select", "Codec", ("s", ""),
                         options=("as", ["a2dp-sink"]), option_labels=("as", ["Automatic"]),
                         sensitive=("b", False), subtitle=("s", "Not while a call uses the headset")))
    no_step = [S("vendor.volume", "general", "General", "range", "Volume", ("i", 5), min=("i", 0), max=("i", 10))]
    headset(gcc_world, audio_replies=[reply(settings)], get_vendor=[reply([])],
            set_replies=[reply(no_step)])
    r = run(gcc_world, program, [settle(300), dump("main")])
    main = r.dump("main")
    assert "subtitle" not in main.one(type="AdwActionRow", text="Equalizer")
    codec = main.one(type="AdwComboRow", text="Codec")
    assert codec["sensitive"] is False and codec["subtitle"] == "Not while a call uses the headset"
    # Showing it sends nothing
    assert sets(gcc_world) == []
    # The maker answered with nothing: no group for it
    assert not main.has(type="AdwPreferencesGroup", text="Soundcore")
