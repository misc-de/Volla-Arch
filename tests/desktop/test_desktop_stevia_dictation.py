# The microphone key of the on-screen keyboard (stevia-plinius 0002, 0008, 0009, 0012, 0013):
# Stevia's own code with our patches, built on the host (stevia_harness.py), driven by
# c/stevia_dictation_harness.c:
#
# - the key in every layout (left of the space bar, hidden with a width of 0, lit while on, its
#   animation and how a press, a release and sliding off reach the input surface),
# - the input surface's decision where the key is offered (setting, purpose and hints of the
#   field, no field at all, no schema), also with the schemas and overrides our packages ship:
#   on a fresh install the key must be there,
# - the dictation client against a stand-in of org.plinius.Dictate1 on a private session bus,
#   with the real service's interface: Start and Stop by tap and by hold, the text into the
#   field with a space before it where needed or typed through the virtual keyboard, the key's
#   light and animation from the service's signals, and the buzz once the microphone listens.
#
# The input method and the virtual keyboard (the two ends that need a compositor) are stand-ins
# in the harness; everything between them is Stevia's code.

import re

import pytest

import stevia_harness
from stevia_harness import Unavailable

pytestmark = pytest.mark.slow

# zwp_text_input_v3 content purposes and hints, as the compositor sends them
PURPOSES = ["normal", "alpha", "digits", "number", "phone", "url", "email", "name", "password",
            "pin", "date", "time", "datetime", "terminal"]
HINT_COMPLETION, HINT_SPELLCHECK = 0x1, 0x2
HINT_HIDDEN_TEXT, HINT_SENSITIVE_DATA = 0x40, 0x80


def purpose(name):
    return PURPOSES.index(name)


@pytest.fixture(scope="module")
def stevia(tmp_path_factory):
    try:
        build = stevia_harness.prepared_build()
        session = stevia_harness.Session(build, tmp_path_factory.mktemp("stevia"))
    except Unavailable as e:
        pytest.skip(str(e))
    yield session
    session.close()


def run(stevia, *steps, **kw):
    try:
        return stevia.run(*steps, **kw)
    except Unavailable as e:
        pytest.skip(str(e))


def calls(result):
    return [line.split()[1] for line in result.lines if line.startswith("call ")]


def rows(lines):
    """{layer: [(what, width, expand, style)]} of "row" lines."""
    out = {}
    for line in lines:
        m = re.match(r"row (\d+) width=([\d.]+):(.*)", line)
        if not m:
            continue
        keys = []
        for key in m.group(3).split():
            what, _, rest = key.rpartition("=")
            width, _, style = rest.partition("/")
            keys.append((what, float(width.rstrip("*")), width.endswith("*"), style))
        out[int(m.group(1))] = (float(m.group(2)), keys)
    return out


def mic_and_space(keys):
    names = [k[0] for k in keys]
    i = names.index("MIC")
    return keys[i], keys[i + 1]


# ----- The key in the layouts (pos-osk-widget.c, 0002) -----

def test_every_layout_has_the_key_left_of_the_space_bar_hidden_until_dictation_is_on(stevia):
    layouts = sorted(p.stem for p in (stevia.build.src / "src" / "layouts").glob("*.json")
                     if p.stem != "terminal")
    assert {"us", "de", "fr", "es", "it", "nl", "pl", "pt", "ru"} <= set(layouts)
    steps = []
    for layout in layouts:
        steps += [f"osk:{layout}", "rows", "dictation:1", "rows", "dictation:0", "rows"]
    r = run(stevia, *steps, service=False)
    assert r.problems() == []
    for i, layout in enumerate(layouts):
        off, on, off_again = (rows(r.after(i * 6 + n)) for n in (1, 3, 5))
        assert off and off.keys() == on.keys() == off_again.keys(), layout
        for layer in off:
            width_off, keys_off = off[layer]
            width_on, keys_on = on[layer]
            assert [k[0] for k in keys_off].count("MIC") == 1, (layout, layer)
            mic_off, space_off = mic_and_space(keys_off)
            mic_on, space_on = mic_and_space(keys_on)
            # Right before the space bar; hidden it has no width and the space bar its room
            assert space_off[0] == "SPACE" and space_off[2], (layout, layer, keys_off)
            assert mic_off[1] == 0.0 and mic_on[1] == 1.0, (layout, layer)
            assert space_on[1] == space_off[1] - 1.0, (layout, layer)
            assert mic_on[3] == "sys"
            # The row keeps its width: nothing else moves
            assert width_on == width_off, (layout, layer)
            assert [k for k in keys_on if k[0] not in ("MIC", "SPACE")] == \
                [k for k in keys_off if k[0] not in ("MIC", "SPACE")]
            assert off_again[layer] == off[layer]


def test_dictation_switched_on_before_the_layout_is_loaded_shows_the_key(stevia):
    r = run(stevia, "osk:de", "dictation:1", "relayout:us", "rows", "state", service=False)
    assert r.problems() == []
    for _width, keys in rows(r.after(3)).values():
        assert mic_and_space(keys)[0][1] == 1.0
    assert r.states("key")[-1]["shown"] == "1"


def test_the_key_is_lit_while_the_microphone_is_on(stevia):
    r = run(stevia, "osk:us", "dictation:1", "lit:1", "rows", "state", "lit:0", "rows",
            "state", service=False)
    assert r.problems() == []
    for _width, keys in rows(r.after(3)).values():
        assert mic_and_space(keys)[0][3] == "return"
    for _width, keys in rows(r.after(6)).values():
        assert mic_and_space(keys)[0][3] == "sys"
    assert [s["lit"] for s in r.states("key")] == ["1", "0"]


def test_a_press_a_release_and_sliding_off_reach_the_actions_of_the_key(stevia):
    r = run(stevia, "osk:us", "dictation:1", "actions:dictate,dictate-press,dictate-cancel",
            "press", "release", "press", "slide: ", "release: ", service=False)
    assert r.problems() == []
    # The press is known before the key-down that buzzes (0013 keeps it quiet)
    assert r.after(3) == ["action dictate-press", "signal key-down -"]
    # The microphone types nothing: no symbol, no key-up
    assert r.after(4) == ["action dictate"]
    assert r.after(5) == ["action dictate-press", "signal key-down -"]
    # Sliding off ends the press without the action of a release
    assert r.after(6) == ["action dictate-cancel", "signal key-cancelled -"]
    assert r.after(7) == []


def test_without_press_actions_only_the_release_counts(stevia):
    r = run(stevia, "osk:us", "dictation:1", "actions:dictate", "press", "release",
            "press", "slide: ", service=False)
    assert r.problems() == []
    assert r.after(3) == ["signal key-down -"]
    assert r.after(4) == ["action dictate"]
    assert r.after(6) == ["signal key-cancelled -"]


def test_a_key_without_its_action_warns_instead_of_crashing(stevia):
    r = run(stevia, "osk:us", "dictation:1", "press", "release", service=False)
    assert r.problems() == ["WARNING pos-osk-widget: Key action 'dictate' not available"]


def test_a_hidden_key_cannot_be_pressed(stevia):
    r = run(stevia, "osk:us", "actions:dictate,dictate-press", "press", service=False)
    assert r.after(2) == ["touch NOKEY mic"]


# ----- Its animation (0009) -----

def draws(result):
    return [tuple(line.split()[1:]) for line in result.lines if line.startswith("draw ")]


def test_the_key_animates_for_what_dictation_does_and_only_the_key_changes(stevia):
    r = run(stevia, "osk:us", "dictation:1", "draw",
            "activity:listening", "level:1", "frame:40000", "draw", "draw-clipped",
            "activity:recognizing", "frame:40000", "draw",
            "activity:idle", *["frame:100000"] * 12, "state", "draw", service=False)
    assert r.problems() == []
    idle, listening, clipped, recognizing, idle_again = draws(r)
    # The ring and the arc are drawn over the key, nothing else is redrawn differently
    assert listening[0] != idle[0] and recognizing[0] not in (idle[0], listening[0])
    assert idle[1] == listening[1] == recognizing[1] == idle_again[1]
    # Redrawn for the animation alone, the key looks the same and nothing else is touched
    assert clipped[0] == listening[0] and clipped[1] != listening[1]
    # Idle again, the ring fades out and the animation ends
    assert idle_again == idle
    assert r.states("key")[-1]["ticking"] == "0"
    assert [line for line in r.lines if line.startswith("frame")][-1] == "frame more=0"


def test_the_ring_follows_the_voice_like_a_level_meter(stevia):
    r = run(stevia, "osk:us", "dictation:1",
            "level:0.9", "state",                          # nothing while the microphone is off
            "activity:listening", "level:1.7", "state",    # clamped to 1
            "frame:40000", "state",                        # rises quickly
            "level:0", "frame:40000", "state",             # falls slowly
            "activity:speech", "level:-1", "state",
            "activity:bogus", "state",                     # unknown: idle
            "activity:listening", "level:1", "frame:10000", "state",  # at most 30 steps a second
            "dictation:0", "activity:speech", "draw", "state",  # a hidden key: nothing to draw
            service=False)
    assert r.problems() == []
    s = r.states("key")
    assert s[0]["level"] == "0.00" and s[0]["ticking"] == "0"
    assert s[1]["level"] == "1.00" and s[1]["activity"] == "2" and s[1]["ticking"] == "1"
    assert float(s[2]["drawn"]) > 0.5
    assert float(s[2]["drawn"]) * 0.7 < float(s[3]["drawn"]) < float(s[2]["drawn"])
    assert s[4]["activity"] == "3" and s[4]["level"] == "0.00"
    assert s[5]["activity"] == "0" and s[5]["level"] == "0.00"
    assert s[6]["drawn"] == s[5]["drawn"]
    assert s[7]["shown"] == "0" and s[7]["activity"] == "3"
    assert draws(r)[0][0] == "mic=00001505"  # the hash of no pixel at all


# ----- Where the key is offered (pos-input-surface.c: dictation_allowed, 0002 and 0008) -----

def shown(result):
    return [s["shown"] == "1" for s in result.states("dictation")]


def mic_widths(lines):
    return [mic_and_space(keys)[0][1] for _w, keys in rows(lines).values()]


def test_the_key_is_offered_in_text_fields_only(stevia):
    steps = ["surface", "enabled:1"]
    for p in PURPOSES:
        steps += [f"field:active=1,purpose={purpose(p)},hint=0", "state"]
    r = run(stevia, *steps)
    assert r.problems() == []
    offered = dict(zip(PURPOSES, shown(r)))
    assert offered == {p: p in ("normal", "alpha", "name") for p in PURPOSES}
    # What the osks show follows
    keys = [s["shown"] == "1" for s in r.states("key")]
    assert keys == shown(r)


@pytest.mark.parametrize("hint,offered", [
    (0, True),
    (HINT_COMPLETION | HINT_SPELLCHECK, True),
    (HINT_HIDDEN_TEXT, False),
    (HINT_SENSITIVE_DATA, False),
    (HINT_HIDDEN_TEXT | HINT_SENSITIVE_DATA | HINT_COMPLETION, False),
])
def test_fields_for_secrets_get_no_key(stevia, hint, offered):
    r = run(stevia, "surface", "enabled:1",
            f"field:active=1,purpose={purpose('name')},hint={hint:#x}", "state")
    assert r.problems() == []
    assert shown(r) == [offered]


def test_the_setting_switches_the_key_at_once(stevia):
    r = run(stevia, "surface", "field:active=1,purpose=0", "state", "enabled:1", "state",
            "all-rows", "enabled:0", "state", "all-rows")
    assert r.problems() == []
    assert shown(r) == [False, True, False]
    lines_on, lines_off = r.block("all-rows"), r.block("all-rows", 1)
    split_on = lines_on.index("osk terminal")
    assert mic_widths(lines_on[:split_on]) and set(mic_widths(lines_on[:split_on])) == {1.0}
    # Never in the terminal layout
    assert set(mic_widths(lines_on[split_on:])) == {0.0}
    assert set(mic_widths(lines_off)) == {0.0}


def test_the_key_is_there_without_a_field_when_the_keyboard_is_opened_by_hand(stevia):
    r = run(stevia, "surface", "enabled:1", "state",
            f"field:active=1,purpose={purpose('password')}", "state", "field:active=0", "state")
    assert r.problems() == []
    assert shown(r) == [True, False, True]


def test_without_the_dictation_schema_there_is_no_key_and_no_call(stevia):
    r = run(stevia, "surface", "field:active=1,purpose=0", "state", "action:dictate",
            "action:dictate-press", "wait:100", "state", schemas="no-dictate")
    assert r.problems() == []
    assert shown(r) == [False, False]
    assert r.states("dictation")[-1]["on"] == "0"
    assert calls(r) == []


def test_without_a_session_bus_there_is_no_key(stevia):
    r = run(stevia, "surface", "enabled:1", "field:active=1,purpose=0", "state", service=False,
            bus=False)
    assert shown(r) == [False]
    assert [p for p in r.problems() if "dictation" in p] == \
        [p for p in r.problems() if p.startswith("WARNING pos-input-surface: No session bus")]
    assert len(r.problems()) >= 1


# The key vanished on the phone after a fresh install: plinius-dictate's own default is off and
# nothing switched it on. The image brings the speech model (plinius-dictate-models), whose
# override switches dictation on.
STARTUP_CRITICAL = ("CRITICAL pos-input-surface: pos_input_method_get_active: assertion "
                    "'POS_IS_INPUT_METHOD (self)' failed")


def test_with_the_shipped_settings_a_text_field_has_the_key(stevia):
    overrides = [f.name for f in stevia_harness.installed_overrides()]
    assert "60_plinius-dictate-models.gschema.override" in overrides
    r = run(stevia, "surface", f"field:active=1,purpose={purpose('normal')}", "state",
            "all-rows", schemas="shipped")
    # The known one, see test_starting_with_dictation_on_logs_no_critical
    assert [p for p in r.problems() if p != STARTUP_CRITICAL] == []
    assert shown(r) == [True]
    assert r.states("key")[-1]["shown"] == "1"
    lines = r.block("all-rows")
    assert set(mic_widths(lines[:lines.index("osk terminal")])) == {1.0}


def test_plinius_dictate_alone_leaves_dictation_off(stevia):
    r = run(stevia, "surface", "field:active=1,purpose=0", "state")
    assert r.problems() == []
    assert shown(r) == [False]


def test_starting_with_dictation_on_logs_no_critical(stevia):
    r = run(stevia, "enabled:1", "surface", "state")
    assert shown(r) == [True]
    assert r.problems() == []


# ----- The dictation client (0002, 0009, 0012, 0013) -----

ON = ["surface", "enabled:1"]
FIELD = "field:active=1,purpose=0"


def commits(result):
    return [line[len("commit "):] for line in result.lines if line.startswith("commit ")]


def test_a_tap_starts_and_a_second_tap_stops(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "state", "wait:100", "emit:StateChanged:listening",
            "state", "tap", "wait:100", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    on, confirmed, off = r.states("dictation")
    # Lit at once, with the arc turning until the service tells what it does
    assert on["on"] == "1" and on["activity"] == "loading"
    assert confirmed["on"] == "1"
    assert off["on"] == "0"
    assert [s["lit"] for s in r.states("key")] == ["1", "1", "0"]


@pytest.mark.parametrize("text,cursor,recognized,committed", [
    ("Hello", 5, "world", " world"),
    ("Hello ", 6, "world", "world"),
    ("", 0, "World", "World"),
    ("Hello", 5, ", right", ", right"),
    ("Hello", 0, "Oh", "Oh"),
    ("Grüße", len("Grüße".encode()), "ja", " ja"),
    ("Line\n", 5, "next", "next"),
])
def test_recognized_text_goes_into_the_field_with_a_space_where_needed(stevia, text, cursor,
                                                                        recognized, committed):
    r = run(stevia, *ON, f"field:active=1,purpose=0,text={text},cursor={cursor}", "visible:1",
            "tap", "wait:50", f"emit:Text:{recognized}")
    assert r.problems() == []
    assert commits(r) == [committed]


def test_text_of_the_last_words_after_stopping_still_goes_into_the_field(stevia):
    r = run(stevia, *ON, f"{FIELD},text=One,cursor=3", "visible:1", "tap", "wait:50", "tap",
            "wait:50", "emit:Activity:recognizing", "state", "emit:Text:two", "emit:Activity:idle",
            "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert commits(r) == [" two"]
    # Unlit, but the arc turns until the last words arrived
    recognizing, idle = r.states("key")
    assert recognizing["lit"] == "0" and recognizing["activity"] == "4"
    assert idle["activity"] == "0"


def test_leaving_the_field_stops_and_drops_later_text(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:50", "field:active=0", "wait:50",
            "emit:Text:lost", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert commits(r) == []
    assert "typed" not in r.text
    assert r.states("dictation")[-1]["on"] == "0"


def test_a_password_field_hides_the_key_and_stops_listening(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:50",
            f"field:active=1,purpose={purpose('password')}", "wait:50", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert shown(r) == [False]
    assert r.states("key")[-1]["shown"] == "0"


def test_switching_dictation_off_while_listening_stops(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:50", "enabled:0", "wait:50", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert r.states("dictation")[-1] == {"shown": "0", "on": "0", "accept": "1", "held": "0",
                                         "activity": "loading"}


def test_hiding_the_keyboard_stops_listening(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:50", "visible:0", "wait:50", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert r.states("dictation")[-1]["on"] == "0"


def test_the_service_stopping_by_itself_puts_the_key_out(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:50", "emit:StateChanged:listening",
            "state", "emit:StateChanged:idle", "state", "tap", "wait:50")
    assert r.problems() == []
    listening, stopped = r.states("dictation")
    assert listening["on"] == "1" and stopped["on"] == "0"
    assert [s["lit"] for s in r.states("key")] == ["1", "0"]
    # The next tap starts again
    assert calls(r) == ["Start", "Start"]


def test_a_failed_start_puts_the_key_out(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "start-reply:error", "tap", "wait:100", "state",
            "emit:Text:late")
    assert r.problems() == ["WARNING pos-input-surface: Starting dictation failed: "
                            "GDBus.Error:org.plinius.Dictate1.Error.Microphone: No microphone"]
    assert r.states("dictation")[-1] == {"shown": "1", "on": "0", "accept": "0", "held": "0",
                                         "activity": "idle"}
    assert r.states("key")[-1]["lit"] == "0"
    assert commits(r) == []


def test_without_the_service_the_key_goes_out_again(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:100", "state", service=False)
    assert len(r.problems()) == 1
    assert r.problems()[0].startswith("WARNING pos-input-surface: Starting dictation failed: "
                                      "GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown")
    assert r.states("dictation")[-1]["on"] == "0"


def test_the_key_shows_the_activity_and_level_of_the_service(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:50", "emit:Activity:listening",
            "emit:Level:0.5", "state", "emit:Activity:speech", "emit:Level:2", "state",
            "emit:Activity:idle", "state")
    assert r.problems() == []
    listening, speech, idle = r.states("key")
    assert (listening["activity"], listening["level"]) == ("2", "0.50")
    assert (speech["activity"], speech["level"]) == ("3", "1.00")
    assert (idle["activity"], idle["level"]) == ("0", "0.00")
    assert [s["activity"] for s in r.states("dictation")] == ["listening", "speech", "idle"]


def test_the_action_without_a_press_switches_on_and_off(stevia):
    # Activated without the key going down (not by touch): a plain toggle
    r = run(stevia, *ON, FIELD, "visible:1", "action:dictate", "wait:50", "state",
            "action:dictate", "wait:50", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert [s["on"] for s in r.states("dictation")] == ["1", "0"]


def test_signals_with_unexpected_arguments_are_ignored(stevia):
    r = run(stevia, *ON, f"{FIELD},text=A,cursor=1", "visible:1", "tap", "wait:50",
            "emit:Text:int:1", "emit:StateChanged:int:1", "emit:Activity:int:1",
            "emit:Level:int:1", "state")
    assert r.problems() == []
    assert commits(r) == []
    assert r.states("dictation")[-1]["on"] == "1"
    assert r.states("dictation")[-1]["activity"] == "loading"
    assert feedback(r.lines) == []


# ----- Holding the key (0012) -----

def test_holding_the_key_listens_until_it_is_let_go(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "press", "wait:500", "release", "wait:150",
            "state", "wait:500", "state")
    assert r.problems() == []
    # Start on the press; Stop only a moment after letting go, so the last syllable counts
    assert r.index_of("call Stop") > r.index("state")
    assert calls(r) == ["Start", "Stop"]
    held, after = r.states("dictation")
    assert held["on"] == "1" and after["on"] == "0"


def test_a_short_tap_leaves_the_microphone_on(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:800", "state")
    assert r.problems() == []
    assert calls(r) == ["Start"]
    assert r.states("dictation")[-1]["on"] == "1"


def test_grabbing_the_key_again_right_after_letting_go_goes_on_listening(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "press", "wait:500", "release", "wait:100",
            "press", "wait:500", "state", "release", "wait:600", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    regrabbed, released = r.states("dictation")
    assert regrabbed["on"] == "1" and released["on"] == "0"
    assert r.index_of("call Stop") > r.index("state")


def test_sliding_off_a_held_key_stops_at_once(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "press", "wait:200", "slide: ", "wait:100",
            "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    assert r.states("dictation")[-1]["on"] == "0"
    # Sliding typed nothing
    assert commits(r) == []


def test_sliding_off_while_switching_off_by_tap_changes_nothing(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "tap", "wait:100", "press", "slide: ",
            "wait:100", "state")
    assert r.problems() == []
    assert calls(r) == ["Start"]
    assert r.states("dictation")[-1]["on"] == "1"


def test_a_stop_before_the_service_answered_is_sent_once_it_did(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "start-reply:delay=400", "tap", "tap", "wait:150",
            "state", "wait:600", "state")
    assert r.problems() == []
    assert calls(r) == ["Start", "Stop"]
    # Not while Start() is unanswered: a Stop() then would find no session
    assert r.index_of("call Stop") > r.index("state")
    assert [s["on"] for s in r.states("dictation")] == ["0", "0"]


def test_switched_off_and_on_again_before_the_answer_stays_one_session(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "start-reply:delay=300", "tap", "tap", "tap",
            "wait:600", "state")
    assert r.problems() == []
    assert calls(r) == ["Start"]
    assert r.states("dictation")[-1]["on"] == "1"


# ----- The buzz (0013) -----

def feedback(lines):
    return [line for line in lines if line.startswith("feedback ")]


def test_switching_on_buzzes_with_the_first_sound_not_on_the_press(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "press", "wait:50", "emit:Activity:listening",
            "emit:Level:0.1", "emit:Level:0.3", "release", "tap")
    assert r.problems() == []
    press, level1, level2, release, tap = (r.block(s) for s in (
        "press", "emit:Level:0.1", "emit:Level:0.3", "release", "tap"))
    assert feedback(press) == []
    assert feedback(level1) == ["feedback key-pressed"]
    assert feedback(level2) == feedback(release) == []
    # Switching off is an ordinary key press
    assert feedback(tap) == ["feedback key-pressed"]


def test_a_microphone_that_never_delivers_never_buzzes(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "start-reply:error", "tap", "wait:100",
            "emit:Level:0.5")
    assert feedback(r.lines) == []


def test_other_keys_still_buzz_on_the_press(stevia):
    r = run(stevia, *ON, FIELD, "visible:1", "press: ", "release: ")
    assert r.problems() == []
    assert feedback(r.block("press: ")) == ["feedback key-pressed"]
    assert commits(r) == [" "]


# ----- Without a text field: typed through the virtual keyboard (0008) -----

def typed(result):
    return [re.match(r"typed \[(.*)\] keymaps=(\d+)$", line, re.S).group(1)
            for line in result.lines if line.startswith("typed ")]


def test_without_a_field_the_text_is_typed_and_the_layout_comes_back(stevia):
    r = run(stevia, *ON, "visible:1", "tap", "wait:50", "emit:Text:Hello", "emit:Text:wörld",
            'emit:Text:"ok" ÄÖÜ!', "emit:Text:, done", "wait:300", "typed")
    assert r.problems() == []
    assert commits(r) == []
    # A space only between utterances, and not before punctuation
    assert typed(r) == ['Hello wörld"ok" ÄÖÜ!, done']
    keymaps = [line for line in r.lines if line.startswith("keymap ")]
    assert keymaps[0] == keymaps[-1] == "keymap layout"
    assert "keymap other" in keymaps


def test_a_long_text_with_many_characters_is_typed_in_several_keymaps(stevia):
    text = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789äöüßÄÖÜ"
    assert len(set(text)) > 64
    r = run(stevia, *ON, "visible:1", "tap", "wait:50", f"emit:Text:{text}", "wait:300",
            "typed")
    assert r.problems() == []
    assert typed(r) == [text]
    assert r.block(f"emit:Text:{text}").count("keymap other") == 2


def test_control_characters_are_not_typed(stevia):
    r = run(stevia, *ON, "visible:1", "tap", "wait:50", "emit:Text:\n", "wait:300", "typed",
            "emit:Text:one\ttwo", "wait:300", "typed")
    assert r.problems() == []
    # Nothing for a line break alone; the space is the one between two utterances
    assert typed(r) == ["", " onetwo"]


def test_text_for_a_hidden_keyboard_is_dropped(stevia):
    r = run(stevia, *ON, "visible:1", "tap", "wait:50", "visible:0", "emit:Text:gone",
            "wait:300", "typed")
    assert r.problems() == []
    assert typed(r) == [""]
    assert calls(r) == ["Start", "Stop"]


def test_the_keyboard_going_away_while_starting_leaves_nothing_behind(stevia):
    # A service that never answers Start(): the call is cancelled with the keyboard
    r = run(stevia, *ON, FIELD, "visible:1", "start-reply:never", "tap", "state", "destroy",
            "emit-unheard:Text:late", "emit-unheard:Activity:idle")
    assert r.problems() == []
    assert r.states("dictation") == [{"shown": "1", "on": "1", "accept": "1", "held": "0",
                                      "activity": "loading"}]
    assert "destroyed" in r.lines
    assert commits(r) == []
