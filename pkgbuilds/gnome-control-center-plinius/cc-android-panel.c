/*
 * cc-android-panel.c
 *
 * Plinius: "Android", a panel of its own in the Apps section below Apps: Android apps in the
 * Waydroid container of waydroid-plinius (docs/PLAN-ANDROID.md "GCC-Panel Android").
 *
 * - Not set up: what the update channel has (plinius-android-image available --json: version,
 *   security update, the size of the download and on the phone) and "Set Up Android".
 * - Set up: whether Android runs (Waydroid's container manager on the system bus,
 *   id.waydro.Container: GetSession, every few seconds while the page shows) with "Stop", which
 *   ends Android and its apps (Waydroid lets any user do that; it starts again with the next
 *   Android app); the image's versions (/var/lib/waydroid/plinius-android.json, written by
 *   plinius-android-image) and whether the channel has a newer one (plinius-android-image check
 *   --json), which the Updates page installs with the system; the storage Android takes
 *   ("pkexec waydroid-plinius-usage", no PIN: Android's files belong to its own user IDs); and
 *   "Reset Android" and "Remove Android", each on a page of its own that asks first, with the
 *   choice to delete ~/Android, Android's internal storage, too.
 * - Setting up, resetting and removing run "pkexec waydroid-plinius-manage setup|reset|remove
 *   [--files]" (an administrator's PIN) on a page that lists its steps: done, the current one,
 *   the ones to come. The helper prints "step NAME" as one begins and "bytes DONE TOTAL" while
 *   the image downloads; the bar shows the current step, rate and time left only while bytes
 *   come in and never at the end. Every other line of its output is kept for "Details".
 *
 * The panel is only listed with waydroid-plinius (its polkit actions), and comes and goes with
 * it without a restart of Settings. Our own strings use the gettext domain
 * plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-android-panel"

#include <adwaita.h>
#include <glib/gi18n.h>
#include <json-glib/json-glib.h>
#include <stdio.h>

#include "cc-android-panel.h"
#include "shell/cc-application.h"
#include "shell/cc-shell-model.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)
#define NP_(Singular, Plural, N) g_dngettext (PLINIUS_DOMAIN, Singular, Plural, N)
/* N_(): marked for translation (xgettext -k N_), looked up with P_() where shown */

/* waydroid-plinius */
#define POLICY_DIR "/usr/share/polkit-1/actions"
#define POLICY "/usr/share/polkit-1/actions/org.plinius.waydroid.policy"
#define ANDROID_IMAGE "/usr/lib/waydroid-plinius/plinius-android-image"
#define MANAGE "/usr/lib/waydroid-plinius/waydroid-plinius-manage"
#define USAGE "/usr/lib/waydroid-plinius/waydroid-plinius-usage"
/* Waydroid: set up once its configuration is there; the image's versions as installed */
#define WAYDROID_CFG "/var/lib/waydroid/waydroid.cfg"
#define ANDROID_STATE "/var/lib/waydroid/plinius-android.json"

#define CONTAINER_NAME "id.waydro.Container"
#define CONTAINER_PATH "/ContainerManager"
#define CONTAINER_INTERFACE "id.waydro.ContainerManager"

/* How often the page looks whether Android runs, while it shows */
#define POLL_SECONDS 3
/* Rate and time left only once a download has run that long */
#define RATE_AFTER_US (2 * G_USEC_PER_SEC)

/* pkexec: the PIN dialog was closed, or the user may not */
#define EXIT_PKEXEC_DISMISSED 126
#define EXIT_PKEXEC_NOT_AUTHORIZED 127
/* waydroid-plinius-manage */
#define EXIT_NOTHING 6
#define EXIT_UNREACHABLE 4

typedef enum {
    JOB_SETUP,
    JOB_RESET,
    JOB_REMOVE,
} JobKind;

/* A step of a job: the name the helper prints, the title shown */
typedef struct {
    const char *name;
    const char *title;
} Step;

static const Step setup_steps[] = {
    { "download", N_("Downloading Android") },
    { "unpack", N_("Unpacking and checking the image") },
    { "setup", N_("Setting up Android") },
    { "start", N_("Starting Android's service") },
    { NULL, NULL },
};

static const Step reset_steps[] = {
    { "stop", N_("Stopping Android") },
    { "delete", N_("Deleting your Android data") },
    { NULL, NULL },
};

static const Step remove_steps[] = {
    { "stop", N_("Stopping Android") },
    { "delete", N_("Removing Android") },
    { NULL, NULL },
};

typedef struct _Job Job;

struct _CcAndroidPanel {
    CcPanel parent_instance;

    AdwToastOverlay *toast_overlay;

    AdwActionRow *status_row;
    GtkWidget *stop_button;

    /* Not set up */
    AdwPreferencesGroup *setup_group;
    AdwActionRow *image_row;
    GtkWidget *setup_button;

    /* Set up */
    AdwPreferencesGroup *version_group;
    AdwActionRow *android_row;
    AdwActionRow *patch_row;
    AdwActionRow *build_row;
    AdwActionRow *unknown_row;
    AdwActionRow *update_row;
    GtkWidget *update_button;
    AdwPreferencesGroup *storage_group;
    GtkLabel *apps_size;
    GtkLabel *files_size;
    GtkLabel *system_size;
    AdwPreferencesGroup *manage_group;

    GDBusProxy *proxy;
    GCancellable *cancellable;
    guint poll_id;
    gboolean set_up;
    gboolean available; /* the channel has an image (before the set-up) */
};

G_DEFINE_TYPE (CcAndroidPanel, cc_android_panel, CC_TYPE_PANEL)

static void refresh (CcAndroidPanel *self);

/* One job at a time, across panels: the helper changes the whole phone's Android */
static gboolean job_busy;

/* ----- Small helpers ----- */

static GtkWidget *
value_label (void)
{
    GtkWidget *label = gtk_label_new ("…");

    gtk_widget_add_css_class (label, "dim-label");
    /* Short values (sizes, versions, a date): never cut, the row's subtitle wraps instead */
    return label;
}

static AdwActionRow *
info_row (AdwPreferencesGroup *group, const char *title, GtkLabel **value)
{
    AdwActionRow *row = ADW_ACTION_ROW (adw_action_row_new ());

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    if (value) {
        GtkWidget *label = value_label ();

        adw_action_row_add_suffix (row, label);
        *value = GTK_LABEL (label);
    }
    adw_preferences_group_add (group, GTK_WIDGET (row));
    return row;
}

static void
set_value (AdwActionRow *row, const char *text)
{
    GtkWidget *label = g_object_get_data (G_OBJECT (row), "plinius-value");

    gtk_label_set_text (GTK_LABEL (label), text);
}

static AdwActionRow *
value_row (AdwPreferencesGroup *group, const char *title)
{
    GtkLabel *label;
    AdwActionRow *row = info_row (group, title, &label);

    g_object_set_data (G_OBJECT (row), "plinius-value", label);
    return row;
}

static GtkWidget *
pill (const char *label, const char *style)
{
    GtkWidget *button = gtk_button_new_with_label (label);

    gtk_widget_set_halign (button, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (button, "pill");
    if (style)
        gtk_widget_add_css_class (button, style);
    return button;
}

static GtkWidget *
wrapped_label (const char *text, const char *style)
{
    GtkWidget *label = gtk_label_new (text);

    gtk_label_set_wrap (GTK_LABEL (label), TRUE);
    gtk_label_set_justify (GTK_LABEL (label), GTK_JUSTIFY_CENTER);
    if (style)
        gtk_widget_add_css_class (label, style);
    return label;
}

static AdwNavigationPage *
navigation_page (const char *title, const char *tag, GtkWidget *content)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    AdwNavigationPage *page;

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), content);
    page = adw_navigation_page_new (toolbar, title);
    adw_navigation_page_set_tag (page, tag);
    return page;
}

static AdwNavigationView *
navigation_of (GtkWidget *widget)
{
    return ADW_NAVIGATION_VIEW (gtk_widget_get_ancestor (widget, ADW_TYPE_NAVIGATION_VIEW));
}

static void
open_panel (const char *panel_id)
{
    g_action_group_activate_action (G_ACTION_GROUP (g_application_get_default ()), "launch-panel",
                                    g_variant_new ("(s@av)", panel_id, g_variant_new_array (G_VARIANT_TYPE_VARIANT, NULL, 0)));
}

/* "16 (LineageOS 23.2)" and the like from the image's description */
static char *
android_text (JsonObject *image)
{
    const char *android = json_object_get_string_member_with_default (image, "android", "");
    const char *lineage = json_object_get_string_member_with_default (image, "lineage", "");

    /* Translators: Android's version and the version of LineageOS it is built from */
    return g_strdup_printf (P_("%s (LineageOS %s)"), android, lineage);
}

/* The security update as a date of the locale ("2026-12-01" as Android names it) */
static char *
patch_text (JsonObject *image)
{
    const char *patch = json_object_get_string_member_with_default (image, "security_patch", "");
    g_autoptr(GDateTime) date = NULL;
    guint y, m, d;

    if (sscanf (patch, "%4u-%2u-%2u", &y, &m, &d) == 3)
        date = g_date_time_new_local (y, m, d, 0, 0, 0);
    /* The locale's date (%x), as everywhere on the phone */
    return date ? g_date_time_format (date, "%x") : g_strdup (patch);
}

/* ----- Programs whose JSON answers fill the page ----- */

typedef void (*JsonDone) (CcAndroidPanel *self, JsonObject *answer, gint code);

typedef struct {
    CcAndroidPanel *self; /* weak: the panel may go while the program runs */
    JsonDone done;
} JsonCall;

static void
json_call_done (GObject *source, GAsyncResult *result, gpointer data)
{
    JsonCall *call = data;
    g_autoptr(GError) error = NULL;
    g_autofree char *out = NULL;
    g_autoptr(JsonParser) parser = json_parser_new ();
    JsonNode *root;
    JsonObject *answer = NULL;
    gint code = -1;

    if (g_subprocess_communicate_utf8_finish (G_SUBPROCESS (source), result, &out, NULL, &error) &&
        g_subprocess_get_if_exited (G_SUBPROCESS (source)))
        code = g_subprocess_get_exit_status (G_SUBPROCESS (source));
    if (out && json_parser_load_from_data (parser, out, -1, NULL) && (root = json_parser_get_root (parser)) &&
        JSON_NODE_HOLDS_OBJECT (root))
        answer = json_node_get_object (root);
    if (call->self) {
        g_object_remove_weak_pointer (G_OBJECT (call->self), (gpointer *) &call->self);
        call->done (call->self, answer, code);
    }
    g_free (call);
}

static void
run_json (CcAndroidPanel *self, const char *const *argv, JsonDone done)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) process = g_subprocess_newv (argv, G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_SILENCE,
                                                        &error);
    JsonCall *call;

    if (process == NULL) {
        g_warning ("Cannot run %s: %s", argv[0], error->message);
        done (self, NULL, -1);
        return;
    }
    call = g_new0 (JsonCall, 1);
    call->self = self;
    call->done = done;
    g_object_add_weak_pointer (G_OBJECT (self), (gpointer *) &call->self);
    g_subprocess_communicate_utf8_async (process, NULL, NULL, json_call_done, call);
}

/* ----- Before the set-up: what the channel has ----- */

static void
available_done (CcAndroidPanel *self, JsonObject *answer, gint code)
{
    JsonObject *image = answer && json_object_has_member (answer, "available") &&
                                JSON_NODE_HOLDS_OBJECT (json_object_get_member (answer, "available"))
                            ? json_object_get_object_member (answer, "available")
                            : NULL;
    const char *result = answer ? json_object_get_string_member_with_default (answer, "result", "") : "";

    self->available = image != NULL;
    gtk_widget_set_sensitive (self->setup_button, self->available && !job_busy);
    if (image) {
        g_autofree char *title = android_text (image);
        g_autofree char *patch = patch_text (image);
        g_autofree char *download = g_format_size (json_object_get_int_member_with_default (image, "download", 0));
        g_autofree char *size = g_format_size (json_object_get_int_member_with_default (image, "size", 0));
        g_autofree char *subtitle = NULL;

        /* Translators: the security update's date; the size of the download; the size on the phone */
        subtitle = g_strdup_printf (P_("Security update from %s. Download %s, %s on the phone."), patch, download, size);
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->image_row), title);
        adw_action_row_set_subtitle (self->image_row, subtitle);
        return;
    }
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->image_row), P_("Android Image"));
    if (g_str_equal (result, "noandroid") || g_str_equal (result, "skip") || g_str_equal (result, "none"))
        adw_action_row_set_subtitle (self->image_row, P_("The update channel has no Android image yet"));
    else if (code == EXIT_UNREACHABLE)
        adw_action_row_set_subtitle (self->image_row, P_("The update server cannot be reached"));
    else
        adw_action_row_set_subtitle (self->image_row, P_("The Android image of the update channel cannot be checked"));
}

/* ----- Set up: versions, updates, storage ----- */

static void
show_versions (CcAndroidPanel *self, JsonObject *image)
{
    gtk_widget_set_visible (GTK_WIDGET (self->android_row), image != NULL);
    gtk_widget_set_visible (GTK_WIDGET (self->patch_row), image != NULL);
    gtk_widget_set_visible (GTK_WIDGET (self->build_row), image != NULL);
    gtk_widget_set_visible (GTK_WIDGET (self->unknown_row), image == NULL);
    if (image) {
        g_autofree char *android = android_text (image);
        g_autofree char *patch = patch_text (image);

        set_value (self->android_row, android);
        set_value (self->patch_row, patch);
        set_value (self->build_row, json_object_get_string_member_with_default (image, "version", ""));
    }
}

/* What plinius-android-image wrote when it put the image in place */
static void
read_versions (CcAndroidPanel *self)
{
    g_autoptr(JsonParser) parser = json_parser_new ();
    JsonNode *root;
    JsonObject *image = NULL;

    if (json_parser_load_from_file (parser, ANDROID_STATE, NULL) && (root = json_parser_get_root (parser)) &&
        JSON_NODE_HOLDS_OBJECT (root)) {
        JsonNode *installed = json_object_get_member (json_node_get_object (root), "installed");

        if (installed && JSON_NODE_HOLDS_OBJECT (installed))
            image = json_node_get_object (installed);
    }
    show_versions (self, image);
}

static void
check_done (CcAndroidPanel *self, JsonObject *answer, gint code)
{
    const char *result = answer ? json_object_get_string_member_with_default (answer, "result", "") : "";
    JsonNode *installed = answer ? json_object_get_member (answer, "installed") : NULL;
    JsonNode *available = answer ? json_object_get_member (answer, "available") : NULL;
    gboolean update = answer && json_object_get_boolean_member_with_default (answer, "update", FALSE);

    /* The channel knows the image Android has: its versions, also without the state file */
    if (installed && JSON_NODE_HOLDS_OBJECT (installed) && !update)
        show_versions (self, json_node_get_object (installed));

    gtk_widget_set_visible (self->update_button, FALSE);
    if (update && available && JSON_NODE_HOLDS_OBJECT (available)) {
        JsonObject *image = json_node_get_object (available);
        g_autofree char *android = android_text (image);
        g_autofree char *subtitle = NULL;

        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->update_row), P_("Update Available"));
        /* Translators: Android's versions ("16 (LineageOS 23.2)"), then the image's version */
        subtitle = g_strdup_printf (P_("Android %s, version %s. It is installed with the system updates."), android,
                                    json_object_get_string_member_with_default (image, "version", ""));
        adw_action_row_set_subtitle (self->update_row, subtitle);
        gtk_widget_set_visible (self->update_button, TRUE);
        return;
    }
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->update_row), P_("Updates"));
    if (g_str_equal (result, "ok") || g_str_equal (result, "stale"))
        adw_action_row_set_subtitle (self->update_row, P_("Android is up to date"));
    else if (g_str_equal (result, "noandroid") || g_str_equal (result, "skip") || g_str_equal (result, "none"))
        adw_action_row_set_subtitle (self->update_row, P_("The update channel has no Android image"));
    else if (code == EXIT_UNREACHABLE)
        adw_action_row_set_subtitle (self->update_row, P_("The update server cannot be reached"));
    else
        adw_action_row_set_subtitle (self->update_row, P_("The Android image of the update channel cannot be checked"));
}

static void
set_size (GtkLabel *label, JsonObject *answer, const char *member)
{
    g_autofree char *text = g_format_size (json_object_get_int_member_with_default (answer, member, 0));

    gtk_label_set_text (label, text);
}

static void
usage_done (CcAndroidPanel *self, JsonObject *answer, gint code)
{
    /* No sizes (the helper is missing or refused): no group of dots */
    gtk_widget_set_visible (GTK_WIDGET (self->storage_group), answer != NULL && code == 0);
    if (answer == NULL || code != 0)
        return;
    set_size (self->apps_size, answer, "apps");
    set_size (self->files_size, answer, "files");
    set_size (self->system_size, answer, "system");
}

/* ----- Whether Android runs ----- */

static void
show_state (CcAndroidPanel *self, const char *state)
{
    gboolean running = g_strcmp0 (state, "RUNNING") == 0 || g_strcmp0 (state, "FROZEN") == 0;

    if (!self->set_up)
        adw_action_row_set_subtitle (self->status_row, P_("Not set up"));
    else if (state == NULL)
        adw_action_row_set_subtitle (self->status_row, P_("Android's service is not running"));
    else if (g_str_equal (state, "RUNNING"))
        adw_action_row_set_subtitle (self->status_row, P_("Running"));
    else if (g_str_equal (state, "FROZEN"))
        adw_action_row_set_subtitle (self->status_row, P_("Paused while no Android app is in use"));
    else
        adw_action_row_set_subtitle (self->status_row, P_("Not running. It starts with the first Android app."));
    gtk_widget_set_visible (self->stop_button, self->set_up && running);
}

static void
session_done (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), result, &error);
    g_autoptr(GVariant) session = NULL;
    CcAndroidPanel *self;
    const char *state = NULL;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self = CC_ANDROID_PANEL (data);
    if (reply) {
        session = g_variant_get_child_value (reply, 0);
        /* No session: {} */
        if (!g_variant_lookup (session, "state", "&s", &state))
            state = "STOPPED";
        show_state (self, state);
        return;
    }
    /* "Waydroid is not initialized" and the like: it does not run */
    show_state (self, "STOPPED");
}

static void
query_session (CcAndroidPanel *self)
{
    g_autofree char *owner = self->proxy ? g_dbus_proxy_get_name_owner (self->proxy) : NULL;

    if (!self->set_up || owner == NULL) {
        show_state (self, NULL);
        return;
    }
    g_dbus_proxy_call (self->proxy, "GetSession", NULL, G_DBUS_CALL_FLAGS_NONE, 10000, self->cancellable, session_done,
                       self);
}

static void
stop_done (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), result, &error);
    CcAndroidPanel *self;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self = CC_ANDROID_PANEL (data);
    gtk_widget_set_sensitive (self->stop_button, TRUE);
    if (!reply) {
        g_dbus_error_strip_remote_error (error);
        g_warning ("Stopping Android failed: %s", error->message);
        adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (P_("Android could not be stopped")));
    }
    query_session (self);
}

static void
on_stop_clicked (CcAndroidPanel *self)
{
    if (!self->proxy)
        return;
    gtk_widget_set_sensitive (self->stop_button, FALSE);
    /* TRUE: the session ends too, as when the container stops by itself */
    g_dbus_proxy_call (self->proxy, "Stop", g_variant_new ("(b)", TRUE), G_DBUS_CALL_FLAGS_NONE, 60000,
                       self->cancellable, stop_done, self);
}

static gboolean
poll_cb (gpointer data)
{
    CcAndroidPanel *self = data;

    /* Set up or removed meanwhile (another user, a terminal): the whole page anew */
    if (g_file_test (WAYDROID_CFG, G_FILE_TEST_EXISTS) != self->set_up)
        refresh (self);
    else
        query_session (self);
    return G_SOURCE_CONTINUE;
}

static void
on_map (CcAndroidPanel *self)
{
    if (!self->poll_id)
        self->poll_id = g_timeout_add_seconds (POLL_SECONDS, poll_cb, self);
}

static void
on_unmap (CcAndroidPanel *self)
{
    g_clear_handle_id (&self->poll_id, g_source_remove);
}

/* The whole page for the state of the phone */
static void
refresh (CcAndroidPanel *self)
{
    self->set_up = g_file_test (WAYDROID_CFG, G_FILE_TEST_EXISTS);

    gtk_widget_set_visible (GTK_WIDGET (self->setup_group), !self->set_up);
    gtk_widget_set_visible (GTK_WIDGET (self->version_group), self->set_up);
    gtk_widget_set_visible (GTK_WIDGET (self->manage_group), self->set_up);
    gtk_widget_set_visible (GTK_WIDGET (self->storage_group), FALSE);
    query_session (self);

    if (!self->set_up) {
        const char *argv[] = { ANDROID_IMAGE, "available", "--json", NULL };

        self->available = FALSE;
        gtk_widget_set_sensitive (self->setup_button, FALSE);
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->image_row), P_("Android Image"));
        adw_action_row_set_subtitle (self->image_row, P_("Looking for the image in the update channel…"));
        run_json (self, argv, available_done);
    } else {
        const char *check[] = { ANDROID_IMAGE, "check", "--json", NULL };
        const char *usage[] = { "pkexec", USAGE, NULL };

        read_versions (self);
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->update_row), P_("Updates"));
        adw_action_row_set_subtitle (self->update_row, P_("Checking for a new version…"));
        gtk_widget_set_visible (self->update_button, FALSE);
        run_json (self, check, check_done);
        run_json (self, usage, usage_done);
    }
}

static void
proxy_ready_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    GDBusProxy *proxy = g_dbus_proxy_new_for_bus_finish (result, &error);
    CcAndroidPanel *self;

    if (!proxy) {
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_warning ("Cannot watch Waydroid's container manager: %s", error->message);
        return;
    }
    self = CC_ANDROID_PANEL (user_data);
    self->proxy = proxy;
    g_signal_connect_object (proxy, "notify::g-name-owner", G_CALLBACK (query_session), self, G_CONNECT_SWAPPED);
    query_session (self);
}

/* ----- Jobs: waydroid-plinius-manage through pkexec, on a page with its steps ----- */

struct _Job {
    GWeakRef panel;
    JobKind kind;
    const Step *steps;
    gint current; /* index of the step in progress, -1 before the first */
    AdwNavigationPage *page;
    GtkWidget *icon;
    GtkWidget *title;
    GtkWidget *text;
    GtkWidget *list;
    GPtrArray *step_icons; /* GtkImage per step */
    GPtrArray *step_rows;
    GtkWidget *bar;
    GtkWidget *detail;
    GtkWidget *buttons;
    GtkWidget *details;
    GtkTextBuffer *log;
    GSubprocess *proc;
    GDataInputStream *stream;
    /* The download: where the rate is measured from */
    gint64 bytes_since;
    guint64 bytes_start;
    guint pulse_id;
};

static void
job_free (Job *job)
{
    g_weak_ref_clear (&job->panel);
    g_clear_handle_id (&job->pulse_id, g_source_remove);
    g_clear_object (&job->page);
    g_clear_pointer (&job->step_icons, g_ptr_array_unref);
    g_clear_pointer (&job->step_rows, g_ptr_array_unref);
    g_clear_object (&job->proc);
    g_clear_object (&job->stream);
    g_free (job);
}

static gboolean
job_pulse (gpointer data)
{
    Job *job = data;

    gtk_progress_bar_pulse (GTK_PROGRESS_BAR (job->bar));
    return G_SOURCE_CONTINUE;
}

/* The list as far as the job got: done ✓, the current one marked, the ones to come dimmed */
static void
job_show_steps (Job *job)
{
    for (guint i = 0; i < job->step_icons->len; i++) {
        GtkWidget *icon = g_ptr_array_index (job->step_icons, i);
        GtkWidget *row = g_ptr_array_index (job->step_rows, i);
        gboolean done = (gint) i < job->current;
        gboolean now = (gint) i == job->current;

        gtk_image_set_from_icon_name (GTK_IMAGE (icon), done ? "object-select-symbolic"
                                                       : now ? "media-playback-start-symbolic"
                                                             : "content-loading-symbolic");
        gtk_widget_remove_css_class (icon, "success");
        gtk_widget_remove_css_class (icon, "accent");
        if (done)
            gtk_widget_add_css_class (icon, "success");
        else if (now)
            gtk_widget_add_css_class (icon, "accent");
        if (done || now)
            gtk_widget_remove_css_class (row, "dim-label");
        else
            gtk_widget_add_css_class (row, "dim-label");
    }
}

static void
job_enter (Job *job, const char *name)
{
    for (gint i = job->current + 1; job->steps[i].name; i++) {
        if (g_str_equal (job->steps[i].name, name)) {
            job->current = i;
            break;
        }
    }
    job_show_steps (job);
    /* A new step: no bytes counted yet, the bar pulses until some are */
    gtk_widget_set_visible (job->detail, FALSE);
    job->bytes_since = 0;
    if (!job->pulse_id)
        job->pulse_id = g_timeout_add (150, job_pulse, job);
}

/* "bytes DONE TOTAL": the bar, and below it the amount; rate and time left once it has run a
 * moment, and never once everything is there */
static void
job_bytes (Job *job, guint64 done, guint64 total)
{
    g_autofree char *have = g_format_size (done);
    g_autofree char *all = g_format_size (total);
    g_autofree char *amount = NULL;
    gint64 now = g_get_monotonic_time ();

    if (total == 0)
        return;
    g_clear_handle_id (&job->pulse_id, g_source_remove);
    gtk_progress_bar_set_fraction (GTK_PROGRESS_BAR (job->bar), MIN ((double) done / total, 1.0));
    if (job->bytes_since == 0) {
        job->bytes_since = now;
        job->bytes_start = done;
    }
    /* Translators: bytes downloaded of all, e.g. "350 MB of 1.2 GB" */
    amount = g_strdup_printf (P_("%s of %s"), have, all);
    if (done < total && now - job->bytes_since >= RATE_AFTER_US && done > job->bytes_start) {
        double rate = (done - job->bytes_start) / ((now - job->bytes_since) / (double) G_USEC_PER_SEC);
        guint left = (guint) ((total - done) / rate);
        g_autofree char *speed = g_format_size ((guint64) rate);
        g_autofree char *eta = NULL;
        g_autofree char *text = NULL;

        if (left < 60)
            eta = g_strdup (P_("less than a minute left"));
        else
            eta = g_strdup_printf (NP_("about %u minute left", "about %u minutes left", (left + 30) / 60),
                                   (left + 30) / 60);
        /* Translators: amount ("350 MB of 1.2 GB") · rate ("5 MB") per second · time left */
        text = g_strdup_printf (P_("%s · %s/s · %s"), amount, speed, eta);
        gtk_label_set_text (GTK_LABEL (job->detail), text);
    } else {
        gtk_label_set_text (GTK_LABEL (job->detail), amount);
    }
    gtk_widget_set_visible (job->detail, TRUE);
}

static void
job_add_line (Job *job, const char *line)
{
    GtkTextIter end;

    if (g_str_has_prefix (line, "step ")) {
        job_enter (job, line + strlen ("step "));
        return;
    }
    if (g_str_has_prefix (line, "bytes ")) {
        guint64 done = 0, total = 0;

        if (sscanf (line + strlen ("bytes "), "%" G_GUINT64_FORMAT " %" G_GUINT64_FORMAT, &done, &total) == 2)
            job_bytes (job, done, total);
        return;
    }
    gtk_text_buffer_get_end_iter (job->log, &end);
    gtk_text_buffer_insert (job->log, &end, line, -1);
    gtk_text_buffer_insert (job->log, &end, "\n", 1);
}

static void
job_done_clicked (Job *job)
{
    AdwNavigationView *nav = navigation_of (GTK_WIDGET (job->page));
    g_autoptr(CcAndroidPanel) panel = g_weak_ref_get (&job->panel);

    if (nav && panel)
        adw_navigation_view_pop_to_page (nav, ADW_NAVIGATION_PAGE (panel));
}

static void
job_finish (Job *job, gboolean ok, const char *title, const char *text)
{
    GtkWidget *done = pill (P_("Done"), ok ? "suggested-action" : NULL);

    g_clear_handle_id (&job->pulse_id, g_source_remove);
    adw_navigation_page_set_can_pop (job->page, TRUE);
    gtk_image_set_from_icon_name (GTK_IMAGE (job->icon), ok ? "object-select-symbolic" : "dialog-warning-symbolic");
    gtk_widget_remove_css_class (job->icon, "dim-label");
    gtk_widget_add_css_class (job->icon, ok ? "success" : "error");
    gtk_label_set_text (GTK_LABEL (job->title), title);
    gtk_label_set_text (GTK_LABEL (job->text), text);
    gtk_widget_set_visible (job->text, TRUE);
    if (ok) {
        job->current = job->step_icons->len;
        job_show_steps (job);
    }
    gtk_widget_set_visible (job->bar, FALSE);
    gtk_widget_set_visible (job->detail, FALSE);
    gtk_widget_set_visible (job->details, !ok);
    g_signal_connect_swapped (done, "clicked", G_CALLBACK (job_done_clicked), job);
    gtk_box_append (GTK_BOX (job->buttons), done);
}

static void
job_result (Job *job, gint code)
{
    switch (job->kind) {
    case JOB_SETUP:
        if (code == 0)
            job_finish (job, TRUE, P_("Android Is Set Up"),
                        P_("Android apps start from the app grid. Android itself starts with the first one, which takes a little longer."));
        else if (code == EXIT_NOTHING)
            job_finish (job, FALSE, P_("Android Was Not Set Up"), P_("The update channel has no Android image."));
        else if (code == EXIT_UNREACHABLE)
            job_finish (job, FALSE, P_("Android Was Not Set Up"), P_("The update server cannot be reached. Nothing was changed."));
        else
            job_finish (job, FALSE, P_("Android Was Not Set Up"), P_("Something went wrong. See the details below."));
        break;
    case JOB_RESET:
        if (code == 0)
            job_finish (job, TRUE, P_("Android Has Been Reset"), P_("Android starts as new with the next Android app."));
        else
            job_finish (job, FALSE, P_("Android Was Not Reset"), P_("Something went wrong. See the details below."));
        break;
    case JOB_REMOVE:
    default:
        if (code == 0)
            job_finish (job, TRUE, P_("Android Has Been Removed"), P_("Android can be set up again on this page."));
        else
            job_finish (job, FALSE, P_("Android Was Not Removed"), P_("Something went wrong. See the details below."));
        break;
    }
}

static void
job_exited (GObject *source, GAsyncResult *result, gpointer data)
{
    Job *job = data;
    g_autoptr(GError) error = NULL;
    g_autoptr(CcAndroidPanel) panel = g_weak_ref_get (&job->panel);
    AdwNavigationView *nav = navigation_of (GTK_WIDGET (job->page));
    gint code = 1;

    if (g_subprocess_wait_finish (G_SUBPROCESS (source), result, &error) && g_subprocess_get_if_exited (job->proc))
        code = g_subprocess_get_exit_status (job->proc);
    job_busy = FALSE;
    if (panel)
        refresh (panel);

    /* No PIN given: back to where it was asked for, nothing happened */
    if (code == EXIT_PKEXEC_DISMISSED || code == EXIT_PKEXEC_NOT_AUTHORIZED) {
        adw_navigation_page_set_can_pop (job->page, TRUE);
        if (nav && adw_navigation_view_get_visible_page (nav) == job->page)
            adw_navigation_view_pop (nav);
        job_free (job);
        return;
    }
    /* Back leads to the panel: the page that asked first is out of date now */
    if (nav && panel) {
        AdwNavigationPage *pages[] = { ADW_NAVIGATION_PAGE (panel), job->page };
        GListModel *stack = adw_navigation_view_get_navigation_stack (nav);
        gboolean found = FALSE;

        for (guint i = 0; i < g_list_model_get_n_items (stack) && !found; i++) {
            g_autoptr(GObject) page = g_list_model_get_item (stack, i);

            found = page == G_OBJECT (panel);
        }
        g_object_unref (stack);
        if (found && adw_navigation_view_get_visible_page (nav) == job->page)
            adw_navigation_view_replace (nav, pages, G_N_ELEMENTS (pages));
    }
    job_result (job, code);
    /* The page keeps the job for its button */
    g_object_set_data_full (G_OBJECT (job->page), "plinius-job", job, (GDestroyNotify) job_free);
}

static void job_read_line (Job *job);

static void
job_line_read (GObject *source, GAsyncResult *result, gpointer data)
{
    Job *job = data;
    g_autoptr(GError) error = NULL;
    g_autofree char *line = g_data_input_stream_read_line_finish_utf8 (job->stream, result, NULL, &error);

    if (line == NULL && error == NULL) {
        g_subprocess_wait_async (job->proc, NULL, job_exited, job);
        return;
    }
    /* Not valid UTF-8, but the line has been consumed anyway */
    job_add_line (job, line ? line : "\xef\xbf\xbd");
    job_read_line (job);
}

static void
job_read_line (Job *job)
{
    g_data_input_stream_read_line_async (job->stream, G_PRIORITY_DEFAULT, NULL, job_line_read, job);
}

static Job *
job_new (CcAndroidPanel *self, JobKind kind)
{
    Job *job = g_new0 (Job, 1);
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 12);
    GtkWidget *log_view, *log_scroll, *scroll, *clamp;
    const char *title;

    g_weak_ref_init (&job->panel, self);
    job->kind = kind;
    job->current = -1;
    switch (kind) {
    case JOB_SETUP:
        job->steps = setup_steps;
        title = P_("Setting Up Android");
        break;
    case JOB_RESET:
        job->steps = reset_steps;
        title = P_("Resetting Android");
        break;
    case JOB_REMOVE:
    default:
        job->steps = remove_steps;
        title = P_("Removing Android");
        break;
    }

    job->icon = gtk_image_new_from_icon_name ("plinius-android-symbolic");
    gtk_image_set_pixel_size (GTK_IMAGE (job->icon), 64);
    gtk_widget_set_margin_top (job->icon, 24);
    gtk_widget_add_css_class (job->icon, "dim-label");
    job->title = wrapped_label (title, "title-2");
    job->text = wrapped_label ("", NULL);
    gtk_widget_set_visible (job->text, FALSE);

    /* The steps, all of them from the start */
    job->list = gtk_list_box_new ();
    gtk_list_box_set_selection_mode (GTK_LIST_BOX (job->list), GTK_SELECTION_NONE);
    gtk_widget_add_css_class (job->list, "boxed-list");
    gtk_widget_set_margin_top (job->list, 12);
    job->step_icons = g_ptr_array_new ();
    job->step_rows = g_ptr_array_new ();
    for (gsize i = 0; job->steps[i].name; i++) {
        GtkWidget *row = adw_action_row_new ();
        GtkWidget *icon = gtk_image_new ();

        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_(job->steps[i].title));
        adw_action_row_add_prefix (ADW_ACTION_ROW (row), icon);
        gtk_list_box_append (GTK_LIST_BOX (job->list), row);
        g_ptr_array_add (job->step_icons, icon);
        g_ptr_array_add (job->step_rows, row);
    }
    job_show_steps (job);

    job->bar = gtk_progress_bar_new ();
    gtk_widget_set_margin_top (job->bar, 6);
    job->detail = wrapped_label ("", "dim-label");
    gtk_widget_add_css_class (job->detail, "caption");
    gtk_widget_set_visible (job->detail, FALSE);
    job->buttons = gtk_box_new (GTK_ORIENTATION_VERTICAL, 12);
    gtk_widget_set_margin_top (job->buttons, 12);

    /* Only someone tracking down an error needs the log */
    log_view = gtk_text_view_new ();
    gtk_text_view_set_editable (GTK_TEXT_VIEW (log_view), FALSE);
    gtk_text_view_set_cursor_visible (GTK_TEXT_VIEW (log_view), FALSE);
    gtk_text_view_set_monospace (GTK_TEXT_VIEW (log_view), TRUE);
    gtk_text_view_set_wrap_mode (GTK_TEXT_VIEW (log_view), GTK_WRAP_WORD_CHAR);
    job->log = gtk_text_view_get_buffer (GTK_TEXT_VIEW (log_view));
    log_scroll = gtk_scrolled_window_new ();
    gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (log_scroll), log_view);
    gtk_scrolled_window_set_min_content_height (GTK_SCROLLED_WINDOW (log_scroll), 240);
    gtk_widget_add_css_class (log_scroll, "card");
    job->details = gtk_expander_new (P_("Details"));
    gtk_expander_set_child (GTK_EXPANDER (job->details), log_scroll);
    gtk_widget_set_visible (job->details, FALSE);

    gtk_box_append (GTK_BOX (box), job->icon);
    gtk_box_append (GTK_BOX (box), job->title);
    gtk_box_append (GTK_BOX (box), job->text);
    gtk_box_append (GTK_BOX (box), job->list);
    gtk_box_append (GTK_BOX (box), job->bar);
    gtk_box_append (GTK_BOX (box), job->detail);
    gtk_box_append (GTK_BOX (box), job->buttons);
    gtk_box_append (GTK_BOX (box), job->details);
    gtk_widget_set_margin_start (box, 12);
    gtk_widget_set_margin_end (box, 12);
    gtk_widget_set_margin_bottom (box, 24);
    clamp = adw_clamp_new ();
    adw_clamp_set_child (ADW_CLAMP (clamp), box);
    scroll = gtk_scrolled_window_new ();
    gtk_scrolled_window_set_policy (GTK_SCROLLED_WINDOW (scroll), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scroll), clamp);
    job->page = g_object_ref_sink (navigation_page (title, "plinius-android-job", scroll));
    /* It cannot be left until the job is done */
    adw_navigation_page_set_can_pop (job->page, FALSE);
    return job;
}

static void
job_start (CcAndroidPanel *self, JobKind kind, gboolean files)
{
    g_autoptr(GError) error = NULL;
    GInputStream *out;
    Job *job;
    const char *argv[] = { "pkexec", MANAGE, kind == JOB_SETUP ? "setup" : kind == JOB_RESET ? "reset" : "remove",
                           files ? "--files" : NULL, NULL };

    if (job_busy)
        return;
    job = job_new (self, kind);
    cc_panel_push_subpage (CC_PANEL (self), job->page);
    job->proc = g_subprocess_newv (argv, G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_MERGE, &error);
    if (job->proc == NULL) {
        job_add_line (job, error->message);
        job_result (job, 1);
        g_object_set_data_full (G_OBJECT (job->page), "plinius-job", job, (GDestroyNotify) job_free);
        return;
    }
    job_busy = TRUE;
    gtk_widget_set_sensitive (self->setup_button, FALSE);
    job->pulse_id = g_timeout_add (150, job_pulse, job);
    out = g_subprocess_get_stdout_pipe (job->proc);
    job->stream = g_data_input_stream_new (out);
    job_read_line (job);
}

static void
on_setup_clicked (CcAndroidPanel *self)
{
    job_start (self, JOB_SETUP, FALSE);
}

/* ----- Reset and remove: a page that asks first ----- */

typedef struct {
    CcAndroidPanel *self;
    JobKind kind;
    AdwSwitchRow *files_row;
} Confirm;

static void
on_confirmed (AdwButtonRow *row, Confirm *confirm)
{
    job_start (confirm->self, confirm->kind, adw_switch_row_get_active (confirm->files_row));
}

static void
ask_first (CcAndroidPanel *self, JobKind kind)
{
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *what = adw_preferences_group_new ();
    GtkWidget *go = adw_preferences_group_new ();
    GtkWidget *files = adw_switch_row_new ();
    GtkWidget *button = adw_button_row_new ();
    Confirm *confirm = g_new0 (Confirm, 1);
    gboolean reset = kind == JOB_RESET;
    const char *title = reset ? P_("Reset Android") : P_("Remove Android");
    AdwNavigationPage *subpage;

    adw_preferences_group_set_description (
        ADW_PREFERENCES_GROUP (what),
        reset ? P_("Your Android apps, their data, your accounts in Android and Android's settings are deleted. "
                   "Android starts as new, as on its first start.")
              : P_("Android's image and its set-up are removed from the phone, and with them your Android apps, "
                   "their data, your accounts in Android and Android's settings. Android can be set up again here."));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (files), P_("Also Delete Android's Files"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (files),
                                 P_("The Android folder in your home: photos, downloads and other files of Android's apps"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (what), files);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (what));

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (button), title);
    gtk_widget_add_css_class (button, "destructive-action");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (go), button);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (go));

    confirm->self = self;
    confirm->kind = kind;
    confirm->files_row = ADW_SWITCH_ROW (files);
    g_signal_connect_data (button, "activated", G_CALLBACK (on_confirmed), confirm, (GClosureNotify) (void (*) (void)) g_free,
                           0);

    subpage = navigation_page (title, reset ? "plinius-android-reset" : "plinius-android-remove", page);
    cc_panel_push_subpage (CC_PANEL (self), subpage);
}

static void
on_reset_activated (CcAndroidPanel *self)
{
    ask_first (self, JOB_RESET);
}

static void
on_remove_activated (CcAndroidPanel *self)
{
    ask_first (self, JOB_REMOVE);
}

static void
on_updates_clicked (void)
{
    open_panel ("updates");
}

/* ----- The panel ----- */

static void
cc_android_panel_dispose (GObject *object)
{
    CcAndroidPanel *self = CC_ANDROID_PANEL (object);

    g_clear_handle_id (&self->poll_id, g_source_remove);
    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->proxy);

    G_OBJECT_CLASS (cc_android_panel_parent_class)->dispose (object);
}

static void
cc_android_panel_class_init (CcAndroidPanelClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = cc_android_panel_dispose;
}

static void
cc_android_panel_init (CcAndroidPanel *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *status_group = adw_preferences_group_new ();
    GtkWidget *button_group, *reset_row, *remove_row;

    adw_navigation_page_set_title (ADW_NAVIGATION_PAGE (self), "Android");
    self->toast_overlay = ADW_TOAST_OVERLAY (adw_toast_overlay_new ());
    adw_toast_overlay_set_child (self->toast_overlay, page);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), GTK_WIDGET (self->toast_overlay));
    adw_navigation_page_set_child (ADW_NAVIGATION_PAGE (self), toolbar);

    /* Android, and whether it runs */
    adw_preferences_group_set_description (
        ADW_PREFERENCES_GROUP (status_group),
        P_("Android apps run next to Linux in a container of their own, each in a window of its own. Android does not see "
           "Linux's files and gets the phone's hardware only through Linux."));
    self->status_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->status_row), "Android");
    adw_action_row_add_prefix (self->status_row, gtk_image_new_from_icon_name ("plinius-android-symbolic"));
    self->stop_button = gtk_button_new_with_label (P_("Stop"));
    gtk_widget_set_valign (self->stop_button, GTK_ALIGN_CENTER);
    gtk_widget_set_tooltip_text (self->stop_button, P_("Ends Android and its apps until the next Android app starts"));
    gtk_widget_set_visible (self->stop_button, FALSE);
    g_signal_connect_swapped (self->stop_button, "clicked", G_CALLBACK (on_stop_clicked), self);
    adw_action_row_add_suffix (self->status_row, self->stop_button);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (status_group), GTK_WIDGET (self->status_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (status_group));

    /* Not set up: the image of the channel, and the button */
    self->setup_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->setup_group, P_("Set Up"));
    adw_preferences_group_set_description (self->setup_group,
                                           P_("The image comes from the update channel, signed like the system's packages, "
                                              "and is updated with the system."));
    self->image_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->image_row), P_("Android Image"));
    adw_preferences_group_add (self->setup_group, GTK_WIDGET (self->image_row));
    self->setup_button = pill (P_("Set Up Android"), "suggested-action");
    gtk_widget_set_margin_top (self->setup_button, 24);
    gtk_widget_set_sensitive (self->setup_button, FALSE);
    g_signal_connect_swapped (self->setup_button, "clicked", G_CALLBACK (on_setup_clicked), self);
    adw_preferences_group_add (self->setup_group, self->setup_button);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->setup_group);

    /* Set up: versions and updates */
    self->version_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->version_group, P_("Version"));
    self->android_row = value_row (self->version_group, "Android");
    self->patch_row = value_row (self->version_group, P_("Security Update"));
    self->build_row = value_row (self->version_group, P_("Image"));
    self->unknown_row = info_row (self->version_group, P_("Image"), NULL);
    adw_action_row_set_subtitle (self->unknown_row,
                                 P_("Not known yet. It shows once Android has an image from the update channel."));
    self->update_row = info_row (self->version_group, P_("Updates"), NULL);
    self->update_button = gtk_button_new_with_label (P_("Updates"));
    gtk_widget_set_valign (self->update_button, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (self->update_button, "suggested-action");
    gtk_widget_set_visible (self->update_button, FALSE);
    g_signal_connect (self->update_button, "clicked", G_CALLBACK (on_updates_clicked), NULL);
    adw_action_row_add_suffix (self->update_row, self->update_button);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->version_group);

    /* Set up: storage */
    self->storage_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->storage_group, P_("Storage"));
    adw_action_row_set_subtitle (info_row (self->storage_group, P_("Apps and Data"), &self->apps_size),
                                 P_("Your Android apps, their data and Android's settings"));
    adw_action_row_set_subtitle (info_row (self->storage_group, P_("Files"), &self->files_size),
                                 P_("The Android folder in your home: photos, downloads and other files of Android's apps"));
    adw_action_row_set_subtitle (info_row (self->storage_group, P_("System"), &self->system_size),
                                 P_("Android's image, for every user of the phone"));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->storage_group);

    /* Set up: reset and remove, each asks first */
    self->manage_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    button_group = GTK_WIDGET (self->manage_group);
    reset_row = adw_button_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (reset_row), P_("Reset Android…"));
    g_signal_connect_swapped (reset_row, "activated", G_CALLBACK (on_reset_activated), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (button_group), reset_row);
    remove_row = adw_button_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (remove_row), P_("Remove Android…"));
    gtk_widget_add_css_class (remove_row, "destructive-action");
    g_signal_connect_swapped (remove_row, "activated", G_CALLBACK (on_remove_activated), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (button_group), remove_row);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->manage_group);

    g_signal_connect (self, "map", G_CALLBACK (on_map), NULL);
    g_signal_connect (self, "unmap", G_CALLBACK (on_unmap), NULL);

    self->cancellable = g_cancellable_new ();
    refresh (self);
    g_dbus_proxy_new_for_bus (G_BUS_TYPE_SYSTEM,
                              G_DBUS_PROXY_FLAGS_DO_NOT_LOAD_PROPERTIES | G_DBUS_PROXY_FLAGS_DO_NOT_CONNECT_SIGNALS |
                                  G_DBUS_PROXY_FLAGS_DO_NOT_AUTO_START,
                              NULL, CONTAINER_NAME, CONTAINER_PATH, CONTAINER_INTERFACE, self->cancellable, proxy_ready_cb,
                              self);
}

/* Listed only with waydroid-plinius; it comes and goes with the package, without a restart */
static GFileMonitor *policy_monitor;

static void
update_visibility (void)
{
    CcApplication *application = CC_APPLICATION (g_application_get_default ());

    cc_shell_model_set_panel_visibility (cc_application_get_model (application), "android",
                                         g_file_test (POLICY, G_FILE_TEST_EXISTS) ? CC_PANEL_VISIBLE : CC_PANEL_HIDDEN);
}

static void
policy_changed_cb (GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event)
{
    update_visibility ();
}

void
cc_android_panel_static_init_func (void)
{
    if (policy_monitor == NULL) {
        g_autoptr(GFile) dir = g_file_new_for_path (POLICY_DIR);

        policy_monitor = g_file_monitor_directory (dir, G_FILE_MONITOR_NONE, NULL, NULL);
        if (policy_monitor)
            g_signal_connect (policy_monitor, "changed", G_CALLBACK (policy_changed_cb), NULL);
    }
    update_visibility ();
}
