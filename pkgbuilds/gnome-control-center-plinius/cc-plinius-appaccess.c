/*
 * cc-plinius-appaccess.c: the group "Access" on an app's page (Apps › app): whether the app may use
 * a camera, the microphone, a FIDO key (a security key for passkeys) and the network, send SMS and
 * place calls - Ask, Allow or Don't Allow - and how often it used them or was blocked, from
 * plinius-appaccessd (org.plinius.AppAccess1 on the system bus). The group is the page's own group
 * of Required Permissions: our rows go on top of it, the page's rows stay below them. Without the
 * daemon the group is as the page has it.
 *
 * SMS and Calls: ofono2mm asks plinius-appaccessd before an app sends an SMS, calls or sends a USSD
 * request. The daemon keeps a policy for an app only when it knows the app for sure (a program
 * confined by its own AppArmor profile, found through its desktop file); any other program is
 * asked about every time. So the two rows show only for an app the daemon lists them for: one that
 * asked already, or one with a policy for them.
 *
 * Camera: the phone's own cameras reach the apps through the camera portal, which keeps its own
 * answer per app (permission store, table devices, id camera: yes/no, none = it asks); cameras on
 * USB through plinius-appaccess. The row sets both; an answer the portal already had (given to its
 * own question) is taken over. The uses of the phone's cameras are counted by camera-hal-bridge.
 * For Flatpak apps GNOME's own camera switch is hidden, it is the same answer.
 *
 * Microphone: WirePlumber gives an app the audio sources by plinius-appaccessd's verdict (the hook
 * of plinius-appaccess), Flatpak apps too. GNOME's own microphone switch of Flatpak apps (the
 * permission store's answer for the device portal, which PipeWire does not ask) is hidden while
 * the row shows.
 *
 * The app is the one systemd names its scope after: the desktop file's id, for Flatpak the app id
 * (X-Flatpak). Changes take effect at once, also for the app's running instances; the page follows
 * changes made elsewhere (the agent's question) through the daemon's signals.
 *
 * Network: the attempts plinius-appaccess blocked, and the app's connections of the last 24 hours
 * from plinius-netlogd (org.plinius.NetLog1, the same app ids), when it answers.
 *
 * Android apps (Waydroid's launchers, category X-WayDroid-App) run in the Waydroid container, which
 * neither plinius-appaccess nor the portals reach: their page says that Android keeps the app in
 * its sandbox, shows the app's permissions as Android's settings group them (camera, microphone,
 * location ...) with a switch each, through waydroid-plinius-app (pkexec, no PIN; only
 * while the user's own Android runs; while it does not, a button starts it in the background
 * through waydroid-plinius-stores). Next to Open, Remove uninstalls an app the user installed
 * (not one of Android's system), after asking, and goes back to the list. The list marks them with
 * Android's icon after the name, as Usage does.
 *
 * Games of the DOS Installer that start in their sandbox (plinius-dos-installer's sandbox.py:
 * bubblewrap, a Wayland socket of a security context) are sandboxed for the page as well: no "not
 * sandboxed" banner, and the group says what the sandbox keeps from them above the rows, which
 * still apply (the microphone, say).
 *
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include <config.h>

#include <adwaita.h>
#include <gio/gdesktopappinfo.h>
#include <glib/gi18n.h>
#include <json-glib/json-glib.h>

#include "cc-plinius-appaccess.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)
#define PN_(Singular, Plural, N) g_dngettext (PLINIUS_DOMAIN, Singular, Plural, N)

#define AA_NAME      "org.plinius.AppAccess1"
#define AA_PATH      "/org/plinius/AppAccess1"
#define AA_INTERFACE "org.plinius.AppAccess1"

#define NETLOG_NAME      "org.plinius.NetLog1"
#define NETLOG_PATH      "/org/plinius/NetLog1"
#define NETLOG_INTERFACE "org.plinius.NetLog1"
/* The connections shown: those of the last 24 hours */
#define NETLOG_SECONDS   86400

#define PERM_STORE_NAME      "org.freedesktop.impl.portal.PermissionStore"
#define PERM_STORE_PATH      "/org/freedesktop/impl/portal/PermissionStore"
#define PERM_STORE_INTERFACE "org.freedesktop.impl.portal.PermissionStore"

/* Waydroid's launchers of Android apps */
#define ANDROID_CATEGORY        "X-WayDroid-App"
#define ANDROID_ICON            "plinius-android-app-symbolic"
#define ANDROID_APP_HELPER     "/usr/lib/waydroid-plinius/waydroid-plinius-app"
/* Starts the user's Android in the background (as the user, as the Android page does) */
#define ANDROID_STORES          "/usr/lib/waydroid-plinius/waydroid-plinius-stores"

/* The DOS Installer's sandbox for games, and the keys of its launchers */
#define GAME_SANDBOX            "/usr/bin/plinius-game-sandbox"
#define SCUMMVM_GAME_KEY        "X-Plinius-ScummVM-Target"
#define DOS_GAME_KEY            "X-Plinius-DOS-Game"

/* Android's permission groups as waydroid-plinius-app names them, in its order */
static const struct {
    const char *id;
    const char *title;
} android_groups[] = {
    { "camera", N_("Camera") },
    { "microphone", N_("Microphone") },
    { "location", N_("Location") },
    { "nearby", N_("Nearby Devices") },
    { "notifications", N_("Notifications") },
    { "contacts", N_("Contacts") },
    { "calendar", N_("Calendar") },
    { "phone", N_("Phone") },
    { "call_log", N_("Call Logs") },
    { "sms", N_("SMS") },
    { "photos", N_("Photos and Videos") },
    { "music", N_("Music and Audio") },
    { "files", N_("Files") },
    { "activity", N_("Physical Activity") },
    { "sensors", N_("Body Sensors") },
};

enum { RES_CAMERA, RES_MICROPHONE, RES_KEY, RES_NETWORK, RES_SMS, RES_CALL, RES_MAX };

/* The daemon's names; the rows' choices are its policies in this order: 0 ask, 1 allow, 2 deny */
static const char *const res_names[RES_MAX] = { "camera", "microphone", "security-key", "network", "sms", "call" };

typedef struct {
    CcPanel         *panel;  /* owns this */
    GDBusConnection *bus;
    GDBusConnection *session;      /* the portal's permission store */
    GtkWidget       *group;        /* the page's group the rows are in */
    GPtrArray       *others;       /* the page's rows in that group */
    char            *title;        /* the group's own title and description */
    char            *description;
    GtkWidget       *gnome_camera; /* GNOME's camera switch of Flatpak apps */
    GtkWidget       *gnome_microphone; /* … and its microphone switch */
    AdwComboRow     *rows[RES_MAX];
    GtkWidget       *android_switches[G_N_ELEMENTS (android_groups)];
    GtkWidget       *android_stopped;  /* "Android is not running" */
    GtkWidget       *android_start;    /* … with Start */
    GtkWidget       *android_remove;   /* Remove next to the page's Open button */
    GAppInfo        *info;
    gboolean         android;      /* the app is an Android app: none of our rows apply */
    gboolean         game;         /* a game in the DOS Installer's sandbox */
    char            *android_package;
    gboolean         android_updating;
    GCancellable    *android_cancellable;
    guint32          allowed[RES_MAX], denied[RES_MAX];  /* the daemon's counts */
    gboolean         listed[RES_MAX];  /* in the daemon's answer: SMS and Calls show only then */
    gint64           last_allowed[RES_MAX], last_denied[RES_MAX];
    gint64           connections;  /* plinius-netlogd's, -1 unknown */
    char            *app;
    gboolean         updating;
    GCancellable    *cancellable;
    guint            signal_ids[2];
} Access;

static void fetch (Access *a);
static void show_access (Access *a, gboolean shown);
static void portal_fetch (Access *a);
static void on_set (GObject *source, GAsyncResult *result, gpointer user_data);

static void
access_free (Access *a)
{
    g_cancellable_cancel (a->cancellable);
    g_clear_object (&a->cancellable);
    g_cancellable_cancel (a->android_cancellable);
    g_clear_object (&a->android_cancellable);
    g_free (a->android_package);
    for (guint i = 0; i < G_N_ELEMENTS (a->signal_ids); i++)
        if (a->signal_ids[i])
            g_dbus_connection_signal_unsubscribe (a->bus, a->signal_ids[i]);
    g_clear_object (&a->bus);
    g_clear_object (&a->session);
    g_ptr_array_unref (a->others);
    g_free (a->title);
    g_free (a->description);
    g_free (a->app);
    g_clear_object (&a->info);
    g_free (a);
}

static int
res_from_name (const char *name)
{
    for (int i = 0; i < RES_MAX; i++)
        if (g_str_equal (name, res_names[i]))
            return i;
    return -1;
}

/* The rows and the title "Access" while plinius-appaccess answers, else the group as the page has
 * it: its own title, shown while one of its rows shows */
static void
show_access (Access *a, gboolean shown)
{
    gboolean visible = shown;

    gtk_widget_set_visible (a->android_stopped, FALSE);
    for (guint i = 0; i < G_N_ELEMENTS (a->android_switches); i++)
        gtk_widget_set_visible (a->android_switches[i], FALSE);
    if (a->android_remove)
        gtk_widget_set_visible (a->android_remove, FALSE);
    for (int i = 0; i < RES_MAX; i++)
        gtk_widget_set_visible (GTK_WIDGET (a->rows[i]), shown && (i < RES_SMS || a->listed[i]));
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (a->group), shown ? P_("Access") : a->title);
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (a->group),
                                           !shown ? a->description
                                           : a->game ? P_("This game runs in a sandbox of its own: it only sees its "
                                                          "own files, has no network and cannot reach other apps. "
                                                          "With “Ask”, the app is blocked when it tries, and a "
                                                          "notification asks whether to allow it.")
                                           : P_("With “Ask”, the app is blocked when it tries, and a "
                                                "notification asks whether to allow it."));
    for (guint i = 0; i < a->others->len && !visible; i++)
        visible = gtk_widget_get_visible (g_ptr_array_index (a->others, i));
    gtk_widget_set_visible (a->group, visible);
}

/* The package of Waydroid's launcher waydroid.PACKAGE.desktop, NULL for anything else: an Android
 * package name, nothing the helper would take for an option */
static char *
android_package_of (GAppInfo *info)
{
    const char *id = g_app_info_get_id (info);
    g_autofree char *package = NULL;
    gboolean start = TRUE, dot = FALSE;

    if (!id || !g_str_has_prefix (id, "waydroid.") || !g_str_has_suffix (id, ".desktop"))
        return NULL;
    package = g_strndup (id + strlen ("waydroid."), strlen (id) - strlen ("waydroid.") - strlen (".desktop"));
    for (const char *c = package; *c; c++) {
        if (*c == '.') {
            if (start)
                return NULL;
            start = dot = TRUE;
        } else if (start ? g_ascii_isalpha (*c) : (g_ascii_isalnum (*c) || *c == '_')) {
            start = FALSE;
        } else {
            return NULL;
        }
    }
    return dot && !start ? g_steal_pointer (&package) : NULL;
}

/* The helper's answer: a switch for each group the app asks for, "Android is not running" while it
 * does not; nothing more when the helper fails or it is another user's Android */
static void
on_android_listed (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autofree char *out = NULL;
    g_autoptr(GError) error = NULL;
    g_autoptr(JsonParser) parser = NULL;
    JsonObject *root;
    JsonArray *groups;
    const char *state;
    Access *a;

    if (!g_subprocess_communicate_utf8_finish (G_SUBPROCESS (source), result, &out, NULL, &error)) {
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_warning ("waydroid-plinius-app: %s", error->message);
        return;
    }
    a = user_data;
    parser = json_parser_new ();
    if (!g_subprocess_get_successful (G_SUBPROCESS (source)) || !json_parser_load_from_data (parser, out, -1, NULL)
        || !JSON_NODE_HOLDS_OBJECT (json_parser_get_root (parser))) {
        g_debug ("waydroid-plinius-app: no answer");
        return;
    }
    root = json_node_get_object (json_parser_get_root (parser));
    state = json_object_get_string_member_with_default (root, "state", "");
    for (guint i = 0; i < G_N_ELEMENTS (a->android_switches); i++)
        gtk_widget_set_visible (a->android_switches[i], FALSE);
    gtk_widget_set_visible (a->android_stopped, g_str_equal (state, "stopped"));
    if (a->android_remove) {
        gtk_widget_set_sensitive (a->android_remove, TRUE);
        gtk_widget_set_visible (a->android_remove, g_str_equal (state, "running")
                                && json_object_get_boolean_member_with_default (root, "removable", FALSE));
    }
    groups = json_object_has_member (root, "groups") ? json_object_get_array_member (root, "groups") : NULL;
    if (!g_str_equal (state, "running") || !groups)
        return;
    a->android_updating = TRUE;
    for (guint n = 0; n < json_array_get_length (groups); n++) {
        JsonNode *node = json_array_get_element (groups, n);
        JsonObject *g = JSON_NODE_HOLDS_OBJECT (node) ? json_node_get_object (node) : NULL;
        const char *id = g ? json_object_get_string_member_with_default (g, "group", "") : "";
        gboolean fixed = g && json_object_get_boolean_member_with_default (g, "fixed", FALSE);

        for (guint i = 0; i < G_N_ELEMENTS (android_groups); i++) {
            if (!g_str_equal (id, android_groups[i].id))
                continue;
            adw_switch_row_set_active (ADW_SWITCH_ROW (a->android_switches[i]),
                                       json_object_get_boolean_member_with_default (g, "granted", FALSE));
            gtk_widget_set_sensitive (a->android_switches[i], !fixed);
            adw_action_row_set_subtitle (ADW_ACTION_ROW (a->android_switches[i]), fixed ? P_("Set by Android") : NULL);
            gtk_widget_set_visible (a->android_switches[i], TRUE);
        }
    }
    a->android_updating = FALSE;
}

static void
android_fetch (Access *a)
{
    g_autoptr(GSubprocess) proc = NULL;
    g_autoptr(GError) error = NULL;

    g_cancellable_cancel (a->android_cancellable);
    g_clear_object (&a->android_cancellable);
    a->android_cancellable = g_cancellable_new ();
    proc = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error,
                             "pkexec", ANDROID_APP_HELPER, "list", a->android_package, NULL);
    if (!proc) {
        g_warning ("waydroid-plinius-app: %s", error->message);
        return;
    }
    g_subprocess_communicate_utf8_async (proc, NULL, a->android_cancellable, on_android_listed, a);
}

/* A switch on its way: the panel (a reference: the page may be gone when it is done), the app and
 * the switch */
typedef struct {
    CcPanel   *panel;
    char      *package;
    GtkWidget *row;
} AndroidSet;

static void
on_android_set (GObject *source, GAsyncResult *result, gpointer user_data)
{
    AndroidSet *set = user_data;
    g_autoptr(GError) error = NULL;
    gboolean done = g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error);
    Access *a = g_object_get_data (G_OBJECT (set->panel), "plinius-appaccess");

    if (!done)
        g_warning ("waydroid-plinius-app: cannot change the permission: %s", error->message);
    /* Still the page of that app: the switch again, and what holds if Android refused */
    if (a && a->android && !g_strcmp0 (a->android_package, set->package)) {
        gtk_widget_set_sensitive (set->row, TRUE);
        if (!done)
            android_fetch (a);
    }
    g_object_unref (set->panel);
    g_object_unref (set->row);
    g_free (set->package);
    g_free (set);
}

static void
on_android_switched (AdwSwitchRow *row, GParamSpec *pspec, Access *a)
{
    guint i = GPOINTER_TO_UINT (g_object_get_data (G_OBJECT (row), "group"));
    g_autoptr(GSubprocess) proc = NULL;
    g_autoptr(GError) error = NULL;
    AndroidSet *set;

    if (a->android_updating || !a->android_package)
        return;
    proc = g_subprocess_new (G_SUBPROCESS_FLAGS_NONE, &error, "pkexec", ANDROID_APP_HELPER, "set",
                             a->android_package, android_groups[i].id, adw_switch_row_get_active (row) ? "on" : "off",
                             NULL);
    if (!proc) {
        g_warning ("waydroid-plinius-app: %s", error->message);
        android_fetch (a);
        return;
    }
    gtk_widget_set_sensitive (GTK_WIDGET (row), FALSE);
    set = g_new0 (AndroidSet, 1);
    set->panel = g_object_ref (a->panel);
    set->package = g_strdup (a->android_package);
    set->row = g_object_ref (GTK_WIDGET (row));
    g_subprocess_wait_check_async (proc, NULL, on_android_set, set);
}

/* The app's name in a text of ours: "{name}" stands for it */
static char *
with_app_name (const char *text, const char *name)
{
    g_auto(GStrv) parts = g_strsplit (text, "{name}", -1);

    return g_strjoinv (name, parts);
}

/* A removal on its way: the panel (a reference: the page may be gone when it is done), the app */
typedef struct {
    CcPanel *panel;
    char    *package;
    char    *name;
} AndroidRemoval;

static void
android_removal_free (AndroidRemoval *r)
{
    g_object_unref (r->panel);
    g_free (r->package);
    g_free (r->name);
    g_free (r);
}

static void
on_android_removed (GObject *source, GAsyncResult *result, gpointer user_data)
{
    AndroidRemoval *r = user_data;
    g_autoptr(GError) error = NULL;
    gboolean done = g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error);
    Access *a = g_object_get_data (G_OBJECT (r->panel), "plinius-appaccess");
    gboolean shown = a && a->android && !g_strcmp0 (a->android_package, r->package);

    if (done) {
        /* Gone, and Waydroid took its launcher away: back to the list, which no longer has it */
        if (shown) {
            gtk_widget_set_visible (a->android_remove, FALSE);
            gtk_widget_activate_action (a->group, "navigation.pop", NULL);
        }
    } else {
        g_autofree char *heading = with_app_name (P_("{name} was not removed"), r->name);
        AdwDialog *dialog = adw_alert_dialog_new (heading, P_("Android did not remove the app."));

        g_warning ("waydroid-plinius-app: cannot remove %s: %s", r->package, error->message);
        adw_alert_dialog_add_response (ADW_ALERT_DIALOG (dialog), "close", P_("Close"));
        adw_dialog_present (dialog, GTK_WIDGET (r->panel));
        if (shown)
            android_fetch (a);
    }
    android_removal_free (r);
}

static void
on_android_remove_response (AdwAlertDialog *dialog, const char *response, Access *a)
{
    g_autoptr(GSubprocess) proc = NULL;
    g_autoptr(GError) error = NULL;
    AndroidRemoval *r;

    if (g_strcmp0 (response, "remove") != 0 || !a->android_package)
        return;
    proc = g_subprocess_new (G_SUBPROCESS_FLAGS_NONE, &error, "pkexec", ANDROID_APP_HELPER, "remove",
                             a->android_package, NULL);
    if (!proc) {
        g_warning ("waydroid-plinius-app: %s", error->message);
        return;
    }
    gtk_widget_set_sensitive (a->android_remove, FALSE);
    r = g_new0 (AndroidRemoval, 1);
    r->panel = g_object_ref (a->panel);
    r->package = g_strdup (a->android_package);
    r->name = g_strdup (g_app_info_get_display_name (a->info));
    g_subprocess_wait_check_async (proc, NULL, on_android_removed, r);
}

/* Ask first: the app goes with its data */
static void
on_android_remove_clicked (Access *a)
{
    g_autofree char *heading = with_app_name (P_("Remove {name}?"), g_app_info_get_display_name (a->info));
    AdwDialog *dialog = adw_alert_dialog_new (heading, P_("The app and its data are removed from Android."));

    adw_alert_dialog_add_response (ADW_ALERT_DIALOG (dialog), "cancel", P_("Cancel"));
    adw_alert_dialog_add_response (ADW_ALERT_DIALOG (dialog), "remove", P_("Remove"));
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (dialog), "remove", ADW_RESPONSE_DESTRUCTIVE);
    g_signal_connect (dialog, "response", G_CALLBACK (on_android_remove_response), a);
    adw_dialog_present (dialog, a->group);
}

/* Remove next to the page's Open button (as plinius-software puts its own Remove there) */
static void
add_android_remove (Access *a, GtkWidget *launch_button)
{
    GtkWidget *wrap = launch_button ? gtk_widget_get_parent (launch_button) : NULL;

    if (a->android_remove || !(ADW_IS_WRAP_BOX (wrap) || GTK_IS_BOX (wrap)))
        return;
    a->android_remove = gtk_button_new_with_label (P_("Remove"));
    gtk_widget_add_css_class (a->android_remove, "pill");
    gtk_widget_add_css_class (a->android_remove, "destructive-action");
    gtk_button_set_can_shrink (GTK_BUTTON (a->android_remove), TRUE);
    gtk_widget_set_visible (a->android_remove, FALSE);
    g_signal_connect_swapped (a->android_remove, "clicked", G_CALLBACK (on_android_remove_clicked), a);
    if (ADW_IS_WRAP_BOX (wrap))
        adw_wrap_box_append (ADW_WRAP_BOX (wrap), a->android_remove);
    else
        gtk_box_append (GTK_BOX (wrap), a->android_remove);
}

/* Android is up (or did not come): read the app's permissions, if its page still shows */
static void
on_android_started (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcPanel) panel = user_data;
    g_autoptr(GError) error = NULL;
    Access *a = g_object_get_data (G_OBJECT (panel), "plinius-appaccess");

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error))
        g_warning ("waydroid-plinius-stores: Android did not start: %s", error->message);
    if (!a)
        return;
    gtk_widget_set_sensitive (a->android_start, TRUE);
    if (a->android && a->android_package)
        android_fetch (a);
}

static void
on_android_start_clicked (Access *a)
{
    g_autoptr(GSubprocess) proc = NULL;
    g_autoptr(GError) error = NULL;

    proc = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_SILENCE, &error, ANDROID_STORES, "start", NULL);
    if (!proc) {
        g_warning ("waydroid-plinius-stores: %s", error->message);
        return;
    }
    gtk_widget_set_sensitive (a->android_start, FALSE);
    g_subprocess_wait_check_async (proc, NULL, on_android_started, g_object_ref (a->panel));
}

/* An Android app: Android's sandbox and its permissions instead of our rows. Not one of an app
 * (Android itself, Waydroid.desktop): the group as the page has it. */
static void
show_android (Access *a)
{
    g_free (a->android_package);
    a->android_package = android_package_of (a->info);
    if (!a->android_package)
        return;
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (a->group), P_("Access"));
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (a->group),
                                           P_("Android keeps this app in a sandbox of its own: it runs as a "
                                              "user of its own, with data of its own, and only uses what "
                                              "Android allows it."));
    gtk_widget_set_visible (a->group, TRUE);
    if (g_file_test (ANDROID_APP_HELPER, G_FILE_TEST_IS_EXECUTABLE))
        android_fetch (a);
}

/* "14:02" today, else the date and time in the locale's way */
static char *
format_when (gint64 unix_time)
{
    g_autoptr(GDateTime) when = g_date_time_new_from_unix_local (unix_time);
    g_autoptr(GDateTime) now = g_date_time_new_now_local ();
    int y1, m1, d1, y2, m2, d2;

    if (!when)
        return g_strdup ("");
    g_date_time_get_ymd (when, &y1, &m1, &d1);
    g_date_time_get_ymd (now, &y2, &m2, &d2);
    if (y1 == y2 && m1 == m2 && d1 == d2)
        return g_date_time_format (when, "%R");
    return g_date_time_format (when, "%x %R");
}

static char *
row_subtitle (Access *a, int res)
{
    g_autoptr(GPtrArray) parts = g_ptr_array_new_with_free_func (g_free);
    guint32 allowed = a->allowed[res], denied = a->denied[res];

    if (denied) {
        g_autofree char *when = format_when (a->last_denied[res]);

        /* TRANSLATORS: %u is a number, %s a time ("14:02") or a date and time */
        g_ptr_array_add (parts, g_strdup_printf (PN_ ("%u attempt blocked, last %s",
                                                      "%u attempts blocked, last %s", denied),
                                                 denied, when));
    }
    /* Allowed network use: the connections plinius-netlogd saw (the daemon does not count it) */
    if (res == RES_NETWORK && a->connections > 0) {
        guint n = (guint) MIN (a->connections, G_MAXUINT);

        /* TRANSLATORS: %u is a number */
        g_ptr_array_add (parts, g_strdup_printf (PN_ ("%u connection in the last 24 hours",
                                                      "%u connections in the last 24 hours", n), n));
    }
    if (allowed && res != RES_NETWORK) {
        g_autofree char *when = format_when (a->last_allowed[res]);

        /* TRANSLATORS: %u is a number, %s a time ("14:02") or a date and time */
        g_ptr_array_add (parts, g_strdup_printf (PN_ ("Used %u time, last %s", "Used %u times, last %s", allowed),
                                                 allowed, when));
    }
    if (parts->len == 0) {
        if (res != RES_NETWORK)
            return g_strdup (P_("Not used yet"));
        return g_strdup (a->connections == 0 ? P_("No connections in the last 24 hours") : P_("No blocked attempts"));
    }
    g_ptr_array_add (parts, NULL);
    return g_strjoinv (" · ", (char **) parts->pdata);
}

static void
update_subtitle (Access *a, int res)
{
    g_autofree char *subtitle = row_subtitle (a, res);

    adw_action_row_set_subtitle (ADW_ACTION_ROW (a->rows[res]), subtitle);
}

/* The app's connections: the counts of its rows summed up */
static void
on_netlog_got (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GVariantIter) iter = NULL;
    g_autoptr(GError) error = NULL;
    const char *app;
    guint32 count;
    gint64 sum = 0;
    Access *a;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    a = user_data;
    /* No plinius-netlogd: the row shows the blocked attempts only */
    if (!reply) {
        g_debug ("plinius-netlog: %s", error->message);
        return;
    }
    g_variant_get (reply, "(a(ssuqssuuxx))", &iter);
    while (g_variant_iter_next (iter, "(&ssuqssuuxx)", &app, NULL, NULL, NULL, NULL, NULL, NULL, &count, NULL, NULL))
        if (g_str_equal (app, a->app))
            sum += count;
    a->connections = sum;
    update_subtitle (a, RES_NETWORK);
}

static void
netlog_fetch (Access *a)
{
    g_dbus_connection_call (a->bus, NETLOG_NAME, NETLOG_PATH, NETLOG_INTERFACE, "Query",
                            g_variant_new ("(u)", NETLOG_SECONDS), G_VARIANT_TYPE ("(a(ssuqssuuxx))"),
                            G_DBUS_CALL_FLAGS_NONE, -1, a->cancellable, on_netlog_got, a);
}

static void
on_got (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GVariantIter) iter = NULL;
    g_autoptr(GError) error = NULL;
    const char *name;
    guint32 policy, allowed, denied;
    gint64 last_allowed, last_denied;
    Access *a;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    a = user_data;
    if (!reply) {
        /* No plinius-appaccess, or it may not be asked: nothing to show */
        g_debug ("plinius-appaccess: %s", error->message);
        show_access (a, FALSE);
        return;
    }
    a->updating = TRUE;
    g_variant_get (reply, "(a(suuuxx))", &iter);
    while (g_variant_iter_next (iter, "(&suuuxx)", &name, &policy, &allowed, &denied, &last_allowed, &last_denied)) {
        int res = res_from_name (name);

        if (res < 0 || policy > 2)
            continue;
        adw_combo_row_set_selected (a->rows[res], policy);
        a->listed[res] = TRUE;
        a->allowed[res] = allowed;
        a->denied[res] = denied;
        a->last_allowed[res] = last_allowed;
        a->last_denied[res] = last_denied;
        update_subtitle (a, res);
    }
    a->updating = FALSE;
    show_access (a, TRUE);
    if (a->gnome_camera)
        gtk_widget_set_visible (a->gnome_camera, FALSE);
    if (a->gnome_microphone)
        gtk_widget_set_visible (a->gnome_microphone, FALSE);
    portal_fetch (a);
    netlog_fetch (a);
}

/* The portal's answer for the app's camera: "yes" Allow, "no" Don't Allow; the row follows it and
 * plinius-appaccess is told, so that cameras on USB get the same */
static void
on_portal_got (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;
    g_autofree const char **values = NULL;
    Access *a;
    guint policy;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    a = user_data;
    /* No entry for the app (the portal will ask) or no permission store: the row stays */
    if (!reply)
        return;
    g_variant_get (reply, "(^a&s)", &values);
    if (!values || !values[0])
        return;
    policy = g_str_equal (values[0], "yes") ? 1 : g_str_equal (values[0], "no") ? 2 : 0;
    if (policy == 0 || adw_combo_row_get_selected (a->rows[RES_CAMERA]) == policy)
        return;
    a->updating = TRUE;
    adw_combo_row_set_selected (a->rows[RES_CAMERA], policy);
    a->updating = FALSE;
    g_dbus_connection_call (a->bus, AA_NAME, AA_PATH, AA_INTERFACE, "SetPolicy",
                            g_variant_new ("(ssu)", a->app, res_names[RES_CAMERA], policy), NULL,
                            G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_set, g_object_ref (a->panel));
}

static void
portal_fetch (Access *a)
{
    if (!a->session || !a->app)
        return;
    g_dbus_connection_call (a->session, PERM_STORE_NAME, PERM_STORE_PATH, PERM_STORE_INTERFACE, "GetPermission",
                            g_variant_new ("(sss)", "devices", "camera", a->app), G_VARIANT_TYPE ("(as)"),
                            G_DBUS_CALL_FLAGS_NONE, -1, a->cancellable, on_portal_got, a);
}

/* Ask: no entry (the portal asks); Allow: "yes"; Don't Allow: "no" */
static void
portal_set (Access *a, guint policy)
{
    const char *const yes[] = { "yes", NULL }, *const no[] = { "no", NULL };

    if (!a->session)
        return;
    if (policy == 0)
        g_dbus_connection_call (a->session, PERM_STORE_NAME, PERM_STORE_PATH, PERM_STORE_INTERFACE,
                                "DeletePermission", g_variant_new ("(sss)", "devices", "camera", a->app), NULL,
                                G_DBUS_CALL_FLAGS_NONE, -1, NULL, NULL, NULL);
    else
        g_dbus_connection_call (a->session, PERM_STORE_NAME, PERM_STORE_PATH, PERM_STORE_INTERFACE,
                                "SetPermission",
                                g_variant_new ("(sbss^as)", "devices", TRUE, "camera", a->app,
                                               policy == 1 ? yes : no),
                                NULL, G_DBUS_CALL_FLAGS_NONE, -1, NULL, NULL, NULL);
}

static void
fetch (Access *a)
{
    g_cancellable_cancel (a->cancellable);
    g_clear_object (&a->cancellable);
    if (!a->app || !a->bus) {
        show_access (a, FALSE);
        return;
    }
    a->cancellable = g_cancellable_new ();
    /* What the last answer said is not this one's: counts the daemon leaves out are none */
    memset (a->allowed, 0, sizeof (a->allowed));
    memset (a->denied, 0, sizeof (a->denied));
    memset (a->last_allowed, 0, sizeof (a->last_allowed));
    memset (a->last_denied, 0, sizeof (a->last_denied));
    memset (a->listed, 0, sizeof (a->listed));
    a->connections = -1;
    g_dbus_connection_call (a->bus, AA_NAME, AA_PATH, AA_INTERFACE, "Get", g_variant_new ("(s)", a->app),
                            G_VARIANT_TYPE ("(a(suuuxx))"), G_DBUS_CALL_FLAGS_NONE, -1, a->cancellable,
                            on_got, a);
}

/* @user_data: a reference to the panel; the change is never cancelled, the page may be gone */
static void
on_set (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(CcPanel) panel = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;
    Access *a;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (reply)
        return;
    /* Refused: show again what holds */
    g_warning ("plinius-appaccess: cannot change the policy: %s", error->message);
    a = g_object_get_data (G_OBJECT (panel), "plinius-appaccess");
    if (a)
        fetch (a);
}

static void
on_selected (AdwComboRow *row, GParamSpec *pspec, Access *a)
{
    int res = GPOINTER_TO_INT (g_object_get_data (G_OBJECT (row), "resource"));
    guint policy = adw_combo_row_get_selected (row);

    if (a->updating || !a->app || policy > 2)
        return;
    if (res == RES_CAMERA)
        portal_set (a, policy);
    g_dbus_connection_call (a->bus, AA_NAME, AA_PATH, AA_INTERFACE, "SetPolicy",
                            g_variant_new ("(ssu)", a->app, res_names[res], policy), NULL,
                            G_DBUS_CALL_FLAGS_NONE, -1, NULL, on_set, g_object_ref (a->panel));
}

/* Changed (s app), AccessDenied (s app, …): the page shows that app, read it again */
static void
on_signal (GDBusConnection *bus, const char *sender, const char *path, const char *iface,
           const char *signal_name, GVariant *params, gpointer user_data)
{
    Access *a = user_data;
    const char *app = NULL;

    if (g_variant_n_children (params) < 1)
        return;
    g_variant_get_child (params, 0, "&s", &app);
    if (!a->android && a->app && g_str_equal (app, a->app) && gtk_widget_get_mapped (GTK_WIDGET (a->rows[0])))
        fetch (a);
}

/* The id systemd names the app's scope after */
static char *
app_id_of (GAppInfo *info)
{
    const char *id;

    if (G_IS_DESKTOP_APP_INFO (info)) {
        char *flatpak = g_desktop_app_info_get_string (G_DESKTOP_APP_INFO (info), "X-Flatpak");

        if (flatpak)
            return flatpak;
    }
    id = g_app_info_get_id (info);
    if (!id)
        return NULL;
    return g_str_has_suffix (id, ".desktop") ? g_strndup (id, strlen (id) - strlen (".desktop")) : g_strdup (id);
}

static Access *
access_new (CcPanel *panel, GtkWidget *group)
{
    static const char *const titles[RES_MAX] = { N_("Camera"), N_("Microphone"), N_("FIDO Key"), N_("Network"),
                                                 N_("SMS"), N_("Calls") };
    const char *choices[] = { P_("Ask"), P_("Allow"), P_("Don't Allow"), NULL };
    Access *a = g_new0 (Access, 1);
    GtkWidget *row;

    a->panel = panel;

    a->bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, NULL);
    a->session = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, NULL);
    a->group = group;
    a->title = g_strdup (adw_preferences_group_get_title (ADW_PREFERENCES_GROUP (group)));
    a->description = g_strdup (adw_preferences_group_get_description (ADW_PREFERENCES_GROUP (group)));
    /* The page's rows go below ours: out of the group and in again after them */
    a->others = g_ptr_array_new_with_free_func (g_object_unref);
    for (guint i = 0; (row = adw_preferences_group_get_row (ADW_PREFERENCES_GROUP (group), i)); i++)
        g_ptr_array_add (a->others, g_object_ref (row));
    for (guint i = 0; i < a->others->len; i++)
        adw_preferences_group_remove (ADW_PREFERENCES_GROUP (group), g_ptr_array_index (a->others, i));
    for (int i = 0; i < RES_MAX; i++) {
        g_autoptr(GtkStringList) model = gtk_string_list_new (choices);

        a->rows[i] = ADW_COMBO_ROW (adw_combo_row_new ());
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (a->rows[i]), P_(titles[i]));
        adw_combo_row_set_model (a->rows[i], G_LIST_MODEL (model));
        gtk_widget_set_visible (GTK_WIDGET (a->rows[i]), FALSE);
        g_object_set_data (G_OBJECT (a->rows[i]), "resource", GINT_TO_POINTER (i));
        g_signal_connect (a->rows[i], "notify::selected", G_CALLBACK (on_selected), a);
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (a->rows[i]));
    }
    for (guint i = 0; i < G_N_ELEMENTS (android_groups); i++) {
        a->android_switches[i] = adw_switch_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (a->android_switches[i]), P_(android_groups[i].title));
        gtk_widget_set_visible (a->android_switches[i], FALSE);
        g_object_set_data (G_OBJECT (a->android_switches[i]), "group", GUINT_TO_POINTER (i));
        g_signal_connect (a->android_switches[i], "notify::active", G_CALLBACK (on_android_switched), a);
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), a->android_switches[i]);
    }
    a->android_stopped = adw_action_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (a->android_stopped), P_("Android is not running"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (a->android_stopped),
                                 P_("The permissions show here while Android runs."));
    gtk_widget_set_visible (a->android_stopped, FALSE);
    a->android_start = gtk_button_new_with_label (P_("Start"));
    gtk_widget_set_valign (a->android_start, GTK_ALIGN_CENTER);
    gtk_widget_set_visible (a->android_start, g_file_test (ANDROID_STORES, G_FILE_TEST_IS_EXECUTABLE));
    g_signal_connect_swapped (a->android_start, "clicked", G_CALLBACK (on_android_start_clicked), a);
    adw_action_row_add_suffix (ADW_ACTION_ROW (a->android_stopped), a->android_start);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), a->android_stopped);
    for (guint i = 0; i < a->others->len; i++)
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), g_ptr_array_index (a->others, i));
    if (a->bus) {
        a->signal_ids[0] = g_dbus_connection_signal_subscribe (a->bus, AA_NAME, AA_INTERFACE, "Changed", AA_PATH,
                                                               NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_signal, a, NULL);
        a->signal_ids[1] = g_dbus_connection_signal_subscribe (a->bus, AA_NAME, AA_INTERFACE, "AccessDenied",
                                                               AA_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_signal,
                                                               a, NULL);
    }
    g_object_set_data_full (G_OBJECT (panel), "plinius-appaccess", a, (GDestroyNotify) access_free);
    return a;
}

/**
 * cc_plinius_appaccess_update_app_page:
 * @panel: the Apps panel
 * @info: the app the page is about
 * @group: the page's group of Required Permissions, its rows already set for the app; it becomes
 *   the group "Access", our rows on top
 * @gnome_camera: GNOME's camera switch of Flatpak apps, hidden while "Access" shows
 * @gnome_microphone: GNOME's microphone switch of Flatpak apps, hidden as well
 * @launch_button: the page's Open button: Remove of Android apps goes next to it
 *
 * Shows plinius-appaccessd's policies and counts for the app (the group as the page has it
 * without the daemon).
 */
void
cc_plinius_appaccess_update_app_page (CcPanel *panel, GAppInfo *info, GtkWidget *group, GtkWidget *gnome_camera,
                                      GtkWidget *gnome_microphone, GtkWidget *launch_button)
{
    Access *a = g_object_get_data (G_OBJECT (panel), "plinius-appaccess");

    if (!a)
        a = access_new (panel, group);
    add_android_remove (a, launch_button);
    a->gnome_camera = gnome_camera;
    a->gnome_microphone = gnome_microphone;
    g_free (a->app);
    a->app = app_id_of (info);
    g_set_object (&a->info, info);
    a->android = cc_plinius_appaccess_is_android_app (info);
    a->game = cc_plinius_appaccess_is_sandboxed_game (info);
    /* An answer about another app's permissions still on its way */
    g_cancellable_cancel (a->android_cancellable);
    show_access (a, FALSE);
    if (a->android) {
        /* An answer still on its way is another app's */
        g_cancellable_cancel (a->cancellable);
        show_android (a);
        return;
    }
    fetch (a);
}

/**
 * cc_plinius_appaccess_is_android_app:
 * @info: an app
 *
 * Returns: whether @info is one of Waydroid's launchers (an Android app, or Android itself)
 */
gboolean
cc_plinius_appaccess_is_android_app (GAppInfo *info)
{
    const char *categories = G_IS_DESKTOP_APP_INFO (info)
                                 ? g_desktop_app_info_get_categories (G_DESKTOP_APP_INFO (info)) : NULL;
    g_auto(GStrv) list = categories ? g_strsplit (categories, ";", -1) : NULL;

    return list && g_strv_contains ((const char *const *) list, ANDROID_CATEGORY);
}

/**
 * cc_plinius_appaccess_is_sandboxed_game:
 * @info: an app
 *
 * Returns: whether @info is a game of the DOS Installer that starts in its sandbox: a ScummVM
 * game's launcher (X-Plinius-ScummVM-Target) that runs plinius-game-sandbox, or a DOS game's
 * (X-Plinius-DOS-Game) that runs plinius-dos-installer --play, which starts DOSBox in it. Only
 * while the sandbox is installed: a launcher that starts ScummVM itself is no such game.
 */
gboolean
cc_plinius_appaccess_is_sandboxed_game (GAppInfo *info)
{
    g_autofree char *scummvm = NULL, *dos = NULL, *exe = NULL;

    if (!G_IS_DESKTOP_APP_INFO (info) || !g_file_test (GAME_SANDBOX, G_FILE_TEST_IS_EXECUTABLE))
        return FALSE;
    /* The program as Exec= names it, with or without its folder */
    exe = g_path_get_basename (g_app_info_get_executable (info));
    scummvm = g_desktop_app_info_get_string (G_DESKTOP_APP_INFO (info), SCUMMVM_GAME_KEY);
    dos = g_desktop_app_info_get_string (G_DESKTOP_APP_INFO (info), DOS_GAME_KEY);
    if (scummvm && *scummvm)
        return g_str_equal (exe, "plinius-game-sandbox");
    if (dos && *dos)
        return g_str_equal (exe, "plinius-dos-installer");
    return FALSE;
}

/**
 * cc_plinius_appaccess_is_sandboxed:
 * @info: an app
 *
 * Returns: whether @info runs in a sandbox of ours: an Android app (Android's) or a game of the
 * DOS Installer (its own); the Apps page then shows no "not sandboxed" banner
 */
gboolean
cc_plinius_appaccess_is_sandboxed (GAppInfo *info)
{
    return cc_plinius_appaccess_is_android_app (info) || cc_plinius_appaccess_is_sandboxed_game (info);
}

/**
 * cc_plinius_appaccess_mark_android_row:
 * @row: an app's row in the list of installed apps
 *
 * Puts Android's icon right after the app's name, as Usage shows Android apps: the first of the
 * row's suffixes, the name no longer taking the row's width.
 */
void
cc_plinius_appaccess_mark_android_row (AdwActionRow *row)
{
    GtkWidget *icon = gtk_image_new_from_icon_name (ANDROID_ICON);
    GtkWidget *header = gtk_list_box_row_get_child (GTK_LIST_BOX_ROW (row));
    GtkWidget *suffixes, *title = NULL;

    gtk_widget_set_tooltip_text (icon, P_("Android app"));
    gtk_accessible_update_property (GTK_ACCESSIBLE (icon), GTK_ACCESSIBLE_PROPERTY_LABEL, P_("Android app"), -1);
    gtk_widget_set_valign (icon, GTK_ALIGN_CENTER);
    adw_action_row_add_suffix (row, icon);
    suffixes = gtk_widget_get_parent (icon);
    if (GTK_IS_BOX (suffixes))
        gtk_box_reorder_child_after (GTK_BOX (suffixes), icon, NULL);
    /* The row's title box (libadwaita's header: prefixes, icon, title box, suffixes) */
    for (GtkWidget *c = header ? gtk_widget_get_first_child (header) : NULL; c && !title;
         c = gtk_widget_get_next_sibling (c))
        if (GTK_IS_BOX (c) && gtk_widget_has_css_class (c, "title"))
            title = c;
    if (title) {
        gtk_widget_set_hexpand (title, FALSE);
        gtk_widget_set_hexpand (icon, TRUE);
        gtk_widget_set_halign (icon, GTK_ALIGN_START);
    }
}
