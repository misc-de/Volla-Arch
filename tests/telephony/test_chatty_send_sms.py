# chatty-plinius 0003: the voice assistant sends an SMS through Chatty, nobody else may.
#
# Chatty used to export app.send-sms, so every program on the session bus could send an SMS
# through it (org.gtk.Actions.Activate). Now org.plinius.Chatty1.SendSms (number, text) does it,
# only for a caller under the AppArmor profile plinius.ai; everyone else gets
# org.plinius.Chatty1.Error.NotAllowed and nothing is sent.
#
# The interface of chatty-application.c of the prepared tree (from the source cache) runs in
# tests/telephony/c/chatty_sms_harness.c as a GApplication on a bus of the test's own; the modem
# account and the chat print what they are asked to do. The AppArmor label comes from the bus's
# real GetConnectionCredentials answer, replaced by the one the test gives.

import os
import re
from pathlib import Path

import pytest
from gi.repository import GLib

from app_bus import App, Bus, remote_error
from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HERE = Path(__file__).resolve().parent
CHATTY = PKG / "chatty-plinius"
APP_ID = "org.plinius.TestChatty"
SMS_IF = "org.plinius.Chatty1"


def function(text, head):
    i = text.index(head)
    return text[i:text.index("\n}\n", i) + 3]


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("chatty-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return (work / "src" / "Chatty" / "src" / "chatty-application.c").read_text()


@pytest.fixture(scope="module")
def harness(source, tmp_path_factory):
    d = tmp_path_factory.mktemp("chatty-sms")
    start = source.index("/*\n * org.plinius.Chatty1.SendSms")
    end = source.index("\n", source.index("send_sms_vtable = {")) + 1
    code = "\n".join((
        source[start:end],
        function(source, "static gboolean\nchatty_application_dbus_register ("),
        function(source, "static void\nchatty_application_dbus_unregister ("),
    ))
    (d / "chatty_sms_code.c").write_text(code)
    return compile_c(d / "chatty_sms_harness", [HERE / "c" / "chatty_sms_harness.c"], flags=[f"-I{d}"],
                     pkgs=["gio-2.0", "gio-unix-2.0"])


@pytest.fixture
def chatty(harness, tmp_path):
    bus = Bus(tmp_path)
    started = []

    def start(**env):
        started.append(App(bus, harness, APP_ID, tmp_path, **env))
        return started[-1]
    yield start
    for app in started:
        if app.proc.poll() is None:
            app.proc.kill()
            app.proc.wait()
    bus.stop()


def send(app, number, text):
    return app.call(SMS_IF, "SendSms", GLib.Variant("(ss)", (number, text)))


def refused(app, number, text):
    with pytest.raises(GLib.Error) as e:
        send(app, number, text)
    return remote_error(e.value)


@pytest.mark.parametrize("label", ["plinius.ai (enforce)", "plinius.ai (complain)"])
def test_the_assistant_sends_as_one_typed_in_the_chat(chatty, label):
    app = chatty(HARNESS_LABEL=label)
    assert send(app, "+49 170 222", "Komme später.") == ()
    assert app.events() == [f"credentials {os.getpid()}", "send +49 170 222: Komme später."]


@pytest.mark.parametrize("label", [None, "none", "unconfined", "plinius.chatty (enforce)", "plinius.ai-x (enforce)",
                                   "xplinius.ai (enforce)", "-"],
                         ids=["the bus's own", "no label", "unconfined", "another profile", "a longer name",
                              "a prefix", "the bus failed"])
def test_everyone_else_is_refused_and_nothing_is_sent(chatty, label):
    app = chatty(**({"HARNESS_LABEL": label} if label else {}))
    assert refused(app, "+49 900 1", "Hallo") == "org.plinius.Chatty1.Error.NotAllowed"
    # The credentials of the caller were asked for, not those of Chatty
    assert app.events() == [f"credentials {os.getpid()}"]


@pytest.mark.parametrize("modem", ["none", "offline"])
def test_without_a_connected_modem_it_says_so(chatty, modem):
    app = chatty(HARNESS_LABEL="plinius.ai (enforce)", HARNESS_MODEM=modem)
    assert refused(app, "0170123", "Bin da") == "org.plinius.Chatty1.Error.NoModem"
    assert not [e for e in app.events() if e.startswith("send")]


@pytest.mark.parametrize("number, text", [("0170123", ""), ("", "Hallo"), ("0170 1,0170 2", "Hallo"),
                                          ("Anna", "Hallo")],
                         ids=["empty text", "no number", "two numbers", "a name"])
def test_not_one_number_or_no_text_is_not_sent(chatty, number, text):
    app = chatty(HARNESS_LABEL="plinius.ai (enforce)")
    assert refused(app, number, text) == "org.freedesktop.DBus.Error.InvalidArgs"
    assert not [e for e in app.events() if e.startswith("send")]


def test_send_sms_takes_a_number_and_a_text(chatty):
    app = chatty(HARNESS_LABEL="plinius.ai (enforce)")
    with pytest.raises(GLib.Error) as e:
        app.call(SMS_IF, "SendSms", GLib.Variant("(s)", ("0170123",)))
    assert remote_error(e.value) == "org.freedesktop.DBus.Error.InvalidArgs"
    assert app.events() == []


def test_no_action_sends_any_more(source):
    """GApplication exports every app action to the session bus: none of them may send."""
    entries = source[source.index("static const GActionEntry app_entries[]"):]
    entries = entries[:entries.index("};")]
    assert re.findall(r'\{ "([\w-]+)"', entries) == ["about", "help", "open-chat", "show-window"]
    assert "send-sms" not in source and "chatty_chat_send_message_async" in source


def test_pkgbuild_applies_the_patches_in_order():
    pkgbuild = (CHATTY / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d Chatty -Np1 -i "\$srcdir/(\d{4}-[^"]+)"', pkgbuild)
    assert applied == sorted(p.name for p in CHATTY.glob("*.patch"))
    assert applied[-1].startswith("0003-application-Send-an-SMS")
