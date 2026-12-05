/*
 * cc-usb-panel.c
 *
 * Plinius: "USB", a panel of its own in the sidebar below NFC: what the phone offers a
 * computer on the cable (file sharing, network, internet for the computer), the same as the
 * USB quick setting of Phosh. plinius-usb does the work (org.plinius.Usb on the system bus,
 * docs/HARDWARE.md "USB-Connect"):
 * - Enabled, the first switch (plinius-usb 0.5): off is charging only. Nothing is offered to a
 *   computer, not even by the preset, and the phone refuses devices newly plugged into it; the
 *   functions and the preset are insensitive then. Both ways need the unlocked user.
 * - SetFunctions(as) with any combination of "mtp", "ncm", "gateway" (gateway includes ncm),
 *   none = charging only. Only while a computer is attached (Connected); unplugging switches
 *   everything off, so the choice is made again for every plug-in.
 * - Switching on needs the unlocked user of the active session, the service checks it.
 * - NetworkOnConnect: network right at plug-in, without unlocking (development preset).
 * - Power, with any partner that speaks USB Power Delivery (plinius-usb 0.4): PowerRole "sink"
 *   (the phone takes power) or "source" (it powers the device), SetPowerRole(s) asks the partner
 *   for a power role swap and fails with the reason if it refuses. PowerRoleSwappable says
 *   whether the partner can be asked; a device that only takes power gets it anyway.
 *   SupplyPowerOnConnect powers every such device at plug-in, also while the phone is locked.
 *   One switch "Power the Connected Device" below the functions is both: it sets the preset
 *   and asks a partner on the cable for the swap right away. It works without a computer. Its
 *   subtitle only says when the phone stops powering (10 % battery).
 * A function the service does not list in AvailableFunctions has no row (e.g. "webcam" before
 * the mtu3 patch, "mtp" without umtprd).
 *
 * The panel is only listed when plinius-usb is installed.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#include <adwaita.h>
#include <glib/gi18n.h>

#include "cc-usb-panel.h"
#include "shell/cc-application.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)
/* N_(): marked for translation (xgettext -k N_), looked up with P_() where shown */

#define USB_NAME "org.plinius.Usb"
#define USB_PATH "/org/plinius/Usb"
#define USB_INTERFACE "org.plinius.Usb"
#define USB_SERVICE_POLICY "/usr/share/dbus-1/system.d/org.plinius.Usb.conf"

/* The functions in the order of the rows */
static const struct {
    const char *name;
    const char *title;
    const char *subtitle;
} functions[] = {
    { "mtp", N_("File Sharing"), N_("The computer sees the files of your home folder (MTP)") },
    { "ncm", N_("Network"), N_("A network between the phone and the computer (NCM)") },
    { "gateway", N_("Internet for the Computer"), N_("The computer goes online through the phone, includes Network") },
    { "webcam", N_("Webcam"), N_("The computer gets a picture of the phone's camera") },
};

struct _CcUsbPanel {
    CcPanel parent_instance;

    AdwToastOverlay *toast_overlay;
    AdwSwitchRow *enabled_row;
    AdwActionRow *status_row;
    AdwPreferencesGroup *functions_group;
    AdwSwitchRow *function_rows[G_N_ELEMENTS (functions)];
    AdwSwitchRow *preset_row;
    AdwSwitchRow *power_row;

    GDBusProxy *proxy;
    GCancellable *cancellable;
    gboolean updating;
    /* The preset or SetPowerRole is waiting for an answer */
    gboolean power_busy;
};

G_DEFINE_TYPE (CcUsbPanel, cc_usb_panel, CC_TYPE_PANEL)

static gboolean
strv_has (GVariant *list, const char *name)
{
    g_autofree const char **names = list ? g_variant_get_strv (list, NULL) : NULL;

    return names && g_strv_contains (names, name);
}

static AdwSwitchRow *
row_of (CcUsbPanel *self, const char *name)
{
    for (guint i = 0; i < G_N_ELEMENTS (functions); i++)
        if (g_str_equal (functions[i].name, name))
            return self->function_rows[i];
    return NULL;
}

/* All rows from the service's properties */
/* The power row: the preset as the switch */
static void
update_power (CcUsbPanel *self, GVariant *preset_value)
{
    adw_switch_row_set_active (self->power_row, preset_value && g_variant_get_boolean (preset_value));
    /* Before plinius-usb 0.4 there is no preset: the row stays insensitive */
    gtk_widget_set_sensitive (GTK_WIDGET (self->power_row), preset_value && !self->power_busy);
}

static void
update (CcUsbPanel *self)
{
    g_autofree char *owner = self->proxy ? g_dbus_proxy_get_name_owner (self->proxy) : NULL;
    g_autoptr(GVariant) connected = NULL, active = NULL, available = NULL, preset = NULL;
    g_autoptr(GVariant) power_preset = NULL, enabled_value = NULL;
    gboolean is_connected, gateway, enabled;

    if (owner) {
        connected = g_dbus_proxy_get_cached_property (self->proxy, "Connected");
        active = g_dbus_proxy_get_cached_property (self->proxy, "Functions");
        available = g_dbus_proxy_get_cached_property (self->proxy, "AvailableFunctions");
        preset = g_dbus_proxy_get_cached_property (self->proxy, "NetworkOnConnect");
        /* Not there before plinius-usb 0.4: the row stays insensitive */
        power_preset = g_dbus_proxy_get_cached_property (self->proxy, "SupplyPowerOnConnect");
        /* Not there before plinius-usb 0.5: USB is always on, the switch stays insensitive */
        enabled_value = g_dbus_proxy_get_cached_property (self->proxy, "Enabled");
    }
    is_connected = connected && g_variant_get_boolean (connected);
    gateway = strv_has (active, "gateway");
    enabled = !enabled_value || g_variant_get_boolean (enabled_value);

    self->updating = TRUE;

    adw_switch_row_set_active (self->enabled_row, enabled);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->enabled_row),
                                 enabled ? P_("Computers and devices plugged into the phone can use USB")
                                         : P_("Only charging: nothing is shared with a computer, and devices plugged into the phone are refused"));
    gtk_widget_set_sensitive (GTK_WIDGET (self->enabled_row), enabled_value != NULL);

    if (!owner)
        adw_action_row_set_subtitle (self->status_row, P_("The USB service is not running"));
    else if (is_connected)
        adw_action_row_set_subtitle (self->status_row, P_("Connected to a computer"));
    else
        adw_action_row_set_subtitle (self->status_row, P_("No computer connected, only charging"));

    for (guint i = 0; i < G_N_ELEMENTS (functions); i++) {
        AdwSwitchRow *row = self->function_rows[i];

        gtk_widget_set_visible (GTK_WIDGET (row), strv_has (available, functions[i].name));
        adw_switch_row_set_active (row, strv_has (active, functions[i].name));
        gtk_widget_set_sensitive (GTK_WIDGET (row), is_connected && enabled);
    }
    /* Internet for the computer needs the network, it cannot go off on its own then */
    if (gateway)
        gtk_widget_set_sensitive (GTK_WIDGET (row_of (self, "ncm")), FALSE);

    gtk_widget_set_sensitive (GTK_WIDGET (self->preset_row), preset != NULL && enabled);
    adw_switch_row_set_active (self->preset_row, preset && g_variant_get_boolean (preset));

    update_power (self, power_preset);

    self->updating = FALSE;
}

static void
call_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), result, &error);
    CcUsbPanel *self;

    if (reply || g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;

    self = CC_USB_PANEL (user_data);
    g_dbus_error_strip_remote_error (error);
    g_warning ("Changing the USB functions failed: %s", error->message);
    adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (error->message));
    /* Show the real state again */
    update (self);
}

static void
on_function_changed (CcUsbPanel *self)
{
    g_autoptr(GStrvBuilder) builder = NULL;
    g_auto(GStrv) names = NULL;

    if (self->updating || !self->proxy)
        return;

    builder = g_strv_builder_new ();
    for (guint i = 0; i < G_N_ELEMENTS (functions); i++)
        if (gtk_widget_get_visible (GTK_WIDGET (self->function_rows[i])) &&
            adw_switch_row_get_active (self->function_rows[i]))
            g_strv_builder_add (builder, functions[i].name);
    names = g_strv_builder_end (builder);

    /* The service rebuilds the gadget and reports the result in Functions */
    g_dbus_proxy_call (self->proxy, "SetFunctions", g_variant_new ("(^as)", names), G_DBUS_CALL_FLAGS_NONE, -1,
                       self->cancellable, call_cb, self);
}

static void
on_enabled_changed (CcUsbPanel *self)
{
    if (self->updating || !self->proxy)
        return;
    /* The service ends what runs and refuses new devices; the rows follow its Enabled */
    g_dbus_proxy_call (self->proxy, "org.freedesktop.DBus.Properties.Set",
                       g_variant_new ("(ssv)", USB_INTERFACE, "Enabled",
                                      g_variant_new_boolean (adw_switch_row_get_active (self->enabled_row))),
                       G_DBUS_CALL_FLAGS_NONE, -1, self->cancellable, call_cb, self);
}

static void
on_preset_changed (CcUsbPanel *self)
{
    if (self->updating || !self->proxy)
        return;
    g_dbus_proxy_call (self->proxy, "org.freedesktop.DBus.Properties.Set",
                       g_variant_new ("(ssv)", USB_INTERFACE, "NetworkOnConnect",
                                      g_variant_new_boolean (adw_switch_row_get_active (self->preset_row))),
                       G_DBUS_CALL_FLAGS_NONE, -1, self->cancellable, call_cb, self);
}

static void
power_role_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), result, &error);
    CcUsbPanel *self;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;

    self = CC_USB_PANEL (user_data);
    self->power_busy = FALSE;
    if (!reply) {
        g_dbus_error_strip_remote_error (error);
        g_warning ("Changing the power direction failed: %s", error->message);
        adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (error->message));
    }
    /* The real state, the service reports it in PowerRole */
    update (self);
}

/* The preset is set: a partner on the cable that can swap is asked right away */
static void
power_preset_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), result, &error);
    g_autoptr(GVariant) role_value = NULL, swappable_value = NULL;
    CcUsbPanel *self;
    gboolean supply, swappable;
    const char *role;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;

    self = CC_USB_PANEL (user_data);
    if (!reply) {
        self->power_busy = FALSE;
        g_dbus_error_strip_remote_error (error);
        g_warning ("Changing the power supply failed: %s", error->message);
        adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (error->message));
        update (self);
        return;
    }

    supply = adw_switch_row_get_active (self->power_row);
    role_value = g_dbus_proxy_get_cached_property (self->proxy, "PowerRole");
    swappable_value = g_dbus_proxy_get_cached_property (self->proxy, "PowerRoleSwappable");
    role = role_value ? g_variant_get_string (role_value, NULL) : "";
    swappable = swappable_value && g_variant_get_boolean (swappable_value);
    if (!*role || !swappable || g_str_equal (role, "source") == supply) {
        self->power_busy = FALSE;
        update (self);
        return;
    }
    /* The partner answers the swap, that takes a moment */
    g_dbus_proxy_call (self->proxy, "SetPowerRole", g_variant_new ("(s)", supply ? "source" : "sink"),
                       G_DBUS_CALL_FLAGS_NONE, 15000, self->cancellable, power_role_cb, self);
}

static void
on_power_changed (CcUsbPanel *self)
{
    if (self->updating || !self->proxy)
        return;

    self->power_busy = TRUE;
    gtk_widget_set_sensitive (GTK_WIDGET (self->power_row), FALSE);
    g_dbus_proxy_call (self->proxy, "org.freedesktop.DBus.Properties.Set",
                       g_variant_new ("(ssv)", USB_INTERFACE, "SupplyPowerOnConnect",
                                      g_variant_new_boolean (adw_switch_row_get_active (self->power_row))),
                       G_DBUS_CALL_FLAGS_NONE, -1, self->cancellable, power_preset_cb, self);
}

static void
proxy_ready_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    GDBusProxy *proxy = g_dbus_proxy_new_for_bus_finish (result, &error);
    CcUsbPanel *self;

    if (!proxy) {
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_warning ("Cannot reach plinius-usb: %s", error->message);
        return;
    }

    self = CC_USB_PANEL (user_data);
    self->proxy = proxy;
    g_signal_connect_object (proxy, "g-properties-changed", G_CALLBACK (update), self, G_CONNECT_SWAPPED);
    g_signal_connect_object (proxy, "notify::g-name-owner", G_CALLBACK (update), self, G_CONNECT_SWAPPED);
    update (self);
}

static void
cc_usb_panel_dispose (GObject *object)
{
    CcUsbPanel *self = CC_USB_PANEL (object);

    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->proxy);

    G_OBJECT_CLASS (cc_usb_panel_parent_class)->dispose (object);
}

static void
cc_usb_panel_class_init (CcUsbPanelClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = cc_usb_panel_dispose;
}

static void
cc_usb_panel_init (CcUsbPanel *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *status_group = adw_preferences_group_new ();
    GtkWidget *preset_group = adw_preferences_group_new ();

    adw_navigation_page_set_title (ADW_NAVIGATION_PAGE (self), "USB");
    self->toast_overlay = ADW_TOAST_OVERLAY (adw_toast_overlay_new ());
    adw_toast_overlay_set_child (self->toast_overlay, page);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), GTK_WIDGET (self->toast_overlay));
    adw_navigation_page_set_child (ADW_NAVIGATION_PAGE (self), toolbar);

    /* USB at all: the first switch, off = charging only */
    self->enabled_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->enabled_row), "USB");
    adw_switch_row_set_active (self->enabled_row, TRUE);
    gtk_widget_set_sensitive (GTK_WIDGET (self->enabled_row), FALSE);
    g_signal_connect_swapped (self->enabled_row, "notify::active", G_CALLBACK (on_enabled_changed), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (status_group), GTK_WIDGET (self->enabled_row));

    /* Is a computer on the cable? (a wall charger is not one) */
    self->status_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->status_row), P_("Computer"));
    adw_action_row_add_prefix (self->status_row, gtk_image_new_from_icon_name ("plinius-usb-symbolic"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (status_group), GTK_WIDGET (self->status_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (status_group));

    /* Functions, any combination; all off = charging only */
    self->functions_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->functions_group, P_("Use USB For"));
    adw_preferences_group_set_description (self->functions_group,
                                           P_("Sharing only while a computer is connected and the phone is unlocked. Unplugging ends it, so nothing is shared with the next computer by itself."));
    for (guint i = 0; i < G_N_ELEMENTS (functions); i++) {
        AdwSwitchRow *row = ADW_SWITCH_ROW (adw_switch_row_new ());

        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_(functions[i].title));
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_(functions[i].subtitle));
        gtk_widget_set_visible (GTK_WIDGET (row), FALSE);
        gtk_widget_set_sensitive (GTK_WIDGET (row), FALSE);
        g_signal_connect_swapped (row, "notify::active", G_CALLBACK (on_function_changed), self);
        adw_preferences_group_add (self->functions_group, GTK_WIDGET (row));
        self->function_rows[i] = row;
    }

    /* Charge or discharge, at every plug-in and right away: the last row of the functions */
    self->power_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->power_row), P_("Power the Connected Device"));
    /* What the switch means, in short: the rest it does as one would expect */
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->power_row), P_("At 10 % battery the phone stops powering."));
    update_power (self, NULL);
    g_signal_connect_swapped (self->power_row, "notify::active", G_CALLBACK (on_power_changed), self);
    adw_preferences_group_add (self->functions_group, GTK_WIDGET (self->power_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->functions_group);

    /* Development preset: network at every plug-in, also while locked (SSH) */
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (preset_group), P_("When Plugging In"));
    self->preset_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->preset_row), P_("Network Right Away"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->preset_row),
                                 P_("Network with every computer, also while the phone is locked. Meant for development."));
    gtk_widget_set_sensitive (GTK_WIDGET (self->preset_row), FALSE);
    g_signal_connect_swapped (self->preset_row, "notify::active", G_CALLBACK (on_preset_changed), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (preset_group), GTK_WIDGET (self->preset_row));

    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (preset_group));

    self->cancellable = g_cancellable_new ();
    g_dbus_proxy_new_for_bus (G_BUS_TYPE_SYSTEM, G_DBUS_PROXY_FLAGS_NONE, NULL, USB_NAME, USB_PATH, USB_INTERFACE,
                              self->cancellable, proxy_ready_cb, self);
}

/* Only with plinius-usb */
void
cc_usb_panel_static_init_func (void)
{
    CcApplication *application = CC_APPLICATION (g_application_get_default ());

    cc_shell_model_set_panel_visibility (cc_application_get_model (application), "usb",
                                         g_file_test (USB_SERVICE_POLICY, G_FILE_TEST_EXISTS) ? CC_PANEL_VISIBLE
                                                                                            : CC_PANEL_HIDDEN);
}
