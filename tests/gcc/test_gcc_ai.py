# The AI panel (cc-ai-panel.c): the voice assistant of plinius-ai on and off (its user unit through a
# fake systemctl that makes or removes the link "systemctl enable" makes), the language model it
# keeps in memory (a file in the test's home), how it talks and which data it may use: the settings
# org.plinius.ai (pkgbuilds/plinius-ai/org.plinius.ai.gschema.xml, compiled into the session's schemas).

import os

import pytest

from fake_programs import Programs
from fake_schemas import schemas_without
from gcc_harness import (build_panel, call, dump, gcc_session, gcc_world, select,  # noqa: F401
                         set_active, settle, wait)

SCHEMA = "org.plinius.ai"
UNIT = "plinius-ai-assistant.service"
GB = 1000 * 1000 * 1000

GLUE = r'''
#include "gcc_driver.h"
#include "cc-ai-panel.h"

GType gcc_test_panel_get_type (void);

CcPanel *
gcc_test_create_panel (GccTest *t)
{
    /* Without plinius-ai's schema the panel cannot be made: only the listing is asked */
    if (!g_strcmp0 (gcc_test_param (t, "panel"), "none"))
        return g_object_new (gcc_test_panel_get_type (), "window", t->window, NULL);
    return g_object_new (CC_TYPE_AI_PANEL, "window", t->window, NULL);
}

void
gcc_test_setup (GccTest *t)
{
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (!g_str_equal (name, "static_init"))
        return FALSE;
    cc_ai_panel_static_init_func ();
    json_builder_add_null_value (result);
    return TRUE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("ai"), "ai", ["cc-ai-panel.c"], GLUE)


@pytest.fixture(scope="module")
def no_ai_schemas(gcc_session, tmp_path_factory):
    return schemas_without(gcc_session, tmp_path_factory.mktemp("ai-schemas"), SCHEMA)


class Phone:
    def __init__(self, world):
        self.world = world
        self.link = world.home / ".config/systemd/user/graphical-session.target.wants" / UNIT
        self.models = world.home / ".local/share/plinius-ai/models"
        self.progs = Programs(world.tmp / "programs")
        self.progs.program(world.fake_bin.path / "systemctl")
        self.progs.rule("systemctl", ["--user", "enable", "--now", UNIT], write={str(self.link): ""})
        self.progs.rule("systemctl", ["--user", "disable", "--now", UNIT], remove=[str(self.link)])

    def enabled(self, on=True):
        self.link.parent.mkdir(parents=True, exist_ok=True)
        if on:
            self.link.write_text("")
        elif self.link.exists():
            self.link.unlink()

    def model(self, name="gemma-4-E2B_q4_0-it.gguf", size=3 * GB + 349516256, link=True):
        """The model file somewhere in the home, assistant.gguf a link to it (or the file itself)"""
        store = self.world.home / "aimess/models"
        store.mkdir(parents=True, exist_ok=True)
        self.models.mkdir(parents=True, exist_ok=True)
        target = store / name if link else self.models / "assistant.gguf"
        with open(target, "wb") as f:
            f.truncate(size)  # sparse: the size counts, not the bytes
        if link:
            os.symlink(target, self.models / "assistant.gguf")
        return target


@pytest.fixture
def phone(gcc_world):
    return Phone(gcc_world)


def get(key):
    return {"op": "gsettings_get", "schema": SCHEMA, "key": key, "label": key}


def put(key, value):
    return {"op": "gsettings_set", "schema": SCHEMA, "key": key, "value": value}


def switch(s, title):
    return s.one(type="AdwSwitchRow", text=title)


def combo(s, title):
    return s.one(type="AdwComboRow", text=title)


ASSISTANT = "Voice Assistant"
FOLLOW = "Wait for Follow-up Questions"
LOCK = "On the Lock Screen"


@pytest.mark.parametrize("with_schema, shown", [(True, "visible"), (False, "hidden")])
def test_listed_only_with_plinius_ai(program, gcc_world, no_ai_schemas, with_schema, shown):
    if not with_schema:
        gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(no_ai_schemas)
    r = gcc_world.run(program, [call("static_init")], params={} if with_schema else {"panel": "none"})
    assert r.visibility == {"ai": shown}


def test_page_with_the_assistant_off_and_a_model(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    groups = s.find(type="AdwPreferencesGroup")
    assert groups[0]["subtitle"] == (
        "Speech and answers are worked out on the phone. Conversations stay in the Assistant app; only the online sources switched on below use the internet.")
    assert [g.get("text") for g in groups] == [None, "Conversation", "Access to Your Data", "Online Sources"]
    sw = switch(s, ASSISTANT)
    assert sw["active"] is False and sw.get("sensitive", True) is True
    assert sw["subtitle"] == "Off: the button does what is set for it"
    # The model's name, and its file plus 2.7 GB that stay in memory with it
    assert s.one(type="AdwActionRow", text="Language Model")["subtitle"] == (
        "gemma-4-E2B_q4_0-it\nKeeps 6.0\xa0GB of memory while the assistant is on")
    # The settings' defaults
    assert switch(s, FOLLOW)["active"] is True
    assert switch(s, FOLLOW)["subtitle"].startswith("After a list of appointments the microphone stays open")
    assert switch(s, LOCK)["active"] is True
    assert combo(s, "Form of Address")["selected_text"] == "Automatic"
    assert combo(s, "Language")["selected_text"] == "Automatic"
    assert [i for i in combo(s, "Language")["items"]] == ["Automatic", "Deutsch", "English", "Français"]
    assert not phone.progs.calls("systemctl")
    assert not r.warnings()


def test_assistant_on_says_how_to_use_it(program, gcc_world, phone):
    phone.model(link=False)
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    assert switch(s, ASSISTANT)["active"] is True
    assert switch(s, ASSISTANT)["subtitle"] == "Press the assistant button and speak"
    assert s.one(type="AdwActionRow", text="Language Model")["subtitle"].startswith("assistant\n")


def test_without_a_model_the_switch_only_turns_off(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("off")])
    sw = switch(r.dump("off"), ASSISTANT)
    assert sw["active"] is False and sw.get("sensitive") is False and sw["subtitle"] == "Needs a language model"
    assert r.dump("off").one(type="AdwActionRow", text="Language Model")["subtitle"] == "Not installed"
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("on")])
    sw = switch(r.dump("on"), ASSISTANT)
    assert sw["active"] is True and sw.get("sensitive", True) is True


def test_a_dangling_link_is_no_model(program, gcc_world, phone):
    phone.model().unlink()
    r = gcc_world.run(program, [settle(), dump("page")])
    assert r.dump("page").one(type="AdwActionRow", text="Language Model")["subtitle"] == "Not installed"


def test_switch_enables_and_disables_the_unit(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(800),
                                dump("on"), set_active(False, type="AdwSwitchRow", text=ASSISTANT), wait(800),
                                dump("off")])
    assert phone.progs.calls("systemctl") == [["--user", "enable", "--now", UNIT],
                                              ["--user", "disable", "--now", UNIT]]
    assert switch(r.dump("on"), ASSISTANT)["active"] is True
    assert switch(r.dump("on"), ASSISTANT)["subtitle"] == "Press the assistant button and speak"
    assert switch(r.dump("off"), ASSISTANT)["active"] is False and not phone.link.exists()
    assert not r.warnings()


def test_switch_waits_for_systemctl(program, gcc_world, phone):
    phone.model()
    phone.progs.rule("systemctl", ["--user", "enable", "--now", UNIT], first=True, sleep=1,
                     write={str(phone.link): ""})
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(300),
                                dump("busy"), wait(1500), dump("done")])
    assert switch(r.dump("busy"), ASSISTANT).get("sensitive") is False
    assert switch(r.dump("done"), ASSISTANT).get("sensitive", True) is True


def test_switch_that_systemctl_refuses_goes_back(program, gcc_world, phone):
    phone.model()
    phone.progs.rule("systemctl", ["--user", "enable", "--now", UNIT], first=True, code=1)
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(800),
                                dump("after")])
    assert switch(r.dump("after"), ASSISTANT)["active"] is False
    warnings = [m["message"] for m in r.warnings()]
    assert len(warnings) == 1 and warnings[0].startswith("systemctl failed: ")


def test_without_systemctl(program, gcc_world, phone):
    phone.model()
    (gcc_world.fake_bin.path / "systemctl").unlink()
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(300),
                                dump("after")])
    assert switch(r.dump("after"), ASSISTANT)["active"] is False
    assert switch(r.dump("after"), ASSISTANT).get("sensitive", True) is True
    assert {m["message"].split(":")[0] for m in r.warnings()} == {"Cannot run systemctl"}


def test_conversation_rows_write_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), set_active(False, type="AdwSwitchRow", text=FOLLOW),
                                set_active(False, type="AdwSwitchRow", text=LOCK),
                                select(item="Formal", type="AdwComboRow", text="Form of Address"),
                                select(item="Français", type="AdwComboRow", text="Language"), settle(),
                                get("follow-up-listening"), get("lock-screen"), get("address"), get("language")])
    assert [r.value(k) for k in ("follow-up-listening", "lock-screen", "address", "language")] == [
        "false", "false", "'formal'", "'fr'"]
    r = gcc_world.run(program, [settle(), select(item="Informal", type="AdwComboRow", text="Form of Address"),
                                select(item="Automatic", type="AdwComboRow", text="Language"), settle(),
                                get("address"), get("language")])
    assert (r.value("address"), r.value("language")) == ("'informal'", "'auto'")


def test_rows_follow_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("address", "'informal'"), put("language", "'de'"),
                                put("follow-up-listening", "false"), settle(), dump("changed")])
    s = r.dump("changed")
    assert combo(s, "Form of Address")["selected_text"] == "Informal"
    assert combo(s, "Language")["selected_text"] == "Deutsch"
    assert switch(s, FOLLOW)["active"] is False
    # Shown, not written back
    assert not phone.progs.calls("systemctl")


# --- Access to Your Data: one switch per area of data-access ---------------------------------------------------
AREAS = [("contacts", "Contacts", "x-office-address-book-symbolic",
          "Numbers, addresses and birthdays; names for calls and messages"),
         ("calls", "Calls", "call-start-symbolic", "Calling, missed calls"),
         ("messages", "Messages", "chat-message-new-symbolic", "Unread SMS, reading them out, sending SMS"),
         ("email", "Email", "mail-unread-symbolic", "Reading and sending emails, notifications of mail apps"),
         ("calendar", "Calendar", "x-office-calendar-symbolic", "Reading, adding, moving and deleting appointments"),
         ("notifications", "Notifications", "preferences-system-notifications-symbolic",
          "What other apps report, for \u201cAnything new?\u201d"),
         ("media", "Music and Podcasts", "audio-x-generic-symbolic",
          "Library, stations, podcasts, YouTube and voice memos in Emilia; pausing and skipping always work"),
         ("files", "Files and Photos", "folder-pictures-symbolic", "Finding files and showing photos in your folders")]


def test_data_areas_all_on_by_default(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    assert s.one(type="AdwPreferencesGroup", text="Access to Your Data")["subtitle"] == (
        "The assistant only reads and uses what is switched on here.")
    rows = s.within(type="AdwPreferencesGroup", text="Access to Your Data").find(type="AdwSwitchRow")
    assert [row["text"] for row in rows] == [title for _, title, _, _ in AREAS]
    for row, (_, _, icon, subtitle) in zip(rows, AREAS):
        assert row["active"] is True and row["subtitle"] == subtitle
        assert [n["icon"] for n in row.walk() if n.get("type") == "GtkImage" and n.get("icon")] == [icon]
    assert not r.warnings()


def test_data_area_switches_write_the_list(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), set_active(False, type="AdwSwitchRow", text="Contacts"),
                                set_active(False, type="AdwSwitchRow", text="Music and Podcasts"), settle(),
                                {**get("data-access"), "label": "off"},
                                # On again: back in the order of the rows, not at the end
                                set_active(True, type="AdwSwitchRow", text="Contacts"), settle(),
                                {**get("data-access"), "label": "on"}])
    assert r.value("off") == "['calls', 'messages', 'email', 'calendar', 'notifications', 'files']"
    assert r.value("on") == "['contacts', 'calls', 'messages', 'email', 'calendar', 'notifications', 'files']"
    r = gcc_world.run(program, [settle()] + [set_active(False, type="AdwSwitchRow", text=title)
                                             for _, title, _, _ in AREAS] + [settle(), get("data-access")])
    assert r.value("data-access") == "[]"


def test_data_area_rows_follow_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("data-access", "['calendar', 'weather']"), settle(), dump("changed"),
                                get("data-access")])
    s = r.dump("changed")
    assert {title: switch(s, title)["active"] for _, title, _, _ in AREAS} == {
        title: nick == "calendar" for nick, title, _, _ in AREAS}
    # Shown, not written back: an area this panel does not know stays in the list
    assert r.value("data-access") == "['calendar', 'weather']"
    assert not r.warnings()


# --- reading out new SMS as they come (read-messages) ------------------------------------------------------------
READ = "Read Out New Messages"


def test_read_out_row_defaults_and_writes(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("page"),
                                select(item="Always", type="AdwComboRow", text=READ), settle(),
                                {**get("read-messages"), "label": "always"},
                                select(item="Off", type="AdwComboRow", text=READ), settle(),
                                {**get("read-messages"), "label": "off"}])
    row = combo(r.dump("page"), READ)
    assert row["items"] == ["Off", "Only with a Headset", "Always"]
    assert row["selected_text"] == "Only with a Headset" and row.get("sensitive", True) is True
    assert row["subtitle"] == "New SMS as they arrive, not during calls"
    assert (r.value("always"), r.value("off")) == ("'always'", "'off'")
    assert not r.warnings()


def test_read_out_row_needs_access_to_messages(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), set_active(False, type="AdwSwitchRow", text="Messages"), settle(),
                                dump("closed"), put("read-messages", "'always'"),
                                set_active(True, type="AdwSwitchRow", text="Messages"), settle(), dump("open")])
    closed, opened = combo(r.dump("closed"), READ), combo(r.dump("open"), READ)
    assert closed.get("sensitive") is False and closed["subtitle"] == "Needs access to messages"
    assert opened.get("sensitive", True) is True and opened["selected_text"] == "Always"
    assert opened["subtitle"] == "New SMS as they arrive, not during calls"


# --- Online Sources: services on the internet, off by default (online-sources) ---------------------------------
WEATHER = "Weather"


def test_online_sources_off_by_default(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    assert s.one(type="AdwPreferencesGroup", text="Online Sources")["subtitle"] == (
        "Off unless switched on here: a source switched on sends its question to a service on the internet.")
    (row,) = s.within(type="AdwPreferencesGroup", text="Online Sources").find(type="AdwSwitchRow")
    assert row["text"] == WEATHER and row["active"] is False
    assert row["subtitle"] == "Open-Meteo, with the place you name or the phone's location rounded to about a kilometer"
    assert [n["icon"] for n in row.walk() if n.get("type") == "GtkImage" and n.get("icon")] == [
        "weather-few-clouds-symbolic"]
    assert not r.warnings()


def test_online_source_switch_writes_the_list(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=WEATHER), settle(),
                                {**get("online-sources"), "label": "on"},
                                set_active(False, type="AdwSwitchRow", text=WEATHER), settle(),
                                {**get("online-sources"), "label": "off"}])
    assert (r.value("on"), r.value("off")) == ("['weather']", "[]")


def test_online_source_rows_follow_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("online-sources", "['weather', 'rates']"), settle(), dump("changed"),
                                get("online-sources")])
    assert switch(r.dump("changed"), WEATHER)["active"] is True
    # Shown, not written back: a source this panel does not know stays in the list
    assert r.value("online-sources") == "['weather', 'rates']"
    assert not r.warnings()


# --- Wake Word: "Hey Plinius" (org.plinius.wakeword enabled, plinius-wakeword) ----------------------------------
WAKE = "Wake Word"


@pytest.fixture(scope="module")
def no_wake_schema(gcc_session, tmp_path_factory):
    return schemas_without(gcc_session, tmp_path_factory.mktemp("wake-schemas"), "org.plinius.wakeword")


def test_wake_word_off_and_only_with_the_assistant_on(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    row = switch(s, WAKE)
    assert row["active"] is False and row.get("sensitive", True) is False
    # It says plainly that the microphone then listens all the time
    assert row["subtitle"] == ("Say “Hey Plinius”. The microphone then listens all the time while the screen is on, "
                               "the phone charges or a car kit is connected; nothing is recorded or sent")
    # Right below the assistant's switch, in its group
    assert [x["text"] for x in s.find(type="AdwSwitchRow")][:2] == [ASSISTANT, WAKE]
    assert not r.warnings()


def test_wake_word_switch_writes_the_setting(program, gcc_world, phone):
    phone.model()
    phone.enabled()
    wake = {"op": "gsettings_get", "schema": "org.plinius.wakeword", "key": "enabled"}
    r = gcc_world.run(program, [settle(), dump("on"), set_active(True, type="AdwSwitchRow", text=WAKE), settle(),
                                {**wake, "label": "set"},
                                {"op": "gsettings_set", "schema": "org.plinius.wakeword", "key": "enabled",
                                 "value": "false"}, settle(), dump("back")])
    assert switch(r.dump("on"), WAKE).get("sensitive", True) is True
    assert r.value("set") == "true"
    assert switch(r.dump("back"), WAKE)["active"] is False


def test_no_wake_word_row_without_plinius_wakeword(program, gcc_world, phone, no_wake_schema):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(no_wake_schema)
    phone.model()
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("page")])
    assert not r.dump("page").find(type="AdwSwitchRow", text=WAKE)
    assert switch(r.dump("page"), ASSISTANT)["active"] is True
    assert not r.warnings()
