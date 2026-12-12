/*
 * cc-plinius-auracast.c
 *
 * Plinius: "Share Audio" on the Bluetooth panel, a row at its top (below Contacts) that opens a
 * page to share the phone's sound as an Auracast broadcast: LE Audio earbuds, hearing aids and
 * speakers nearby listen to what the phone plays, without pairing.
 *
 * plinius-auracast's daemon does it (org.plinius.Auracast on the session bus, started on demand):
 * Start, Stop, NewCode and the properties Active and Code. The switch starts and stops it, the
 * password row shows the broadcast's password (new at each start) with a button for a new one,
 * and the options are the keys of org.plinius.auracast: "Without Password" (public) and the
 * quality (standard: 24 kHz mono, which every receiver plays; high: 48 kHz stereo). The daemon
 * applies a changed option to a running broadcast at once. The page has the tag
 * "plinius-share-audio", so the quick setting's long press opens it.
 *
 * Nothing of this shows without plinius-auracast. Our own strings use the gettext domain
 * plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-auracast"

#include "cc-plinius-auracast.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define DAEMON "/usr/lib/plinius-auracast/plinius-auracast-daemon"
#define SCHEMA "org.plinius.auracast"
#define BUS_NAME "org.plinius.Auracast"
#define BUS_PATH "/org/plinius/Auracast"
#define TAG "plinius-share-audio"
/* Starting restarts WirePlumber and waits for the broadcast's output */
#define CALL_TIMEOUT 30000

typedef struct {
    GDBusProxy *proxy;
    GSettings *settings;
    GCancellable *cancellable;
    GtkWidget *nav_row, *state_label;
    AdwSwitchRow *switch_row;
    AdwActionRow *code_row;
    GtkWidget *new_code;
    AdwComboRow *quality_row;
    char *error;
    gboolean busy, updating;
} Share;

static const char *const QUALITIES[] = { "standard", "high", NULL };

static void
share_free (Share *self)
{
    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->proxy);
    g_clear_object (&self->settings);
    g_free (self->error);
    g_free (self);
}

static gboolean
proxy_bool (GDBusProxy *proxy, const char *name)
{
    g_autoptr(GVariant) value = proxy ? g_dbus_proxy_get_cached_property (proxy, name) : NULL;

    return value && g_variant_is_of_type (value, G_VARIANT_TYPE_BOOLEAN) && g_variant_get_boolean (value);
}

static char *
proxy_string (GDBusProxy *proxy, const char *name)
{
    g_autoptr(GVariant) value = proxy ? g_dbus_proxy_get_cached_property (proxy, name) : NULL;

    return value && g_variant_is_of_type (value, G_VARIANT_TYPE_STRING) ? g_variant_dup_string (value, NULL) : NULL;
}

/* What the page shows, from the daemon's properties (none while it is not running: off) */
static void
update (Share *self)
{
    gboolean active = proxy_bool (self->proxy, "Active");
    gboolean public = g_settings_get_boolean (self->settings, "public");
    g_autofree char *code = active ? proxy_string (self->proxy, "Code") : NULL;
    g_autofree char *quality = g_settings_get_string (self->settings, "quality");

    self->updating = TRUE;
    adw_switch_row_set_active (self->switch_row, active);
    gtk_widget_set_sensitive (GTK_WIDGET (self->switch_row), !self->busy);
    /* Why the last start failed, until the next call */
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->switch_row), self->error ? self->error : "");
    if (code && *code)
        adw_action_row_set_subtitle (self->code_row, code);
    else if (public)
        adw_action_row_set_subtitle (self->code_row, P_("None, anyone nearby can listen"));
    else
        adw_action_row_set_subtitle (self->code_row, P_("A new one at each start"));
    gtk_widget_set_sensitive (self->new_code, active && code && *code && !self->busy);
    adw_combo_row_set_selected (self->quality_row, g_strcmp0 (quality, "high") == 0 ? 1 : 0);
    gtk_label_set_label (GTK_LABEL (self->state_label), active ? P_("On") : P_("Off"));
    self->updating = FALSE;
}

static void
on_called (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), result, &error);
    Share *self = data;

    if (!reply && g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self->busy = FALSE;
    g_clear_pointer (&self->error, g_free);
    if (!reply) {
        g_autofree char *remote = g_dbus_error_get_remote_error (error);

        if (g_strcmp0 (remote, "org.plinius.Auracast.Error.Unavailable") == 0)
            self->error = g_strdup (P_("Switch on Bluetooth first"));
        else
            self->error = g_strdup (P_("Sharing could not start"));
        g_dbus_error_strip_remote_error (error);
        g_warning ("Share Audio: %s", error->message);
    }
    update (self);
}

static void
call (Share *self, const char *method)
{
    if (self->proxy == NULL || self->busy)
        return;
    self->busy = TRUE;
    update (self);
    /* The daemon starts on demand: the call may start it */
    g_dbus_proxy_call (self->proxy, method, NULL, G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT, self->cancellable,
                       on_called, self);
}

static void
on_switch (Share *self)
{
    if (self->updating)
        return;
    call (self, adw_switch_row_get_active (self->switch_row) ? "Start" : "Stop");
}

static void
on_new_code (Share *self)
{
    call (self, "NewCode");
}

static void
on_quality (Share *self)
{
    guint selected = adw_combo_row_get_selected (self->quality_row);

    if (self->updating || selected >= G_N_ELEMENTS (QUALITIES) - 1)
        return;
    g_settings_set_string (self->settings, "quality", QUALITIES[selected]);
}

static void
on_proxy_ready (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    GDBusProxy *proxy = g_dbus_proxy_new_for_bus_finish (result, &error);
    Share *self;

    if (proxy == NULL) {
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_warning ("No proxy for plinius-auracast: %s", error->message);
        return;
    }
    self = data;
    self->proxy = proxy;
    /* Started or stopped here, by the quick setting or by itself; the daemon came or went */
    g_signal_connect_swapped (proxy, "g-properties-changed", G_CALLBACK (update), self);
    g_signal_connect_swapped (proxy, "notify::g-name-owner", G_CALLBACK (update), self);
    update (self);
}

static AdwNavigationPage *
page_new (Share *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *prefs = adw_preferences_page_new ();
    AdwPreferencesGroup *group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    AdwPreferencesGroup *options = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    GtkStringList *qualities = gtk_string_list_new (NULL);
    GtkWidget *public_row = adw_switch_row_new ();

    adw_preferences_group_set_description (
        group, P_("Everyone nearby with an Auracast receiver can listen to what the phone plays. Sharing ends after "
                  "five minutes without sound and when Bluetooth goes off."));
    self->switch_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->switch_row), P_("Share Audio"));
    g_signal_connect_swapped (self->switch_row, "notify::active", G_CALLBACK (on_switch), self);
    adw_preferences_group_add (group, GTK_WIDGET (self->switch_row));

    self->code_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->code_row), P_("Password"));
    adw_action_row_set_subtitle_selectable (self->code_row, TRUE);
    gtk_widget_add_css_class (GTK_WIDGET (self->code_row), "property");
    self->new_code = gtk_button_new_from_icon_name ("view-refresh-symbolic");
    gtk_widget_set_tooltip_text (self->new_code, P_("New Password"));
    gtk_widget_set_valign (self->new_code, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (self->new_code, "flat");
    g_signal_connect_swapped (self->new_code, "clicked", G_CALLBACK (on_new_code), self);
    adw_action_row_add_suffix (self->code_row, self->new_code);
    adw_preferences_group_add (group, GTK_WIDGET (self->code_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), group);

    adw_preferences_group_set_title (options, P_("Options"));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (public_row), P_("Without Password"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (public_row), P_("Anyone nearby can listen"));
    g_settings_bind (self->settings, "public", public_row, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (options, public_row);

    gtk_string_list_append (qualities, P_("Standard (Mono)"));
    gtk_string_list_append (qualities, P_("High (Stereo)"));
    self->quality_row = ADW_COMBO_ROW (adw_combo_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->quality_row), P_("Quality"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->quality_row),
                                 P_("Standard plays on every receiver"));
    adw_combo_row_set_model (self->quality_row, G_LIST_MODEL (qualities));
    g_object_unref (qualities);
    g_signal_connect_swapped (self->quality_row, "notify::selected", G_CALLBACK (on_quality), self);
    adw_preferences_group_add (options, GTK_WIDGET (self->quality_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), options);

    g_signal_connect_swapped (self->settings, "changed", G_CALLBACK (update), self);

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), prefs);
    return adw_navigation_page_new_with_tag (toolbar, P_("Share Audio"), TAG);
}

/* The row to the page (its tag registered with the panel, for the quick setting's long press),
 * or NULL without plinius-auracast */
GtkWidget *
cc_plinius_auracast_row_new (CcPanel *panel)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, SCHEMA, TRUE) : NULL;
    AdwNavigationPage *page;
    GtkWidget *row;
    Share *self;

    if (schema == NULL || !g_file_test (DAEMON, G_FILE_TEST_IS_EXECUTABLE))
        return NULL;

    self = g_new0 (Share, 1);
    self->settings = g_settings_new (SCHEMA);
    self->cancellable = g_cancellable_new ();

    row = g_object_new (ADW_TYPE_ACTION_ROW, "action-name", "navigation.push", NULL);
    gtk_actionable_set_action_target (GTK_ACTIONABLE (row), "s", TAG);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Share Audio"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_("For Auracast earbuds, hearing aids and speakers"));
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("audio-speakers-symbolic"));
    self->state_label = gtk_label_new (NULL);
    gtk_widget_add_css_class (self->state_label, "dim-label");
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), self->state_label);
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    self->nav_row = row;
    /* Freed with the panel, after its pages and rows: the bus and the settings go with it, so
     * nothing updates them any more */
    g_object_set_data_full (G_OBJECT (panel), "plinius-share", self, (GDestroyNotify) share_free);

    page = page_new (self);
    cc_panel_add_subpage (panel, TAG, page);
    update (self);
    /* Not started for the page: only the switch starts the daemon */
    g_dbus_proxy_new_for_bus (G_BUS_TYPE_SESSION, G_DBUS_PROXY_FLAGS_DO_NOT_AUTO_START_AT_CONSTRUCTION, NULL,
                              BUS_NAME, BUS_PATH, BUS_NAME, self->cancellable, on_proxy_ready, self);
    return row;
}
