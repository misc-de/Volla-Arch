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
 * - App stores (waydroid-plinius-stores, as the user, no PIN): a switch per store of the package's
 *   list (F-Droid, Aurora Store, ...), which puts it into the user's Android or takes it out (its
 *   apps stay); Android starts for that if it does not run. While Android is stopped the switches
 *   show what was seen last. IzzyOnDroid, a catalog for F-Droid, is offered once F-Droid is
 *   there: F-Droid asks the user itself before it adds it. After a set-up or a reset the stores
 *   marked as default come in as a last step ("waydroid-plinius-stores defaults").
 * - Google's services (waydroid-plinius-google, status without PIN, "pkexec ... set VARIANT" with
 *   an administrator's PIN): none, microG or Google, for the whole phone. Another choice asks
 *   first on a page of its own (what is downloaded, whose data goes, where Google's apps come
 *   from), then runs on the page of steps; Android is started afterwards ("waydroid-plinius-stores
 *   start"), and if it does not come up, Google's services are taken out again (set none). With
 *   Google, the Android ID Google asks for to register the phone (from waydroid-plinius-usage),
 *   with a button that copies it.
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
#define STORES "/usr/lib/waydroid-plinius/waydroid-plinius-stores"
#define GOOGLE "/usr/lib/waydroid-plinius/waydroid-plinius-google"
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
/* waydroid-plinius-manage, waydroid-plinius-stores */
#define EXIT_NOTHING 6
#define EXIT_UNREACHABLE 4
#define EXIT_NOT_STARTED 5
/* A job's run of waydroid-plinius-stores defaults: not yet, running, else its exit code */
#define STORES_NOT_RUN (-2)
#define STORES_RUNNING (-1)

typedef enum {
    JOB_SETUP,
    JOB_RESET,
    JOB_REMOVE,
    JOB_GOOGLE,
} JobKind;

/* A Google job's programs, one after the other: the switch, Android's start, and if Android does
 * not come up, Google's services out again */
typedef enum {
    GOOGLE_SWITCH,
    GOOGLE_START,
    GOOGLE_UNDO,
} GooglePhase;

/* The end of a Google job beyond the helper's exit codes */
#define GOOGLE_UNDONE 100
#define GOOGLE_NOT_UNDONE 101

/* Google's variants, in the order shown; the helper names them by id */
static const char *const google_ids[] = { "none", "microg", "google" };
#define N_GOOGLE G_N_ELEMENTS (google_ids)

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
    { "stores", N_("Installing the app stores") },
    { NULL, NULL },
};

static const Step reset_steps[] = {
    { "stop", N_("Stopping Android") },
    { "delete", N_("Deleting your Android data") },
    { "stores", N_("Installing the app stores") },
    { NULL, NULL },
};

static const Step remove_steps[] = {
    { "stop", N_("Stopping Android") },
    { "delete", N_("Removing Android") },
    { NULL, NULL },
};

/* What a store is good for, by the id of waydroid-plinius-stores' list (a store without one
 * shows none) */
static const struct {
    const char *id;
    const char *summary;
} store_summaries[] = {
    { "fdroid", N_("Free apps, built from their source code and checked by F-Droid") },
    { "aurora", N_("Apps from Google Play, without a Google account") },
    { "droidify", N_("F-Droid's apps in a different look") },
    { "obtainium", N_("Apps straight from the release pages of their developers") },
    { "accrescent", N_("A small store with a focus on privacy and security") },
};

typedef struct _Job Job;
typedef struct _StoreRow StoreRow;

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
    AdwPreferencesGroup *stores_group;
    GPtrArray *store_rows; /* StoreRow, in the order of the list */
    AdwActionRow *izzy_row;
    GtkWidget *izzy_button;
    GtkWidget *izzy_spinner;
    gboolean listing;    /* a list of the stores is on its way */
    gboolean relist;     /* and another one is wanted after it */
    gint running;        /* Android's session runs (1) or not (0) as last seen; -1 before the first look */
    AdwPreferencesGroup *google_group;
    AdwActionRow *google_rows[N_GOOGLE];
    GtkWidget *google_checks[N_GOOGLE];
    gulong google_handlers[N_GOOGLE];
    char *google_variant; /* in use: an id of google_ids */
    char *google_last;    /* the last variant whose data Android may hold, or NULL */
    char *google_names[N_GOOGLE];
    guint64 google_download[N_GOOGLE];
    AdwActionRow *gsf_row;
    GtkWidget *gsf_label;
    GtkWidget *gsf_copy;
    char *gsf_id;

    GDBusProxy *proxy;
    GCancellable *cancellable;
    guint poll_id;
    gboolean set_up;
    gboolean available; /* the channel has an image (before the set-up) */
};

G_DEFINE_TYPE (CcAndroidPanel, cc_android_panel, CC_TYPE_PANEL)

static void refresh (CcAndroidPanel *self);
static void list_stores (CcAndroidPanel *self);
static void google_query (CcAndroidPanel *self);
static void gsf_show (CcAndroidPanel *self);
static gboolean job_spawn (Job *job, const char *const *argv, GError **error);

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
    g_clear_pointer (&self->gsf_id, g_free);
    if (json_object_has_member (answer, "gsf_id") && JSON_NODE_HOLDS_VALUE (json_object_get_member (answer, "gsf_id")) &&
        json_node_get_value_type (json_object_get_member (answer, "gsf_id")) == G_TYPE_STRING)
        self->gsf_id = g_strdup (json_object_get_string_member (answer, "gsf_id"));
    gsf_show (self);
}

/* ----- App stores: waydroid-plinius-stores, as the user ----- */

struct _StoreRow {
    CcAndroidPanel *self;
    char *id;
    AdwActionRow *row;
    GtkWidget *toggle;  /* GtkSwitch */
    GtkWidget *spinner;
    gulong handler;
    gboolean busy;
};

static void
store_row_free (StoreRow *store)
{
    g_free (store->id);
    g_free (store);
}

static const char *
store_summary (const char *id)
{
    for (gsize i = 0; i < G_N_ELEMENTS (store_summaries); i++) {
        if (g_str_equal (store_summaries[i].id, id))
            return P_(store_summaries[i].summary);
    }
    return NULL;
}

/* The switch as Android has it, without it counting as a choice */
static void
store_show (StoreRow *store, gboolean installed)
{
    g_signal_handler_block (store->toggle, store->handler);
    gtk_switch_set_active (GTK_SWITCH (store->toggle), installed);
    gtk_switch_set_state (GTK_SWITCH (store->toggle), installed);
    g_signal_handler_unblock (store->toggle, store->handler);
}

static void
store_busy (StoreRow *store, gboolean busy)
{
    store->busy = busy;
    gtk_widget_set_visible (store->spinner, busy);
    gtk_widget_set_sensitive (store->toggle, !busy);
}

static gboolean any_store_busy (CcAndroidPanel *self);

typedef struct {
    StoreRow *store;
    gboolean install;
} StoreCall;

static void
store_done (GObject *source, GAsyncResult *result, gpointer data)
{
    StoreCall *call = data;
    StoreRow *store = call->store;
    gboolean install = call->install;
    g_autoptr(GError) error = NULL;
    gint code = 1;

    g_free (call);
    if (g_subprocess_wait_finish (G_SUBPROCESS (source), result, &error) && g_subprocess_get_if_exited (G_SUBPROCESS (source)))
        code = g_subprocess_get_exit_status (G_SUBPROCESS (source));
    g_object_unref (source);
    /* The panel went meanwhile */
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    store_busy (store, FALSE);
    if (code == 0 || code == EXIT_NOTHING) {
        store_show (store, install);
    } else {
        const char *text = code == EXIT_UNREACHABLE    ? P_("The store could not be downloaded")
                           : code == EXIT_NOT_STARTED ? P_("Android did not start")
                           : install                  ? P_("The store could not be installed")
                                                      : P_("The store could not be removed");

        store_show (store, !install);
        adw_toast_overlay_add_toast (store->self->toast_overlay, adw_toast_new (text));
    }
    /* What Android has now, F-Droid's catalog row with it */
    list_stores (store->self);
}

static gboolean
on_store_toggled (GtkSwitch *toggle, gboolean install, StoreRow *store)
{
    const char *argv[] = { STORES, install ? "install" : "remove", store->id, NULL };
    g_autoptr(GError) error = NULL;
    GSubprocess *process;
    StoreCall *call;

    /* One change at a time; the switch keeps its state until Android has the store or not */
    if (store->busy || job_busy || any_store_busy (store->self)) {
        store_show (store, gtk_switch_get_state (toggle));
        return TRUE;
    }
    process = g_subprocess_newv (argv, G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error);
    if (process == NULL) {
        g_warning ("Cannot run %s: %s", argv[0], error->message);
        store_show (store, !install);
        adw_toast_overlay_add_toast (store->self->toast_overlay,
                                     adw_toast_new (install ? P_("The store could not be installed")
                                                            : P_("The store could not be removed")));
        return TRUE;
    }
    store_busy (store, TRUE);
    call = g_new0 (StoreCall, 1);
    call->store = store;
    call->install = install;
    g_subprocess_wait_async (process, store->self->cancellable, store_done, call);
    return TRUE;
}

static gboolean
any_store_busy (CcAndroidPanel *self)
{
    for (guint i = 0; i < self->store_rows->len; i++) {
        if (((StoreRow *) g_ptr_array_index (self->store_rows, i))->busy)
            return TRUE;
    }
    return FALSE;
}

static StoreRow *
store_row (CcAndroidPanel *self, const char *id, const char *name)
{
    StoreRow *store;
    const char *summary = store_summary (id);

    for (guint i = 0; i < self->store_rows->len; i++) {
        store = g_ptr_array_index (self->store_rows, i);
        if (g_str_equal (store->id, id))
            return store;
    }
    store = g_new0 (StoreRow, 1);
    store->self = self;
    store->id = g_strdup (id);
    store->row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (store->row), name);
    if (summary)
        adw_action_row_set_subtitle (store->row, summary);
    store->spinner = adw_spinner_new ();
    gtk_widget_set_visible (store->spinner, FALSE);
    adw_action_row_add_suffix (store->row, store->spinner);
    store->toggle = gtk_switch_new ();
    gtk_widget_set_valign (store->toggle, GTK_ALIGN_CENTER);
    adw_action_row_add_suffix (store->row, store->toggle);
    adw_action_row_set_activatable_widget (store->row, store->toggle);
    store->handler = g_signal_connect (store->toggle, "state-set", G_CALLBACK (on_store_toggled), store);
    adw_preferences_group_add (self->stores_group, GTK_WIDGET (store->row));
    g_ptr_array_add (self->store_rows, store);
    return store;
}

static void
stores_done (CcAndroidPanel *self, JsonObject *answer, gint code)
{
    JsonNode *list = answer ? json_object_get_member (answer, "stores") : NULL;
    gboolean fdroid = FALSE;

    self->listing = FALSE;
    if (list && JSON_NODE_HOLDS_ARRAY (list) && code == 0) {
        JsonArray *stores = json_node_get_array (list);

        for (guint i = 0; i < json_array_get_length (stores); i++) {
            JsonNode *node = json_array_get_element (stores, i);
            JsonObject *entry;
            JsonNode *installed;
            const char *id, *name;
            StoreRow *store;

            if (!JSON_NODE_HOLDS_OBJECT (node))
                continue;
            entry = json_node_get_object (node);
            id = json_object_get_string_member_with_default (entry, "id", NULL);
            name = json_object_get_string_member_with_default (entry, "name", NULL);
            if (id == NULL || name == NULL)
                continue;
            store = store_row (self, id, name);
            installed = json_object_get_member (entry, "installed");
            /* Not known (never seen while Android ran): off, as on a new Android */
            if (!store->busy)
                store_show (store, installed && JSON_NODE_HOLDS_VALUE (installed) &&
                                       json_node_get_value_type (installed) == G_TYPE_BOOLEAN &&
                                       json_node_get_boolean (installed));
            if (g_str_equal (id, "fdroid") && gtk_switch_get_state (GTK_SWITCH (store->toggle)))
                fdroid = TRUE;
        }
    }
    if (self->store_rows->len > 0 && gtk_widget_get_parent (GTK_WIDGET (self->izzy_row)) == NULL)
        adw_preferences_group_add (self->stores_group, GTK_WIDGET (self->izzy_row));
    gtk_widget_set_visible (GTK_WIDGET (self->stores_group), self->set_up && self->store_rows->len > 0);
    gtk_widget_set_visible (GTK_WIDGET (self->izzy_row), fdroid);
    if (self->relist) {
        self->relist = FALSE;
        list_stores (self);
    }
}

static void
list_stores (CcAndroidPanel *self)
{
    const char *argv[] = { STORES, "list", "--json", NULL };

    if (!self->set_up)
        return;
    if (self->listing) {
        self->relist = TRUE;
        return;
    }
    self->listing = TRUE;
    run_json (self, argv, stores_done);
}

static void
izzy_done (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    CcAndroidPanel *self;
    gint code = 1;

    if (g_subprocess_wait_finish (G_SUBPROCESS (source), result, &error) && g_subprocess_get_if_exited (G_SUBPROCESS (source)))
        code = g_subprocess_get_exit_status (G_SUBPROCESS (source));
    g_object_unref (source);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self = CC_ANDROID_PANEL (data);
    gtk_widget_set_visible (self->izzy_spinner, FALSE);
    gtk_widget_set_sensitive (self->izzy_button, TRUE);
    if (code != 0)
        adw_toast_overlay_add_toast (self->toast_overlay,
                                     adw_toast_new (code == EXIT_NOT_STARTED ? P_("Android did not start")
                                                                            : P_("F-Droid could not be asked")));
}

static void
on_izzy_clicked (CcAndroidPanel *self)
{
    const char *argv[] = { STORES, "repo", "izzy", NULL };
    g_autoptr(GError) error = NULL;
    GSubprocess *process = g_subprocess_newv (argv, G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE,
                                              &error);

    if (process == NULL) {
        g_warning ("Cannot run %s: %s", argv[0], error->message);
        adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (P_("F-Droid could not be asked")));
        return;
    }
    gtk_widget_set_visible (self->izzy_spinner, TRUE);
    gtk_widget_set_sensitive (self->izzy_button, FALSE);
    g_subprocess_wait_async (process, self->cancellable, izzy_done, self);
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
    /* Started or stopped since the last look: the stores as Android has them, or as they were seen
     * last (the page's own refresh lists them for the first look) */
    if (self->set_up && state != NULL) {
        if (self->running >= 0 && running != self->running)
            list_stores (self);
        self->running = running;
    }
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
    gtk_widget_set_visible (GTK_WIDGET (self->stores_group), self->set_up && self->store_rows->len > 0);
    gtk_widget_set_visible (GTK_WIDGET (self->google_group), FALSE);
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
        list_stores (self);
        google_query (self);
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
    gint stores_code; /* STORES_NOT_RUN, STORES_RUNNING, or how the app stores went */
    Step *own_steps;  /* a Google job's steps, made for its switch */
    char *google_target;
    GooglePhase google_phase;
    gint google_code; /* the switch's exit code */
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
    g_free (job->own_steps);
    g_free (job->google_target);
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

/* The app stores' step after a set-up or reset that went well: a warning if they did not come */
static gboolean
stores_failed (Job *job)
{
    GtkWidget *icon;

    if (job->stores_code == 0 || job->stores_code == EXIT_NOTHING)
        return FALSE;
    icon = g_ptr_array_index (job->step_icons, job->step_icons->len - 1);
    gtk_image_set_from_icon_name (GTK_IMAGE (icon), "dialog-warning-symbolic");
    gtk_widget_remove_css_class (icon, "success");
    gtk_widget_add_css_class (icon, "warning");
    return TRUE;
}

static void
job_result (Job *job, gint code)
{
    switch (job->kind) {
    case JOB_SETUP:
        if (code == 0) {
            job_finish (job, TRUE, P_("Android Is Set Up"),
                        P_("Android apps start from the app grid. The app stores are there too, to install more apps."));
            if (stores_failed (job))
                gtk_label_set_text (GTK_LABEL (job->text),
                                    P_("Android apps start from the app grid. The app stores could not be installed; "
                                       "turn them on below App Stores."));
        } else if (code == EXIT_NOTHING)
            job_finish (job, FALSE, P_("Android Was Not Set Up"), P_("The update channel has no Android image."));
        else if (code == EXIT_UNREACHABLE)
            job_finish (job, FALSE, P_("Android Was Not Set Up"), P_("The update server cannot be reached. Nothing was changed."));
        else
            job_finish (job, FALSE, P_("Android Was Not Set Up"), P_("Something went wrong. See the details below."));
        break;
    case JOB_RESET:
        if (code == 0) {
            job_finish (job, TRUE, P_("Android Has Been Reset"),
                        P_("Android has started as new. The app stores are in the app grid again."));
            if (stores_failed (job))
                gtk_label_set_text (GTK_LABEL (job->text),
                                    P_("Android starts as new with the next Android app. The app stores could not be "
                                       "installed; turn them on below App Stores."));
        } else
            job_finish (job, FALSE, P_("Android Was Not Reset"), P_("Something went wrong. See the details below."));
        break;
    case JOB_GOOGLE:
        if (code == 0) {
            const char *target = job->google_target;

            job_finish (job, TRUE, P_("Google Services Changed"),
                        g_str_equal (target, "none")     ? P_("Android starts without Google's services from now on.")
                        : g_str_equal (target, "microg") ? P_("Android has started with microG.")
                                                         : P_("Android has started with Google's services. Register the phone "
                                                              "with Google below Google Services, so that the Play Store works."));
        } else if (code == GOOGLE_UNDONE) {
            job_finish (job, FALSE, P_("Google Services Not Changed"),
                        P_("Android did not start with them, so they were taken out again. See the details below."));
        } else if (code == GOOGLE_NOT_UNDONE) {
            job_finish (job, FALSE, P_("Android Did Not Start"),
                        P_("Android did not start with the new Google services, and they could not be taken out again. "
                           "See the details below."));
        } else if (code == EXIT_UNREACHABLE) {
            job_finish (job, FALSE, P_("Google Services Not Changed"), P_("The download could not be had. Nothing was changed."));
        } else {
            job_finish (job, FALSE, P_("Google Services Not Changed"), P_("Something went wrong. See the details below."));
        }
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

/* A Google job after one of its programs: TRUE if the next one runs; else code is the job's end */
static gboolean
google_next (Job *job, gint *code)
{
    g_autoptr(GError) error = NULL;

    switch (job->google_phase) {
    case GOOGLE_SWITCH:
        /* No PIN given: nothing happened */
        if (*code == EXIT_PKEXEC_DISMISSED || *code == EXIT_PKEXEC_NOT_AUTHORIZED)
            return FALSE;
        job->google_code = *code;
        if ((*code != 0 && *code != EXIT_NOTHING) || g_str_equal (job->google_target, "none")) {
            if (*code == EXIT_NOTHING)
                *code = 0;
            return FALSE;
        }
        {
            /* Whether Android comes up with them, as the user */
            const char *argv[] = { STORES, "start", NULL };

            job->google_phase = GOOGLE_START;
            job_enter (job, "start");
            if (job_spawn (job, argv, &error))
                return TRUE;
            job_add_line (job, error->message);
            g_clear_error (&error);
            *code = EXIT_NOT_STARTED;
        }
        G_GNUC_FALLTHROUGH;
    case GOOGLE_START:
        if (*code == 0)
            return FALSE;
        {
            /* Android does not come up: Google's services out again (the PIN is kept a moment) */
            const char *argv[] = { "pkexec", GOOGLE, "set", "none", NULL };

            job->google_phase = GOOGLE_UNDO;
            job_add_line (job, "Android did not start: Google's services are taken out again");
            if (job_spawn (job, argv, &error))
                return TRUE;
            job_add_line (job, error->message);
            *code = GOOGLE_NOT_UNDONE;
            return FALSE;
        }
    case GOOGLE_UNDO:
    default:
        *code = *code == 0 ? GOOGLE_UNDONE : GOOGLE_NOT_UNDONE;
        return FALSE;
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

    if (job->kind == JOB_GOOGLE && google_next (job, &code))
        return;
    if (job->stores_code == STORES_RUNNING) {
        /* The app stores were the last step: the job itself went well */
        job->stores_code = code;
        code = 0;
    } else if (code == 0 && (job->kind == JOB_SETUP || job->kind == JOB_RESET)) {
        /* Android is there as new: the default stores into it, as the user (no PIN) */
        const char *argv[] = { STORES, "defaults", NULL };
        g_autoptr(GError) spawn_error = NULL;

        job->stores_code = STORES_RUNNING;
        if (job_spawn (job, argv, &spawn_error))
            return;
        job_add_line (job, spawn_error->message);
        job->stores_code = 1;
    }
    job_busy = FALSE;
    if (panel)
        refresh (panel);

    /* No PIN given: back to where it was asked for, nothing happened */
    if (job->stores_code == STORES_NOT_RUN && (code == EXIT_PKEXEC_DISMISSED || code == EXIT_PKEXEC_NOT_AUTHORIZED)) {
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

/* Runs argv for the job: its output into the page, line by line */
static gboolean
job_spawn (Job *job, const char *const *argv, GError **error)
{
    g_clear_object (&job->stream);
    g_clear_object (&job->proc);
    job->proc = g_subprocess_newv (argv, G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_MERGE, error);
    if (job->proc == NULL)
        return FALSE;
    job->stream = g_data_input_stream_new (g_subprocess_get_stdout_pipe (job->proc));
    job_read_line (job);
    return TRUE;
}

static Job *
job_new_full (CcAndroidPanel *self, JobKind kind, const Step *steps, const char *title)
{
    Job *job = g_new0 (Job, 1);
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 12);
    GtkWidget *log_view, *log_scroll, *scroll, *clamp;

    g_weak_ref_init (&job->panel, self);
    job->kind = kind;
    job->current = -1;
    job->stores_code = STORES_NOT_RUN;
    job->steps = steps;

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

static Job *
job_new (CcAndroidPanel *self, JobKind kind)
{
    switch (kind) {
    case JOB_SETUP:
        return job_new_full (self, kind, setup_steps, P_("Setting Up Android"));
    case JOB_RESET:
        return job_new_full (self, kind, reset_steps, P_("Resetting Android"));
    case JOB_REMOVE:
    default:
        return job_new_full (self, kind, remove_steps, P_("Removing Android"));
    }
}

static void
job_start (CcAndroidPanel *self, JobKind kind, gboolean files)
{
    g_autoptr(GError) error = NULL;
    Job *job;
    const char *argv[] = { "pkexec", MANAGE, kind == JOB_SETUP ? "setup" : kind == JOB_RESET ? "reset" : "remove",
                           files ? "--files" : NULL, NULL };

    if (job_busy)
        return;
    job = job_new (self, kind);
    cc_panel_push_subpage (CC_PANEL (self), job->page);
    if (!job_spawn (job, argv, &error)) {
        job_add_line (job, error->message);
        job_result (job, 1);
        g_object_set_data_full (G_OBJECT (job->page), "plinius-job", job, (GDestroyNotify) job_free);
        return;
    }
    job_busy = TRUE;
    gtk_widget_set_sensitive (self->setup_button, FALSE);
    job->pulse_id = g_timeout_add (150, job_pulse, job);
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

/* ----- Google's services: waydroid-plinius-google ----- */

static gint
google_index (const char *id)
{
    for (guint i = 0; i < N_GOOGLE; i++) {
        if (g_strcmp0 (google_ids[i], id) == 0)
            return i;
    }
    return -1;
}

/* The choice as Android has it, without it counting as a new one */
static void
google_show_choice (CcAndroidPanel *self)
{
    gint current = MAX (google_index (self->google_variant), 0);

    for (guint i = 0; i < N_GOOGLE; i++) {
        g_signal_handler_block (self->google_checks[i], self->google_handlers[i]);
        gtk_check_button_set_active (GTK_CHECK_BUTTON (self->google_checks[i]), (gint) i == current);
        g_signal_handler_unblock (self->google_checks[i], self->google_handlers[i]);
    }
    gsf_show (self);
}

static void
google_done (CcAndroidPanel *self, JsonObject *answer, gint code)
{
    JsonNode *variants = answer ? json_object_get_member (answer, "variants") : NULL;
    const char *variant = answer ? json_object_get_string_member_with_default (answer, "variant", NULL) : NULL;
    JsonNode *last = answer ? json_object_get_member (answer, "last") : NULL;

    if (code != 0 || google_index (variant) < 0 || !variants || !JSON_NODE_HOLDS_ARRAY (variants)) {
        gtk_widget_set_visible (GTK_WIDGET (self->google_group), FALSE);
        return;
    }
    g_free (self->google_variant);
    self->google_variant = g_strdup (variant);
    g_clear_pointer (&self->google_last, g_free);
    if (last && JSON_NODE_HOLDS_VALUE (last) && json_node_get_value_type (last) == G_TYPE_STRING)
        self->google_last = g_strdup (json_node_get_string (last));
    for (guint i = 0; i < json_array_get_length (json_node_get_array (variants)); i++) {
        JsonNode *node = json_array_get_element (json_node_get_array (variants), i);
        JsonObject *v;
        gint index;

        if (!JSON_NODE_HOLDS_OBJECT (node))
            continue;
        v = json_node_get_object (node);
        index = google_index (json_object_get_string_member_with_default (v, "id", NULL));
        if (index <= 0)
            continue;
        g_free (self->google_names[index]);
        self->google_names[index] = g_strdup (json_object_get_string_member_with_default (v, "name", google_ids[index]));
        self->google_download[index] = json_object_get_int_member_with_default (v, "download", 0);
    }
    for (guint i = 1; i < N_GOOGLE; i++) {
        g_autofree char *size = g_format_size (self->google_download[i]);
        g_autofree char *subtitle = NULL;

        /* Translators: the size of the download, e.g. "113 MB" */
        if (i == 1)
            subtitle = g_strdup_printf (P_("A free replacement for Google's services: signing in, notifications and "
                                           "location, without Google's own apps. Download %s."), size);
        else
            subtitle = g_strdup_printf (P_("Google's own services and the Play Store, from MindTheGapps. Download %s. "
                                           "Apps that insist on a locked bootloader still refuse to run."), size);
        adw_action_row_set_subtitle (self->google_rows[i], subtitle);
    }
    google_show_choice (self);
    gtk_widget_set_visible (GTK_WIDGET (self->google_group), self->set_up);
}

static void
google_query (CcAndroidPanel *self)
{
    const char *argv[] = { GOOGLE, "status", "--json", NULL };

    run_json (self, argv, google_done);
}

/* The Android ID Google asks for, while Google's services are in use */
static void
gsf_show (CcAndroidPanel *self)
{
    gboolean google = g_strcmp0 (self->google_variant, "google") == 0;

    gtk_widget_set_visible (GTK_WIDGET (self->gsf_row), google);
    gtk_label_set_text (GTK_LABEL (self->gsf_label), self->gsf_id ? self->gsf_id : "");
    gtk_widget_set_visible (self->gsf_label, self->gsf_id != NULL);
    gtk_widget_set_visible (self->gsf_copy, self->gsf_id != NULL);
    adw_action_row_set_subtitle (self->gsf_row,
                                 self->gsf_id ? P_("Google lets the Play Store work on a phone it does not know only once "
                                                   "this ID is entered at google.com/android/uncertified.")
                                              : P_("The ID shows once Android has started with Google's services and "
                                                   "reached Google."));
}

static void
on_gsf_copy_clicked (CcAndroidPanel *self)
{
    if (self->gsf_id == NULL)
        return;
    gdk_clipboard_set_text (gtk_widget_get_clipboard (self->gsf_copy), self->gsf_id);
    adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (P_("Copied")));
}

static void
google_start (CcAndroidPanel *self, const char *target)
{
    gboolean none = g_str_equal (target, "none");
    gboolean clears = !none && self->google_last && !g_str_equal (self->google_last, target);
    const char *argv[] = { "pkexec", GOOGLE, "set", target, NULL };
    g_autoptr(GError) error = NULL;
    Step *steps;
    gsize n = 0;
    Job *job;

    if (job_busy)
        return;
    steps = g_new0 (Step, 6);
    if (!none)
        steps[n++] = (Step) { "download", N_("Downloading") };
    steps[n++] = (Step) { "stop", N_("Stopping Android") };
    steps[n++] = (Step) { "install", N_("Changing Android's system") };
    if (clears)
        steps[n++] = (Step) { "data", N_("Deleting the data of the old services") };
    if (!none)
        steps[n++] = (Step) { "start", N_("Starting Android") };
    job = job_new_full (self, JOB_GOOGLE, steps, P_("Changing Google Services"));
    job->own_steps = steps;
    job->google_target = g_strdup (target);
    job->google_phase = GOOGLE_SWITCH;
    cc_panel_push_subpage (CC_PANEL (self), job->page);
    if (!job_spawn (job, argv, &error)) {
        job_add_line (job, error->message);
        job_result (job, 1);
        g_object_set_data_full (G_OBJECT (job->page), "plinius-job", job, (GDestroyNotify) job_free);
        return;
    }
    job_busy = TRUE;
    job->pulse_id = g_timeout_add (150, job_pulse, job);
}

typedef struct {
    CcAndroidPanel *self;
    char *target;
} GoogleConfirm;

static void
google_confirm_free (GoogleConfirm *confirm)
{
    g_free (confirm->target);
    g_free (confirm);
}

static void
on_google_confirmed (AdwButtonRow *row, GoogleConfirm *confirm)
{
    google_start (confirm->self, confirm->target);
}

/* Another choice: what it does, on a page that asks first */
static void
google_ask (CcAndroidPanel *self, const char *target)
{
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *what = adw_preferences_group_new ();
    GtkWidget *go = adw_preferences_group_new ();
    GtkWidget *button = adw_button_row_new ();
    gint index = google_index (target);
    gboolean none = index == 0;
    g_autoptr(GString) text = g_string_new (NULL);
    GoogleConfirm *confirm = g_new0 (GoogleConfirm, 1);

    if (none) {
        g_string_append (text, P_("Google's services are taken out of Android, for every user of the phone. Apps that need "
                                  "them stay, but may stop working."));
    } else {
        const char *name = self->google_names[index] ? self->google_names[index] : google_ids[index];
        g_autofree char *size = g_format_size (self->google_download[index]);

        /* Translators: the name of the services (microG, Google) twice, and the size of the download */
        g_string_append_printf (text, P_("%s is downloaded (%s) and checked, Android stops and starts again with %s, for "
                                         "every user of the phone."),
                                name, size, name);
        if (self->google_last && !g_str_equal (self->google_last, target)) {
            g_string_append (text, "\n\n");
            g_string_append (text, P_("The data of Google's services in Android goes, with the Google accounts there. Your "
                                      "apps and their data stay."));
        }
        if (g_str_equal (target, "google")) {
            g_string_append (text, "\n\n");
            g_string_append (text, P_("Google's apps are not part of this phone's system: they come from MindTheGapps, and "
                                      "Google's terms apply to them."));
        }
    }
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (what), text->str);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (what));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (button), none ? P_("Take Google's Services Out") : P_("Switch"));
    gtk_widget_add_css_class (button, none ? "destructive-action" : "suggested-action");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (go), button);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (go));
    confirm->self = self;
    confirm->target = g_strdup (target);
    g_signal_connect_data (button, "activated", G_CALLBACK (on_google_confirmed), confirm,
                           (GClosureNotify) (void (*) (void)) google_confirm_free, 0);
    cc_panel_push_subpage (CC_PANEL (self), navigation_page (P_("Google Services"), "plinius-android-google", page));
}

static void
on_google_toggled (GtkCheckButton *check, CcAndroidPanel *self)
{
    gint index = -1;

    if (!gtk_check_button_get_active (check))
        return;
    for (guint i = 0; i < N_GOOGLE; i++) {
        if (self->google_checks[i] == GTK_WIDGET (check))
            index = i;
    }
    /* The choice stays as Android has it until the switch is done */
    google_show_choice (self);
    if (index < 0 || g_strcmp0 (google_ids[index], self->google_variant) == 0 || job_busy)
        return;
    google_ask (self, google_ids[index]);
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
    g_clear_pointer (&self->store_rows, g_ptr_array_unref);
    g_clear_object (&self->izzy_row);
    g_clear_pointer (&self->google_variant, g_free);
    g_clear_pointer (&self->google_last, g_free);
    g_clear_pointer (&self->gsf_id, g_free);
    for (guint i = 0; i < N_GOOGLE; i++)
        g_clear_pointer (&self->google_names[i], g_free);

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

    /* Set up: the app stores, a row each once waydroid-plinius-stores has listed them */
    self->store_rows = g_ptr_array_new_with_free_func ((GDestroyNotify) store_row_free);
    self->stores_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->stores_group, P_("App Stores"));
    adw_preferences_group_set_description (self->stores_group,
                                           P_("Stores install Android apps and keep them up to date. Turning one on or off "
                                              "starts Android if need be; the apps of a store stay when it is turned off."));
    gtk_widget_set_visible (GTK_WIDGET (self->stores_group), FALSE);
    self->izzy_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->izzy_row), "IzzyOnDroid");
    adw_action_row_set_subtitle (self->izzy_row,
                                 P_("More apps for F-Droid, straight from their developers. F-Droid asks before it adds them."));
    self->izzy_spinner = adw_spinner_new ();
    gtk_widget_set_visible (self->izzy_spinner, FALSE);
    adw_action_row_add_suffix (self->izzy_row, self->izzy_spinner);
    self->izzy_button = gtk_button_new_with_label (P_("Add…"));
    gtk_widget_set_valign (self->izzy_button, GTK_ALIGN_CENTER);
    g_signal_connect_swapped (self->izzy_button, "clicked", G_CALLBACK (on_izzy_clicked), self);
    adw_action_row_add_suffix (self->izzy_row, self->izzy_button);
    gtk_widget_set_visible (GTK_WIDGET (self->izzy_row), FALSE);
    /* Into the group below the stores, once they are there */
    g_object_ref_sink (self->izzy_row);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->stores_group);

    /* Set up: Google's services, one choice for the phone */
    self->google_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->google_group, P_("Google Services"));
    adw_preferences_group_set_description (self->google_group,
                                           P_("Some Android apps need Google's services, for notifications, maps or signing "
                                              "in. Android here comes without them: choose what it gets, for every user of "
                                              "the phone."));
    for (guint i = 0; i < N_GOOGLE; i++) {
        self->google_rows[i] = ADW_ACTION_ROW (adw_action_row_new ());
        self->google_checks[i] = gtk_check_button_new ();
        if (i > 0)
            gtk_check_button_set_group (GTK_CHECK_BUTTON (self->google_checks[i]), GTK_CHECK_BUTTON (self->google_checks[0]));
        gtk_widget_set_valign (self->google_checks[i], GTK_ALIGN_CENTER);
        adw_action_row_add_prefix (self->google_rows[i], self->google_checks[i]);
        adw_action_row_set_activatable_widget (self->google_rows[i], self->google_checks[i]);
        self->google_handlers[i] = g_signal_connect (self->google_checks[i], "toggled", G_CALLBACK (on_google_toggled), self);
        adw_preferences_group_add (self->google_group, GTK_WIDGET (self->google_rows[i]));
    }
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->google_rows[0]), P_("None"));
    adw_action_row_set_subtitle (self->google_rows[0],
                                 P_("No Google services. Apps that need them may lack notifications or refuse to start."));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->google_rows[1]), "microG");
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->google_rows[2]), "Google");
    self->gsf_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->gsf_row), P_("Device Registration"));
    self->gsf_label = gtk_label_new (NULL);
    gtk_label_set_selectable (GTK_LABEL (self->gsf_label), TRUE);
    gtk_widget_add_css_class (self->gsf_label, "monospace");
    adw_action_row_add_suffix (self->gsf_row, self->gsf_label);
    self->gsf_copy = gtk_button_new_from_icon_name ("edit-copy-symbolic");
    gtk_widget_set_valign (self->gsf_copy, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (self->gsf_copy, "flat");
    gtk_widget_set_tooltip_text (self->gsf_copy, P_("Copy"));
    g_signal_connect_swapped (self->gsf_copy, "clicked", G_CALLBACK (on_gsf_copy_clicked), self);
    adw_action_row_add_suffix (self->gsf_row, self->gsf_copy);
    gtk_widget_set_visible (GTK_WIDGET (self->gsf_row), FALSE);
    adw_preferences_group_add (self->google_group, GTK_WIDGET (self->gsf_row));
    gtk_widget_set_visible (GTK_WIDGET (self->google_group), FALSE);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->google_group);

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

    self->running = -1;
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
