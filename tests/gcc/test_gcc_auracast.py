# "Share Audio" on the Bluetooth panel (cc-plinius-auracast.c): a row at the top, below Contacts,
# only with plinius-auracast (its daemon in the program's root and the schema org.plinius.auracast),
# opens the page with the tag plinius-share-audio (the quick setting's long press). The page shows
# the broadcast of org.plinius.Auracast (a fake on the private session bus): the switch, the
# password with a button for a new one, "Without Password" and the quality (both keys of
# org.plinius.auracast). The switch calls Start and Stop, says why a start failed, and the page
# follows the daemon's PropertiesChanged; without the daemon on the bus everything is off and
# nothing starts it.

import pytest

from gcc_harness import (build_panel, click, dump, gcc_session, gcc_world, push, select,  # noqa: F401
                         set_active, settle, wait_for)

DAEMON = "/usr/lib/plinius-auracast/plinius-auracast-daemon"
PBAP_ASK = "/usr/lib/bluetooth/plinius-pbap-ask"
NAME, PATH, IFACE = "org.plinius.Auracast", "/org/plinius/Auracast", "org.plinius.Auracast"
SCHEMA = "org.plinius.auracast"
XML = f"""<node><interface name="{IFACE}">
 <method name="Start"/><method name="Stop"/><method name="NewCode"/>
 <property name="Available" type="b" access="read"/><property name="Active" type="b" access="read"/>
 <property name="Code" type="s" access="read"/><property name="Quality" type="s" access="read"/>
</interface></node>"""
DESCRIPTION = ("Everyone nearby with an Auracast receiver can listen to what the phone plays. "
               "Sharing ends after five minutes without sound and when Bluetooth goes off.")

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-bt-contacts.h"

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *toolbar = gtk_widget_get_ancestor (GTK_WIDGET (t->page), ADW_TYPE_TOOLBAR_VIEW);

    cc_plinius_bt_contacts_add (t->panel, ADW_TOOLBAR_VIEW (toolbar));
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("auracast"), "auracast",
                       ["cc-plinius-bt-contacts.c", "cc-plinius-auracast.c"], GLUE,
                       replacements={
                           "cc-plinius-bt-contacts.c": [(f'"{PBAP_ASK}"', f'"{{root}}{PBAP_ASK}"')],
                           "cc-plinius-auracast.c": [(f'"{DAEMON}"', f'"{{root}}{DAEMON}"')]})


def installed(program, path):
    f = program.root / path.lstrip("/")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("#!/bin/sh\n")
    f.chmod(0o755)
    return f


@pytest.fixture
def auracast(program):
    """plinius-auracast installed: its daemon in the program's root."""
    f = installed(program, DAEMON)
    yield f
    f.unlink()


@pytest.fixture
def obex(program):
    f = installed(program, PBAP_ASK)
    yield f
    f.unlink()


def daemon(world, active=False, code="", own=True, replies=None):
    world.service("session", NAME, PATH, XML, own=own, replies=replies, properties={
        "Available": "true", "Active": "true" if active else "false", "Code": repr(code),
        "Quality": "'standard'"})


def gsettings_get(key, label):
    return {"op": "gsettings_get", "schema": SCHEMA, "key": key, "label": label}


def gsettings_set(key, value):
    return {"op": "gsettings_set", "schema": SCHEMA, "key": key, "value": value}


def within(node, **sel):
    """The nodes below node (itself included) that match sel."""
    return [c for c in node.walk() if c.matches(**sel)]


OPEN = [click(type="AdwActionRow", text="Share Audio"), wait_for(type="AdwSwitchRow", text="Share Audio"),
        settle()]


def page_state(screen):
    switch = screen.one(type="AdwSwitchRow", text="Share Audio")
    code = screen.one(type="AdwActionRow", text="Password")
    button, = within(code, tooltip="New Password")
    quality = screen.one(type="AdwComboRow", text="Quality")
    public = screen.one(type="AdwSwitchRow", text="Without Password")
    return {"on": switch.get("active"), "switch": switch.get("subtitle"),
            "switch sensitive": switch.get("sensitive", True), "code": code.get("subtitle"),
            "new": button.get("sensitive", True), "quality": quality.get("selected"),
            "public": public.get("active")}


def test_without_plinius_auracast_nothing_shows(program, gcc_world):
    daemon(gcc_world)
    r = gcc_world.run(program, [dump("panel")])
    assert not r.dump("panel").has(type="AdwActionRow", text="Share Audio")
    assert not gcc_world.calls(NAME)


def test_row_below_contacts_and_off_without_the_daemon(program, gcc_world, auracast, obex):
    r = gcc_world.run(program, [dump("panel"), *OPEN, dump("page")])
    panel = r.dump("panel")
    rows = [n["text"] for n in panel.find(type="AdwActionRow")]
    assert rows[:2] == ["Contacts", "Share Audio"]
    row = panel.one(type="AdwActionRow", text="Share Audio")
    assert row["subtitle"] == "For Auracast earbuds, hearing aids and speakers"
    assert any(c.get("icon") == "audio-speakers-symbolic" for c in row.walk())
    assert within(row, type="GtkLabel", text="Off")
    page = r.dump("page")
    assert page.has(type="AdwNavigationPage", text="Share Audio")
    group = page.one(type="AdwPreferencesGroup", subtitle=DESCRIPTION)
    assert within(group, type="AdwSwitchRow", text="Share Audio")
    assert page_state(page) == {"on": False, "switch": None, "switch sensitive": True,
                                "code": "A new one at each start", "new": False, "quality": 0,
                                "public": False}
    assert page.has(type="AdwPreferencesGroup", text="Options")
    # Showing the page starts nothing
    assert not gcc_world.calls(NAME)
    assert not r.warnings()


def test_only_share_audio_without_bluez_obex_plinius(program, gcc_world, auracast):
    r = gcc_world.run(program, [dump("panel")])
    panel = r.dump("panel")
    assert [n["text"] for n in panel.find(type="AdwActionRow")][:1] == ["Share Audio"]
    assert not panel.has(type="AdwActionRow", text="Contacts")


def test_a_running_broadcast_shows_its_password(program, gcc_world, auracast):
    daemon(gcc_world, active=True, code="K7QX2M9P")
    r = gcc_world.run(program, [wait_for(type="GtkLabel", text="On"), dump("panel"), *OPEN, dump("page")])
    assert within(r.dump("panel").one(type="AdwActionRow", text="Share Audio"), type="GtkLabel", text="On")
    state = page_state(r.dump("page"))
    assert state["on"] is True and state["code"] == "K7QX2M9P" and state["new"] is True


def test_the_tag_opens_the_page(program, gcc_world, auracast):
    r = gcc_world.run(program, [push("plinius-share-audio"), wait_for(type="AdwSwitchRow", text="Share Audio"),
                                dump("page")])
    assert r.dump("page").has(type="AdwNavigationPage", text="Share Audio")


def test_the_switch_starts_and_the_page_follows(program, gcc_world, auracast):
    daemon(gcc_world)
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *OPEN, set_active(True, type="AdwSwitchRow", text="Share Audio"), settle(200),
        ctl.set_property(PATH, IFACE, "Code", "'K7QX2M9P'"),
        ctl.set_property(PATH, IFACE, "Active", "true"),
        wait_for(type="AdwActionRow", subtitle="K7QX2M9P"), dump("on"),
        click(tooltip="New Password"), settle(200),
        set_active(False, type="AdwSwitchRow", text="Share Audio"), settle(200),
        ctl.set_property(PATH, IFACE, "Active", "false"),
        wait_for(type="AdwActionRow", subtitle="A new one at each start"), dump("off")])
    assert [c["member"] for c in gcc_world.calls(NAME)] == ["Start", "NewCode", "Stop"]
    on = page_state(r.dump("on"))
    assert on["on"] is True and on["code"] == "K7QX2M9P" and on["switch sensitive"] is True
    assert page_state(r.dump("off"))["on"] is False
    assert not r.warnings()


@pytest.mark.parametrize("error, text", [
    ("org.plinius.Auracast.Error.Unavailable", "Switch on Bluetooth first"),
    ("org.plinius.Auracast.Error.Failed", "Sharing could not start"),
])
def test_a_failed_start_says_why(program, gcc_world, auracast, error, text):
    daemon(gcc_world, replies={"Start": {"error": error, "message": "no"}})
    r = gcc_world.run(program, [*OPEN, set_active(True, type="AdwSwitchRow", text="Share Audio"),
                                wait_for(type="AdwSwitchRow", subtitle=text), dump("page")])
    state = page_state(r.dump("page"))
    assert state["on"] is False and state["switch"] == text
    assert r.warnings(ignore=[r"^Share Audio: "]) == []


def test_without_the_daemon_a_start_fails(program, gcc_world, auracast):
    # Not on the bus and nothing to start it: the call fails, the page says so
    r = gcc_world.run(program, [*OPEN, set_active(True, type="AdwSwitchRow", text="Share Audio"),
                                wait_for(type="AdwSwitchRow", subtitle="Sharing could not start"), dump("page")])
    assert page_state(r.dump("page"))["on"] is False


def test_options_are_the_daemons_keys(program, gcc_world, auracast):
    daemon(gcc_world)
    r = gcc_world.run(program, [
        *OPEN, set_active(True, type="AdwSwitchRow", text="Without Password"), settle(),
        dump("public"), gsettings_get("public", "public key"),
        select(index=1, type="AdwComboRow", text="Quality"), settle(), gsettings_get("quality", "quality"),
        gsettings_set("quality", "'standard'"), settle(), dump("standard")])
    assert r.value("public key") == "true"
    assert page_state(r.dump("public"))["code"] == "None, anyone nearby can listen"
    assert r.value("quality") == "'high'"
    assert page_state(r.dump("standard"))["quality"] == 0
    # The options start nothing
    assert not gcc_world.calls(NAME)


def test_a_stored_high_quality_shows(program, gcc_world, auracast):
    r = gcc_world.run(program, [gsettings_set("quality", "'high'"), *OPEN, dump("page")])
    assert page_state(r.dump("page"))["quality"] == 1
