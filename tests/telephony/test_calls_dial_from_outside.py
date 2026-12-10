# gnome-calls-plinius 0006: what other programs may make GNOME Calls dial.
#
# Any program on the session bus could make Calls dial or send a USSD code: a tel: URI, app.dial
# and app.dial-tel over org.gtk.Actions or org.freedesktop.Application, --dial. Now such a request
# only puts the number into the dial pad and shows the window; the person taps Call (an emergency
# number too). Inside Calls the call buttons of contacts and the history still dial.
# org.plinius.Calls1.Dial dials at once, only for a caller under the AppArmor profile plinius.ai.
#
# The functions of calls-application.c and calls-manager.c of the prepared tree (from the source
# cache) run in tests/telephony/c/calls_dial_harness.c as a GApplication on a bus of the test's
# own; the window and the origins print what they are asked to do. The AppArmor label comes from
# the bus's real GetConnectionCredentials answer, replaced by the one the test gives.

import os
import re
from pathlib import Path

import pytest
from gi.repository import GLib

from app_bus import App, Bus, remote_error, run_local
from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HERE = Path(__file__).resolve().parent
CALLS = PKG / "gnome-calls-plinius"
APP_ID = "org.plinius.TestCalls"
ACTIONS, FDO_APP = "org.gtk.Actions", "org.freedesktop.Application"
DIAL_IF = "org.plinius.Calls1"
NOT_ALLOWED = "org.plinius.Calls1.Error.NotAllowed"


def function(text, head):
    """A C function from its return type line and name up to its closing brace."""
    i = text.index(head)
    return text[i:text.index("\n}\n", i) + 3]


def region(text, start, last_head):
    """From start up to the end of the function last_head."""
    i = text.index(start)
    return text[i:text.index("\n}\n", text.index(last_head, i)) + 3]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("gnome-calls-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "calls"


@pytest.fixture(scope="module")
def harness(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("calls-dial")
    app = (prepared / "src/calls-application.c").read_text()
    manager = (prepared / "src/calls-manager.c").read_text()
    code = "\n".join((
        region(app, "/*\n * What other programs ask for", "calls_application_is_from_outside (CallsApplication"),
        region(app, "#define DIALLING", "dial_action (GSimpleAction"),
        function(app, "static int\ncalls_application_command_line ("),
        function(app, "static void\nactivate ("),
        function(app, "static void\napp_open ("),
        function(manager, "static void\non_dial_protocol_activated ("),
    ))
    (d / "calls_dial_code.c").write_text(code)
    return compile_c(d / "calls_dial_harness", [HERE / "c" / "calls_dial_harness.c"], flags=[f"-I{d}"],
                     pkgs=["gio-2.0", "gio-unix-2.0"])


@pytest.fixture
def bus(tmp_path):
    b = Bus(tmp_path)
    yield b
    b.stop()


@pytest.fixture
def calls(harness, bus, tmp_path):
    """Calls on the bus as nobody special: no label in the bus's answer about the caller."""
    started = []

    def start(**env):
        # Started without arguments it shows its window
        started.append(App(bus, harness, APP_ID, tmp_path, started=["present"], **env))
        return started[-1]
    yield start
    for app in started:
        if app.proc.poll() is None:
            app.proc.kill()
            app.proc.wait()


def activate(app, action, target):
    app.call(ACTIONS, "Activate", GLib.Variant("(sava{sv})", (action, [target], {})))


# --- requests from other programs only fill in the dial pad --------------------------------------

@pytest.mark.parametrize("number", ["+49 900 1234567", "*100#", "112"],
                         ids=["premium number", "USSD code", "emergency number"])
def test_app_dial_over_d_bus_only_fills_in_the_dial_pad(calls, number):
    app = calls()
    activate(app, "dial", GLib.Variant("s", number))
    events = app.events()
    shown = re.sub(r"[\s]", "", number)
    assert events == [f"show {shown}", "present"]


def test_activate_action_of_freedesktop_application_too(calls):
    app = calls()
    app.call(FDO_APP, "ActivateAction", GLib.Variant("(sava{sv})", ("dial", [GLib.Variant("s", "tel:0900-123")], {})))
    assert app.events() == ["show 0900123", "present"]


def test_the_history_s_dial_tel_from_outside_does_not_reach_the_origin(calls):
    app = calls()
    activate(app, "dial-tel", GLib.Variant("(ss)", ("+4990012345", "sim")))
    assert app.events() == ["show +4990012345", "present"]


def test_a_sip_address_from_outside_waits_in_the_dial_pad_too(calls):
    app = calls()
    activate(app, "dial", GLib.Variant("s", "sip:///alice@example.org"))
    assert app.events() == ["show sip:alice@example.org", "present"]


def test_a_tel_uri_opened_fills_in_the_dial_pad(calls):
    app = calls()
    app.call(FDO_APP, "Open", GLib.Variant("(asa{sv})", (["tel:+49%20900%201234"], {})))
    assert app.events() == ["present", "show +499001234", "present"]


def test_what_cannot_be_opened_is_said_and_not_dialled(calls):
    app = calls()
    app.call(FDO_APP, "Open", GLib.Variant("(asa{sv})", (["mailto:a@example.org"], {})))
    assert app.events() == ["message Don't know how to open `mailto:a@example.org'"]


def test_a_second_start_with_dial_or_a_tel_uri_fills_in_the_dial_pad(calls):
    app = calls()
    app.second("--dial", "+49 900 1")
    app.second("tel:+499002")
    events = app.events()
    assert "show +499001" in events and "show +499002" in events
    assert not [e for e in events if e.startswith(("dial", "origin-dial"))]


def test_an_invalid_tel_uri_is_neither_dialled_nor_shown(calls):
    app = calls()
    activate(app, "dial", GLib.Variant("s", "tel:"))
    activate(app, "dial", GLib.Variant("s", "0900 call me"))
    assert app.events() == ["message Tried dialing invalid tel URI `tel:'"]


@pytest.mark.parametrize("args, shown", [(["--dial", "+49 900 1"], "show +499001"),
                                         (["tel:+499002"], "show +499002"),
                                         (["sips:bob@example.org"], "show sips:bob@example.org")])
def test_the_first_start_with_dial_or_a_uri_fills_in_the_dial_pad(harness, bus, tmp_path, args, shown):
    """No D-Bus in between: the command line of the program's own start is from outside too."""
    events = run_local(harness, bus, APP_ID, tmp_path, *args)
    assert shown in events and "present" in events
    assert not [e for e in events if e.startswith(("dial", "origin-dial"))]


def test_inside_calls_the_call_buttons_still_dial(harness, bus, tmp_path):
    """A contact's call button (app.dial) and the history's (app.dial-tel with the SIM it came in on)."""
    events = run_local(harness, bus, APP_ID, tmp_path, HARNESS_LOCAL="+49 170 1")
    assert events[:2] == ["dial +491701", "origin-dial +49 170 1"]
    assert not [e for e in events if e.startswith("show")]


# --- org.plinius.Calls1.Dial: at once, for the voice assistant only --------------------------------

@pytest.mark.parametrize("label", ["plinius.ai (enforce)", "plinius.ai (complain)", "plinius.ai"])
def test_the_assistant_dials_at_once(calls, label):
    app = calls(HARNESS_LABEL=label)
    assert app.call(DIAL_IF, "Dial", GLib.Variant("(s)", ("+49 170 1234567",))) == ()
    assert app.events() == [f"credentials {os.getpid()}", "present", "dial +491701234567"]


def test_the_assistant_sends_a_ussd_code_as_a_dial(calls):
    """calls_main_window_dial tells a USSD code from a number and sends it."""
    app = calls(HARNESS_LABEL="plinius.ai (enforce)")
    app.call(DIAL_IF, "Dial", GLib.Variant("(s)", ("*100#",)))
    assert app.events()[-1] == "dial *100#"


@pytest.mark.parametrize("label", [None, "none", "unconfined", "plinius.chatty (enforce)", "plinius.ai-x (enforce)",
                                   "plinius.aix", "xplinius.ai (enforce)", "plinius.ai (enforce", "-"],
                         ids=["the bus's own", "no label", "unconfined", "another profile", "a longer name",
                              "a longer name, no mode", "a prefix", "no closing parenthesis", "the bus failed"])
def test_everyone_else_is_refused_and_nothing_is_dialled(calls, label):
    app = calls(**({"HARNESS_LABEL": label} if label else {}))
    with pytest.raises(GLib.Error) as e:
        app.call(DIAL_IF, "Dial", GLib.Variant("(s)", ("+49 900 1234567",)))
    assert remote_error(e.value) == NOT_ALLOWED
    # The credentials of the caller were asked for, not those of Calls
    assert app.events() == [f"credentials {os.getpid()}"]


def test_the_assistant_gets_an_error_for_what_is_no_number(calls):
    app = calls(HARNESS_LABEL="plinius.ai (enforce)")
    with pytest.raises(GLib.Error) as e:
        app.call(DIAL_IF, "Dial", GLib.Variant("(s)", ("call mum",)))
    assert remote_error(e.value) == "org.freedesktop.DBus.Error.InvalidArgs"
    assert [e for e in app.events() if e.startswith("dial")] == []


def test_dial_takes_exactly_one_string(calls):
    app = calls(HARNESS_LABEL="plinius.ai (enforce)")
    with pytest.raises(GLib.Error) as e:
        app.call(DIAL_IF, "Dial", GLib.Variant("(ss)", ("1", "2")))
    assert remote_error(e.value) == "org.freedesktop.DBus.Error.InvalidArgs"
    assert app.events() == []


# --- the package ---------------------------------------------------------------------------------

def test_pkgbuild_applies_the_patch_after_the_others():
    pkgbuild = (CALLS / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d calls -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied == ["0001", "0002", "0003", "0004", "0005", "0006"]
    patch = next(CALLS.glob("0006-*.patch"))
    assert patch.name in pkgbuild


def test_only_the_new_call_box_dials_what_comes_from_outside(prepared):
    """In calls-application.c only dial_target calls calls_main_window_dial, and only with at_once:
    a new path for requests from outside cannot dial past it."""
    app = (prepared / "src/calls-application.c").read_text()
    assert app.count("calls_main_window_dial (") == 1  # in dial_target, behind at_once
    assert "open_target (self, arg, FALSE)" in app
    assert '"dial", g_variant_new_string (arg)' not in app
