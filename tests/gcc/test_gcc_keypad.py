# Phosh's lock screen settings on Lock & Unlock (cc-plinius-keypad.c), rows of the lock options'
# group after GNOME's own:
# - "Scramble PIN Keypad", bound to Phosh's own setting mobi.phosh.shell.lockscreen
#   shuffle-keypad. Phosh's schema is a stand-in with the real id, path, key and default (the
#   host has no Phosh); with phosh-plinius' real schema override the switch is on in the Phosh
#   session.
# - "Camera on Lock Screen", bound to phosh-plinius' org.plinius.display lockscreen-camera (the
#   real schema of the package, on by default).

import shutil
import subprocess

import pytest

from conftest import PKG
from fake_schemas import schemas_with, schemas_without
from gcc_harness import build_panel, call, dump, gcc_session, gcc_world, set_active, settle  # noqa: F401

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-keypad.h"

static gboolean added;

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *lock = adw_preferences_group_new ();
    GtkWidget *own = adw_switch_row_new ();

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (lock), "Screen Lock");
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (own), "Automatic Screen Lock");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (lock), own);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (lock));
    added = cc_plinius_keypad_setup (ADW_PREFERENCES_GROUP (lock));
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
DISPLAY = "org.plinius.display"
TITLE = "Scramble PIN Keypad"
SUBTITLE = ("The digits of the lock screen in a new order each time, so nobody learns the PIN from "
            "where the finger taps.")
CAMERA = "Camera on Lock Screen"
CAMERA_SUBTITLE = ("A camera button in the lower right corner. Pictures can be taken without "
                   "unlocking; only those taken then can be seen.")


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("keypad"), "keypad", ["cc-plinius-keypad.c"], GLUE)


@pytest.fixture
def phosh(gcc_session, gcc_world, tmp_path):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas_with(gcc_session, tmp_path / "s",
                                                                   {SCHEMA: SCHEMA_XML}))
    return tmp_path / "s"


def get(label, schema=SCHEMA, key="shuffle-keypad"):
    return {"op": "gsettings_get", "schema": schema, "key": key, "label": label}


def row(screen, title=TITLE):
    r = screen.one(type="AdwSwitchRow", text=title)
    return r["active"], r.get("sensitive", True)


def titles(screen):
    return [r["text"] for r in screen.find(type="AdwSwitchRow")]


def test_nothing_without_phosh(program, gcc_session, gcc_world, tmp_path):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas_without(gcc_session, tmp_path / "s", DISPLAY))
    r = gcc_world.run(program, [settle(), call("added"), dump("page")])
    assert r.value("added") is False
    assert titles(r.dump("page")) == ["Automatic Screen Lock"]
    assert not r.warnings()


def test_only_the_camera_without_phoshs_own_schema(program, gcc_world):
    # phosh-plinius' schema is there (the session's), Phosh's stand-in is not
    r = gcc_world.run(program, [settle(), call("added"), dump("page")])
    assert r.value("added") is True
    assert titles(r.dump("page")) == ["Automatic Screen Lock", CAMERA]
    assert not r.warnings()


def test_the_switches_are_rows_of_the_lock_options(program, gcc_world, phosh):
    r = gcc_world.run(program, [settle(), call("added"), dump("page")])
    s = r.dump("page")
    assert r.value("added") is True
    assert row(s) == (False, True)
    assert row(s, CAMERA) == (True, True)
    assert s.one(type="AdwSwitchRow", text=TITLE)["subtitle"] == SUBTITLE
    assert s.one(type="AdwSwitchRow", text=CAMERA)["subtitle"] == CAMERA_SUBTITLE
    # One block: the lock options' group, ours after GNOME's own rows
    groups = s.find(type="AdwPreferencesGroup")
    assert [g["text"] for g in groups] == ["Screen Lock"]
    assert titles(s) == ["Automatic Screen Lock", TITLE, CAMERA]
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


@pytest.mark.parametrize("active, value", [(False, "false"), (True, "true")])
def test_switching_the_camera(program, gcc_world, phosh, active, value):
    steps = [settle()]
    if active:
        steps.append({"op": "gsettings_set", "schema": DISPLAY, "key": "lockscreen-camera", "value": "false"})
        steps.append(settle())
    steps += [set_active(active, type="AdwSwitchRow", text=CAMERA), settle(),
              get("after", DISPLAY, "lockscreen-camera"), get("keypad"), dump("done")]
    r = gcc_world.run(program, steps)
    assert r.value("after") == value
    assert row(r.dump("done"), CAMERA) == (active, True)
    # The other switch stays as it was
    assert r.value("keypad") == "false"
    assert gcc_world.fake_bin.calls("pkexec") == []
    assert not r.warnings()


def test_a_change_elsewhere_shows(program, gcc_world, phosh):
    r = gcc_world.run(program, [settle(), dump("before"),
                                {"op": "gsettings_set", "schema": SCHEMA, "key": "shuffle-keypad", "value": "true"},
                                {"op": "gsettings_set", "schema": DISPLAY, "key": "lockscreen-camera", "value": "false"},
                                settle(), dump("after")])
    assert row(r.dump("before"))[0] is False
    assert row(r.dump("before"), CAMERA)[0] is True
    assert row(r.dump("after"))[0] is True
    assert row(r.dump("after"), CAMERA)[0] is False


def test_on_in_the_phosh_session_through_the_override(program, gcc_world, phosh):
    shutil.copy(PKG / "phosh-plinius" / "91-phosh-plinius.gschema.override", phosh)
    subprocess.run(["glib-compile-schemas", str(phosh)], check=True, capture_output=True)
    gcc_world.extra_env["XDG_CURRENT_DESKTOP"] = "Phosh:GNOME"
    r = gcc_world.run(program, [settle(), get("value"), get("camera", DISPLAY, "lockscreen-camera"),
                                dump("page")])
    assert r.value("value") == "true"
    assert r.value("camera") == "true"
    assert row(r.dump("page")) == (True, True)
    assert row(r.dump("page"), CAMERA) == (True, True)
