# File Sharing on Remote Access (cc-plinius-file-sharing.c, its row added by cc-desktop-vnc-panel.c,
# the Sharing panel hidden by patch 0106), here on a test panel with an overview row of its own:
#
# - The row says On while gsd-sharing has File Sharing on for the current network, and is hidden
#   without gnome-user-share (its schema org.gnome.desktop.file-sharing).
# - The page's switch turns it on and off for the current network (gsd-sharing's EnableService and
#   DisableService on the session bus), only where gsd-sharing allows it (SharingStatus); the other
#   networks it is on are listed with a button that takes each off. gsd-sharing is a fake.
# - The address row shows dav://<Avahi's name>:<port> while gnome-user-share's Apache runs (its pid
#   in ~/.config/user-share/pid, "Listen N" on that process's command line, read from a stand-in
#   /proc in the program's root), a hint and an unusable copy button while it does not, checked
#   again every 2 seconds while the page shows. Avahi is a fake on the test's system bus.
# - The password goes to ~/.config/user-share/passwd in Apache's htdigest format, 0600, its
#   directory made when missing; an empty one removes the file; the entry shows dots only when a
#   password is set. Require Password is the schema's require-password; while it is on and no
#   password is set, a row under the address says that no computer gets in.
# - The page's description names the device name of System › About (hostnamed's PrettyHostname).

import hashlib
import shutil
import socket
import stat

import pytest

from fake_schemas import schemas_with
from fake_nm import FakeNM
from fake_sharing import (SCHEMA, SCHEMA_XML, SERVICE_SCHEMA, SERVICE_SCHEMA_XML, SHARING, SHARING_PATH,
                          SHARING_XML, listed)
from gcc_harness import (back, build_panel, call, click, dump, gcc_session, gcc_world, push,  # noqa: F401
                         set_active, set_text, settle, wait_for)

AVAHI = "org.freedesktop.Avahi"
AVAHI_XML = """<node><interface name='org.freedesktop.Avahi.Server'>
<method name='GetHostNameFqdn'><arg type='s' direction='out'/></method>
</interface></node>"""
HOSTNAME = "org.freedesktop.hostname1"
HOSTNAME_PATH = "/org/freedesktop/hostname1"
HOSTNAME_XML = """<node><interface name="org.freedesktop.hostname1">
 <property name="Hostname" type="s" access="read"/>
 <property name="StaticHostname" type="s" access="read"/>
 <property name="PrettyHostname" type="s" access="read"/>
</interface></node>"""
PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_XML = """<node><interface name="org.freedesktop.portal.OpenURI">
 <method name="OpenURI"><arg type="s" name="parent_window" direction="in"/>
  <arg type="s" name="uri" direction="in"/><arg type="a{sv}" name="options" direction="in"/>
  <arg type="o" name="handle" direction="out"/></method>
 <method name="OpenFile"><arg type="s" name="parent_window" direction="in"/>
  <arg type="h" name="fd" direction="in"/><arg type="a{sv}" name="options" direction="in"/>
  <arg type="o" name="handle" direction="out"/></method>
 <method name="OpenDirectory"><arg type="s" name="parent_window" direction="in"/>
  <arg type="h" name="fd" direction="in"/><arg type="a{sv}" name="options" direction="in"/>
  <arg type="o" name="handle" direction="out"/></method>
 <property name="version" type="u" access="read"/>
</interface></node>"""
SERVICE = "gnome-user-share-webdav"
HINT = "Shown while File Sharing is on"
REALM = "Please log in as the user guest"
WIFI = "802-11-wireless"

GLUE = r'''
#include "gcc_driver.h"
#include "cc-list-row.h"
#include "cc-plinius-file-sharing.h"
#include "shell/cc-object-storage.h"

#include <glib/gstdio.h>

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *group = adw_preferences_group_new ();
    GtkWidget *row = g_object_new (CC_TYPE_LIST_ROW, "show-arrow", TRUE, "use-underline", TRUE, "action-name",
                                   "navigation.push", NULL);

    /* As GNOME Settings' main () does */
    cc_object_storage_initialize ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), "_File Sharing");
    gtk_actionable_set_action_target (GTK_ACTIONABLE (row), "s", "plinius-files");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (group));
    cc_plinius_file_sharing_add (t->panel, row, "plinius-files");
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "write")) {
        cc_plinius_file_sharing_write_password (json_array_get_string_element (args, 0));
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "write_null")) {
        cc_plinius_file_sharing_write_password (NULL);
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "rename")) {
        g_assert (g_rename (json_array_get_string_element (args, 0), json_array_get_string_element (args, 1)) == 0);
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "require")) {
        g_autoptr(GSettings) settings = g_settings_new ("org.gnome.desktop.file-sharing");
        g_autofree char *value = g_settings_get_string (settings, "require-password");

        json_builder_add_string_value (result, value);
        return TRUE;
    }
    if (g_str_equal (name, "set_require")) {
        g_autoptr(GSettings) settings = g_settings_new ("org.gnome.desktop.file-sharing");

        g_settings_set_string (settings, "require-password", json_array_get_string_element (args, 0));
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "enabled") || g_str_equal (name, "set_enabled")) {
        /* gsd-sharing's list of the networks gnome-user-share is on */
        g_autoptr(GSettings) settings = g_settings_new_with_path (
            "org.gnome.settings-daemon.plugins.sharing.service",
            "/org/gnome/settings-daemon/plugins/sharing/gnome-user-share-webdav/");
        g_auto(GStrv) list = NULL;

        if (g_str_equal (name, "set_enabled")) {
            g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();

            for (guint i = 0; i < json_array_get_length (args); i++)
                g_strv_builder_add (builder, json_array_get_string_element (args, i));
            list = g_strv_builder_end (builder);
            g_settings_set_strv (settings, "enabled-connections", (const char *const *) list);
            json_builder_add_null_value (result);
            return TRUE;
        }
        list = g_settings_get_strv (settings, "enabled-connections");
        json_builder_begin_array (result);
        for (char **u = list; *u; u++)
            json_builder_add_string_value (result, *u);
        json_builder_end_array (result);
        return TRUE;
    }
    if (g_str_equal (name, "clipboard")) {
        /* What the copy button put on the clipboard */
        GdkClipboard *clipboard = gtk_widget_get_clipboard (GTK_WIDGET (t->panel));
        GdkContentProvider *content = gdk_clipboard_get_content (clipboard);
        g_auto(GValue) value = G_VALUE_INIT;

        g_value_init (&value, G_TYPE_STRING);
        if (content && gdk_content_provider_get_value (content, &value, NULL))
            json_builder_add_string_value (result, g_value_get_string (&value));
        else
            json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "unref_panel")) {
        /* The panel goes while calls are still out: their answers find nothing freed */
        GtkWidget *nav = GTK_WIDGET (gtk_widget_get_ancestor (GTK_WIDGET (t->panel), ADW_TYPE_NAVIGATION_VIEW));

        g_object_add_weak_pointer (G_OBJECT (t->panel), (gpointer *) &t->panel);
        adw_navigation_view_replace (ADW_NAVIGATION_VIEW (nav), NULL, 0);
        json_builder_add_boolean_value (result, t->panel == NULL);
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("file-sharing"), "file-sharing",
                       ["cc-plinius-file-sharing.c"], GLUE,
                       replacements={"cc-plinius-file-sharing.c": [('"/proc"', '"{root}/proc"')]},
                       upstream=("panels/common/cc-hostname.c", "panels/common/hostname-helper.c",
                                 "shell/cc-object-storage.c"),
                       pkgs=("libnm",))


@pytest.fixture(scope="module")
def schemas(gcc_session, tmp_path_factory):
    return schemas_with(gcc_session, tmp_path_factory.mktemp("schemas"),
                        {SCHEMA: SCHEMA_XML, SERVICE_SCHEMA: SERVICE_SCHEMA_XML})


@pytest.fixture(scope="module")
def schemas_without_gsd(gcc_session, tmp_path_factory):
    """gnome-user-share's schema, not gnome-settings-daemon's list of networks"""
    return schemas_with(gcc_session, tmp_path_factory.mktemp("schemas-no-gsd"), {SCHEMA: SCHEMA_XML})


class Share:
    def __init__(self, program, world, schemas):
        self.root = program.root
        for d in list(self.root.iterdir()):
            shutil.rmtree(d) if d.is_dir() else d.unlink()
        self.world = world
        self.dir = world.home / ".config" / "user-share"
        world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas)
        world.service("system", HOSTNAME, HOSTNAME_PATH, HOSTNAME_XML,
                      properties={"Hostname": "'plinius'", "StaticHostname": "'plinius'",
                                  "PrettyHostname": "'Volla Phone'"})

    def server(self, pid=4242, args=("/usr/bin/httpd", "-f", "/usr/share/gnome-user-share/dav_user_2.4.conf",
                                     "-C", "Listen 4711", "-D", "RequirePasswordAlways"), pid_text=None):
        """gnome-user-share's Apache: its pid file and the process's command line"""
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "pid").write_text(pid_text if pid_text is not None else f"{pid}\n")
        if args is not None:
            proc = self.root / "proc" / str(pid)
            proc.mkdir(parents=True, exist_ok=True)
            (proc / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in args))

    def avahi(self, name="plinius-2.local", **kw):
        self.world.service("system", AVAHI, "/", AVAHI_XML, replies={"GetHostNameFqdn": f"({name!r},)"}, **kw)

    def gsd(self, networks=(), current="uuid-home", name="Home", status=3, replies=None, **kw):
        """gsd-sharing: the networks File Sharing is on ([(uuid, name, carrier)]), the current
        network and its SharingStatus (0 offline, 1 mobile broadband, 2 low security, 3 available)"""
        self.world.service("session", SHARING, SHARING_PATH, SHARING_XML,
                           properties={"CurrentNetwork": f"{current!r}", "CurrentNetworkName": f"{name!r}",
                                       "CarrierType": f"{WIFI!r}", "SharingStatus": f"uint32 {status}"},
                           replies={"ListNetworks": listed(networks), **(replies or {})}, **kw)

    def passwd(self):
        return self.dir / "passwd"

    def nm(self, *connections):
        """NetworkManager with saved connections: (uuid, id, type[, wifi mode]); after the other
        fake services (starting it starts the buses with those)"""
        nm = FakeNM(self.world)
        for uuid, name, kind, *mode in connections:
            extra = ""
            if kind == WIFI:
                ssid = "[" + ", ".join(f"byte {b:#x}" for b in name.encode()) + "]"
                extra = f", '802-11-wireless': {{'ssid': <{ssid}>, 'mode': <'{mode[0] if mode else 'infrastructure'}'>}}"
            nm.connection(f"{{'connection': {{'id': <'{name}'>, 'uuid': <'{uuid}'>, 'type': <'{kind}'>}}{extra}}}")
        nm.start()
        return nm


HOME = ("uuid-home", "Home", WIFI)
OFFICE = ("uuid-office", "Office", WIFI)
DOCK = ("uuid-dock", "Dock", "802-3-ethernet")


@pytest.fixture
def share(program, gcc_world, schemas):
    return Share(program, gcc_world, schemas)


PAGE = {"type": "AdwNavigationPage", "tag": "plinius-files"}
SHOW = [push("plinius-files"), wait_for(**PAGE)]
SWITCH = {"type": "AdwSwitchRow", "text": "File Sharing"}


def fallback_host():
    name = socket.gethostname()
    return name if "." in name else f"{name}.local"


def nav_label(screen):
    row = screen.one(type="CcListRow", text="File Sharing")
    labels = [n.get("text") for n in row.walk() if n.get("type") == "GtkLabel"]
    return labels[-1] if labels else None


def page(screen):
    return screen.within(**PAGE)


def switch(screen):
    return page(screen).one(**SWITCH)


def address(screen):
    return page(screen).one(type="AdwActionRow", text="File Sharing Address")["subtitle"]


def copy_usable(screen):
    return page(screen).one(type="GtkButton", tooltip="Copy").get("sensitive", True)


NETWORKS = {"type": "AdwPreferencesGroup", "text": "Networks"}


def nets(screen):
    """[(name, subtitle, on, usable)] of the list of networks, [] without it"""
    if not page(screen).has(**NETWORKS):
        return []
    return [(r["text"], r.get("subtitle"), r["active"], r.get("sensitive", True))
            for r in page(screen).within(**NETWORKS).find(type="AdwSwitchRow")]


def net(name):
    return {"type": "AdwSwitchRow", "text": name}


# ----- The overview's row -----

@pytest.mark.parametrize("networks, shown", [([HOME], "On"), ([OFFICE], "Off"), ([], "Off")])
def test_the_row_says_whether_it_is_on_here(program, gcc_world, share, networks, shown):
    share.gsd(networks)
    r = gcc_world.run(program, [settle(300), dump("overview")])
    assert nav_label(r.dump("overview")) == shown
    assert gcc_world.calls(SHARING, "ListNetworks")[0]["args"] == [SERVICE]
    assert not r.warnings()


def test_no_row_and_no_page_without_gnome_user_share(program, gcc_world, share, gcc_session):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(gcc_session.schemas)
    share.gsd([HOME])
    r = gcc_world.run(program, [settle(200), dump("overview")])
    assert not r.dump("overview").has(type="CcListRow", text="File Sharing")
    assert not gcc_world.calls(SHARING)
    assert not r.warnings()


@pytest.mark.parametrize("gsd", ["missing", "left"])
def test_without_gsd_sharing_it_is_off_and_not_available(program, gcc_world, share, gsd):
    if gsd == "left":
        share.gsd([HOME], own=False)
    r = gcc_world.run(program, [settle(200), dump("overview"), *SHOW, dump("page")])
    assert nav_label(r.dump("overview")) == "Off"
    sw = switch(r.dump("page"))
    assert sw["subtitle"] == "Not available"
    assert sw["active"] is False and sw.get("sensitive", True) is False
    assert not r.warnings()


def test_without_a_session_bus(program, gcc_world, share):
    r = gcc_world.run(program, [settle(200), *SHOW, dump("page")], session_bus=False)
    assert switch(r.dump("page"))["subtitle"] == "Not available"
    assert not r.warnings(ignore=(r"session bus",))


# ----- The switch and the networks -----

def test_the_page_on_the_current_network(program, gcc_world, share):
    share.gsd([HOME])
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")])
    s = r.dump("page")
    sw = switch(s)
    assert sw["active"] is True and sw.get("sensitive", True) is True
    assert sw["subtitle"] == "Current network: Home"
    texts = page(s).texts()
    assert ("File sharing allows sharing the Public folder with other devices on the current network. This "
            "device will be visible as “Volla Phone”. The name is set under System › About.") in texts
    assert not r.warnings()


NM_HOME = ("uuid-home", "Home", WIFI)
NM_OFFICE = ("uuid-office", "office", WIFI)
NM_DOCK = ("uuid-dock", "Dock", "802-3-ethernet")
NM_HOTSPOT = ("uuid-ap", "Hotspot", WIFI, "ap")
NM_MOBILE = ("uuid-gsm", "Provider", "gsm")
NM_VPN = ("uuid-vpn", "Work", "vpn")


def test_every_known_network_with_a_switch(program, gcc_world, share):
    # gsd-sharing has one NetworkManager no longer knows
    share.gsd([HOME, ("uuid-gone", "Cafe", WIFI)])
    share.nm(NM_OFFICE, NM_HOME, NM_DOCK, NM_HOTSPOT, NM_MOBILE, NM_VPN)
    r = gcc_world.run(program, [*SHOW, settle(300), dump("page")])
    s = r.dump("page")
    # The current one first, then by name; the hotspot, mobile data and VPNs are not networks here
    assert nets(s) == [("Home", "Current network", True, True), ("Cafe", None, True, True),
                       ("Dock", None, False, True), ("office", None, False, True)]
    group = page(s).one(**NETWORKS)
    assert group["subtitle"] == ("File Sharing starts by itself on the networks switched on here, only for "
                                 "computers on that network: never from the internet or over mobile data.")
    icons = [n.get("icon") for n in page(s).within(**NETWORKS).find(type="GtkImage")]
    assert icons[:4] == ["network-wireless-symbolic", "network-wireless-symbolic", "network-wired-symbolic",
                         "network-wireless-symbolic"]
    assert not r.warnings()


def test_no_networks_no_list(program, gcc_world, share):
    share.gsd([])
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")])
    assert not page(r.dump("page")).has(**NETWORKS)


def test_switching_another_network_on(program, gcc_world, share):
    share.gsd([HOME])
    share.nm(NM_HOME, NM_DOCK)
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(300),
        call("set_enabled", "uuid-home", label="before"),
        ctl.set_reply(SHARING_PATH, SHARING, "ListNetworks", listed([HOME, DOCK])),
        set_active(True, **net("Dock")), settle(300), call("enabled"), dump("page")])
    # Into gsd-sharing's list: it starts there when the phone joins it
    assert r.value("enabled") == ["uuid-home", "uuid-dock"]
    assert not gcc_world.calls(SHARING, "EnableService")
    assert ("Dock", None, True, True) in nets(r.dump("page"))
    assert not r.warnings()


def test_a_network_already_in_gsds_list_is_not_added_twice(program, gcc_world, share):
    share.gsd([HOME])
    share.nm(NM_HOME, NM_DOCK)
    r = gcc_world.run(program, [
        *SHOW, settle(300), call("set_enabled", "uuid-home", "uuid-dock"),
        set_active(True, **net("Dock")), settle(300), call("enabled")])
    assert r.value("enabled") == ["uuid-home", "uuid-dock"]


def test_switching_the_current_network_on_in_the_list(program, gcc_world, share):
    share.gsd([])
    share.nm(NM_HOME)
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(300),
        ctl.set_reply(SHARING_PATH, SHARING, "ListNetworks", listed([HOME])),
        set_active(True, **net("Home")), settle(300), dump("page")])
    assert [c["args"] for c in gcc_world.calls(SHARING, "EnableService")] == [[SERVICE]]
    assert switch(r.dump("page"))["active"] is True
    assert nets(r.dump("page")) == [("Home", "Current network", True, True)]


def test_switching_a_network_off(program, gcc_world, share):
    share.gsd([HOME, DOCK])
    share.nm(NM_HOME, NM_DOCK)
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(300),
        ctl.set_reply(SHARING_PATH, SHARING, "ListNetworks", listed([HOME])),
        set_active(False, **net("Dock")), settle(300), dump("page")])
    assert [c["args"] for c in gcc_world.calls(SHARING, "DisableService")] == [[SERVICE, "uuid-dock"]]
    assert nets(r.dump("page")) == [("Home", "Current network", True, True), ("Dock", None, False, True)]
    assert not r.warnings()


def test_without_gsds_settings_other_networks_cannot_go_on(program, gcc_world, share, schemas_without_gsd):
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas_without_gsd)
    share.gsd([("uuid-office", "office", WIFI)], current="uuid-home")
    share.nm(NM_HOME, NM_DOCK, NM_OFFICE)
    r = gcc_world.run(program, [*SHOW, settle(300), dump("page")])
    # The current one through gsd-sharing, one that is on can go off, the others not
    assert nets(r.dump("page")) == [("Home", "Current network", False, True), ("Dock", None, False, False),
                                    ("office", None, True, True)]


def test_without_gsd_sharing_the_list_cannot_be_used(program, gcc_world, share):
    share.nm(NM_HOME)
    r = gcc_world.run(program, [*SHOW, settle(300), dump("page")])
    assert nets(r.dump("page")) == [("Home", None, False, False)]


def test_without_networkmanager_only_gsds_networks(program, gcc_world, share):
    share.gsd([HOME, OFFICE])
    r = gcc_world.run(program, [*SHOW, settle(300), dump("page")])
    assert nets(r.dump("page")) == [("Home", "Current network", True, True), ("Office", None, True, True)]


def test_switching_on(program, gcc_world, share):
    share.gsd([OFFICE])
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(200), dump("off"),
        ctl.set_reply(SHARING_PATH, SHARING, "ListNetworks", listed([OFFICE, HOME])),
        set_active(True, **SWITCH), settle(300), dump("on"), back(), settle(200), dump("overview")])
    assert switch(r.dump("off"))["active"] is False
    assert [c["args"] for c in gcc_world.calls(SHARING, "EnableService")] == [[SERVICE]]
    s = r.dump("on")
    assert switch(s)["active"] is True and switch(s).get("sensitive", True) is True
    assert nav_label(r.dump("overview")) == "On"


def test_switching_off(program, gcc_world, share):
    share.gsd([HOME])
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(200),
        ctl.set_reply(SHARING_PATH, SHARING, "ListNetworks", listed([])),
        set_active(False, **SWITCH), settle(300), dump("off"), back(), settle(200), dump("overview")])
    assert [c["args"] for c in gcc_world.calls(SHARING, "DisableService")] == [[SERVICE, "uuid-home"]]
    assert switch(r.dump("off"))["active"] is False
    assert nav_label(r.dump("overview")) == "Off"
    assert not r.warnings()


def test_a_refused_switch_goes_back(program, gcc_world, share):
    share.gsd([], replies={"EnableService": {"error": "org.freedesktop.DBus.Error.Failed", "message": "no"}})
    r = gcc_world.run(program, [*SHOW, settle(200), set_active(True, **SWITCH), settle(300), dump("page")])
    assert switch(r.dump("page"))["active"] is False
    assert switch(r.dump("page")).get("sensitive", True) is True
    assert [m["message"] for m in r.warnings()] == ["Could not switch File Sharing: no"]


@pytest.mark.parametrize("kw, subtitle", [
    ({"status": 0}, "Not connected to a network"),
    ({"current": "", "name": "", "status": 3}, "Not connected to a network"),
    ({"status": 1}, "Not over mobile data"),
    ({"status": 2}, "Not on an open Wi-Fi network"),
])
def test_where_it_may_not_be_switched_on(program, gcc_world, share, kw, subtitle):
    share.gsd([], **kw)
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")])
    sw = switch(r.dump("page"))
    assert sw["subtitle"] == subtitle
    assert sw["active"] is False and sw.get("sensitive", True) is False


def test_on_where_it_may_not_be_it_can_still_be_switched_off(program, gcc_world, share):
    share.gsd([HOME], status=2)
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")])
    sw = switch(r.dump("page"))
    assert sw["active"] is True and sw.get("sensitive", True) is True


def test_a_network_without_a_name_is_named_by_its_id(program, gcc_world, share):
    share.gsd([], name="")
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")])
    assert switch(r.dump("page"))["subtitle"] == "Current network: uuid-home"


def test_follows_gsd_sharing(program, gcc_world, share):
    """Another network joined: gsd-sharing's properties change, the page asks again."""
    share.gsd([OFFICE])
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(200), dump("home"),
        ctl.set_property(SHARING_PATH, SHARING, "CurrentNetworkName", "'Office'"),
        ctl.set_property(SHARING_PATH, SHARING, "CurrentNetwork", "'uuid-office'"),
        wait_for(type="AdwSwitchRow", subtitle="Current network: Office"), settle(200), dump("office")])
    assert switch(r.dump("home"))["active"] is False
    assert switch(r.dump("office"))["active"] is True
    assert nets(r.dump("office"))[0] == ("Office", "Current network", True, True)
    assert not r.warnings()


def test_gsd_sharing_leaves_and_comes_back(program, gcc_world, share):
    share.gsd([HOME])
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(200),
        ctl.release(SHARING), wait_for(type="AdwSwitchRow", subtitle="Not available"), dump("gone"),
        ctl.own(SHARING), wait_for(type="AdwSwitchRow", subtitle="Current network: Home"), dump("back")])
    assert switch(r.dump("gone"))["active"] is False
    assert switch(r.dump("back"))["active"] is True


def test_calls_out_when_the_panel_goes(program, gcc_world, share):
    share.gsd([HOME], replies={"ListNetworks": {"delay_ms": 300, "reply": listed([HOME])}})
    r = gcc_world.run(program, [settle(50), call("unref_panel"), settle(500)])
    assert r.value("unref_panel") is True
    assert not r.warnings()


# ----- The address -----

def test_address_with_avahis_name_and_the_port(program, gcc_world, share):
    share.gsd([HOME])
    share.server()
    share.avahi()
    r = gcc_world.run(program, [*SHOW, wait_for(type="AdwActionRow", subtitle="dav://plinius-2.local:4711"),
                                dump("page")])
    s = r.dump("page")
    assert address(s) == "dav://plinius-2.local:4711"
    assert copy_usable(s) is True
    assert not r.warnings()


def test_copying_the_address(program, gcc_world, share):
    share.gsd([HOME])
    share.server()
    share.avahi()
    r = gcc_world.run(program, [*SHOW, wait_for(type="AdwActionRow", subtitle="dav://plinius-2.local:4711"),
                                click(type="GtkButton", tooltip="Copy"), settle(100), dump("page"),
                                call("clipboard")])
    assert r.value("clipboard") == "dav://plinius-2.local:4711"
    assert "Address copied to clipboard" in r.dump("page").texts()


@pytest.mark.parametrize("kw", [{}, {"own": False}])
def test_without_avahi_the_host_name_with_local(program, gcc_world, share, kw):
    share.server()
    if kw:
        share.avahi(**kw)
    r = gcc_world.run(program, [*SHOW, settle(300), dump("page")])
    assert address(r.dump("page")) == f"dav://{fallback_host()}:4711"
    assert not r.warnings()


def test_an_empty_name_from_avahi_keeps_the_host_name(program, gcc_world, share):
    share.server()
    share.avahi(name="")
    r = gcc_world.run(program, [*SHOW, settle(300), dump("page")])
    assert address(r.dump("page")) == f"dav://{fallback_host()}:4711"


def test_no_system_bus(program, gcc_world, share):
    share.server()
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")], system_bus=False)
    assert address(r.dump("page")) == f"dav://{fallback_host()}:4711"


@pytest.mark.parametrize("server", [
    None,                                                     # never started: no pid file
    {"args": None},                                           # stale pid file: no such process
    {"args": ("/usr/bin/sleep", "60")},                       # the pid now belongs to another process
    {"args": ("/usr/bin/httpd", "-C", "Listen 0")},           # no port
    {"args": ("/usr/bin/httpd", "-C", "Listen 70000")},
    {"args": ("/usr/bin/httpd", "-C", "Listen http")},
    {"pid_text": "not a pid\n"},
    {"pid_text": "0\n"},
    {"pid_text": ""},
])
def test_hint_while_the_server_does_not_run(program, gcc_world, share, server):
    if server is not None:
        share.server(**server)
    share.avahi()
    r = gcc_world.run(program, [*SHOW, settle(200), dump("page")])
    s = r.dump("page")
    assert address(s) == HINT
    assert copy_usable(s) is False
    assert not r.warnings()


def test_starting_while_on_and_not_listening_yet(program, gcc_world, share, tmp_path):
    """Switched on, gnome-user-share's server takes a moment: the row says so, then the address."""
    share.gsd([HOME])
    share.avahi()
    share.server()
    pid_file = share.dir / "pid"
    parked = tmp_path / "pid"
    pid_file.rename(parked)
    r = gcc_world.run(program, [
        *SHOW, settle(200), dump("starting"),
        call("rename", str(parked), str(pid_file)),
        wait_for(type="AdwActionRow", subtitle="dav://plinius-2.local:4711", timeout=3000), dump("running")])
    assert address(r.dump("starting")) == "Starting…"
    assert copy_usable(r.dump("starting")) is False
    assert copy_usable(r.dump("running")) is True
    assert not r.warnings()


def test_switched_off_the_hint_again(program, gcc_world, share):
    share.gsd([HOME])
    ctl = gcc_world.control("session")
    r = gcc_world.run(program, [
        *SHOW, settle(200), dump("on"),
        ctl.set_reply(SHARING_PATH, SHARING, "ListNetworks", listed([])),
        set_active(False, **SWITCH), settle(300), dump("off")])
    assert address(r.dump("on")) == "Starting…"
    assert address(r.dump("off")) == HINT


def test_follows_the_server(program, gcc_world, share, tmp_path):
    """The server starts while the page shows and stops again: the row follows (every 2 s)."""
    share.avahi()
    share.server()
    pid_file = share.dir / "pid"
    parked = tmp_path / "pid"
    pid_file.rename(parked)
    r = gcc_world.run(program, [
        *SHOW, settle(200), dump("before"),
        call("rename", str(parked), str(pid_file)),
        wait_for(type="AdwActionRow", subtitle="dav://plinius-2.local:4711", timeout=3000), dump("running"),
        call("rename", str(pid_file), str(parked)),
        wait_for(type="AdwActionRow", subtitle=HINT, timeout=3000), dump("stopped")])
    assert address(r.dump("before")) == HINT
    assert copy_usable(r.dump("running")) is True
    assert copy_usable(r.dump("stopped")) is False
    assert not r.warnings()


def test_not_followed_while_the_page_is_hidden(program, gcc_world, share, tmp_path):
    """Back on the overview the timer stops: the server's start is seen only on the next showing."""
    share.avahi()
    share.server()
    pid_file = share.dir / "pid"
    parked = tmp_path / "pid"
    pid_file.rename(parked)
    r = gcc_world.run(program, [
        *SHOW, settle(200), back(), settle(100),
        call("rename", str(parked), str(pid_file)), settle(2500), dump("overview"),
        *SHOW, settle(100), dump("again")])
    assert address(r.dump("again")) == "dav://plinius-2.local:4711"


def test_opening_the_public_folder(program, gcc_world, share):
    public = gcc_world.home / "Public"
    public.mkdir()
    (gcc_world.home / ".config" / "user-dirs.dirs").write_text('XDG_PUBLICSHARE_DIR="$HOME/Public"\n')
    gcc_world.service("session", PORTAL, PORTAL_PATH, PORTAL_XML, properties={"version": "uint32 5"})
    r = gcc_world.run(program, [*SHOW, settle(100), click(type="AdwButtonRow", text="Open Public Folder"),
                                settle(500)])
    calls = [c for c in gcc_world.calls(PORTAL) if c["member"] in ("OpenURI", "OpenFile", "OpenDirectory")]
    assert len(calls) == 1
    assert not r.warnings()


def test_no_public_folder_no_button(program, gcc_world, share):
    r = gcc_world.run(program, [*SHOW, settle(100), dump("page")])
    assert not page(r.dump("page")).has(type="AdwButtonRow", text="Open Public Folder")
    assert not r.warnings()


# ----- The password -----

@pytest.mark.parametrize("content, shown", [(None, ""), ("", ""), ("guest:realm:0123\n", "password")])
def test_the_entry_shows_dots_only_with_a_password(program, gcc_world, share, content, shown):
    if content is not None:
        share.dir.mkdir(parents=True)
        share.passwd().write_text(content)
    r = gcc_world.run(program, [*SHOW, dump("page")])
    assert page(r.dump("page")).one(type="AdwPasswordEntryRow", text="Password")["value"] == shown
    # Showing what is there writes nothing
    if content is None:
        assert not share.passwd().exists()


def test_typing_a_password_writes_it(program, gcc_world, share):
    r = gcc_world.run(program, [*SHOW, call("set_require", "always"),
                                set_text("s3cret", type="AdwPasswordEntryRow", text="Password"), settle(50)])
    digest = hashlib.md5(f"guest:{REALM}:s3cret".encode()).hexdigest()
    assert share.passwd().read_text() == f"guest:{REALM}:{digest}\n"
    assert not r.warnings()


def test_require_password_is_the_schemas_key(program, gcc_world, share):
    r = gcc_world.run(program, [
        *SHOW, dump("never"),
        set_active(True, type="AdwSwitchRow", text="Require Password"), call("require", label="after_on"),
        dump("always"),
        call("set_require", "never"), settle(50), dump("never_again")])
    never = page(r.dump("never"))
    req = never.one(type="AdwSwitchRow", text="Require Password")
    assert req["active"] is False and req["subtitle"] == "Computers sign in as “guest”"
    assert never.one(type="AdwPasswordEntryRow", text="Password").get("sensitive", True) is False
    assert r.value("after_on") == "always"
    assert page(r.dump("always")).one(type="AdwPasswordEntryRow", text="Password").get("sensitive", True) is True
    assert page(r.dump("never_again")).one(type="AdwSwitchRow", text="Require Password")["active"] is False


def test_the_password_is_written_also_before_the_first_start(program, gcc_world, share):
    assert not share.dir.exists()
    r = gcc_world.run(program, [call("write", "s3cret äöü")])
    assert not r.warnings()
    digest = hashlib.md5(f"guest:{REALM}:s3cret äöü".encode()).hexdigest()
    assert share.passwd().read_text() == f"guest:{REALM}:{digest}\n"
    assert stat.S_IMODE(share.passwd().stat().st_mode) == 0o600
    assert stat.S_IMODE(share.dir.stat().st_mode) == 0o700


def test_a_new_password_replaces_the_old_one_and_keeps_the_directory(program, gcc_world, share):
    share.dir.mkdir(mode=0o755, parents=True)
    share.dir.chmod(0o755)  # as gnome-user-share makes it
    share.passwd().write_text("old\n")
    share.passwd().chmod(0o644)
    gcc_world.run(program, [call("write", "new")])
    digest = hashlib.md5(f"guest:{REALM}:new".encode()).hexdigest()
    assert share.passwd().read_text() == f"guest:{REALM}:{digest}\n"
    assert stat.S_IMODE(share.passwd().stat().st_mode) == 0o600
    assert stat.S_IMODE(share.dir.stat().st_mode) == 0o755


@pytest.mark.parametrize("op", [("write", ""), ("write_null",)])
@pytest.mark.parametrize("there", [True, False])
def test_an_empty_password_removes_the_file(program, gcc_world, share, op, there):
    if there:
        share.dir.mkdir(parents=True)
        share.passwd().write_text("guest:x:y\n")
    r = gcc_world.run(program, [call(*op)])
    assert not share.passwd().exists()
    assert not r.warnings()


def test_failures_are_warnings(program, gcc_world, share):
    # The directory is a file
    share.dir.parent.mkdir(parents=True, exist_ok=True)
    share.dir.write_text("")
    r = gcc_world.run(program, [call("write", "pw")])
    assert [m["message"] for m in r.warnings()] == [f"Could not create {share.dir}: Not a directory"]
    share.dir.unlink()
    # The directory cannot be written
    share.dir.mkdir()
    share.dir.chmod(0o500)
    try:
        r = gcc_world.run(program, [call("write", "pw")])
        msgs = [m["message"] for m in r.warnings()]
        assert len(msgs) == 1 and msgs[0].startswith(f"Could not write {share.passwd()}: "), msgs
    finally:
        share.dir.chmod(0o700)
    # The password file is a directory that is not empty: it cannot be removed
    (share.passwd() / "x").mkdir(parents=True)
    r = gcc_world.run(program, [call("write", "")])
    msgs = [m["message"] for m in r.warnings()]
    assert len(msgs) == 1 and msgs[0].startswith(f"Could not remove {share.passwd()}: "), msgs


# ----- No password set -----

NO_PASSWORD = {"type": "AdwActionRow", "text": "No Password Set"}


def no_password_shown(screen):
    hits = page(screen).find(**NO_PASSWORD)
    if hits:
        assert hits[0]["subtitle"] == "No computer gets in until a password is set under Security"
    return bool(hits)


@pytest.mark.parametrize("require, content, shown", [
    ("always", None, True),                    # Apache asks for one and has none: nobody gets in
    ("always", "", True),
    ("always", "guest:realm:0123\n", False),
    ("never", None, False),                    # no password asked for
])
def test_a_row_says_when_nobody_can_get_in(program, gcc_world, share, require, content, shown):
    if content is not None:
        share.dir.mkdir(parents=True)
        share.passwd().write_text(content)
    r = gcc_world.run(program, [call("set_require", require), settle(50), *SHOW, dump("page")])
    assert no_password_shown(r.dump("page")) is shown
    assert not r.warnings()


def test_the_row_follows_the_password_and_the_switch(program, gcc_world, share):
    entry = {"type": "AdwPasswordEntryRow", "text": "Password"}
    r = gcc_world.run(program, [
        call("set_require", "always"), settle(50), *SHOW, dump("none"),
        set_text("s3cret", **entry), settle(50), dump("set"),
        set_text("", **entry), settle(50), dump("cleared"),
        set_active(False, type="AdwSwitchRow", text="Require Password"), settle(50), dump("not_required"),
        set_active(True, type="AdwSwitchRow", text="Require Password"), settle(50), dump("required")])
    assert [no_password_shown(r.dump(k)) for k in ("none", "set", "cleared", "not_required", "required")] == \
        [True, False, True, False, True]


def test_the_row_is_read_anew_when_the_page_shows(program, gcc_world, share):
    """A password set elsewhere (another Settings window) is seen on the next showing."""
    r = gcc_world.run(program, [
        call("set_require", "always"), settle(50), *SHOW, dump("before"), back(), settle(100),
        call("write", "s3cret"), *SHOW, settle(100), dump("after")])
    assert no_password_shown(r.dump("before")) is True
    assert no_password_shown(r.dump("after")) is False
