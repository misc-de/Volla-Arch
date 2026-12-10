# The group "Access" on an app's page under Apps (cc-plinius-appaccess.c): plinius-appaccessd's
# policies and counts per app, the camera's answer shared with the portal's permission store. The
# group is the page's group of Required Permissions, our rows on top of the page's rows (SMS and
# Calls only for an app the daemon lists them for).
# The daemon (org.plinius.AppAccess1, interface from its C source) and the permission store are
# fakes on the test's private buses. Android apps (Waydroid's launchers) get Android's sandbox and
# a way to their permissions in Android instead, and their row in the list Android's icon.

import json
import time

import pytest

from conftest import PKG
from gcc_harness import (ROW_TYPES, build_panel, call, click, dump, gcc_session, gcc_world,  # noqa: F401
                         interface_xml, select, set_active, settle)

AA = "org.plinius.AppAccess1"
AA_PATH = "/org/plinius/AppAccess1"
AA_XML = interface_xml(PKG / "plinius-appaccess" / "plinius-appaccessd.c", AA)
NL = "org.plinius.NetLog1"
NL_PATH = "/org/plinius/NetLog1"
NL_XML = interface_xml(PKG / "plinius-netlog" / "plinius-netlogd.c", NL)
PS = "org.freedesktop.impl.portal.PermissionStore"
PS_PATH = "/org/freedesktop/impl/portal/PermissionStore"
# The methods the group uses, as xdg-desktop-portal's interface file has them
PS_XML = f"""<node><interface name="{PS}">
 <method name="SetPermission"><arg name="table" type="s" direction="in"/>
  <arg name="create" type="b" direction="in"/><arg name="id" type="s" direction="in"/>
  <arg name="app" type="s" direction="in"/><arg name="permissions" type="as" direction="in"/></method>
 <method name="DeletePermission"><arg name="table" type="s" direction="in"/>
  <arg name="id" type="s" direction="in"/><arg name="app" type="s" direction="in"/></method>
 <method name="GetPermission"><arg name="table" type="s" direction="in"/>
  <arg name="id" type="s" direction="in"/><arg name="app" type="s" direction="in"/>
  <arg name="permissions" type="as" direction="out"/></method>
</interface></node>"""
NOT_FOUND = {"error": "org.freedesktop.portal.Error.NotFound", "message": "No entry for camera"}

GLUE = r'''
#include <gio/gdesktopappinfo.h>
#include "gcc_driver.h"
#include "cc-plinius-appaccess.h"

/* As the Apps panel has it: the permissions group of the app's page, GNOME's camera and microphone
 * switches in it for Flatpak apps; the group of Required Permissions without a title (Required Permissions for
 * Flatpak apps, Global Shortcuts when the app has some, the group hidden without both); another
 * group below */
static GtkWidget *permissions, *camera, *microphone, *required, *builtin, *shortcuts;
/* The page's head: Open in a wrap box, as the Apps panel has it */
static GtkWidget *launch;

/* What the panel's usage section does before: the rows for the app, the group shown with them */
static void
upstream_rows (const char *rows)
{
    gtk_widget_set_visible (builtin, rows && strstr (rows, "builtin"));
    gtk_widget_set_visible (shortcuts, rows && strstr (rows, "shortcuts"));
    gtk_widget_set_visible (required, gtk_widget_get_visible (builtin) || gtk_widget_get_visible (shortcuts));
}

static void
update (GccTest *t, const char *app)
{
    g_autoptr(GDesktopAppInfo) info = g_desktop_app_info_new (app);

    g_assert (info != NULL);
    cc_plinius_appaccess_update_app_page (t->panel, G_APP_INFO (info), required, camera, microphone, launch);
}

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *below = adw_preferences_group_new ();
    const char *rows = gcc_test_param (t, "rows");

    GtkWidget *head = adw_preferences_group_new (), *wrap = adw_wrap_box_new ();

    launch = gtk_button_new_with_label ("Open");
    adw_wrap_box_append (ADW_WRAP_BOX (wrap), launch);
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (head), "Head");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (head), wrap);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (head));
    permissions = adw_preferences_group_new ();
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (permissions), "Permissions");
    if (!g_strcmp0 (gcc_test_param (t, "camera"), "yes")) {
        camera = adw_switch_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (camera), "GNOME Camera");
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (permissions), camera);
        microphone = adw_switch_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (microphone), "GNOME Microphone");
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (permissions), microphone);
    }
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (permissions));
    required = adw_preferences_group_new ();
    builtin = adw_action_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (builtin), "Required Permissions");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (required), builtin);
    shortcuts = adw_action_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (shortcuts), "Global Shortcuts");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (required), shortcuts);
    upstream_rows (rows ? rows : "builtin");
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (required));
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (below), "Usage");
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (below));
    /* An app info without an id (made from a command line) */
    if (gcc_test_param (t, "commandline")) {
        g_autoptr(GAppInfo) info = g_app_info_create_from_commandline (gcc_test_param (t, "commandline"), "Loose",
                                                                      G_APP_INFO_CREATE_NONE, NULL);

        g_assert (info != NULL && g_app_info_get_id (info) == NULL);
        cc_plinius_appaccess_update_app_page (t->panel, info, required, camera, microphone, launch);
    }
    if (gcc_test_param (t, "app"))
        update (t, gcc_test_param (t, "app"));
}

/* A row of the list of installed apps as CcApplicationsRow makes it: the app's icon as prefix, the
 * arrow as suffix; marked if it is an Android app */
static GtkWidget *list_group, *list_row;

static void
list_row_new (GccTest *t, const char *app)
{
    g_autoptr(GDesktopAppInfo) info = g_desktop_app_info_new (app);
    GtkWidget *arrow = gtk_image_new_from_icon_name ("go-next-symbolic");

    g_assert (info != NULL);
    if (!list_group) {
        list_group = adw_preferences_group_new ();
        adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (list_group), "Installed");
        adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (list_group));
    }
    list_row = adw_action_row_new ();
    adw_action_row_add_suffix (ADW_ACTION_ROW (list_row), arrow);
    gtk_widget_set_name (arrow, "arrow");
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (list_row), g_app_info_get_display_name (G_APP_INFO (info)));
    adw_action_row_add_prefix (ADW_ACTION_ROW (list_row), gtk_image_new_from_icon_name ("application-x-executable"));
    if (cc_plinius_appaccess_is_android_app (G_APP_INFO (info)))
        cc_plinius_appaccess_mark_android_row (ADW_ACTION_ROW (list_row));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (list_group), list_row);
}

/* The first widget below @w with that css class (label "title") or name ("arrow"), or showing that
 * icon */
static GtkWidget *
below (GtkWidget *w, const char *css, const char *name, const char *icon)
{
    for (GtkWidget *c = gtk_widget_get_first_child (w); c; c = gtk_widget_get_next_sibling (c)) {
        GtkWidget *found;

        if ((css && GTK_IS_LABEL (c) && gtk_widget_has_css_class (c, css))
            || (name && g_str_equal (gtk_widget_get_name (c), name))
            || (icon && GTK_IS_IMAGE (c) && !g_strcmp0 (gtk_image_get_icon_name (GTK_IMAGE (c)), icon)))
            return c;
        if ((found = below (c, css, name, icon)))
            return found;
    }
    return NULL;
}

/* Left and right edge of @w in the row's coordinates, -1 without it */
static void
add_edges (JsonBuilder *result, GtkWidget *w)
{
    graphene_rect_t r;

    if (w && gtk_widget_compute_bounds (w, list_row, &r)) {
        json_builder_add_double_value (result, r.origin.x);
        json_builder_add_double_value (result, r.origin.x + r.size.width);
    } else {
        json_builder_add_double_value (result, -1);
        json_builder_add_double_value (result, -1);
    }
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "touch")) {
        /* A file a stand-in program waits for */
        g_assert (g_file_set_contents (json_array_get_string_element (args, 0), "", 0, NULL));
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "list_row")) {
        list_row_new (t, json_array_get_string_element (args, 0));
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "edges")) {
        /* The name's label, Android's icon, the arrow: [left, right] each */
        json_builder_begin_array (result);
        add_edges (result, below (list_row, "title", NULL, NULL));
        add_edges (result, below (list_row, NULL, NULL, "plinius-android-app-symbolic"));
        add_edges (result, below (list_row, NULL, "arrow", NULL));
        json_builder_end_array (result);
        return TRUE;
    }
    if (g_str_equal (name, "sandboxed")) {
        /* What the Apps page asks for its banner, and for the game part alone */
        g_autoptr(GDesktopAppInfo) info = g_desktop_app_info_new (json_array_get_string_element (args, 0));

        g_assert (info != NULL);
        json_builder_begin_array (result);
        json_builder_add_boolean_value (result, cc_plinius_appaccess_is_sandboxed (G_APP_INFO (info)));
        json_builder_add_boolean_value (result, cc_plinius_appaccess_is_sandboxed_game (G_APP_INFO (info)));
        json_builder_end_array (result);
        return TRUE;
    }
    if (g_str_equal (name, "update")) {
        /* Another app's page: the panel's rows for it first */
        upstream_rows (json_array_get_length (args) > 1 ? json_array_get_string_element (args, 1) : "builtin");
        update (t, json_array_get_string_element (args, 0));
        json_builder_add_null_value (result);
        return TRUE;
    }
    return FALSE;
}
'''

CHOICES = ["Ask", "Allow", "Don't Allow"]


PERMISSIONS = "/usr/lib/waydroid-plinius/waydroid-plinius-app"
STORES = "/usr/lib/waydroid-plinius/waydroid-plinius-stores"
GAME_SANDBOX = "/usr/bin/plinius-game-sandbox"


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("appaccess"), "appaccess",
                       ["cc-plinius-appaccess.c"], GLUE, pkgs=("json-glib-1.0",),
                       replacements={"cc-plinius-appaccess.c": [(PERMISSIONS, "{root}" + PERMISSIONS),
                                                                (STORES, "{root}" + STORES),
                                                                (f'"{GAME_SANDBOX}"', '"{root}' + GAME_SANDBOX + '"')]})


@pytest.fixture(autouse=True)
def no_permissions_helper(program):
    """waydroid-plinius and the game sandbox are not installed unless a test puts them there."""
    for path in (PERMISSIONS, STORES, GAME_SANDBOX):
        helper = program.root / path.lstrip("/")
        if helper.exists():
            helper.unlink()


def desktop(world, app_id, flatpak=None, name=None):
    text = f"[Desktop Entry]\nType=Application\nName={name or app_id.title()}\nExec=/bin/true\n"
    if flatpak:
        text += f"X-Flatpak={flatpak}\n"
    (world.data_dir / "applications" / f"{app_id}.desktop").write_text(text)


def android_app(world, package, name, settings=True, categories="X-WayDroid-App;"):
    """A launcher as Waydroid writes it for an Android app (settings: with its action that opens
    Android's App info of the app); waydroid is a stand-in that logs its arguments."""
    world.fake_bin.stub("waydroid")
    text = (f"[Desktop Entry]\nType=Application\nName={name}\nExec=waydroid app launch {package}\n"
            f"Categories={categories}\n")
    if settings:
        text += ("Actions=app-settings;\n\n[Desktop Action app-settings]\nName=App Settings\n"
                 f"Exec=waydroid app intent android.settings.APPLICATION_DETAILS_SETTINGS package:{package}\n")
    (world.data_dir / "applications" / f"waydroid.{package}.desktop").write_text(text)


def game(world, app_id, name, exec_line, key):
    """A launcher of the DOS Installer's: a ScummVM game's (key X-Plinius-ScummVM-Target) or a
    DOS game's (X-Plinius-DOS-Game). Its program is a stand-in: GLib takes no launcher whose
    program is missing."""
    world.fake_bin.stub(exec_line.split()[0])
    text = (f"[Desktop Entry]\nType=Application\nName={name}\nExec={exec_line}\n"
            f"Categories=Game;\n{key}=x\n")
    (world.data_dir / "applications" / f"{app_id}.desktop").write_text(text)


def game_sandbox(program, installed=True):
    """plinius-game-sandbox below the test's root, as the DOS Installer installs it."""
    tool = program.root / GAME_SANDBOX.lstrip("/")
    tool.parent.mkdir(parents=True, exist_ok=True)
    if installed:
        tool.write_text("#!/bin/sh\n")
        tool.chmod(0o755)
    else:
        tool.unlink(missing_ok=True)


def daemon(world, resources=None, **kw):
    """The daemon's Get answers resources: [(name, policy, allowed, denied, last_allowed,
    last_denied)]."""
    entries = ", ".join(f"({n!r}, uint32 {p}, uint32 {a}, uint32 {d}, int64 {la}, int64 {ld})"
                        for n, p, a, d, la, ld in (resources or []))
    reply = f"([{entries}],)" if entries else "(@a(suuuxx) [],)"
    world.service("system", AA, AA_PATH, AA_XML, replies={"Get": kw.pop("get", reply), **kw})


def store(world, camera=None):
    """The portal's permission store; camera: the app's answer ("yes", "no"), None: no entry."""
    reply = f"([{camera!r}],)" if camera else NOT_FOUND
    world.service("session", PS, PS_PATH, PS_XML, replies={"GetPermission": reply})


def netlog(world, rows=None, **kw):
    """plinius-netlogd; rows: [(app, count)] of its Query answer."""
    entries = ", ".join(f"({app!r}, '/usr/bin/x', uint32 6, uint16 443, '192.0.2.1', 'example.org', "
                        f"uint32 2, uint32 {count}, int64 0, int64 0)" for app, count in (rows or []))
    reply = f"([{entries}],)" if entries else "(@a(ssuqssuuxx) [],)"
    world.service("system", NL, NL_PATH, NL_XML, replies={"Query": kw.pop("query", reply)})


def combo_rows(group):
    return [c for c in group.walk() if c.get("type") == "AdwComboRow"]


def access_rows(screen):
    group = screen.one(type="AdwPreferencesGroup", text="Access")
    return [(r["text"], r["selected_text"], r.get("subtitle")) for r in combo_rows(group)]


def group_titles(screen):
    return [g.get("text") for g in screen.find(type="AdwPreferencesGroup")]


def group_rows(screen, title):
    """The rows of the group with that title (None: no title), in order."""
    group = [g for g in screen.find(type="AdwPreferencesGroup") if g.get("text") == title]
    assert len(group) == 1, screen.outline()
    return [r.get("text") for r in group[0].walk() if r.get("type") in ROW_TYPES]


def today_epoch():
    """A time today (UTC, the program's zone), not in the last seconds before midnight."""
    now = time.time()
    if 86400 - now % 86400 < 5:
        time.sleep(6)
        now = time.time()
    return int(now)


def test_policies_and_counts_of_the_app(program, gcc_world):
    desktop(gcc_world, "org.example.Maps")
    today = today_epoch()
    old = 1767323040  # 2026-01-02 03:04 UTC
    daemon(gcc_world, [("camera", 1, 3, 0, today, 0),
                       ("microphone", 0, 2, 1, today, old),
                       ("security-key", 0, 0, 0, 0, 0),
                       ("network", 2, 7, 2, today, old)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.Maps.desktop"})
    screen = r.dump("page")
    hhmm = time.strftime("%H:%M", time.gmtime(today))
    assert access_rows(screen) == [
        ("Camera", "Allow", f"Used 3 times, last {hhmm}"),
        ("Microphone", "Ask", f"1 attempt blocked, last 01/02/26 03:04 · Used 2 times, last {hhmm}"),
        ("FIDO Key", "Ask", "Not used yet"),
        # Allowed network use is not counted here
        ("Network", "Don't Allow", "2 attempts blocked, last 01/02/26 03:04"),
    ]
    assert all(r["items"] == CHOICES
               for r in combo_rows(screen.one(type="AdwPreferencesGroup", text="Access")))
    # One group with what the app may use: our rows on top of the page's Required Permissions
    assert group_titles(screen) == ["Head", "Permissions", "Access", "Usage"]
    assert group_rows(screen, "Access") == ["Camera", "Microphone", "FIDO Key", "Network", "Required Permissions"]
    assert screen.one(type="AdwPreferencesGroup", text="Access")["subtitle"] == (
        "With “Ask”, the app is blocked when it tries, and a notification asks whether to allow it.")
    assert [c["args"] for c in gcc_world.calls(AA, "Get")] == [["org.example.Maps"]]
    assert [c["args"] for c in gcc_world.calls(PS, "GetPermission")] == [
        ["devices", "camera", "org.example.Maps"]]
    # Nothing was changed by showing it
    assert not gcc_world.calls(AA, "SetPolicy") and not gcc_world.calls(PS, "SetPermission")
    assert not r.warnings()


def test_singular_counts_and_used_and_blocked_together(program, gcc_world):
    desktop(gcc_world, "org.example.Cam")
    old = 1767323040
    daemon(gcc_world, [("camera", 0, 1, 1, old, old), ("network", 0, 0, 1, 0, old),
                       ("security-key", 1, 1, 0, old, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.Cam.desktop"})
    assert access_rows(r.dump("page")) == [
        ("Camera", "Ask", "1 attempt blocked, last 01/02/26 03:04 · Used 1 time, last 01/02/26 03:04"),
        ("Microphone", "Ask", None),
        ("FIDO Key", "Allow", "Used 1 time, last 01/02/26 03:04"),
        ("Network", "Ask", "1 attempt blocked, last 01/02/26 03:04"),
    ]


def test_unknown_resources_and_policies_are_left_out(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("speaker", 1, 5, 5, 1, 1), ("network", 7, 0, 3, 0, 1),
                       ("camera", 2, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page")) == [
        ("Camera", "Don't Allow", "Not used yet"),
        ("Microphone", "Ask", None),
        ("FIDO Key", "Ask", None),
        ("Network", "Ask", None),
    ]


def test_without_the_daemon_nothing_shows(program, gcc_world):
    desktop(gcc_world, "org.example.Flat", flatpak="org.example.Flat")
    store(gcc_world, camera="yes")
    r = gcc_world.run(program, [settle(), dump("page")],
                      params={"app": "org.example.Flat.desktop", "camera": "yes"})
    screen = r.dump("page")
    # The group as the page has it: no title, only its own rows
    assert group_titles(screen) == ["Head", "Permissions", None, "Usage"]
    assert group_rows(screen, None) == ["Required Permissions"]
    # GNOME's own camera and microphone switches stay the way to answer
    assert screen.has(type="AdwSwitchRow", text="GNOME Camera")
    assert screen.has(type="AdwSwitchRow", text="GNOME Microphone")
    assert not gcc_world.calls(PS)
    assert not r.warnings()


def test_flatpak_app_by_its_app_id_and_gnome_camera_and_microphone_hidden(program, gcc_world):
    desktop(gcc_world, "flat-launcher", flatpak="org.example.Flat")
    daemon(gcc_world, [("camera", 0, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")],
                      params={"app": "flat-launcher.desktop", "camera": "yes"})
    screen = r.dump("page")
    assert [c["args"] for c in gcc_world.calls(AA, "Get")] == [["org.example.Flat"]]
    assert not screen.has(type="AdwSwitchRow", text="GNOME Camera")
    assert not screen.has(type="AdwSwitchRow", text="GNOME Microphone")
    assert "Access" in group_titles(screen)


@pytest.mark.parametrize("row, index, resource", [("Network", 1, "network"),
                                                   ("FIDO Key", 2, "security-key"),
                                                   ("Microphone", 1, "microphone"),
                                                   ("Network", 0, "network")])
def test_choice_sets_the_policy(program, gcc_world, row, index, resource):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 0, 0, 0, 0, 0), ("security-key", 1, 0, 0, 0, 0),
                       ("network", 2, 0, 0, 0, 0)])
    store(gcc_world)
    gcc_world.run(program, [settle(), select(index, type="AdwComboRow", text=row), settle()],
                  params={"app": "org.example.App.desktop"})
    assert [c["args"] for c in gcc_world.calls(AA, "SetPolicy")] == [
        ["org.example.App", resource, index]]
    # Only the camera is shared with the portal
    assert not gcc_world.calls(PS, "SetPermission") and not gcc_world.calls(PS, "DeletePermission")


@pytest.mark.parametrize("index, portal", [(1, ("SetPermission", ["devices", True, "camera",
                                                                  "org.example.App", ["yes"]])),
                                           (2, ("SetPermission", ["devices", True, "camera",
                                                                  "org.example.App", ["no"]])),
                                           (0, ("DeletePermission", ["devices", "camera",
                                                                     "org.example.App"]))])
def test_camera_choice_goes_to_the_portal_too(program, gcc_world, index, portal):
    desktop(gcc_world, "org.example.App")
    start = 2 if index != 2 else 1
    daemon(gcc_world, [("camera", start, 0, 0, 0, 0)])
    store(gcc_world)
    gcc_world.run(program, [settle(), select(index, type="AdwComboRow", text="Camera"), settle()],
                  params={"app": "org.example.App.desktop"})
    method, args = portal
    assert [c["args"] for c in gcc_world.calls(PS, method)] == [args]
    assert [c["args"] for c in gcc_world.calls(AA, "SetPolicy")] == [
        ["org.example.App", "camera", index]]


@pytest.mark.parametrize("answer, shown", [("no", "Don't Allow"), ("yes", "Allow")])
def test_portal_answer_is_taken_over(program, gcc_world, answer, shown):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 0, 0, 0, 0, 0)])
    store(gcc_world, camera=answer)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[0][1] == shown
    # plinius-appaccess gets the same answer for cameras on USB; nothing goes back to the portal
    assert [c["args"] for c in gcc_world.calls(AA, "SetPolicy")] == [
        ["org.example.App", "camera", 1 if answer == "yes" else 2]]
    assert not gcc_world.calls(PS, "SetPermission") and not gcc_world.calls(PS, "DeletePermission")


@pytest.mark.parametrize("answer", ["yes", "ask"])
def test_portal_answer_already_held_or_unknown_changes_nothing(program, gcc_world, answer):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world, camera=answer)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[0][1] == "Allow"
    assert not gcc_world.calls(AA, "SetPolicy")


def test_portal_with_an_empty_answer_changes_nothing(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 0, 0, 0, 0, 0)])
    gcc_world.service("session", PS, PS_PATH, PS_XML, replies={"GetPermission": "(@as [],)"})
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[0][1] == "Ask"
    assert not gcc_world.calls(AA, "SetPolicy")


def test_refused_change_shows_again_what_holds(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 2, 0, 0, 0, 0)],
           SetPolicy={"error": "org.freedesktop.DBus.Error.AccessDenied", "message": "Not allowed"})
    store(gcc_world)
    r = gcc_world.run(program, [settle(), select(1, type="AdwComboRow", text="Network"), settle(),
                                dump("page")],
                      params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[3][1] == "Don't Allow"
    assert len(gcc_world.calls(AA, "Get")) == 2
    assert [m["message"] for m in r.warnings()] == [
        "plinius-appaccess: cannot change the policy: GDBus.Error:"
        "org.freedesktop.DBus.Error.AccessDenied: Not allowed"]


def test_changes_elsewhere_are_read_again(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, get=["([('network', uint32 0, uint32 0, uint32 0, int64 0, int64 0)],)",
                           "([('network', uint32 2, uint32 0, uint32 1, int64 0, "
                           "int64 1767323040)],)"])
    store(gcc_world)
    ctl = gcc_world.control("system")
    r = gcc_world.run(program, [
        settle(),
        # Another app's change is not this page's
        ctl.emit(AA_PATH, AA, "Changed", "('org.example.Other',)"), settle(),
        dump("other"),
        ctl.emit(AA_PATH, AA, "AccessDenied", "('org.example.App', 'network', uint32 2, uint32 1000)"),
        settle(), dump("denied")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("other"))[3][1:] == ("Ask", "No blocked attempts")
    assert access_rows(r.dump("denied"))[3][1:] == (
        "Don't Allow", "1 attempt blocked, last 01/02/26 03:04")
    assert len(gcc_world.calls(AA, "Get")) == 2


def test_sms_and_calls_show_for_an_app_the_daemon_lists_them_for(program, gcc_world):
    desktop(gcc_world, "org.example.Chat")
    daemon(gcc_world, get=["([('camera', uint32 0, uint32 0, uint32 0, int64 0, int64 0), "
                           "('call', uint32 2, uint32 0, uint32 3, int64 0, int64 1767323040), "
                           "('sms', uint32 1, uint32 2, uint32 0, int64 1767323040, int64 0)],)",
                           # Forgotten elsewhere: the daemon lists them no more
                           "([('camera', uint32 0, uint32 0, uint32 0, int64 0, int64 0)],)"])
    store(gcc_world)
    ctl = gcc_world.control("system")
    r = gcc_world.run(program, [settle(), dump("listed"),
                                ctl.emit(AA_PATH, AA, "Changed", "('org.example.Chat',)"), settle(), dump("gone")],
                      params={"app": "org.example.Chat.desktop"})
    assert access_rows(r.dump("listed"))[4:] == [
        ("SMS", "Allow", "Used 2 times, last 01/02/26 03:04"),
        ("Calls", "Don't Allow", "3 attempts blocked, last 01/02/26 03:04"),
    ]
    assert group_rows(r.dump("listed"), "Access")[4:] == ["SMS", "Calls", "Required Permissions"]
    assert [row[0] for row in access_rows(r.dump("gone"))] == ["Camera", "Microphone", "FIDO Key", "Network"]


@pytest.mark.parametrize("row, index, resource", [("SMS", 2, "sms"), ("Calls", 1, "call")])
def test_sms_and_calls_choice_sets_the_policy(program, gcc_world, row, index, resource):
    desktop(gcc_world, "org.example.Chat")
    daemon(gcc_world, [("sms", 0, 0, 1, 0, 0), ("call", 0, 0, 1, 0, 0)])
    store(gcc_world)
    gcc_world.run(program, [settle(), select(index, type="AdwComboRow", text=row), settle()],
                  params={"app": "org.example.Chat.desktop"})
    assert [c["args"] for c in gcc_world.calls(AA, "SetPolicy")] == [["org.example.Chat", resource, index]]
    assert not gcc_world.calls(PS, "SetPermission") and not gcc_world.calls(PS, "DeletePermission")


def test_page_of_another_app_reuses_the_group(program, gcc_world):
    desktop(gcc_world, "org.example.One")
    desktop(gcc_world, "org.example.Two")
    daemon(gcc_world, [("network", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), call("update", "org.example.Two.desktop"), settle(),
                                dump("page")],
                      params={"app": "org.example.One.desktop"})
    assert group_titles(r.dump("page")) == ["Head", "Permissions", "Access", "Usage"]
    assert [c["args"] for c in gcc_world.calls(AA, "Get")] == [["org.example.One"],
                                                                ["org.example.Two"]]


def test_time_out_of_range_shows_no_time(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 0, 0, 1, 0, 2**63 - 1)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[3][2] == "1 attempt blocked, last "


def test_an_app_without_id_shows_nothing(program, gcc_world):
    daemon(gcc_world, [("network", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"commandline": "/bin/true"})
    assert "Access" not in group_titles(r.dump("page"))
    assert group_rows(r.dump("page"), None) == ["Required Permissions"]
    assert not gcc_world.calls(AA)


def test_without_session_bus_only_the_daemon_is_asked(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 0, 0, 0, 0, 0)])
    store(gcc_world, camera="no")
    r = gcc_world.run(program, [settle(), select(1, type="AdwComboRow", text="Camera"), settle(),
                                dump("page")],
                      params={"app": "org.example.App.desktop"}, session_bus=False)
    assert access_rows(r.dump("page"))[0][1] == "Allow"
    assert not gcc_world.calls(PS)
    assert [c["args"] for c in gcc_world.calls(AA, "SetPolicy")] == [
        ["org.example.App", "camera", 1]]


def test_signal_without_arguments_is_ignored(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 0, 0, 0, 0, 0)])
    store(gcc_world)
    ctl = gcc_world.control("system")
    gcc_world.run(program, [settle(), ctl.emit_raw(AA_PATH, AA, "Changed", "()"), settle()],
                  params={"app": "org.example.App.desktop"})
    assert len(gcc_world.calls(AA, "Get")) == 1


def test_an_older_answer_after_a_newer_question_is_dropped(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    row = "('network', uint32 {}, uint32 0, uint32 0, int64 0, int64 0)"
    daemon(gcc_world, get=[f"([{row.format(0)}],)",
                           {"delay_ms": 400, "reply": f"([{row.format(2)}],)"},
                           f"([{row.format(1)}],)"])
    store(gcc_world)
    ctl = gcc_world.control("system")
    changed = ctl.emit(AA_PATH, AA, "Changed", "('org.example.App',)")
    r = gcc_world.run(program, [settle(), changed, {"op": "wait", "ms": 50}, changed,
                                {"op": "wait", "ms": 700}, dump("page")],
                      params={"app": "org.example.App.desktop"})
    assert len(gcc_world.calls(AA, "Get")) == 3
    assert access_rows(r.dump("page"))[3][1] == "Allow"


def test_portal_answer_after_a_newer_question_is_dropped(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 0, 0, 0, 0, 0)])
    gcc_world.service("session", PS, PS_PATH, PS_XML, replies={"GetPermission": [
        {"delay_ms": 400, "reply": "(['no'],)"}, NOT_FOUND]})
    ctl = gcc_world.control("system")
    r = gcc_world.run(program, [settle(), ctl.emit(AA_PATH, AA, "Changed", "('org.example.App',)"),
                                {"op": "wait", "ms": 700}, dump("page")],
                      params={"app": "org.example.App.desktop"})
    assert len(gcc_world.calls(PS, "GetPermission")) == 2
    assert access_rows(r.dump("page"))[0][1] == "Ask"
    assert not gcc_world.calls(AA, "SetPolicy")


def test_without_rows_of_the_page_the_group_shows_with_ours(program, gcc_world):
    # An app that is no Flatpak: GNOME hides the group, Access shows it again
    desktop(gcc_world, "org.example.Native")
    daemon(gcc_world, [("network", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")],
                      params={"app": "org.example.Native.desktop", "rows": "none"})
    assert group_titles(r.dump("page")) == ["Head", "Permissions", "Access", "Usage"]
    assert group_rows(r.dump("page"), "Access") == ["Camera", "Microphone", "FIDO Key", "Network"]


def test_without_the_daemon_and_without_rows_the_group_stays_hidden(program, gcc_world):
    desktop(gcc_world, "org.example.Native")
    r = gcc_world.run(program, [settle(), dump("page")],
                      params={"app": "org.example.Native.desktop", "rows": "none"})
    assert group_titles(r.dump("page")) == ["Head", "Permissions", "Usage"]
    assert not r.warnings()


def test_global_shortcuts_stay_below_required_permissions(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")],
                      params={"app": "org.example.App.desktop", "rows": "builtin shortcuts"})
    assert group_rows(r.dump("page"), "Access") == [
        "Camera", "Microphone", "FIDO Key", "Network", "Required Permissions", "Global Shortcuts"]


def test_page_without_answer_after_one_with_gives_the_group_back(program, gcc_world):
    desktop(gcc_world, "org.example.One")
    desktop(gcc_world, "org.example.Two")
    daemon(gcc_world, get=["([('network', uint32 1, uint32 0, uint32 0, int64 0, int64 0)],)",
                           {"error": "org.freedesktop.DBus.Error.AccessDenied", "message": "No"}])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("one"),
                                call("update", "org.example.Two.desktop", "shortcuts"), settle(),
                                dump("two")],
                      params={"app": "org.example.One.desktop"})
    assert group_titles(r.dump("one")) == ["Head", "Permissions", "Access", "Usage"]
    assert group_titles(r.dump("two")) == ["Head", "Permissions", None, "Usage"]
    assert group_rows(r.dump("two"), None) == ["Global Shortcuts"]
    # Neither our title nor our description stays
    assert "subtitle" not in r.dump("two").find(type="AdwPreferencesGroup")[1]


def test_network_with_the_connections_of_the_last_day(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 1, 0, 2, 0, 1767323040)])
    store(gcc_world)
    # Only the app's own rows count, all of them
    netlog(gcc_world, [("org.example.App", 5), ("org.example.Other", 40), ("org.example.App", 2),
                       ("service:plinius-pkg", 9)])
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[3] == (
        "Network", "Allow", "2 attempts blocked, last 01/02/26 03:04 · 7 connections in the last 24 hours")
    assert [c["args"] for c in gcc_world.calls(NL, "Query")] == [[86400]]
    assert not r.warnings()


@pytest.mark.parametrize("rows, subtitle", [([("org.example.App", 1)], "1 connection in the last 24 hours"),
                                            ([("org.example.Other", 3)], "No connections in the last 24 hours"),
                                            ([], "No connections in the last 24 hours")])
def test_network_connections_alone(program, gcc_world, rows, subtitle):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 0, 0, 0, 0, 0)])
    store(gcc_world)
    netlog(gcc_world, rows)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[3][2] == subtitle


def test_network_without_an_answer_of_netlog_shows_the_attempts(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("network", 0, 0, 0, 0, 0)])
    store(gcc_world)
    netlog(gcc_world, query={"error": "org.freedesktop.DBus.Error.AccessDenied", "message": "No"})
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "org.example.App.desktop"})
    assert access_rows(r.dump("page"))[3][2] == "No blocked attempts"
    assert len(gcc_world.calls(NL, "Query")) == 1


def test_connections_of_another_app_do_not_stay(program, gcc_world):
    desktop(gcc_world, "org.example.One")
    desktop(gcc_world, "org.example.Two")
    daemon(gcc_world, get=["([('network', uint32 1, uint32 0, uint32 0, int64 0, int64 0)],)",
                           "([('network', uint32 1, uint32 0, uint32 0, int64 0, int64 0)],)"])
    store(gcc_world)
    netlog(gcc_world, query=["([('org.example.One', '/usr/bin/x', uint32 6, uint16 443, '192.0.2.1', "
                             "'example.org', uint32 2, uint32 4, int64 0, int64 0)],)",
                             {"error": "org.freedesktop.DBus.Error.Failed", "message": "gone"}])
    r = gcc_world.run(program, [settle(), dump("one"), call("update", "org.example.Two.desktop"), settle(),
                                dump("two")],
                      params={"app": "org.example.One.desktop"})
    assert access_rows(r.dump("one"))[3][2] == "4 connections in the last 24 hours"
    assert access_rows(r.dump("two"))[3][2] == "No blocked attempts"


def test_android_app_gets_androids_sandbox_and_its_permissions(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    daemon(gcc_world, [("camera", 1, 3, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    screen = r.dump("page")
    access = screen.one(type="AdwPreferencesGroup", text="Access")
    assert access["subtitle"] == ("Android keeps this app in a sandbox of its own: it runs as a user of its own, "
                                  "with data of its own, and only uses what Android allows it.")
    # Our rows never reach the Waydroid container (Android's own switches need waydroid-plinius)
    assert group_rows(screen, "Access") == ["Required Permissions"]
    assert not combo_rows(access)
    # No way out to Android's own settings: the page is the place
    assert not screen.find(type="AdwActionRow", text="Permissions in Android")
    # Neither plinius-appaccess nor the portal is asked about it
    assert not gcc_world.calls(AA) and not gcc_world.calls(PS)
    assert not gcc_world.fake_bin.calls("waydroid")
    assert not r.warnings()


def test_android_itself_keeps_the_group_as_it_is(program, gcc_world):
    # Waydroid.desktop: Android's whole screen, not one app
    android_app(gcc_world, "Waydroid", "Waydroid", settings=False, categories="X-WayDroid-App;Utility;")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "waydroid.Waydroid.desktop"})
    screen = r.dump("page")
    assert group_titles(screen) == ["Head", "Permissions", None, "Usage"]
    assert group_rows(screen, None) == ["Required Permissions"]
    assert not gcc_world.calls(AA)


def test_category_must_be_waydroids_own(program, gcc_world):
    # A category that only begins like Waydroid's is not Android's
    android_app(gcc_world, "org.example.notes", "Notes", categories="X-WayDroid-AppX;Office;")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page")], params={"app": "waydroid.org.example.notes.desktop"})
    assert [row[0] for row in access_rows(r.dump("page"))] == ["Camera", "Microphone", "FIDO Key", "Network"]
    assert "Access" in group_titles(r.dump("page"))


def test_page_of_an_app_after_an_android_app_and_back(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [
        settle(), call("update", "org.example.App.desktop"), settle(), dump("app"),
        call("update", "waydroid.org.example.maps.desktop"), settle(), dump("android")],
        params={"app": "waydroid.org.example.maps.desktop"})
    app = r.dump("app")
    assert group_rows(app, "Access") == ["Camera", "Microphone", "FIDO Key", "Network", "Required Permissions"]
    assert app.one(type="AdwPreferencesGroup", text="Access")["subtitle"].startswith("With “Ask”")
    assert group_rows(r.dump("android"), "Access") == ["Required Permissions"]
    assert [c["args"] for c in gcc_world.calls(AA, "Get")] == [["org.example.App"]]


def test_an_answer_for_the_app_before_is_dropped_on_an_android_page(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    android_app(gcc_world, "org.example.maps", "Maps")
    daemon(gcc_world, get={"reply": "([('camera', uint32 1, uint32 0, uint32 0, int64 0, int64 0)],)",
                           "delay_ms": 500})
    store(gcc_world)
    r = gcc_world.run(program, [
        call("update", "waydroid.org.example.maps.desktop"), settle(1000), dump("page")],
        params={"app": "org.example.App.desktop"})
    assert group_rows(r.dump("page"), "Access") == ["Required Permissions"]


def test_signals_do_not_read_an_android_app_again(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    daemon(gcc_world)
    store(gcc_world)
    ctl = gcc_world.control("system")
    gcc_world.run(program, [
        settle(), ctl.emit(AA_PATH, AA, "Changed", "('waydroid.org.example.maps',)"), settle()],
        params={"app": "waydroid.org.example.maps.desktop"})
    assert not gcc_world.calls(AA, "Get")


def test_android_app_in_the_list_has_androids_icon_after_its_name(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    desktop(gcc_world, "org.example.Notes", name="Notes")
    r = gcc_world.run(program, [
        call("list_row", "waydroid.org.example.maps.desktop"), settle(), call("edges", label="android"),
        call("list_row", "org.example.Notes.desktop"), settle(), call("edges", label="plain"), dump("list")])
    (title_l, title_r), (icon_l, icon_r), (arrow_l, arrow_r) = [r.value("android")[i:i + 2]
                                                                 for i in (0, 2, 4)]
    # Right after the name, the arrow stays at the row's end
    assert title_r < icon_l <= title_r + 12
    assert icon_r - icon_l == 16
    assert arrow_l > icon_r + 100
    # Other apps: no icon, the arrow in the same place
    plain = r.value("plain")
    assert plain[2:4] == [-1, -1] and plain[4:6] == [arrow_l, arrow_r]
    icons = r.dump("list").find(type="GtkImage", icon="plinius-android-app-symbolic")
    assert len(icons) == 1 and icons[0]["tooltip"] == "Android app"



class Permissions:
    """waydroid-plinius-app as the page runs it (through pkexec): its arguments to a log,
    list answers what answer() set; with hold() an answer waits until go()."""

    def __init__(self, program, world):
        self.dir = world.tmp / "permissions"
        self.dir.mkdir(exist_ok=True)
        d = self.dir
        helper = program.root / PERMISSIONS.lstrip("/")
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text(f"""#!/bin/bash
echo "$*" >> "{d}/log"
if [ -e "{d}/$1.hold" ]; then for i in $(seq 200); do [ -e "{d}/$1.go" ] && break; sleep 0.05; done; fi
[ "$1" = list ] && cat "{d}/list.out"
exit $(cat "{d}/$1.code" 2>/dev/null || echo 0)
""")
        helper.chmod(0o755)
        world.fake_bin.stub("pkexec", 'exec "$@"')
        self.answer("running")

    def answer(self, state, groups=(), raw=None, code=0, command="list", removable=False):
        out = raw if raw is not None else json.dumps({"state": state, "removable": removable, "groups": [
            {"group": g, "granted": granted, "fixed": fixed} for g, granted, fixed in groups]})
        (self.dir / "list.out").write_text(out)
        (self.dir / f"{command}.code").write_text(str(code))

    def hold(self, command):
        (self.dir / f"{command}.hold").write_text("")

    def go(self, command):
        return {"op": "call", "name": "touch", "args": [str(self.dir / f"{command}.go")], "label": "go"}

    def calls(self):
        log = self.dir / "log"
        return log.read_text().splitlines() if log.exists() else []


def switches(screen):
    """The switches of the group Access: (title, active, subtitle, sensitive)."""
    access = screen.one(type="AdwPreferencesGroup", text="Access")
    return [(r["text"], r["active"], r.get("subtitle"), r.get("sensitive", True))
            for r in access.walk() if r.get("type") == "AdwSwitchRow"]


def test_android_permissions_as_switches_in_androids_order(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("running", [("camera", True, False), ("location", False, False), ("teleport", True, False),
                             ("sms", False, True)])
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    screen = r.dump("page")
    assert switches(screen) == [("Camera", True, None, True), ("Location", False, None, True),
                                ("SMS", False, "Set by Android", False)]
    assert group_rows(screen, "Access") == ["Camera", "Location", "SMS", "Required Permissions"]
    assert perms.calls() == ["list org.example.maps"]
    assert not r.warnings()


@pytest.mark.parametrize("on, word", [(False, "off"), (True, "on")])
def test_a_switch_changes_the_permission_in_android(program, gcc_world, on, word):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("running", [("camera", not on, False), ("microphone", True, False)])
    r = gcc_world.run(program, [settle(300), set_active(on, type="AdwSwitchRow", text="Camera"), settle(300),
                                dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    assert perms.calls() == ["list org.example.maps", f"set org.example.maps camera {word}"]
    # Done: the switch can be used again, nothing read anew
    assert switches(r.dump("page"))[0] == ("Camera", on, None, True)
    assert not r.warnings()


def test_a_refused_change_shows_again_what_holds(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("running", [("camera", True, False)])
    perms.answer("running", [("camera", True, False)], code=1, command="set")
    r = gcc_world.run(program, [settle(300), set_active(False, type="AdwSwitchRow", text="Camera"), settle(500),
                                dump("page")], params={"app": "waydroid.org.example.maps.desktop"}, check=False)
    assert perms.calls() == ["list org.example.maps", "set org.example.maps camera off", "list org.example.maps"]
    assert switches(r.dump("page")) == [("Camera", True, None, True)]
    assert any("cannot change the permission" in w["message"] for w in r.warnings())


def test_android_not_running_says_so(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("stopped")
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    screen = r.dump("page")
    row = screen.one(type="AdwActionRow", text="Android is not running")
    assert row["subtitle"] == "The permissions show here while Android runs."
    assert group_rows(screen, "Access") == ["Android is not running", "Required Permissions"]


@pytest.mark.parametrize("raw, code", [
    ('{"state": "other-user", "groups": []}', 0),
    ("", 1),                                   # the helper failed
    ("not json", 0),
    ('["running"]', 0),
    ('{"state": "running"}', 0),               # no groups
    ('{"state": "running", "groups": [1, {"granted": true}]}', 0),
])
def test_no_answer_to_show_leaves_only_the_sandbox(program, gcc_world, raw, code):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer(None, raw=raw, code=code)
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    assert group_rows(r.dump("page"), "Access") == ["Required Permissions"]
    assert not r.warnings()


@pytest.mark.parametrize("desktop_id", [
    "waydroid.maps",              # one part only
    "waydroid.org..maps",
    "waydroid.org.1maps",         # a part starts with a letter
    "waydroid.org.ma-ps",
    "waydroid.-org.maps",
    "waydroid.org.maps.",
    "maps.org.example",           # not Waydroid's launcher
])
def test_only_waydroids_launchers_of_a_package_are_asked_about(program, gcc_world, desktop_id):
    Permissions(program, gcc_world)
    gcc_world.fake_bin.stub("waydroid")
    (gcc_world.data_dir / "applications" / f"{desktop_id}.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Maps\nExec=waydroid app launch x\nCategories=X-WayDroid-App;\n"
        "Actions=app-settings;\n\n[Desktop Action app-settings]\nName=App Settings\nExec=waydroid app intent x\n")
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": f"{desktop_id}.desktop"})
    # Not one app of Android: the group as the page has it
    assert group_rows(r.dump("page"), None) == ["Required Permissions"]
    assert Permissions(program, gcc_world).calls() == []


def test_without_pkexec_the_page_stays_without_switches(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    (gcc_world.fake_bin.path / "pkexec").unlink()
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"},
                      check=False)
    assert group_rows(r.dump("page"), "Access") == ["Required Permissions"]
    assert perms.calls() == []
    assert any("waydroid-plinius-app" in w["message"] for w in r.warnings())


def test_an_answer_for_an_android_app_before_is_dropped(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    perms = Permissions(program, gcc_world)
    perms.answer("running", [("camera", True, False)])
    perms.hold("list")
    r = gcc_world.run(program, [settle(100), call("update", "org.example.App.desktop"), perms.go("list"),
                                settle(500), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    screen = r.dump("page")
    assert group_rows(screen, "Access") == ["Camera", "Microphone", "FIDO Key", "Network", "Required Permissions"]
    assert not [s for s in screen.find(type="AdwSwitchRow")]
    assert not r.warnings()


def test_a_change_done_after_leaving_the_page_touches_nothing_there(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    android_app(gcc_world, "org.example.notes", "Notes")
    perms = Permissions(program, gcc_world)
    perms.answer("running", [("camera", True, False)])
    perms.answer("running", [("camera", True, False)], code=1, command="set")
    perms.hold("set")
    r = gcc_world.run(program, [
        settle(300), set_active(False, type="AdwSwitchRow", text="Camera"), settle(100),
        call("update", "waydroid.org.example.notes.desktop"), settle(300), perms.go("set"), settle(500),
        dump("page")], params={"app": "waydroid.org.example.maps.desktop"}, check=False)
    # Refused, but the page shows another app: not read again for it
    assert perms.calls() == ["list org.example.maps", "set org.example.maps camera off", "list org.example.notes"]
    assert switches(r.dump("page")) == [("Camera", True, None, True)]



def remove_button(screen):
    return [b for b in screen.find(type="GtkButton", text="Remove") if "destructive-action" in b.get("classes", [])]


def respond(label):
    return click(type="GtkButton", text=label, within={"type": "AdwAlertDialog"})


def alert(screen):
    d = screen.find(type="AdwAlertDialog")
    return (d[0]["text"], d[0].get("subtitle")) if d else None


@pytest.mark.parametrize("state, removable, shown", [("running", True, True), ("running", False, False),
                                                    ("stopped", True, False)])
def test_remove_next_to_open_for_apps_the_user_installed(program, gcc_world, state, removable, shown):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer(state, [("camera", True, False)], removable=removable)
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    screen = r.dump("page")
    assert bool(remove_button(screen)) == shown
    if shown:
        head = screen.one(type="AdwPreferencesGroup", text="Head")
        assert [b["text"] for b in head.walk() if b.get("type") == "GtkButton"] == ["Open", "Remove"]


def test_remove_asks_then_removes_the_app_from_android(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("running", removable=True)
    r = gcc_world.run(program, [
        settle(300), click(type="GtkButton", text="Remove"), settle(), dump("asked"),
        respond("Remove"), settle(500), dump("done")], params={"app": "waydroid.org.example.maps.desktop"})
    assert alert(r.dump("asked")) == ("Remove Maps?", "The app and its data are removed from Android.")
    assert perms.calls() == ["list org.example.maps", "remove org.example.maps"]
    # Gone: the button too (and the page goes back to the list)
    assert not remove_button(r.dump("done"))
    assert not r.warnings()


def test_cancel_removes_nothing(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("running", removable=True)
    r = gcc_world.run(program, [settle(300), click(type="GtkButton", text="Remove"), settle(), respond("Cancel"),
                                settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    assert perms.calls() == ["list org.example.maps"]
    assert remove_button(r.dump("page"))


def test_a_removal_android_refuses_says_so(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("running", removable=True)
    perms.answer("running", removable=True, code=1, command="remove")
    r = gcc_world.run(program, [
        settle(300), click(type="GtkButton", text="Remove"), settle(), respond("Remove"), settle(500),
        dump("failed")], params={"app": "waydroid.org.example.maps.desktop"}, check=False)
    screen = r.dump("failed")
    assert alert(screen) == ("Maps was not removed", "Android did not remove the app.")
    # Read again what holds: still there, Remove again usable
    assert perms.calls() == ["list org.example.maps", "remove org.example.maps", "list org.example.maps"]
    assert remove_button(screen) and remove_button(screen)[0].get("sensitive", True)
    assert any("cannot remove org.example.maps" in w["message"] for w in r.warnings())


def test_a_removal_done_after_leaving_the_page_touches_nothing_there(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    android_app(gcc_world, "org.example.notes", "Notes")
    perms = Permissions(program, gcc_world)
    perms.answer("running", removable=True)
    perms.hold("remove")
    r = gcc_world.run(program, [
        settle(300), click(type="GtkButton", text="Remove"), settle(), respond("Remove"), settle(100),
        call("update", "waydroid.org.example.notes.desktop"), settle(300), perms.go("remove"), settle(500),
        dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    assert perms.calls() == ["list org.example.maps", "remove org.example.maps", "list org.example.notes"]
    # Notes' page keeps its Remove
    assert remove_button(r.dump("page"))


def test_other_apps_get_no_android_remove(program, gcc_world):
    desktop(gcc_world, "org.example.App")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    Permissions(program, gcc_world).answer("running", removable=True)
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "org.example.App.desktop"})
    assert not remove_button(r.dump("page"))



def stores_helper(program, world, code=0, after=""):
    """waydroid-plinius-stores, which starts Android: its arguments to a log, then after (shell)."""
    log = world.tmp / "stores.log"
    helper = program.root / STORES.lstrip("/")
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text(f'#!/bin/bash\necho "$*" >> "{log}"\n{after}\nexit {code}\n')
    helper.chmod(0o755)
    return lambda: log.read_text().splitlines() if log.exists() else []


def test_start_android_then_its_permissions_show(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("stopped")
    # Android comes up while the helper runs
    stores = stores_helper(program, gcc_world, after=(
        f"echo '{{\"state\": \"running\", \"removable\": true, \"groups\": "
        f"[{{\"group\": \"camera\", \"granted\": true, \"fixed\": false}}]}}' > \"{perms.dir}/list.out\""))
    r = gcc_world.run(program, [
        settle(300), dump("stopped"), click(type="GtkButton", text="Start"), settle(600), dump("running")],
        params={"app": "waydroid.org.example.maps.desktop"})
    assert r.dump("stopped").has(type="GtkButton", text="Start")
    assert stores() == ["start"]
    running = r.dump("running")
    assert switches(running) == [("Camera", True, None, True)]
    assert not running.find(type="AdwActionRow", text="Android is not running")
    assert remove_button(running)
    assert perms.calls() == ["list org.example.maps", "list org.example.maps"]
    assert not r.warnings()


def test_android_that_does_not_start_is_said_and_shown_again(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    perms = Permissions(program, gcc_world)
    perms.answer("stopped")
    stores_helper(program, gcc_world, code=5)
    r = gcc_world.run(program, [settle(300), click(type="GtkButton", text="Start"), settle(600), dump("page")],
                      params={"app": "waydroid.org.example.maps.desktop"}, check=False)
    screen = r.dump("page")
    assert screen.find(type="AdwActionRow", text="Android is not running")
    assert screen.one(type="GtkButton", text="Start").get("sensitive", True)
    assert any("Android did not start" in w["message"] for w in r.warnings())


def test_without_the_stores_helper_there_is_no_start(program, gcc_world):
    android_app(gcc_world, "org.example.maps", "Maps")
    Permissions(program, gcc_world).answer("stopped")
    r = gcc_world.run(program, [settle(300), dump("page")], params={"app": "waydroid.org.example.maps.desktop"})
    assert r.dump("page").find(type="AdwActionRow", text="Android is not running")
    assert not r.dump("page").find(type="GtkButton", text="Start")


# ----- games in the DOS Installer's sandbox -----

GAME_TEXT = ("This game runs in a sandbox of its own: it only sees its own files, has no network and cannot "
             "reach other apps. With “Ask”, the app is blocked when it tries, and a notification asks whether "
             "to allow it.")
ASK_TEXT = "With “Ask”, the app is blocked when it tries, and a notification asks whether to allow it."

GAMES = [
    ("org.plinius.ScummVM.tentacle", "plinius-game-sandbox scummvm tentacle", "X-Plinius-ScummVM-Target", True),
    ("org.plinius.DOSGame.Doom_1", "plinius-dos-installer --play Doom_1", "X-Plinius-DOS-Game", True),
    # A launcher of an older DOS Installer: ScummVM itself, outside
    ("org.plinius.ScummVM.maniac", "scummvm maniac", "X-Plinius-ScummVM-Target", False),
    # The keys of the other kind, or none, do not make a sandbox
    ("org.plinius.ScummVM.mixed", "plinius-dos-installer --play x", "X-Plinius-ScummVM-Target", False),
    ("org.example.fake", "plinius-game-sandbox scummvm x", "X-Other", False),
]


@pytest.mark.parametrize("app_id, exec_line, key, sandboxed", GAMES)
def test_game_in_the_sandbox(program, gcc_world, app_id, exec_line, key, sandboxed):
    game_sandbox(program)
    game(gcc_world, app_id, "Game", exec_line, key)
    daemon(gcc_world, [("microphone", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page"), call("sandboxed", f"{app_id}.desktop", label="s")],
                      params={"app": f"{app_id}.desktop"})
    access = r.dump("page").one(type="AdwPreferencesGroup", text="Access")
    assert access["subtitle"] == (GAME_TEXT if sandboxed else ASK_TEXT)
    assert r.value("s") == [sandboxed, sandboxed]
    # The rows still apply: the microphone, say
    assert [row[0] for row in access_rows(r.dump("page"))] == ["Camera", "Microphone", "FIDO Key", "Network"]
    assert not r.warnings()


def test_game_without_the_sandbox_installed(program, gcc_world):
    game_sandbox(program, installed=False)
    game(gcc_world, "org.plinius.ScummVM.tentacle", "Day of the Tentacle",
         "plinius-game-sandbox scummvm tentacle", "X-Plinius-ScummVM-Target")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("page"),
                                call("sandboxed", "org.plinius.ScummVM.tentacle.desktop", label="s")],
                      params={"app": "org.plinius.ScummVM.tentacle.desktop"})
    assert r.dump("page").one(type="AdwPreferencesGroup", text="Access")["subtitle"] == ASK_TEXT
    assert r.value("s") == [False, False]


def test_android_app_counts_as_sandboxed(program, gcc_world):
    game_sandbox(program)
    android_app(gcc_world, "org.example.maps", "Maps")
    r = gcc_world.run(program, [settle(), call("sandboxed", "waydroid.org.example.maps.desktop", label="s")],
                      params={"app": "waydroid.org.example.maps.desktop"})
    assert r.value("s") == [True, False]


def test_page_of_a_game_then_another_app(program, gcc_world):
    game_sandbox(program)
    game(gcc_world, "org.plinius.DOSGame.Doom_1", "Doom", "plinius-dos-installer --play Doom_1", "X-Plinius-DOS-Game")
    desktop(gcc_world, "org.example.Notes")
    daemon(gcc_world, [("camera", 1, 0, 0, 0, 0)])
    store(gcc_world)
    r = gcc_world.run(program, [settle(), dump("game"), call("update", "org.example.Notes.desktop"), settle(),
                                dump("other")], params={"app": "org.plinius.DOSGame.Doom_1.desktop"})
    assert r.dump("game").one(type="AdwPreferencesGroup", text="Access")["subtitle"] == GAME_TEXT
    assert r.dump("other").one(type="AdwPreferencesGroup", text="Access")["subtitle"] == ASK_TEXT
