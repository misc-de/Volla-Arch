# How the Password Store opens (cc-password-store-dialog.c): with the PIN or with a password of its
# own, chosen in a dialog below Face Unlock, and a password of its own changed. The change itself
# is plinius-login-keyring's ("mode pin|own", the current password and the new one as JSON on its
# stdin): here a script in the program's root that records its arguments and what it read, answers
# with the exit status set and, as the real one does, writes the mode file the row reads. The mode
# file is in the test's XDG_CONFIG_HOME; PINs and passwords are dummies.

import json
import shutil
from pathlib import Path

import pytest

from gcc_harness import (build_panel, call, click, dump, enter, gcc_session, gcc_world,  # noqa: F401
                         set_text, settle, wait, wait_for)

TOOL = "/usr/lib/plinius-login-keyring/plinius-login-keyring"

GLUE = r'''
#include "gcc_driver.h"
#include "cc-password-store-dialog.h"

static CcListRow *row;
static AdwDialog *dialog;

static void
present (GccTest *t)
{
    dialog = ADW_DIALOG (cc_password_store_dialog_new ());
    adw_dialog_present (dialog, GTK_WIDGET (t->window));
}

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *group = adw_preferences_group_new ();

    row = g_object_new (CC_TYPE_LIST_ROW, "title", "Password Store", "show-arrow", TRUE, NULL);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (row));
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (group));
    if (g_strcmp0 (gcc_test_param (t, "open"), "no") != 0)
        present (t);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "close")) {
        json_builder_add_boolean_value (result, adw_dialog_close (dialog));
    } else if (g_str_equal (name, "available")) {
        json_builder_add_boolean_value (result, cc_password_store_dialog_is_available ());
    } else if (g_str_equal (name, "own")) {
        json_builder_add_boolean_value (result, cc_password_store_dialog_has_own_password ());
    } else if (g_str_equal (name, "update_row")) {
        g_autofree char *label = NULL;

        cc_password_store_dialog_update_row (row);
        g_object_get (row, "secondary-label", &label, NULL);
        json_builder_add_string_value (result, label);
    } else {
        return FALSE;
    }
    return TRUE;
}
'''

# GTK's text field misses its focus-out when the dialog closes in a headless run: not the dialog's
IGNORED = (r"did not receive a focus-out event",)
PIN = "2580"
SECRET = "Seven seas"


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("store"), "store", ["cc-password-store-dialog.c"],
                       GLUE, replacements={"cc-password-store-dialog.c": [(f'"{TOOL}"', f'"{{root}}{TOOL}"')]})


class Tool:
    """plinius-login-keyring in the program's root: each call's arguments and stdin recorded."""

    def __init__(self, root):
        self.file = Path(root) / TOOL.lstrip("/")

    def install(self, status=0, sleep=None):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(
            "#!/bin/bash\n"
            'printf "%s\\0" "$@" >> "$0.args"; printf "\\036" >> "$0.args"\n'
            'cat >> "$0.stdin"; printf "\\036" >> "$0.stdin"\n'
            + (f"sleep {sleep}\n" if sleep else "")
            + (f"exit {status}\n" if status else
               'mkdir -p "$XDG_CONFIG_HOME/plinius-login-keyring"\n'
               'echo "$2" > "$XDG_CONFIG_HOME/plinius-login-keyring/mode"\n'))
        self.file.chmod(0o755)
        return self

    def calls(self):
        f = Path(f"{self.file}.args")
        return [r.split("\0")[:-1] for r in f.read_text().split("\036")[:-1]] if f.exists() else []

    def requests(self):
        f = Path(f"{self.file}.stdin")
        return [json.loads(x) for x in f.read_bytes().split(b"\036")[:-1]] if f.exists() else []


@pytest.fixture
def tool(program):
    for d in list(program.root.iterdir()):
        shutil.rmtree(d) if d.is_dir() else d.unlink()
    return Tool(program.root)


def set_mode(world, text):
    f = world.home / ".config/plinius-login-keyring/mode"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def run(world, program, steps, **params):
    first = [] if params.get("open") == "no" else [wait_for(type="CcPasswordStoreDialog"), settle()]
    return world.run(program, [*first, *steps], params=params)


def view(screen):
    """The dialog: which choice is ticked, the fields shown, the status line, the button."""
    d = screen.within(type="CcPasswordStoreDialog")
    ticked = [r["text"] for r in d.find(type="AdwActionRow")
              if r.get("subtitle") and screen.within(type="AdwActionRow", text=r["text"]).one(
                  type="GtkCheckButton")["active"]]
    fields = [e["text"] for e in d.find(type="AdwPasswordEntryRow")]
    status = [(n["text"], "error" in n.get("classes", [])) for n in d.find(type="GtkLabel")
              if n.get("text") and n["text"] != "Password Store" and not n["text"].startswith("Apps keep")
              and not any(n["text"] in (r["text"], r.get("subtitle")) for r in d.find(type="AdwActionRow"))]
    button = d.one(type="GtkButton", contains="a")
    return ticked, fields, status, (button["text"], button.get("sensitive", True))


PIN_ROW = "With your PIN"
OWN_ROW = "With a password of its own"


def field(title, value):
    return set_text(value, type="AdwPasswordEntryRow", text=title)


# ----- Showing the mode -----

def test_with_the_pin_nothing_to_fill_in(program, gcc_world, tool):
    tool.install()
    r = run(gcc_world, program, [dump("d"), call("available"), call("own"), call("update_row")])
    s = r.dump("d")
    assert s.one(type="CcPasswordStoreDialog")["text"] == "Password Store"
    assert s.has(type="GtkLabel", text="Apps keep the passwords of your accounts here. Choose how it opens.")
    rows = {n["text"]: n["subtitle"] for n in s.find(type="AdwActionRow")}
    assert rows == {PIN_ROW: "Opens when you unlock the phone, and follows a new PIN.",
                    OWN_ROW: "Asked once after each start. Safer if copies of your files leave the phone."}
    assert view(s) == ([PIN_ROW], [], [], ("Save", False))
    assert (r.value("available"), r.value("own"), r.value("update_row")) == (True, False, "PIN")
    assert not r.warnings(ignore=IGNORED)


def test_not_available_without_plinius_login_keyring(program, gcc_world, tool):
    r = run(gcc_world, program, [call("available")], open="no")
    assert r.value("available") is False


@pytest.mark.parametrize("text, own, label", [("own\n", True, "Own Password"), ("  own ", True, "Own Password"),
                                              ("pin\n", False, "PIN"), ("garbage", False, "PIN"),
                                              ("", False, "PIN")])
def test_mode_file(program, gcc_world, tool, text, own, label):
    set_mode(gcc_world, text)
    r = run(gcc_world, program, [call("own"), call("update_row")], open="no")
    assert (r.value("own"), r.value("update_row")) == (own, label)


def test_with_a_password_of_its_own(program, gcc_world, tool):
    set_mode(gcc_world, "own\n")
    r = run(gcc_world, program, [dump("d")])
    assert view(r.dump("d")) == ([OWN_ROW], ["Current Password", "New Password", "Confirm Password"], [],
                                 ("Change Password", False))


# ----- From the PIN to a password of its own -----

def test_pin_to_a_password_of_its_own(program, gcc_world, tool):
    tool.install()
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), settle(), dump("own"),
        field("PIN", PIN), field("New Password", SECRET), dump("half"),
        field("Confirm Password", SECRET), dump("ready"),
        click(type="GtkButton", text="Save"), wait_for(type="CcPasswordStoreDialog", gone=True),
        call("own", label="own_after"), call("update_row")])
    assert view(r.dump("own")) == ([OWN_ROW], ["PIN", "New Password", "Confirm Password"], [], ("Save", False))
    assert view(r.dump("half"))[3] == ("Save", False)
    assert view(r.dump("ready"))[3] == ("Save", True)
    assert tool.calls() == [["mode", "own"]]
    assert tool.requests() == [{"current": PIN, "new": SECRET}]
    # The tool wrote the mode: the row says so
    assert (r.value("own_after"), r.value("update_row")) == (True, "Own Password")
    assert not r.warnings(ignore=IGNORED)


def test_back_to_the_current_choice_hides_the_fields(program, gcc_world, tool):
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("New Password", "x"),
        enter(type="AdwPasswordEntryRow", text="New Password"), settle(),  # not ready: nothing happens
        click(type="AdwActionRow", text=PIN_ROW), settle(), dump("d")])
    assert view(r.dump("d")) == ([PIN_ROW], [], [], ("Save", False))
    assert tool.calls() == []


@pytest.mark.parametrize("new, again, text", [
    ("short", "short", "A password has at least 6 characters."),
    ("x" * 129, "x" * 129, "A password has at least 6 characters."),
    ("tab\there", "tab\there", "A password has at least 6 characters."),
    ("del\x7fhere", "del\x7fhere", "A password has at least 6 characters."),
    (SECRET, SECRET + "!", "The passwords do not match. Please enter them again."),
])
def test_password_refused_before_the_tool(program, gcc_world, tool, new, again, text):
    tool.install()
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", new),
        field("Confirm Password", again), click(type="GtkButton", text="Save"),
        wait_for(type="GtkLabel", text=text), dump("d")])
    s = r.dump("d")
    assert view(s)[2] == [(text, True)]
    assert s.one(type="AdwPasswordEntryRow", text="Confirm Password")["value"] == ""
    assert view(s)[3] == ("Save", False)
    assert tool.calls() == []


def test_unicode_password_of_six_characters(program, gcc_world, tool):
    tool.install()
    run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", "äöüßéñ"),
        field("Confirm Password", "äöüßéñ"), enter(type="AdwPasswordEntryRow", text="Confirm Password"),
        wait_for(type="CcPasswordStoreDialog", gone=True)])
    assert tool.requests() == [{"current": PIN, "new": "äöüßéñ"}]


def test_secrets_reach_the_tool_as_json(program, gcc_world, tool):
    set_mode(gcc_world, "own")
    tool.install()
    current = 'qu"ote\\back\tslash\x01 ünï'
    run(gcc_world, program, [
        field("Current Password", current), field("New Password", 'new "one" \\ ok'),
        field("Confirm Password", 'new "one" \\ ok'), click(type="GtkButton", text="Change Password"),
        wait_for(type="CcPasswordStoreDialog", gone=True)])
    assert tool.calls() == [["mode", "own"]]
    assert tool.requests() == [{"current": current, "new": 'new "one" \\ ok'}]


def test_enter_before_everything_is_filled_in_does_nothing(program, gcc_world, tool):
    tool.install()
    run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN),
        enter(type="AdwPasswordEntryRow", text="PIN"), settle(200)])
    assert tool.calls() == []


# ----- From a password of its own back to the PIN -----

def test_password_of_its_own_back_to_the_pin(program, gcc_world, tool):
    set_mode(gcc_world, "own\n")
    tool.install()
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=PIN_ROW), settle(), dump("pin"),
        field("Current Password", SECRET), field("PIN", PIN), dump("ready"),
        click(type="GtkButton", text="Save"), wait_for(type="CcPasswordStoreDialog", gone=True),
        call("update_row")])
    assert view(r.dump("pin")) == ([PIN_ROW], ["Current Password", "PIN"], [], ("Save", False))
    assert view(r.dump("ready"))[3] == ("Save", True)
    assert tool.calls() == [["mode", "pin"]]
    assert tool.requests() == [{"current": SECRET, "new": PIN}]
    assert r.value("update_row") == "PIN"


# ----- What the tool answers -----

@pytest.mark.parametrize("mode, status, emptied, text", [
    ("pin", 3, "PIN", "Wrong PIN. Try again."),
    ("own", 3, "Current Password", "Wrong password. Try again."),
])
def test_wrong_current_password_waits(program, gcc_world, tool, mode, status, emptied, text):
    if mode == "own":
        set_mode(gcc_world, "own")
    tool.install(status)
    first = "PIN" if mode == "pin" else "Current Password"
    r = run(gcc_world, program, [
        *([click(type="AdwActionRow", text=OWN_ROW)] if mode == "pin" else []),
        field(first, "0000000"), field("New Password", SECRET), field("Confirm Password", SECRET),
        click(type="GtkButton", contains="a"), wait_for(type="GtkLabel", text=text), dump("wrong"),
        wait(2300), dump("again")])
    wrong = r.dump("wrong")
    assert view(wrong)[2] == [(text, True)]
    assert wrong.one(type="AdwPasswordEntryRow", text=emptied)["value"] == ""
    assert wrong.one(type="AdwPasswordEntryRow", text="New Password").get("sensitive") is False
    assert view(wrong)[3][1] is False
    again = r.dump("again")
    assert again.one(type="AdwPasswordEntryRow", text="New Password").get("sensitive", True) is True
    # The emptied field is to be filled in again first
    assert view(again)[3][1] is False
    assert len(tool.calls()) == 1


def test_wrong_new_pin(program, gcc_world, tool):
    set_mode(gcc_world, "own")
    tool.install(4)
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=PIN_ROW), field("Current Password", SECRET), field("PIN", "1111"),
        click(type="GtkButton", text="Save"), wait_for(type="GtkLabel", text="Wrong PIN. Try again."),
        dump("d"), wait(2300), field("PIN", PIN), dump("again")])
    s = r.dump("d")
    assert view(s)[2] == [("Wrong PIN. Try again.", True)]
    assert s.one(type="AdwPasswordEntryRow", text="PIN")["value"] == ""
    assert s.one(type="AdwPasswordEntryRow", text="Current Password")["value"] == SECRET
    assert view(r.dump("again"))[3] == ("Save", True)


@pytest.mark.parametrize("status, text", [(5, "The Password Store is not running."),
                                          (1, "The Password Store could not be changed."),
                                          (2, "The Password Store could not be changed.")])
def test_failures_keep_the_fields(program, gcc_world, tool, status, text):
    tool.install(status)
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", SECRET),
        field("Confirm Password", SECRET), click(type="GtkButton", text="Save"),
        wait_for(type="GtkLabel", text=text), dump("d")])
    s = r.dump("d")
    assert view(s)[2] == [(text, True)]
    assert view(s)[3] == ("Save", True)
    assert s.one(type="AdwPasswordEntryRow", text="PIN")["value"] == PIN
    # Changing the choice clears the message
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", SECRET),
        field("Confirm Password", SECRET), click(type="GtkButton", text="Save"),
        wait_for(type="GtkLabel", text=text), click(type="AdwActionRow", text=PIN_ROW), settle(), dump("d")])
    assert view(r.dump("d"))[2] == []


def test_without_the_tool(program, gcc_world, tool):
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", SECRET),
        field("Confirm Password", SECRET), click(type="GtkButton", text="Save"),
        wait_for(type="GtkLabel", text="The Password Store could not be changed."), dump("d")])
    assert view(r.dump("d"))[3] == ("Save", True)
    messages = [m["message"] for m in r.warnings(ignore=IGNORED)]
    assert len(messages) == 1 and messages[0].startswith(f"Running {tool.file} failed")


def test_tool_killed(program, gcc_world, tool):
    tool.install()
    tool.file.write_text("#!/bin/bash\ncat >/dev/null\nkill -9 $$\n")
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", SECRET),
        field("Confirm Password", SECRET), click(type="GtkButton", text="Save"),
        wait_for(type="GtkLabel", text="The Password Store could not be changed.")])
    assert not r.warnings(ignore=IGNORED)


def test_closed_while_the_tool_runs(program, gcc_world, tool):
    tool.install(sleep=1)
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", PIN), field("New Password", SECRET),
        field("Confirm Password", SECRET), click(type="GtkButton", text="Save"), settle(100),
        call("close"), wait(1300), dump("d")])
    assert not r.dump("d").has(type="CcPasswordStoreDialog")
    assert not r.warnings(ignore=IGNORED)


def test_closed_during_the_wait_after_a_wrong_pin(program, gcc_world, tool):
    tool.install(3)
    r = run(gcc_world, program, [
        click(type="AdwActionRow", text=OWN_ROW), field("PIN", "0000"), field("New Password", SECRET),
        field("Confirm Password", SECRET), click(type="GtkButton", text="Save"),
        wait_for(type="GtkLabel", text="Wrong PIN. Try again."), call("close"), wait(2300), dump("d")])
    assert not r.dump("d").has(type="CcPasswordStoreDialog")
    assert not r.warnings(ignore=IGNORED)
