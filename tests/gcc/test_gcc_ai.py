# The AI panel (cc-ai-panel.c): the voice assistant of plinius-ai on and off (its user unit through a
# fake systemctl that makes or removes the link "systemctl enable" makes), the wake word's page
# (org.plinius.wakeword), the language model's page (the catalog, downloads through a fake curl
# that serves fetched(url), the link assistant.gguf in the test's home), how it talks and which
# data it may use: the settings org.plinius.ai (pkgbuilds/plinius-ai/org.plinius.ai.gschema.xml,
# compiled into the session's schemas). The catalog is compiled with small downloads: each model
# fetched(url) of 1000 bytes with its SHA-256, but Qwen3.5 2B with a SHA-256 no download has and
# Qwen3.5 4B too big for any storage.

import hashlib
import os
import re
import stat

import pytest

from conftest import REPO
from fake_programs import Programs
from fake_schemas import schemas_with, schemas_without
from gcc_harness import (apply, build_panel, call, click, dump, gcc_session, gcc_world, push,  # noqa: F401
                         select, set_active, set_text, settle, wait, wait_for)

SCHEMA = "org.plinius.ai"
UNIT = "plinius-ai-assistant.service"
GB = 1000 * 1000 * 1000
SRC = REPO / "pkgbuilds/gnome-control-center-plinius/cc-ai-panel.c"
LLM = "plinius-ai-llm.service"
ENTRY = re.compile(r'\{ "([^"]+)", "([^"]+)",\s*"([^"]+)"\s*"([^"]+)",\s*"([0-9a-f]{64})", '
                   r'G_GUINT64_CONSTANT \((\d+)\),\s*N_\("([^"]+)"\) \}')


def read_catalog():
    return [{"name": m[0], "file": m[1], "url": m[2] + m[3], "sha256": m[4], "size": int(m[5]), "about": m[6]}
            for m in ENTRY.findall(SRC.read_text())]


CATALOG = read_catalog()
E2B, E4B, Q2B, Q4B = (m["name"] for m in CATALOG)


def fetched(url):
    """What the fake curl downloads from url: 1000 bytes"""
    return f"data:{url}".encode().ljust(1000, b".")


def test_the_catalog():
    # Gemma 4 E2B first (recommended, offered without a model), each from Hugging Face at a fixed
    # revision, the file named in the URL, with a SHA-256 and a size
    assert [m["name"] for m in CATALOG] == ["Gemma 4 E2B", "Gemma 4 E4B", "Qwen3.5 2B", "Qwen3.5 4B"]
    for m in CATALOG:
        assert re.fullmatch(r"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/" + re.escape(m["file"]),
                            m["url"]), m["url"]
        assert m["file"].endswith(".gguf") and m["size"] > GB
    assert CATALOG[0]["about"].startswith("Recommended")


def catalog_replacements():
    out = []
    for m in CATALOG:
        sha, size = hashlib.sha256(fetched(m["url"])).hexdigest(), 1000
        if m["name"] == Q2B:
            sha = "0" * 64
        if m["name"] == Q4B:
            sha, size = m["sha256"], 10 ** 15
        out.append((f'"{m["sha256"]}", G_GUINT64_CONSTANT ({m["size"]})', f'"{sha}", G_GUINT64_CONSTANT ({size})'))
    return out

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
    return build_panel(gcc_session, tmp_path_factory.mktemp("ai"), "ai", ["cc-ai-panel.c"], GLUE,
                       replacements={"cc-ai-panel.c": catalog_replacements()})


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

    def own(self, name, size=1000):
        """A model file of the user's own in the models folder"""
        self.models.mkdir(parents=True, exist_ok=True)
        path = self.models / name
        with open(path, "wb") as f:
            f.truncate(size)
        return path

    def chosen(self):
        link = self.models / "assistant.gguf"
        return os.readlink(link) if link.is_symlink() else None

    def curl(self, mode="ok", amount=500):
        """curl ... -C - -o PART URL: appends to PART what fetched(URL) has beyond it; mode "fail"
        exits 22 at once, "hang" writes amount bytes and waits until it is killed"""
        lines = ['out=""; url=""; resume=""',
                 'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2;; -C) resume=1; shift 2;; '
                 '-*) shift;; *) url="$1"; shift;; esac; done',
                 'full=$(printf "%-1000s" "data:$url" | tr " " ".")',
                 'have=0; [ -n "$resume" ] && [ -e "$out" ] && have=$(stat -c %s "$out")']
        if mode == "fail":
            lines.append("exit 22")
        if mode == "hang":
            lines += [f'printf "%s" "${{full:$have:{amount}}}" >> "$out"', "exec sleep 30"]
        lines.append('printf "%s" "${full:$have}" >> "$out"')
        self.world.fake_bin.stub("curl", "\n".join(lines))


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
    assert [g.get("subtitle") for g in groups] == [None, None, None, None]
    assert [g.get("text") for g in groups] == [None, "Conversation", "Access to Your Data", "Online Sources"]
    sw = switch(s, ASSISTANT)
    assert sw["active"] is False and sw.get("sensitive", True) is True
    assert sw["subtitle"] == "Off: the button does what is set for it"
    # The model's name in the catalog, and its file plus 2.7 GB that stay in memory with it
    assert s.one(type="AdwActionRow", text="Language Model")["subtitle"] == (
        "Gemma 4 E2B\nKeeps 6.0\xa0GB of memory while the assistant is on")
    # The settings' defaults
    assert switch(s, FOLLOW)["active"] is True
    assert switch(s, FOLLOW)["subtitle"].startswith("After a list of appointments the microphone stays open")
    assert switch(s, LOCK)["active"] is True
    assert combo(s, "Form of Address")["selected_text"] == "Automatic"
    assert combo(s, "Language")["selected_text"] == "Automatic"
    assert [i for i in combo(s, "Language")["items"]] == ["Automatic", "Deutsch", "English", "Français", "Español"]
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


def test_without_a_model_switching_on_offers_the_recommended_one(program, gcc_world, phone):
    phone.curl()
    r = gcc_world.run(program, [settle(), dump("off"), set_active(True, type="AdwSwitchRow", text=ASSISTANT),
                                wait_for(type="AdwAlertDialog"), dump("asked"),
                                click(type="GtkButton", text="Download"), wait(1500), dump("done")])
    sw = switch(r.dump("off"), ASSISTANT)
    assert sw["active"] is False and sw.get("sensitive", True) is True and sw["subtitle"] == "Needs a language model"
    assert r.dump("off").one(type="AdwActionRow", text="Language Model")["subtitle"] == "Not installed"
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Download Language Model?"
    assert alert["subtitle"] == (
        "Gemma 4 E2B is downloaded now from Hugging Face (1.0\xa0kB). Hugging Face sees the phone's internet "
        "address, no account is needed. The model then works on the phone only, without the internet.")
    # Until the model is there, the switch stays off
    assert switch(r.dump("asked"), ASSISTANT)["active"] is False
    # Downloaded, chosen, then the assistant switched on
    assert phone.chosen() == str(phone.models / CATALOG[0]["file"])
    assert (phone.models / CATALOG[0]["file"]).read_bytes() == fetched(CATALOG[0]["url"])
    assert phone.progs.calls("systemctl") == [["--user", "try-restart", LLM], ["--user", "enable", "--now", UNIT]]
    assert switch(r.dump("done"), ASSISTANT)["active"] is True
    assert not r.warnings()


def test_without_a_model_the_offer_can_be_declined(program, gcc_world, phone):
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("on"), set_active(False, type="AdwSwitchRow", text=ASSISTANT),
                                wait(800), set_active(True, type="AdwSwitchRow", text=ASSISTANT),
                                wait_for(type="AdwAlertDialog"), click(type="GtkButton", text="Cancel"), settle(),
                                dump("after")])
    # Switched on before the model went: it can be switched off
    assert switch(r.dump("on"), ASSISTANT)["active"] is True
    assert switch(r.dump("after"), ASSISTANT)["active"] is False
    assert phone.progs.calls("systemctl") == [["--user", "disable", "--now", UNIT]]
    assert not (phone.models / ".assistant.gguf.new").exists() and phone.chosen() is None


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
                                select(item="Español", type="AdwComboRow", text="Language"), settle(),
                                get("follow-up-listening"), get("lock-screen"), get("address"), get("language")])
    assert [r.value(k) for k in ("follow-up-listening", "lock-screen", "address", "language")] == [
        "false", "false", "'formal'", "'es'"]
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
    assert s.one(type="AdwPreferencesGroup", text="Access to Your Data").get("subtitle") is None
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
    assert s.one(type="AdwPreferencesGroup", text="Online Sources").get("subtitle") is None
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




# --- Wake Word: a page of its own (org.plinius.wakeword enabled and phrase, plinius-wakeword) ------------------
WAKE = "Wake Word"
WAKE_SCHEMA = "org.plinius.wakeword"
LISTENS = ("The microphone listens all the time while the screen is on, the phone charges or a car kit is "
           "connected; nothing is recorded or sent")


def wake_get(key, label=None):
    return {"op": "gsettings_get", "schema": WAKE_SCHEMA, "key": key, "label": label or key}


def wake_put(key, value):
    return {"op": "gsettings_set", "schema": WAKE_SCHEMA, "key": key, "value": value}


def wake_row(s):
    return s.one(type="AdwActionRow", text=WAKE)


def entry(s):
    """The text in the words' entry row (the row itself shows its title)"""
    texts = [n.get("text", "") for n in s.one(type="AdwEntryRow").walk() if n.get("type") == "GtkText"]
    assert len(texts) == 1
    return texts[0]


@pytest.fixture(scope="module")
def no_wake_schema(gcc_session, tmp_path_factory):
    return schemas_without(gcc_session, tmp_path_factory.mktemp("wake-schemas"), WAKE_SCHEMA)


@pytest.fixture(scope="module")
def old_wake_schema(gcc_session, tmp_path_factory):
    """plinius-wakeword 0.1-2: the switch, no words to set"""
    return schemas_with(gcc_session, tmp_path_factory.mktemp("old-wake-schemas"), {WAKE_SCHEMA: f"""<?xml version="1.0"?>
<schemalist><schema id="{WAKE_SCHEMA}" path="/org/plinius/wakeword/">
<key name="enabled" type="b"><default>false</default></key></schema></schemalist>"""})


def test_wake_word_row_off_and_only_with_the_assistant_on(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    row = wake_row(s)
    assert row["subtitle"] == "Off" and row.get("sensitive", True) is False
    # Right below the assistant's switch, then the model, in its group
    assert [x["text"] for x in s.find(type=("AdwSwitchRow", "AdwActionRow"))][:3] == [ASSISTANT, WAKE, "Language Model"]
    assert not r.warnings()


def test_wake_word_page_switch_and_words(program, gcc_world, phone):
    phone.model()
    phone.enabled()
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text=WAKE), settle(), dump("wake"),
                                set_active(True, type="AdwSwitchRow", text=WAKE), settle(), wake_get("enabled", "set"),
                                {"op": "back"}, settle(), dump("main")])
    s = r.dump("wake")
    assert s.one(type="AdwNavigationPage")["text"] == WAKE
    sw = switch(s, WAKE)
    assert sw["active"] is False and sw["subtitle"] == LISTENS
    group = s.one(type="AdwPreferencesGroup", text="Words")
    assert group["subtitle"] == ("Two or three words you rarely say otherwise, with a short pause before and after "
                                 "them. Words in the assistant’s language are recognized best.")
    assert s.one(type="AdwEntryRow")["text"] == "Say" and entry(s) == "Hey Plinius"
    # Already the words it is tuned for: nothing to go back to
    assert not s.find(type="AdwButtonRow")
    assert r.value("set") == "true"
    assert wake_row(r.dump("main"))["subtitle"] == "On: “Hey Plinius”"
    assert not r.warnings()


def test_wake_words_of_ones_own(program, gcc_world, phone):
    phone.enabled()
    r = gcc_world.run(program, [settle(), push("ai-wake-word"), settle(),
                                set_text("  Hallo Computer ", type="AdwEntryRow"), apply(type="AdwEntryRow"), settle(),
                                wake_get("phrase", "own"), wake_put("enabled", "true"), settle(), dump("own words"),
                                click(type="AdwButtonRow", text="Back to “Hey Plinius”"), settle(),
                                wake_get("phrase", "reset"), dump("after reset")])
    assert r.value("own") == "'Hallo Computer'"
    assert r.dump("own words").one(type="AdwButtonRow")["text"] == "Back to “Hey Plinius”"
    assert r.value("reset") == "'Hey Plinius'"
    assert entry(r.dump("after reset")) == "Hey Plinius"
    assert not r.dump("after reset").find(type="AdwButtonRow")
    assert not r.warnings()


@pytest.mark.parametrize("text", ["42 !", "Привет", "Hey " + "x" * 40])
def test_wake_words_it_cannot_use_are_refused(program, gcc_world, phone, text):
    r = gcc_world.run(program, [settle(), push("ai-wake-word"), settle(),
                                set_text(text, type="AdwEntryRow"), apply(type="AdwEntryRow"), settle(),
                                wake_get("phrase"), dump("refused"),
                                set_text("Hey", type="AdwEntryRow"), settle(), dump("typing")])
    assert r.value("phrase") == "'Hey Plinius'"
    assert r.dump("refused").one(type="AdwEntryRow")["classes"] == ["error"]
    assert "classes" not in r.dump("typing").one(type="AdwEntryRow")


def test_wake_words_empty_go_back_to_hey_plinius(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), wake_put("phrase", "'Computer'"), push("ai-wake-word"), settle(),
                                dump("set"), set_text("   ", type="AdwEntryRow"), apply(type="AdwEntryRow"), settle(),
                                wake_get("phrase"), dump("empty")])
    # Set elsewhere: shown here; umlauts and accents count as the letters plinius-wakeword makes of them
    assert entry(r.dump("set")) == "Computer"
    assert r.value("phrase") == "'Hey Plinius'"
    assert entry(r.dump("empty")) == "Hey Plinius"


@pytest.mark.parametrize("text", ["Grüß dich, Ömer", "ÄÜ ẞ", "Café olé", "O'Neil's 'friend'", "Hey Привет R2D2"])
def test_wake_words_with_other_letters(program, gcc_world, phone, text):
    r = gcc_world.run(program, [settle(), push("ai-wake-word"), settle(), set_text(text, type="AdwEntryRow"),
                                apply(type="AdwEntryRow"), settle(), wake_get("phrase"), dump("taken")])
    assert r.value("phrase") == (f'"{text}"' if "'" in text else f"'{text}'")
    assert "classes" not in r.dump("taken").one(type="AdwEntryRow")


def test_wake_word_page_of_a_plinius_wakeword_without_words(program, gcc_world, phone, old_wake_schema):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(old_wake_schema)
    phone.enabled()
    r = gcc_world.run(program, [settle(), wake_put("enabled", "true"), settle(), dump("main"),
                                push("ai-wake-word"), settle(), dump("wake")])
    assert wake_row(r.dump("main"))["subtitle"] == "On: “Hey Plinius”"
    assert switch(r.dump("wake"), WAKE)["active"] is True
    assert not r.dump("wake").find(type="AdwEntryRow")
    assert not r.warnings()


def test_no_wake_word_row_without_plinius_wakeword(program, gcc_world, phone, no_wake_schema):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(no_wake_schema)
    phone.model()
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("page")])
    assert not r.dump("page").find(text=WAKE)
    assert switch(r.dump("page"), ASSISTANT)["active"] is True
    assert not r.warnings()


# --- Language Model: a page of its own, the catalog and files of one's own ------------------------------------------
def models_page():
    return [settle(), click(type="AdwActionRow", text="Language Model"), settle()]


def model_rows(s):
    return s.within(type="AdwPreferencesGroup", subtitle=MODELS).find(type="AdwActionRow")


def row(s, name):
    return s.one(type="AdwActionRow", text=name)


def checked(s, name):
    return [n.get("active", False) for n in row(s, name).walk() if n.get("type") == "GtkCheckButton"]


def buttons(s, name):
    return [n["tooltip"] for n in row(s, name).walk() if n.get("type") == "GtkButton" and n.get("tooltip")]


MODELS = ("The assistant thinks with the model chosen here. The models are downloaded from Hugging Face and "
          "then work on the phone only.")
ABOUT = {E2B: "Recommended: understands best what you want, and quickly", E4B: "Larger, answers more slowly",
         Q2B: "Smaller, misunderstands more often", Q4B: "Larger, answers more slowly"}


def test_model_page_offers_the_catalog(program, gcc_world, phone):
    r = gcc_world.run(program, [*models_page(), dump("models")])
    s = r.dump("models")
    assert s.one(type="AdwNavigationPage")["text"] == "Language Model"
    assert [(n["text"], n["subtitle"]) for n in model_rows(s)] == [
        (E2B, f"{ABOUT[E2B]}\nDownload of 1.0\xa0kB, keeps 2.7\xa0GB of memory"),
        (E4B, f"{ABOUT[E4B]}\nDownload of 1.0\xa0kB, keeps 2.7\xa0GB of memory"),
        (Q2B, f"{ABOUT[Q2B]}\nDownload of 1.0\xa0kB, keeps 2.7\xa0GB of memory"),
        (Q4B, f"{ABOUT[Q4B]}\nDownload of 1.0\xa0PB, keeps 1.0\xa0PB of memory")]
    for m in CATALOG:
        assert buttons(s, m["name"]) == ["Download"] and checked(s, m["name"]) == []
    assert not r.warnings()


def test_model_page_with_models_chosen_and_of_ones_own(program, gcc_world, phone):
    phone.model()                      # Gemma 4 E2B, linked from outside the folder
    phone.own("my-model.gguf", 2 * GB)
    phone.own(CATALOG[2]["file"])      # Qwen3.5 2B, there
    phone.own("notes.txt")
    phone.own(".hidden.gguf")
    os.symlink("/nonexistent.gguf", phone.models / "gone.gguf")
    r = gcc_world.run(program, [*models_page(), dump("models")])
    s = r.dump("models")
    assert [n["text"] for n in model_rows(s)] == [E2B, E4B, Q2B, Q4B, "my-model"]
    # Chosen and lying elsewhere: not this page's to remove
    assert checked(s, E2B) == [True] and buttons(s, E2B) == []
    assert row(s, E2B)["subtitle"] == f"{ABOUT[E2B]}\nKeeps 6.0\xa0GB of memory while the assistant is on"
    assert checked(s, Q2B) == [False] and buttons(s, Q2B) == ["Remove"]
    assert row(s, "my-model")["subtitle"] == "A model file of your own\nKeeps 4.7\xa0GB of memory while the assistant is on"
    assert checked(s, "my-model") == [False] and buttons(s, "my-model") == ["Remove"]
    assert not r.warnings()


def test_a_model_file_in_place_of_the_link(program, gcc_world, phone):
    phone.model(link=False)
    phone.own("my-model.gguf")
    r = gcc_world.run(program, [*models_page(), dump("models"),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                settle(), dump("chosen")])
    assert [n["text"] for n in model_rows(r.dump("models"))][-2:] == ["my-model", "assistant"]
    assert checked(r.dump("models"), "assistant") == [True]
    # Kept, not overwritten by the link
    assert (phone.models / "assistant-own.gguf").stat().st_size == 3 * GB + 349516256
    assert phone.chosen() == str(phone.models / "my-model.gguf")
    assert [n["text"] for n in model_rows(r.dump("chosen"))][-2:] == ["assistant-own", "my-model"]
    assert not r.warnings()


def test_a_model_file_in_place_of_the_link_that_cannot_be_kept(program, gcc_world, phone):
    phone.model(link=False)
    phone.own("my-model.gguf")
    phone.own("assistant-own.gguf")
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                settle(), dump("after")])
    assert phone.chosen() is None and checked(r.dump("after"), "assistant") == [True]
    assert [m["message"] for m in r.warnings()] == [f"Cannot keep the model file {phone.models}/assistant.gguf"]


def test_choosing_a_model_links_it_and_restarts_the_model_server(program, gcc_world, phone):
    phone.model()
    phone.own(CATALOG[2]["file"])
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": Q2B}), wait(500),
                                dump("chosen"), {"op": "back"}, settle(), dump("main")])
    assert phone.chosen() == str(phone.models / CATALOG[2]["file"])
    assert phone.progs.calls("systemctl") == [["--user", "try-restart", LLM]]
    s = r.dump("chosen")
    assert checked(s, Q2B) == [True] and checked(s, E2B) == []
    # Gemma lies outside the folder: chosen no longer, it is not listed as installed
    assert buttons(s, E2B) == ["Download"] and buttons(s, Q2B) == []
    assert r.dump("main").one(type="AdwActionRow", text="Language Model")["subtitle"] == (
        f"{Q2B}\nKeeps 2.7\xa0GB of memory while the assistant is on")
    assert not r.warnings()


def test_a_model_that_cannot_be_linked(program, gcc_world, phone):
    phone.own("my-model.gguf")
    phone.models.chmod(0o555)
    try:
        r = gcc_world.run(program, [*models_page(),
                                    click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                    settle()])
    finally:
        phone.models.chmod(0o755)
    assert phone.chosen() is None
    assert [m["message"].split(":")[0] for m in r.warnings()] == [
        f"Cannot link {phone.models}/assistant.gguf to {phone.models}/my-model.gguf"]
    assert not phone.progs.calls("systemctl")


def test_without_systemctl_the_model_is_chosen_all_the_same(program, gcc_world, phone):
    phone.own("my-model.gguf")
    (gcc_world.fake_bin.path / "systemctl").unlink()
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                settle()])
    assert phone.chosen() == str(phone.models / "my-model.gguf")
    assert {m["message"].split(":")[0] for m in r.warnings()} == {"Cannot run systemctl"}


def test_a_model_server_that_does_not_restart(program, gcc_world, phone):
    phone.own("my-model.gguf")
    phone.progs.rule("systemctl", ["--user", "try-restart", LLM], code=1)
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                wait(800)])
    assert phone.chosen() == str(phone.models / "my-model.gguf")
    assert [m["message"].split(":")[0] for m in r.warnings()] == ["Cannot restart the language model"]


@pytest.mark.parametrize("answer", ["Remove", "Cancel"])
def test_removing_a_model(program, gcc_world, phone, answer):
    path = phone.own("my-model.gguf", 2 * GB)
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkButton", tooltip="Remove", within={"type": "AdwActionRow", "text": "my-model"}),
                                wait_for(type="AdwAlertDialog"), dump("asked"), click(type="GtkButton", text=answer),
                                settle(), dump("after")])
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Remove Language Model?"
    assert alert["subtitle"] == "my-model is removed from the phone and frees 2.0\xa0GB. It can be downloaded again."
    assert path.exists() == (answer == "Cancel")
    assert r.dump("after").has(type="AdwActionRow", text="my-model") == (answer == "Cancel")
    assert not r.warnings()


def test_removing_a_model_that_cannot_be_removed(program, gcc_world, phone):
    path = phone.own("my-model.gguf")
    phone.models.chmod(0o555)
    try:
        r = gcc_world.run(program, [*models_page(),
                                    click(type="GtkButton", tooltip="Remove",
                                          within={"type": "AdwActionRow", "text": "my-model"}),
                                    wait_for(type="AdwAlertDialog"), click(type="GtkButton", text="Remove"), settle()])
    finally:
        phone.models.chmod(0o755)
    assert path.exists()
    assert [m["message"].split(":")[0] for m in r.warnings()] == [f"Cannot remove {path}"]


# --- Downloading a model ------------------------------------------------------------------------------------------
CURL = ["-fsSL", "--proto", "=https", "--proto-redir", "=https", "--retry", "2", "--connect-timeout", "20", "-C", "-"]


def download(name, answer="Download"):
    return [click(type="GtkButton", tooltip="Download", within={"type": "AdwActionRow", "text": name}),
            wait_for(type="AdwAlertDialog"), dump("asked"), click(type="GtkButton", text=answer)]


def test_downloading_a_model_checks_it_and_chooses_it(program, gcc_world, phone):
    phone.model()
    phone.curl()
    m = CATALOG[1]
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(1500), dump("done")])
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Download Language Model?" and alert["subtitle"].startswith("Gemma 4 E4B is downloaded")
    part = phone.models / (m["file"] + ".part")
    assert gcc_world.fake_bin.calls("curl") == [[*CURL, "-o", str(part), m["url"]]]
    assert (phone.models / m["file"]).read_bytes() == fetched(m["url"]) and not part.exists()
    assert phone.chosen() == str(phone.models / m["file"])
    assert phone.progs.calls("systemctl") == [["--user", "try-restart", LLM]]
    s = r.dump("done")
    assert checked(s, E4B) == [True] and buttons(s, E4B) == []
    assert not s.find(type="AdwActionRow", contains="Step")
    assert not r.warnings()


def test_a_download_goes_on_where_it_stopped(program, gcc_world, phone):
    phone.curl()
    m = CATALOG[1]
    part = phone.own(m["file"] + ".part")
    part.write_bytes(fetched(m["url"])[:500])
    r = gcc_world.run(program, [*models_page(), dump("before"), *download(E4B), wait(1500)])
    assert row(r.dump("before"), E4B)["subtitle"] == f"{ABOUT[E4B]}\n500 bytes of 1.0\xa0kB downloaded"
    assert (phone.models / m["file"]).read_bytes() == fetched(m["url"])
    assert not r.warnings()


def test_a_download_that_was_all_there_is_only_checked(program, gcc_world, phone):
    phone.curl()
    m = CATALOG[1]
    phone.own(m["file"] + ".part").write_bytes(fetched(m["url"]))
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(1500)])
    assert gcc_world.fake_bin.calls("curl") == []
    assert phone.chosen() == str(phone.models / m["file"])
    assert not r.warnings()


def test_while_downloading(program, gcc_world, phone):
    phone.curl("hang", amount=10)
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(700), dump("early"), wait(2300), dump("rate"),
                                click(type="GtkButton", text="Cancel"), settle(), dump("stopped")])
    early = r.dump("early")
    progress = early.one(type="AdwActionRow", text="Step 1 of 2: Downloading Gemma 4 E4B")
    assert progress["subtitle"] == "10 bytes of 1.0\xa0kB"
    # One download at a time
    assert all(n.get("sensitive") is False for m in CATALOG
               for n in row(early, m["name"]).walk() if n.get("tooltip") == "Download")
    # Bytes came: rate and time left
    assert r.dump("rate").one(type="AdwActionRow", contains="Step 1 of 2")["subtitle"].startswith(
        "10 bytes of 1.0\xa0kB · ")
    assert "minutes left" in r.dump("rate").one(type="AdwActionRow", contains="Step 1 of 2")["subtitle"]
    # Stopped: what came stays for the next time
    stopped = r.dump("stopped")
    assert not stopped.find(type="AdwActionRow", contains="Step")
    assert row(stopped, E4B)["subtitle"] == f"{ABOUT[E4B]}\n10 bytes of 1.0\xa0kB downloaded"
    assert not stopped.has(type="AdwAlertDialog") and phone.chosen() is None
    assert not r.warnings()


def test_closing_while_downloading(program, gcc_world, phone):
    phone.curl("hang")
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(700)])
    assert (phone.models / (CATALOG[1]["file"] + ".part")).stat().st_size == 500
    assert not r.warnings()


def test_a_download_that_fails(program, gcc_world, phone):
    phone.curl("fail")
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait_for(type="AdwAlertDialog", text="Download Failed"),
                                dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == (
        "Check the internet connection and try again. The download goes on where it stopped.")
    assert phone.chosen() is None
    assert [m["message"].split(":")[0] for m in r.warnings()] == ["Download failed"]


def test_a_download_that_is_not_the_model(program, gcc_world, phone):
    phone.curl()
    m = CATALOG[2]
    r = gcc_world.run(program, [*models_page(), *download(Q2B),
                                wait_for(type="AdwAlertDialog", text="Language Model Not Installed"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == (
        "The downloaded file is not the one expected. Try again later.")
    assert not (phone.models / (m["file"] + ".part")).exists() and not (phone.models / m["file"]).exists()
    assert [x["message"] for x in r.warnings()] == [f"{m['url']} is not the file it should be"]


def test_a_downloaded_model_that_cannot_be_put_in_place(program, gcc_world, phone):
    phone.curl()
    m = CATALOG[1]
    (phone.models / m["file"]).mkdir(parents=True)
    (phone.models / m["file"] / "x").write_text("")
    r = gcc_world.run(program, [*models_page(), *download(E4B),
                                wait_for(type="AdwAlertDialog", text="Language Model Not Installed"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == "The model could not be stored on the phone."
    assert [x["message"].split(":")[0] for x in r.warnings()] == [f"Cannot put {phone.models}/{m['file']} in place"]


def test_without_curl(program, gcc_world, phone):
    r = gcc_world.run(program, [*models_page(), *download(E4B),
                                wait_for(type="AdwAlertDialog", text="Download Failed"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == "The download could not be started."
    assert [x["message"].split(":")[0] for x in r.warnings()] == ["Cannot run curl"]


def test_a_model_too_big_for_the_storage(program, gcc_world, phone):
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkButton", tooltip="Download", within={"type": "AdwActionRow", "text": Q4B}),
                                wait_for(type="AdwAlertDialog"), dump("asked")])
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Not Enough Storage"
    assert re.fullmatch(r"Qwen3\.5 4B needs 1\.0\xa0PB of free storage, .* are free\. Remove files or apps first\.",
                        alert["subtitle"])
    assert gcc_world.fake_bin.calls("curl") == []
