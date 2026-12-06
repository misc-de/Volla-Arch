# The AI panel (cc-ai-panel.c): the voice assistant of plinius-ai on and off (its user unit through a
# fake systemctl that makes or removes the link "systemctl enable" makes), the language model it
# keeps in memory (a file in the test's home), and how it talks: the settings org.plinius.ai
# (pkgbuilds/plinius-ai/org.plinius.ai.gschema.xml, compiled into the session's schemas).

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
    assert groups[0]["subtitle"] == "Everything stays on the phone. What you say and the answers are not saved."
    assert [g.get("text") for g in groups] == [None, "Conversation"]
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
