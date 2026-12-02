/*
 * cc-plinius-datausage.c
 *
 * Plinius: "Data Usage" on the page of each SIM card in Mobile Network, below Mobile Data, Data
 * Roaming and MMS. The row tells how much mobile data the SIM used in this billing period; it
 * opens a page with the period, the one before, and the plan: the day the period starts, a data
 * warning and a data limit (plinius-datausage pauses mobile data at the limit; "Turn On Again"
 * brings it back for the rest of the period). Below the period, the apps and services that used
 * the most of it (plinius-datausage counts them per cgroup; Android and the hotspot as a whole).
 *
 * Everything comes from plinius-datausage over the system bus (org.plinius.DataUsage, GetUsage,
 * SetPlan, Resume), by the SIM's ICCID. Amounts are decimal (1 GB = 1000000000 bytes, as
 * g_format_size shows them). Nothing of this shows without the package or without an ICCID.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * The state is shared and counted (g_rc_box): the row holds it, the page while it is open, and
 * every call to the service until it is answered, so whichever goes first, nothing is left
 * pointing at what is gone. Row and page are followed with weak pointers.
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-datausage"

#include <gio/gdesktopappinfo.h>

#include "cc-list-row.h"
#include "cc-plinius-datausage.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define DAEMON "/usr/bin/plinius-datausage"
#define DU_NAME "org.plinius.DataUsage"
#define DU_PATH "/org/plinius/DataUsage"
#define DU_INTERFACE "org.plinius.DataUsage"

#define GB 1000000000.0
/* What a switch turned on starts with */
#define DEFAULT_WARNING (2 * GB)
#define DEFAULT_LIMIT (5 * GB)
/* Changes of the spin rows go out together, once the user stops for a moment */
#define SEND_DELAY_MS 600
#define REFRESH_S 10
/* Rows in the list of apps, the largest first */
#define MAX_APP_ROWS 15

typedef struct {
    char *iccid;
    GDBusConnection *bus;
    GCancellable *cancellable;
    CcListRow *row; /* on the SIM's page (weak, NULL once it is gone) */

    /* The page, while it is open (weak) */
    AdwPreferencesDialog *dialog;
    AdwActionRow *used_row, *previous_row, *paused_row;
    GtkLabel *used, *previous;
    GtkLevelBar *level;
    AdwPreferencesGroup *apps_group;
    GPtrArray *app_rows;
    AdwSpinRow *day_row, *warning_value, *limit_value;
    AdwSwitchRow *warning_row, *limit_row;
    guint send_id, refresh_id;
    gboolean syncing; /* rows are being set from the service, not by the user */
} DataUsage;

static void
data_usage_clear (gpointer data)
{
    DataUsage *self = data;

    g_clear_object (&self->cancellable);
    g_clear_object (&self->bus);
    g_clear_pointer (&self->app_rows, g_ptr_array_unref);
    g_free (self->iccid);
}

static DataUsage *
data_usage_ref (DataUsage *self)
{
    return g_rc_box_acquire (self);
}

static void
data_usage_unref (gpointer self)
{
    g_rc_box_release_full (self, data_usage_clear);
}

/* The SIM's page went away: no more calls, but an open page stays until it is closed */
static void
row_gone (gpointer data)
{
    DataUsage *self = data;

    g_cancellable_cancel (self->cancellable);
    data_usage_unref (self);
}

/* "Dec 1" in the user's language */
static char *
day_text (gint64 unix_time)
{
    g_autoptr(GDateTime) t = g_date_time_new_from_unix_local (unix_time);

    /* Translators: a day of the year, strftime format, e.g. "Dec 1" (German "1. Dez.") */
    return t ? g_date_time_format (t, P_("%b %-d")) : g_strdup ("");
}

/* "Dec 1 – Dec 31": a period, its last day the day before END */
static char *
period_text (gint64 start, gint64 end)
{
    g_autofree char *from = day_text (start), *to = day_text (end - 86400);

    /* Translators: a period from one day to another */
    return g_strdup_printf (P_("%s – %s"), from, to);
}

static guint64
lookup_u64 (GVariant *usage, const char *key)
{
    guint64 v = 0;

    g_variant_lookup (usage, key, "t", &v);
    return v;
}

static gint64
lookup_i64 (GVariant *usage, const char *key)
{
    gint64 v = 0;

    g_variant_lookup (usage, key, "x", &v);
    return v;
}

static gboolean
lookup_bool (GVariant *usage, const char *key)
{
    gboolean v = FALSE;

    g_variant_lookup (usage, key, "b", &v);
    return v;
}

/* The row on the SIM's page */
/* An app's key (as plinius-datausage names it) as a row: its name and icon */
static GtkWidget *
app_row_new (const char *key, guint64 bytes)
{
    g_autoptr(GDesktopAppInfo) info = NULL;
    g_autoptr(GIcon) icon = NULL;
    g_autofree char *title = NULL, *amount = g_format_size (bytes);
    GtkWidget *row = adw_action_row_new (), *label = gtk_label_new (amount), *image;
    const char *unit;

    if (g_str_has_prefix (key, "app/")) {
        g_autofree char *desktop = g_strconcat (key + 4, ".desktop", NULL);

        info = g_desktop_app_info_new (desktop);
        title = g_strdup (info ? g_app_info_get_name (G_APP_INFO (info)) : key + 4);
        if (info && g_app_info_get_icon (G_APP_INFO (info)))
            icon = g_object_ref (g_app_info_get_icon (G_APP_INFO (info)));
        else
            icon = g_themed_icon_new ("application-x-executable-symbolic");
    } else if (g_str_equal (key, "android")) {
        title = g_strdup (P_("Android Apps"));
        icon = g_themed_icon_new ("plinius-android-app-symbolic");
    } else if (g_str_equal (key, "tethering")) {
        title = g_strdup (P_("Hotspot and USB Tethering"));
        icon = g_themed_icon_new ("network-wireless-hotspot-symbolic");
    } else if (g_str_equal (key, "other") || g_str_equal (key, "kernel")) {
        title = g_strdup (P_("System and Other"));
        icon = g_themed_icon_new ("emblem-system-symbolic");
    } else {
        /* A service: its unit's name without the suffix */
        unit = strchr (key, '/') ? strchr (key, '/') + 1 : key;
        title = g_strndup (unit, strrchr (unit, '.') && strrchr (unit, '.') != unit ? strrchr (unit, '.') - unit
                                                                                       : strlen (unit));
        icon = g_themed_icon_new ("system-run-symbolic");
    }
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
    image = gtk_image_new_from_gicon (icon);
    gtk_image_set_icon_size (GTK_IMAGE (image), GTK_ICON_SIZE_LARGE);
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), image);
    gtk_widget_add_css_class (label, "numeric");
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), label);
    return row;
}

/* The apps of the period, the largest first; the group hides while there are none */
static void
show_apps (DataUsage *self, GVariant *usage)
{
    g_autoptr(GVariant) apps = g_variant_lookup_value (usage, "apps", G_VARIANT_TYPE ("a(stt)"));
    GVariantIter it;
    const char *key;
    guint64 rx, tx;

    for (guint i = 0; i < self->app_rows->len; i++)
        adw_preferences_group_remove (self->apps_group, self->app_rows->pdata[i]);
    g_ptr_array_set_size (self->app_rows, 0);
    if (apps) {
        g_variant_iter_init (&it, apps);
        while (self->app_rows->len < MAX_APP_ROWS && g_variant_iter_next (&it, "(&stt)", &key, &rx, &tx)) {
            GtkWidget *row;

            if (rx + tx == 0)
                continue;
            row = app_row_new (key, rx + tx);
            adw_preferences_group_add (self->apps_group, row);
            g_ptr_array_add (self->app_rows, row);
        }
    }
    gtk_widget_set_visible (GTK_WIDGET (self->apps_group), self->app_rows->len > 0);
}

static void
show_row (DataUsage *self, GVariant *usage)
{
    g_autofree char *amount = g_format_size (lookup_u64 (usage, "received") + lookup_u64 (usage, "sent"));
    g_autofree char *since = day_text (lookup_i64 (usage, "cycle-start"));
    g_autofree char *text = NULL;

    if (lookup_bool (usage, "paused"))
        text = g_strdup (P_("Paused, the data limit is reached"));
    else
        /* Translators: an amount of data and a day, e.g. "1.2 GB since Dec 1" */
        text = g_strdup_printf (P_("%s since %s"), amount, since);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->row), text);
}

/* The page, from the service's answer */
static void
show_page (DataUsage *self, GVariant *usage)
{
    guint64 used = lookup_u64 (usage, "received") + lookup_u64 (usage, "sent");
    guint64 warning = lookup_u64 (usage, "warning"), limit = lookup_u64 (usage, "limit");
    guint64 previous = lookup_u64 (usage, "previous-received") + lookup_u64 (usage, "previous-sent");
    gint64 start = lookup_i64 (usage, "cycle-start"), end = lookup_i64 (usage, "cycle-end");
    gint64 prev_start = lookup_i64 (usage, "previous-start");
    guint32 day = 1;
    g_autofree char *amount = g_format_size (used), *period = period_text (start, end);

    g_variant_lookup (usage, "cycle-day", "u", &day);
    gtk_label_set_text (self->used, amount);
    adw_action_row_set_subtitle (self->used_row, period);
    if (limit) {
        g_autofree char *of = g_format_size (limit);
        g_autofree char *text = NULL;

        gtk_level_bar_set_value (self->level, MIN ((double) used / (double) limit, 1.0));
        /* Translators: the data limit, e.g. "of 5.0 GB" */
        text = g_strdup_printf (P_("of %s"), of);
        gtk_widget_set_tooltip_text (GTK_WIDGET (self->level), text);
    }
    gtk_widget_set_visible (GTK_WIDGET (self->level), limit != 0);
    gtk_widget_set_visible (GTK_WIDGET (self->paused_row), lookup_bool (usage, "paused"));

    if (prev_start) {
        g_autofree char *prev_amount = g_format_size (previous), *prev_period = period_text (prev_start, start);

        gtk_label_set_text (self->previous, prev_amount);
        adw_action_row_set_subtitle (self->previous_row, prev_period);
    }
    gtk_widget_set_visible (GTK_WIDGET (self->previous_row), prev_start != 0);
    show_apps (self, usage);

    /* Not while the user is changing them */
    if (self->send_id)
        return;
    self->syncing = TRUE;
    adw_spin_row_set_value (self->day_row, day);
    adw_switch_row_set_active (self->warning_row, warning != 0);
    if (warning)
        adw_spin_row_set_value (self->warning_value, warning / GB);
    adw_switch_row_set_active (self->limit_row, limit != 0);
    if (limit)
        adw_spin_row_set_value (self->limit_value, limit / GB);
    gtk_widget_set_visible (GTK_WIDGET (self->warning_value), warning != 0);
    gtk_widget_set_visible (GTK_WIDGET (self->limit_value), limit != 0);
    self->syncing = FALSE;
}

static void
usage_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    g_autoptr(GVariant) usage = NULL;
    DataUsage *self = user_data;

    if (!reply) {
        g_dbus_error_strip_remote_error (error);
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_warning ("Cannot get the data usage: %s", error->message);
    } else {
        usage = g_variant_get_child_value (reply, 0);
        if (self->row)
            show_row (self, usage);
        if (self->dialog)
            show_page (self, usage);
    }
    data_usage_unref (self);
}

static void
refresh (DataUsage *self)
{
    g_dbus_connection_call (self->bus, DU_NAME, DU_PATH, DU_INTERFACE, "GetUsage", g_variant_new ("(s)", self->iccid),
                            G_VARIANT_TYPE ("(a{sv})"), G_DBUS_CALL_FLAGS_NONE, 5000, self->cancellable, usage_cb,
                            data_usage_ref (self));
}

static void
done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    DataUsage *self = user_data;

    if (!reply)
        g_dbus_error_strip_remote_error (error);
    if (!reply && !g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        g_warning ("plinius-datausage: %s", error->message);
    /* Also on failure: the rows show what is true */
    if (reply || !g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        refresh (self);
    data_usage_unref (self);
}

static gboolean
send_plan (gpointer user_data)
{
    DataUsage *self = user_data;
    guint64 warning = 0, limit = 0;

    self->send_id = 0;
    if (adw_switch_row_get_active (self->warning_row))
        warning = (guint64) (adw_spin_row_get_value (self->warning_value) * GB + 0.5);
    if (adw_switch_row_get_active (self->limit_row))
        limit = (guint64) (adw_spin_row_get_value (self->limit_value) * GB + 0.5);
    g_dbus_connection_call (self->bus, DU_NAME, DU_PATH, DU_INTERFACE, "SetPlan",
                            g_variant_new ("(sutt)", self->iccid, (guint32) adw_spin_row_get_value (self->day_row),
                                           warning, limit),
                            NULL, G_DBUS_CALL_FLAGS_NONE, 10000, self->cancellable, done_cb, data_usage_ref (self));
    return G_SOURCE_REMOVE;
}

static void
plan_changed (DataUsage *self)
{
    if (self->syncing)
        return;
    gtk_widget_set_visible (GTK_WIDGET (self->warning_value), adw_switch_row_get_active (self->warning_row));
    gtk_widget_set_visible (GTK_WIDGET (self->limit_value), adw_switch_row_get_active (self->limit_row));
    g_clear_handle_id (&self->send_id, g_source_remove);
    self->send_id = g_timeout_add (SEND_DELAY_MS, send_plan, self);
}

/* A switch turned on starts from a value that makes sense */
static void
warning_toggled (DataUsage *self)
{
    double limit = adw_spin_row_get_value (self->limit_value);

    if (!self->syncing && adw_switch_row_get_active (self->warning_row)) {
        self->syncing = TRUE;
        if (adw_switch_row_get_active (self->limit_row))
            adw_spin_row_set_value (self->warning_value, MAX (0.1, limit * 0.8));
        else
            adw_spin_row_set_value (self->warning_value, DEFAULT_WARNING / GB);
        self->syncing = FALSE;
    }
    plan_changed (self);
}

static void
limit_toggled (DataUsage *self)
{
    if (!self->syncing && adw_switch_row_get_active (self->limit_row)) {
        self->syncing = TRUE;
        adw_spin_row_set_value (self->limit_value, DEFAULT_LIMIT / GB);
        self->syncing = FALSE;
    }
    plan_changed (self);
}

static void
resume_clicked (DataUsage *self)
{
    g_dbus_connection_call (self->bus, DU_NAME, DU_PATH, DU_INTERFACE, "Resume", g_variant_new ("(s)", self->iccid),
                            NULL, G_DBUS_CALL_FLAGS_NONE, 30000, self->cancellable, done_cb, data_usage_ref (self));
}

static gboolean
refresh_timer (gpointer user_data)
{
    refresh (user_data);
    return G_SOURCE_CONTINUE;
}

static void
dialog_closed (DataUsage *self)
{
    /* What the user changed last goes out now */
    if (self->send_id) {
        g_clear_handle_id (&self->send_id, g_source_remove);
        send_plan (self);
    }
    /* Closed: no more updates, and the row opens a new page (this one may linger a moment) */
    g_clear_handle_id (&self->refresh_id, g_source_remove);
    g_object_remove_weak_pointer (G_OBJECT (self->dialog), (gpointer *) &self->dialog);
    self->dialog = NULL;
}

/* The page is gone (closed, or destroyed with the window): its timers end, its rows are gone */
static void
page_gone (gpointer data)
{
    DataUsage *self = data;

    g_clear_handle_id (&self->send_id, g_source_remove);
    g_clear_handle_id (&self->refresh_id, g_source_remove);
    data_usage_unref (self);
}

static GtkLabel *
value_label (AdwActionRow *row)
{
    GtkWidget *label = gtk_label_new (NULL);

    gtk_widget_add_css_class (label, "numeric");
    adw_action_row_add_suffix (row, label);
    return GTK_LABEL (label);
}

static AdwSpinRow *
amount_row (AdwPreferencesGroup *group, const char *title)
{
    AdwSpinRow *row = ADW_SPIN_ROW (adw_spin_row_new_with_range (0.1, 9999, 0.5));

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_("Gigabytes"));
    adw_spin_row_set_digits (row, 1);
    adw_preferences_group_add (group, GTK_WIDGET (row));
    return row;
}

static void
open_page (DataUsage *self)
{
    AdwPreferencesPage *page;
    AdwPreferencesGroup *group;
    GtkWidget *button;

    if (self->dialog)
        return;
    page = ADW_PREFERENCES_PAGE (adw_preferences_page_new ());
    self->dialog = ADW_PREFERENCES_DIALOG (adw_preferences_dialog_new ());
    g_object_add_weak_pointer (G_OBJECT (self->dialog), (gpointer *) &self->dialog);
    g_object_set_data_full (G_OBJECT (self->dialog), "plinius-datausage", data_usage_ref (self), page_gone);
    adw_dialog_set_title (ADW_DIALOG (self->dialog), P_("Data Usage"));

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (group, P_("This Billing Period"));
    self->used_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->used_row), P_("Used"));
    self->used = value_label (self->used_row);
    adw_preferences_group_add (group, GTK_WIDGET (self->used_row));
    self->level = GTK_LEVEL_BAR (gtk_level_bar_new_for_interval (0, 1));
    gtk_widget_set_margin_top (GTK_WIDGET (self->level), 12);
    gtk_widget_set_visible (GTK_WIDGET (self->level), FALSE);
    adw_preferences_group_add (group, GTK_WIDGET (self->level));
    self->paused_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->paused_row), P_("Mobile Data Paused"));
    adw_action_row_set_subtitle (self->paused_row, P_("The data limit is reached."));
    button = gtk_button_new_with_mnemonic (P_("_Turn On Again"));
    gtk_widget_set_valign (button, GTK_ALIGN_CENTER);
    g_signal_connect_swapped (button, "clicked", G_CALLBACK (resume_clicked), self);
    adw_action_row_add_suffix (self->paused_row, button);
    gtk_widget_set_visible (GTK_WIDGET (self->paused_row), FALSE);
    adw_preferences_group_add (group, GTK_WIDGET (self->paused_row));
    adw_preferences_page_add (page, group);

    self->apps_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->apps_group, P_("Apps"));
    adw_preferences_group_set_description (self->apps_group,
                                           P_("This billing period. Android apps and the hotspot count as a "
                                              "whole."));
    gtk_widget_set_visible (GTK_WIDGET (self->apps_group), FALSE);
    g_ptr_array_set_size (self->app_rows, 0);
    adw_preferences_page_add (page, self->apps_group);

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    self->previous_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->previous_row), P_("Previous Period"));
    self->previous = value_label (self->previous_row);
    gtk_widget_set_visible (GTK_WIDGET (self->previous_row), FALSE);
    adw_preferences_group_add (group, GTK_WIDGET (self->previous_row));
    adw_preferences_page_add (page, group);

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (group, P_("Plan"));
    adw_preferences_group_set_description (group, P_("The phone counts the data itself, the provider may count a "
                                                     "little differently. Set the limit somewhat below the one of "
                                                     "the contract."));
    self->day_row = ADW_SPIN_ROW (adw_spin_row_new_with_range (1, 31, 1));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->day_row), P_("Period Starts On Day"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->day_row),
                                 P_("Of each month; in shorter months on their last day"));
    adw_preferences_group_add (group, GTK_WIDGET (self->day_row));
    self->warning_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->warning_row), P_("Data Warning"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->warning_row), P_("A notification when reached"));
    adw_preferences_group_add (group, GTK_WIDGET (self->warning_row));
    self->warning_value = amount_row (group, P_("Warn At"));
    self->limit_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->limit_row), P_("Data Limit"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->limit_row), P_("Mobile data pauses when reached"));
    adw_preferences_group_add (group, GTK_WIDGET (self->limit_row));
    self->limit_value = amount_row (group, P_("Limit"));
    adw_preferences_page_add (page, group);
    adw_preferences_dialog_add (self->dialog, page);

    g_signal_connect_swapped (self->day_row, "notify::value", G_CALLBACK (plan_changed), self);
    g_signal_connect_swapped (self->warning_value, "notify::value", G_CALLBACK (plan_changed), self);
    g_signal_connect_swapped (self->limit_value, "notify::value", G_CALLBACK (plan_changed), self);
    g_signal_connect_swapped (self->warning_row, "notify::active", G_CALLBACK (warning_toggled), self);
    g_signal_connect_swapped (self->limit_row, "notify::active", G_CALLBACK (limit_toggled), self);
    g_signal_connect_swapped (self->dialog, "closed", G_CALLBACK (dialog_closed), self);

    self->syncing = TRUE;
    gtk_widget_set_visible (GTK_WIDGET (self->warning_value), FALSE);
    gtk_widget_set_visible (GTK_WIDGET (self->limit_value), FALSE);
    self->syncing = FALSE;
    refresh (self);
    self->refresh_id = g_timeout_add_seconds (REFRESH_S, refresh_timer, self);
    adw_dialog_present (ADW_DIALOG (self->dialog), GTK_WIDGET (self->row));
}

/**
 * cc_plinius_datausage_setup:
 * @list: the list of the SIM page with Mobile Data and Data Roaming
 * @iccid: the SIM card's ICCID
 *
 * Adds the row "Data Usage". Returns %FALSE without plinius-datausage or without an ICCID.
 */
gboolean
cc_plinius_datausage_setup (GtkListBox *list, const char *iccid)
{
    g_autoptr(GError) error = NULL;
    GDBusConnection *bus;
    DataUsage *self;
    GtkWidget *row;

    if (!iccid || !*iccid || !g_file_test (DAEMON, G_FILE_TEST_IS_EXECUTABLE))
        return FALSE;
    bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, &error);
    if (!bus) {
        g_warning ("No system bus: %s", error->message);
        return FALSE;
    }

    row = g_object_new (CC_TYPE_LIST_ROW, "show-arrow", TRUE, "use-underline", TRUE, NULL);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Data _Usage"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    gtk_list_box_append (list, row);

    self = g_rc_box_new0 (DataUsage);
    self->app_rows = g_ptr_array_new ();
    self->iccid = g_strdup (iccid);
    self->bus = bus;
    self->cancellable = g_cancellable_new ();
    self->row = CC_LIST_ROW (row);
    g_object_add_weak_pointer (G_OBJECT (row), (gpointer *) &self->row);
    g_object_set_data_full (G_OBJECT (row), "plinius-datausage", self, row_gone);
    g_signal_connect_swapped (row, "activated", G_CALLBACK (open_page), self);
    /* The subtitle anew whenever the SIM's page shows */
    g_signal_connect_swapped (row, "map", G_CALLBACK (refresh), self);
    refresh (self);
    return TRUE;
}
