# "Scramble PIN Keypad" on Lock & Unlock (cc-plinius-keypad.c): a switch bound to Phosh's own
# setting mobi.phosh.shell.lockscreen shuffle-keypad, below the lock options. Phosh's schema is a
# stand-in with the real id, path, key and default (the host has no Phosh); with phosh-plinius'
# real schema override the switch is on in the Phosh session.

import shutil
import subprocess

import pytest

from conftest import PKG
from fake_schemas import schemas_with
from gcc_harness import build_panel, call, dump, gcc_session, gcc_world, set_active, settle  # noqa: F401

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-keypad.h"

static gboolean added;

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *lock = adw_preferences_group_new ();

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (lock), "Screen Lock");
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (lock));
    added = cc_plinius_keypad_setup (t->page);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (!g_str_equal (name, "added"))
        return FALSE;
    json_builder_add_boolean_value (result, added);
    return TRUE;
}
'''

SCHEMA = "mobi.phosh.shell.lockscreen"
# As in Phosh's data/mobi.phosh.shell.gschema.xml (0.59)
SCHEMA_XML = """<schemalist>
  <schema id="mobi.phosh.shell.lockscreen" path="/mobi/phosh/shell/lockscreen/">
    <key name="shuffle-keypad" type="b"><default>false</default></key>
    <key name="require-unlock" type="b"><default>true</default></key>
  </schema>
</schemalist>
"""
TITLE = "Scramble PIN Keypad"
SUBTITLE = ("The digits of the lock screen in a new order each time, so nobody learns the PIN from "
            "where the finger taps.")


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("keypad"), "keypad", ["cc-plinius-keypad.c"], GLUE)


@pytest.fixture
def phosh(gcc_session, gcc_world, tmp_path):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas_with(gcc_session, tmp_path / "s",
                                                                   {SCHEMA: SCHEMA_XML}))
    return tmp_path / "s"


def get(label):
    return {"op": "gsettings_get", "schema": SCHEMA, "key": "shuffle-keypad", "label": label}


def row(screen):
    r = screen.one(type="AdwSwitchRow", text=TITLE)
    return r["active"], r.get("sensitive", True)


def test_nothing_without_phosh(program, gcc_world):
    r = gcc_world.run(program, [settle(), call("added"), dump("page")])
    assert r.value("added") is False
    assert not r.dump("page").has(type="AdwSwitchRow")
    assert not r.warnings()


def test_the_switch_below_the_lock_options(program, gcc_world, phosh):
    r = gcc_world.run(program, [settle(), call("added"), dump("page")])
    s = r.dump("page")
    assert r.value("added") is True
    assert row(s) == (False, True)
    assert s.one(type="AdwSwitchRow")["subtitle"] == SUBTITLE
    groups = s.find(type="AdwPreferencesGroup")
    assert groups[0]["text"] == "Screen Lock"
    assert any(c.get("text") == TITLE for c in groups[1].walk())
    assert not r.warnings()


@pytest.mark.parametrize("active, value", [(True, "true"), (False, "false")])
def test_switching_writes_phoshs_setting(program, gcc_world, phosh, active, value):
    steps = [settle()]
    if not active:
        steps.append({"op": "gsettings_set", "schema": SCHEMA, "key": "shuffle-keypad", "value": "true"})
        steps.append(settle())
    steps += [set_active(active, type="AdwSwitchRow", text=TITLE), settle(), get("after"), dump("done")]
    r = gcc_world.run(program, steps)
    assert r.value("after") == value
    # The phone's own setting: no PIN prompt, the switch stays usable
    assert row(r.dump("done")) == (active, True)
    assert gcc_world.fake_bin.calls("pkexec") == []
    assert not r.warnings()


def test_a_change_elsewhere_shows(program, gcc_world, phosh):
    r = gcc_world.run(program, [settle(), dump("before"),
                                {"op": "gsettings_set", "schema": SCHEMA, "key": "shuffle-keypad", "value": "true"},
                                settle(), dump("after")])
    assert row(r.dump("before"))[0] is False
    assert row(r.dump("after"))[0] is True


def test_on_in_the_phosh_session_through_the_override(program, gcc_world, phosh):
    shutil.copy(PKG / "phosh-plinius" / "91-phosh-plinius.gschema.override", phosh)
    subprocess.run(["glib-compile-schemas", str(phosh)], check=True, capture_output=True)
    gcc_world.extra_env["XDG_CURRENT_DESKTOP"] = "Phosh:GNOME"
    r = gcc_world.run(program, [settle(), get("value"), dump("page")])
    assert r.value("value") == "true"
    assert row(r.dump("page")) == (True, True)
