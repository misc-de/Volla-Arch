# "Data Usage" on the page of a SIM card in Mobile Network (cc-plinius-datausage.c): the row tells
# the usage of the billing period from org.plinius.DataUsage (a fake service on the test's system
# bus), the page it opens shows the period, the one before and the plan, and sends changes of the
# plan (SetPlan, once the user stops for a moment) and "Turn On Again" (Resume).

import pytest

from gcc_harness import (build_panel, call, click, dump, gcc_session, gcc_world, set_active,  # noqa: F401
                         settle, wait_for)

DAEMON = "/usr/bin/plinius-datausage"
NAME, PATH, IFACE = "org.plinius.DataUsage", "/org/plinius/DataUsage", "org.plinius.DataUsage"
ICCID = "8949000000000000001"
XML = f"""<node><interface name='{IFACE}'>
 <method name='GetUsage'><arg name='sim' type='s' direction='in'/><arg name='usage' type='a{{sv}}' direction='out'/></method>
 <method name='SetPlan'><arg name='sim' type='s' direction='in'/><arg name='cycle_day' type='u' direction='in'/>
  <arg name='warning' type='t' direction='in'/><arg name='limit' type='t' direction='in'/></method>
 <method name='Resume'><arg name='sim' type='s' direction='in'/></method>
 <signal name='Alert'><arg name='sim' type='s'/><arg name='kind' type='s'/><arg name='used' type='t'/>
  <arg name='threshold' type='t'/><arg name='period_end' type='x'/></signal>
</interface></node>"""

# 2027-01-01 to 2027-02-01, 2026-12-01 before it (UTC)
JAN1, FEB1, DEC1 = 1798761600, 1801440000, 1796083200
GB = 1000000000

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-datausage.h"

static GtkWidget *list;
static gboolean set_up;

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *group = adw_preferences_group_new ();
    const char *iccid = gcc_test_param (t, "iccid");

    list = gtk_list_box_new ();
    gtk_widget_add_css_class (list, "boxed-list");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), list);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (group));
    set_up = cc_plinius_datausage_setup (GTK_LIST_BOX (list), iccid && *iccid ? iccid : NULL);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "set_up")) {
        json_builder_add_boolean_value (result, set_up);
        return TRUE;
    }
    if (g_str_equal (name, "drop_row")) {
        /* The SIM's page goes away (the SIM was taken out) while the usage page is open */
        GtkWidget *row = gtk_widget_get_first_child (list);
        gtk_list_box_remove (GTK_LIST_BOX (list), row);
        json_builder_add_boolean_value (result, TRUE);
        return TRUE;
    }
    if (g_str_equal (name, "close_dialog")) {
        GtkRoot *root = gtk_widget_get_root (list);
        AdwDialog *dialog = adw_application_window_get_visible_dialog (ADW_APPLICATION_WINDOW (root));
        json_builder_add_boolean_value (result, dialog && adw_dialog_close (dialog));
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    reps = [(f'"{DAEMON}"', f'"{{root}}{DAEMON}"'), ("#define REFRESH_S 10", "#define REFRESH_S 1")]
    return build_panel(gcc_session, tmp_path_factory.mktemp("datausage"), "datausage", ["cc-plinius-datausage.c"],
                       GLUE, replacements={"cc-plinius-datausage.c": reps})


def usage(received=700 * 1000 * 1000, sent=500 * 1000 * 1000, day=1, warning=0, limit=0, paused=False,
          prev_start=DEC1, prev_received=3 * GB, prev_sent=400 * 1000 * 1000, start=JAN1, end=FEB1, apps=()):
    listed = ", ".join(f"('{k}', uint64 {rx}, uint64 {tx})" for k, rx, tx in apps) or ""
    apps_text = f"[{listed}]" if apps else "@a(stt) []"
    return (f"({{'apps': <{apps_text}>, 'cycle-day': <uint32 {day}>, 'cycle-start': <int64 {start}>, 'cycle-end': <int64 {end}>, "
            f"'received': <uint64 {received}>, 'sent': <uint64 {sent}>, 'previous-start': <int64 {prev_start}>, "
            f"'previous-received': <uint64 {prev_received}>, 'previous-sent': <uint64 {prev_sent}>, "
            f"'warning': <uint64 {warning}>, 'limit': <uint64 {limit}>, 'limit-reached': <{str(paused).lower()}>, "
            f"'paused': <{str(paused).lower()}>, 'active': <true>}},)")


class Phone:
    def __init__(self, program, world):
        import shutil
        self.root = program.root
        for d in list(self.root.iterdir()):
            shutil.rmtree(d) if d.is_dir() else d.unlink()
        self.world = world
        self.daemon = self.root / DAEMON.lstrip("/")
        self.daemon.parent.mkdir(parents=True)
        self.daemon.write_text("#!/bin/sh\n")
        self.daemon.chmod(0o755)

    def service(self, **replies):
        self.world.service("system", NAME, PATH, XML, replies={"GetUsage": usage(), **replies})

    def calls(self, member):
        return [c["args"] for c in self.world.calls(NAME, member)]


@pytest.fixture
def phone(program, gcc_world):
    return Phone(program, gcc_world)


PARAMS = {"iccid": ICCID}
ROW = {"type": "CcListRow", "text": "Data Usage"}
NBSP = " "


def run(program, gcc_world, steps, params=PARAMS, **kw):
    return gcc_world.run(program, steps, params=params, **kw)


def row(screen):
    return screen.one(**ROW)


def opened():
    return [click(**ROW), wait_for(type="AdwPreferencesDialog"), settle(300)]


def test_row_tells_the_usage_of_the_period(program, gcc_world, phone):
    phone.service()
    r = run(program, gcc_world, [call("set_up"), settle(300), dump("main")])
    assert r.value("set_up") is True
    assert row(r.dump("main"))["subtitle"] == f"1.2{NBSP}GB since Jan 1"
    assert phone.calls("GetUsage")[0] == [ICCID]
    assert not r.warnings()


def test_row_says_when_the_limit_paused_data(program, gcc_world, phone):
    phone.service(GetUsage=usage(paused=True, limit=GB))
    r = run(program, gcc_world, [settle(300), dump("main")])
    assert row(r.dump("main"))["subtitle"] == "Paused, the data limit is reached"


@pytest.mark.parametrize("params, executable", [({"iccid": ""}, True), (PARAMS, False)])
def test_nothing_without_an_iccid_or_the_package(program, gcc_world, phone, params, executable):
    phone.service()
    if not executable:
        phone.daemon.chmod(0o644)
    r = run(program, gcc_world, [call("set_up"), dump("main")], params=params)
    assert r.value("set_up") is False
    assert not r.dump("main").has(**ROW)
    assert phone.calls("GetUsage") == []


def test_nothing_without_a_system_bus(program, gcc_world, phone):
    phone.service()
    r = run(program, gcc_world, [call("set_up"), dump("main")], system_bus=False)
    assert r.value("set_up") is False
    assert [m["message"] for m in r.warnings()][0].startswith("No system bus: ")


def test_service_not_answering_is_logged(program, gcc_world, phone):
    phone.service(GetUsage={"error": "org.freedesktop.DBus.Error.ServiceUnknown", "message": "not running"})
    r = run(program, gcc_world, [settle(300), dump("main")])
    assert row(r.dump("main")).get("subtitle") in (None, "")
    # Each time it asks (set up, shown)
    assert {m["message"] for m in r.warnings()} == {"Cannot get the data usage: not running"}


def test_page_shows_the_period_the_one_before_and_the_plan(program, gcc_world, phone):
    phone.service(GetUsage=usage(day=1, warning=2 * GB, limit=5 * GB))
    r = run(program, gcc_world, opened() + [dump("page")])
    s = r.dump("page")
    used = s.one(type="AdwActionRow", text="Used")
    assert used["subtitle"] == "Jan 1 – Jan 31"
    assert [n["text"] for n in used.walk() if n.get("type") == "GtkLabel"][-1] == f"1.2{NBSP}GB"
    prev = s.one(type="AdwActionRow", text="Previous Period")
    assert prev["subtitle"] == "Dec 1 – Dec 31"
    assert [n["text"] for n in prev.walk() if n.get("type") == "GtkLabel"][-1] == f"3.4{NBSP}GB"
    assert s.one(type="AdwSpinRow", text="Period Starts On Day")["value"] == 1
    assert s.one(type="AdwSwitchRow", text="Data Warning")["active"] is True
    assert s.one(type="AdwSpinRow", text="Warn At")["value"] == 2.0
    assert s.one(type="AdwSwitchRow", text="Data Limit")["active"] is True
    assert s.one(type="AdwSpinRow", text="Limit")["value"] == 5.0
    assert s.has(type="GtkLevelBar")
    assert not s.has(type="AdwActionRow", text="Mobile Data Paused")
    # Nothing sent: only showing
    assert phone.calls("SetPlan") == []
    assert not r.warnings()


def test_page_without_a_plan_and_without_a_previous_period(program, gcc_world, phone):
    phone.service(GetUsage=usage(prev_start=0))
    s = run(program, gcc_world, opened() + [dump("page")]).dump("page")
    assert not s.has(type="AdwActionRow", text="Previous Period")
    assert s.one(type="AdwSwitchRow", text="Data Warning")["active"] is False
    assert not s.has(type="AdwSpinRow", text="Warn At")
    assert not s.has(type="AdwSpinRow", text="Limit")
    assert not s.has(type="GtkLevelBar")


def test_changes_go_out_together_once_the_user_stops(program, gcc_world, phone):
    phone.service()
    day = {"type": "AdwSpinRow", "text": "Period Starts On Day"}
    r = run(program, gcc_world, opened() + [
        {"op": "set_value", "target": day, "value": 14}, {"op": "set_value", "target": day, "value": 15},
        settle(1200)])
    assert phone.calls("SetPlan") == [[ICCID, 15, 0, 0]]
    assert not r.warnings()


def test_warning_switched_on_starts_at_2_gb(program, gcc_world, phone):
    phone.service()
    r = run(program, gcc_world, opened() + [set_active(True, type="AdwSwitchRow", text="Data Warning"), dump("on"),
                                            settle(1200)])
    assert phone.calls("SetPlan") == [[ICCID, 1, 2 * GB, 0]]
    assert r.dump("on").one(type="AdwSpinRow", text="Warn At")["value"] == 2.0


def test_warning_switched_on_under_a_limit_starts_at_80_percent(program, gcc_world, phone):
    phone.service(GetUsage=usage(limit=5 * GB))
    run(program, gcc_world, opened() + [set_active(True, type="AdwSwitchRow", text="Data Warning"), settle(1200)])
    assert phone.calls("SetPlan") == [[ICCID, 1, 4 * GB, 5 * GB]]


def test_limit_switched_on_starts_at_5_gb_and_off_again(program, gcc_world, phone):
    phone.service()
    control = gcc_world.control("system")
    # The service answers with the plan it got, as plinius-datausage does
    r = run(program, gcc_world, opened() + [
        control.set_reply(PATH, IFACE, "GetUsage", usage(limit=5 * GB)),
        set_active(True, type="AdwSwitchRow", text="Data Limit"), settle(1200), dump("on"),
        control.set_reply(PATH, IFACE, "GetUsage", usage()),
        set_active(False, type="AdwSwitchRow", text="Data Limit"), settle(1200), dump("off")])
    assert phone.calls("SetPlan") == [[ICCID, 1, 0, 5 * GB], [ICCID, 1, 0, 0]]
    assert r.dump("on").one(type="AdwSpinRow", text="Limit")["value"] == 5.0
    assert not r.dump("off").has(type="AdwSpinRow", text="Limit")


def test_amounts_are_sent_in_bytes(program, gcc_world, phone):
    phone.service(GetUsage=usage(warning=GB, limit=3 * GB))
    run(program, gcc_world, opened() + [
        {"op": "set_value", "target": {"type": "AdwSpinRow", "text": "Limit"}, "value": 2.5}, settle(1200)])
    assert phone.calls("SetPlan") == [[ICCID, 1, GB, 2500000000]]


def test_paused_data_turns_on_again(program, gcc_world, phone):
    phone.service(GetUsage=usage(paused=True, limit=GB))
    control = gcc_world.control("system")
    r = run(program, gcc_world, opened() + [dump("paused"),
                                            control.set_reply(PATH, IFACE, "GetUsage", usage(limit=GB)),
                                            click(type="GtkButton", text="Turn On Again"), settle(500), dump("after")])
    assert r.dump("paused").has(type="AdwActionRow", text="Mobile Data Paused")
    assert phone.calls("Resume") == [[ICCID]]
    assert not r.dump("after").has(type="AdwActionRow", text="Mobile Data Paused")


def test_refused_change_is_logged_and_the_page_shows_what_is_true(program, gcc_world, phone):
    phone.service(SetPlan={"error": "org.freedesktop.DBus.Error.AccessDenied",
                           "message": "Only the user of the unlocked phone may change mobile data settings"})
    r = run(program, gcc_world, opened() + [set_active(True, type="AdwSwitchRow", text="Data Limit"), settle(1500),
                                            dump("after")])
    assert [m["message"] for m in r.warnings()] == [
        "plinius-datausage: Only the user of the unlocked phone may change mobile data settings"]
    assert r.dump("after").one(type="AdwSwitchRow", text="Data Limit")["active"] is False


def test_closing_the_page_sends_what_is_pending(program, gcc_world, phone):
    phone.service()
    r = run(program, gcc_world, opened() + [
        {"op": "set_value", "target": {"type": "AdwSpinRow", "text": "Period Starts On Day"}, "value": 20},
        call("close_dialog"), settle(300), dump("closed")])
    assert r.value("close_dialog") is True
    assert phone.calls("SetPlan") == [[ICCID, 20, 0, 0]]
    assert not r.dump("closed").has(type="AdwPreferencesDialog")


def test_page_follows_the_usage_while_open(program, gcc_world, phone):
    phone.service(GetUsage=[usage(), usage(), usage(received=2 * GB)])
    r = run(program, gcc_world, opened() + [settle(1500), dump("later")])
    used = r.dump("later").one(type="AdwActionRow", text="Used")
    assert [n["text"] for n in used.walk() if n.get("type") == "GtkLabel"][-1] == f"2.5{NBSP}GB"



def test_closed_page_asks_no_more_and_opens_anew(program, gcc_world, phone):
    phone.service()
    # A call to the fake's control marks the moment the page is closed
    mark = gcc_world.control("system").set_reply(PATH, IFACE, "GetUsage", usage())
    r = run(program, gcc_world, opened() + [call("close_dialog"), mark, settle(2500)] + opened() + [dump("again")])
    after_close = gcc_world.calls_after("SetReply", name=NAME, member="GetUsage")
    # Only the one for the page opened again, none from the closed page's timer
    assert len(after_close) == 1
    assert r.dump("again").has(type="AdwPreferencesDialog")


def test_opening_twice_keeps_one_page(program, gcc_world, phone):
    phone.service()
    r = run(program, gcc_world, opened() + [click(**ROW), settle(300), dump("page")])
    assert len(r.dump("page").find(type="AdwPreferencesDialog")) == 1


def test_sim_page_going_away_while_the_usage_page_is_open(program, gcc_world, phone):
    phone.service()
    r = run(program, gcc_world, opened() + [
        {"op": "set_value", "target": {"type": "AdwSpinRow", "text": "Period Starts On Day"}, "value": 9},
        call("drop_row"), settle(1200), call("close_dialog"), settle(300)])
    assert r.value("drop_row") is True
    # The page's rows no longer call back into what is gone: nothing sent, nothing crashed
    assert phone.calls("SetPlan") == []



def app_rows(screen):
    group = screen.one(type="AdwPreferencesGroup", text="Apps")
    return [(r["text"], [n["text"] for n in r.walk() if n.get("type") == "GtkLabel"][-1])
            for r in group.walk() if r.get("type") == "AdwActionRow"]


def test_apps_largest_first_with_their_names(program, gcc_world, phone):
    apps_dir = gcc_world.data_dir / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    (apps_dir / "org.gnome.Epiphany.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Web\nExec=true\nIcon=org.gnome.Epiphany\n")
    (apps_dir / "org.example.NoIcon.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=No Icon\nExec=true\n")
    phone.service(GetUsage=usage(apps=[
        ("app/org.gnome.Epiphany", 600 * 1000 * 1000, 30 * 1000 * 1000),
        ("android", 300 * 1000 * 1000, 20 * 1000 * 1000),
        ("system/systemd-resolved.service", 2000000, 0),
        ("tethering", 1000000, 500000),
        ("app/org.example.Gone", 900000, 0),
        ("app/org.example.NoIcon", 500000, 0),
        ("user/weird", 1000, 0),
        ("other", 2000, 0),
        ("kernel", 1000, 0),
        ("app/org.example.Nothing", 0, 0)]))
    r = run(program, gcc_world, opened() + [dump("page")])
    s = r.dump("page")
    assert app_rows(s) == [("Web", f"630.0{NBSP}MB"), ("Android Apps", f"320.0{NBSP}MB"),
                           ("systemd-resolved", f"2.0{NBSP}MB"), ("Hotspot and USB Tethering", f"1.5{NBSP}MB"),
                           ("org.example.Gone", f"900.0{NBSP}kB"), ("No Icon", f"500.0{NBSP}kB"),
                           ("weird", f"1.0{NBSP}kB"), ("System and Other", f"2.0{NBSP}kB"),
                           ("System and Other", f"1.0{NBSP}kB")]
    group = s.one(type="AdwPreferencesGroup", text="Apps")
    assert group["subtitle"] == "This billing period. Android apps and the hotspot count as a whole."


def test_apps_at_most_fifteen(program, gcc_world, phone):
    phone.service(GetUsage=usage(apps=[(f"system/s{i:02}.service", 100 - i, 0) for i in range(20)]))
    s = run(program, gcc_world, opened() + [dump("page")]).dump("page")
    names = [n for n, _ in app_rows(s)]
    assert names == [f"s{i:02}" for i in range(15)]


def test_apps_hidden_while_there_are_none(program, gcc_world, phone):
    phone.service()
    s = run(program, gcc_world, opened() + [dump("page")]).dump("page")
    assert not s.has(type="AdwPreferencesGroup", text="Apps")


def test_apps_follow_the_usage_without_doubling(program, gcc_world, phone):
    phone.service(GetUsage=usage(apps=[("android", 1000, 0)]))
    control = gcc_world.control("system")
    r = run(program, gcc_world, opened() + [
        control.set_reply(PATH, IFACE, "GetUsage", usage(apps=[("android", 5000, 0), ("other", 10, 0)])),
        settle(1500), dump("later")])
    assert app_rows(r.dump("later")) == [("Android Apps", f"5.0{NBSP}kB"), ("System and Other", "10 bytes")]
