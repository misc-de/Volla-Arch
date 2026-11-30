/*
 * cc-plinius-file-sharing.c
 *
 * Plinius: File Sharing as a page of Remote Access (cc-desktop-vnc-panel.c): gnome-user-share
 * shares the Public folder over WebDAV, gsd-sharing starts it only on the networks it was
 * switched on for. GNOME's Sharing panel is hidden (patch 0106); its device name is the one of
 * System › About, which the page names.
 *
 * The switch: File Sharing on the current network, as gsd-sharing's EnableService and
 * DisableService do it (org.gnome.SettingsDaemon.Sharing on the session bus, ListNetworks for the
 * networks it is on); not on mobile data or an open Wi-Fi network (gsd-sharing's SharingStatus),
 * and set back to what gsd-sharing says whenever that changes or a call fails. The overview's row
 * says On while it is on for the current network.
 *
 * The networks: every saved Wi-Fi network the phone joins (not its hotspot) and Ethernet
 * connection (also the USB network) of NetworkManager, and the ones gsd-sharing has, each with a
 * switch; the current one first. Switched on, gsd-sharing starts File Sharing whenever the phone
 * is on that network: the current one through EnableService, another one into gsd-sharing's list
 * (enabled-connections of its settings for the service). Switched off through DisableService.
 * Mobile data is never among them; only computers on the local network get in
 * (gnome-user-share-plinius refuses every other address).
 *
 * The address: gnome-user-share's Apache listens on a port it picks at every start (passed as
 * -C "Listen N", its pid in ~/.config/user-share/pid) and is announced over mDNS. GNOME showed
 * dav://<host name> without the port, with which no computer gets there. The row shows
 * dav://<Avahi's name of the phone>:<port> while the server runs (Avahi's name, as a second
 * phone on the network makes it plinius-2.local), checked every 2 seconds while the page shows,
 * "Starting…" while it is switched on but does not listen yet, and a hint while it is off; the
 * copy button works only with an address.
 *
 * The password: GNOME wrote it only if ~/.config/user-share was there (gnome-user-share makes
 * it at its first start, so a password set before was lost) and readable by everyone. Here the
 * directory is made and the file is 0600 (replaced, not rewritten: GLib would keep GNOME's 0644);
 * an empty password removes the file (while a password is required nobody gets in then). The
 * entry shows dots only when a password was set; GNOME showed them always and so pretended one.
 * Computers log in as "guest", which the page says. While a password is required and none is set,
 * a row under the address says that no computer gets in.
 *
 * Without gnome-user-share (it brings the schema org.gnome.desktop.file-sharing) the overview's
 * row is hidden. GNOME's strings keep GNOME's translations; our own use the gettext domain
 * plinius-control-center.
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-file-sharing"

#include "cc-plinius-file-sharing.h"

#include <errno.h>
#include <string.h>

#include <glib/gi18n.h>
#include <glib/gstdio.h>
#include <NetworkManager.h>

#include "cc-hostname.h"
#include "cc-list-row.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define PROC "/proc"
/* As gnome-user-share's dav_user_2.4.conf and GNOME's file-share-properties.c */
#define REALM "Please log in as the user guest"
#define USER "guest"
#define REFRESH_SECONDS 2

#define SCHEMA "org.gnome.desktop.file-sharing"
#define SHARING_NAME "org.gnome.SettingsDaemon.Sharing"
#define SHARING_PATH "/org/gnome/SettingsDaemon/Sharing"
#define SERVICE "gnome-user-share-webdav"
/* gsd-sharing's list of the networks a service is on (plugins/sharing/gsd-sharing-manager.c) */
#define SERVICE_SCHEMA "org.gnome.settings-daemon.plugins.sharing.service"
#define SERVICE_PATH "/org/gnome/settings-daemon/plugins/sharing/" SERVICE "/"
#define KEY_CONNECTIONS "enabled-connections"

/* gsd-sharing's SharingStatus (gsd-sharing-enums.h) */
enum {
    STATUS_OFFLINE,
    STATUS_DISABLED_MOBILE_BROADBAND,
    STATUS_DISABLED_LOW_SECURITY,
    STATUS_AVAILABLE,
};

/* Kept on the panel */
typedef struct {
    GtkWidget *nav_row;
    AdwNavigationPage *page;
    AdwToastOverlay *toast_overlay;
    AdwPreferencesPage *prefs;
    AdwSwitchRow *switch_row;
    AdwActionRow *address_row;
    GtkWidget *copy_button;
    GtkWidget *no_password_row; /* shown while a password is required and none is set */
    AdwSwitchRow *require_row;
    AdwPreferencesGroup *networks_group;
    GPtrArray *network_rows;
    GSettings *settings;
    GSettings *service_settings; /* NULL without gnome-settings-daemon's schema */
    NMClient *client;            /* the saved connections; NULL without NetworkManager */
    GDBusProxy *proxy;
    GCancellable *cancellable;
    char *host;        /* the phone's name on the network, e.g. plinius.local */
    guint timeout_id;
    gboolean ready;    /* the proxy was made or could not be */
    gboolean syncing;  /* the switch is set from gsd-sharing, not by the user */
    gboolean busy;     /* a call to switch it is running */
    gboolean on;       /* on for the current network, as gsd-sharing says */
} FileSharing;

static char *
share_file (const char *name)
{
    return g_build_filename (g_get_user_config_dir (), "user-share", name, NULL);
}

/* ----- The address ----- */

/* The port of gnome-user-share's Apache: the process of its pid file with "Listen N" on its
 * command line; 0 while it does not run (no pid file, a stale one, another process) */
static guint
server_port (void)
{
    g_autofree char *pid_file = share_file ("pid");
    g_autofree char *text = NULL;
    g_autofree char *cmdline_path = NULL;
    g_autofree char *cmdline = NULL;
    gsize len = 0;
    guint64 pid;

    if (!g_file_get_contents (pid_file, &text, NULL, NULL))
        return 0;
    g_strstrip (text);
    if (!g_ascii_string_to_unsigned (text, 10, 1, G_MAXINT, &pid, NULL))
        return 0;
    cmdline_path = g_strdup_printf (PROC "/%" G_GUINT64_FORMAT "/cmdline", pid);
    if (!g_file_get_contents (cmdline_path, &cmdline, &len, NULL))
        return 0;
    /* NUL-separated arguments; g_file_get_contents adds one more NUL at the end */
    for (const char *arg = cmdline; arg < cmdline + len; arg += strlen (arg) + 1) {
        guint64 port;

        if (g_str_has_prefix (arg, "Listen ") &&
            g_ascii_string_to_unsigned (arg + strlen ("Listen "), 10, 1, 65535, &port, NULL))
            return (guint) port;
    }
    return 0;
}

static void
refresh_address (FileSharing *self)
{
    guint port = server_port ();
    g_autofree char *address = NULL;

    if (port)
        address = g_strdup_printf ("dav://%s:%u", self->host, port);
    /* Switched on, gnome-user-share takes a moment until its server listens */
    adw_action_row_set_subtitle (self->address_row,
                                 address ? address : self->on ? P_("Starting…") : P_("Shown while File Sharing is on"));
    gtk_widget_set_sensitive (self->copy_button, address != NULL);
}

static void
got_host (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), res, &error);
    FileSharing *self = user_data;
    const char *name;

    if (!reply) {
        /* Without Avahi the name stays the host name with .local */
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_debug ("No host name from Avahi: %s", error->message);
        return;
    }
    g_variant_get (reply, "(&s)", &name);
    if (!*name)
        return;
    g_free (self->host);
    self->host = g_strdup (name);
    refresh_address (self);
}

static void
got_system_bus (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GDBusConnection) bus = g_bus_get_finish (res, &error);
    FileSharing *self = user_data;

    if (!bus) {
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_debug ("No system bus: %s", error->message);
        return;
    }
    g_dbus_connection_call (bus, "org.freedesktop.Avahi", "/", "org.freedesktop.Avahi.Server",
                            "GetHostNameFqdn", NULL, G_VARIANT_TYPE ("(s)"),
                            G_DBUS_CALL_FLAGS_NO_AUTO_START, 2000, self->cancellable, got_host, self);
}

static void
on_copy_clicked (FileSharing *self)
{
    gdk_clipboard_set_text (gtk_widget_get_clipboard (self->copy_button),
                            adw_action_row_get_subtitle (self->address_row));
    adw_toast_overlay_add_toast (self->toast_overlay, adw_toast_new (_("Address copied to clipboard")));
}

static void
on_public_folder_activated (FileSharing *self)
{
    g_autoptr(GFile) file = g_file_new_for_path (g_get_user_special_dir (G_USER_DIRECTORY_PUBLIC_SHARE));
    g_autoptr(GtkFileLauncher) launcher = gtk_file_launcher_new (file);

    gtk_file_launcher_launch (launcher, GTK_WINDOW (gtk_widget_get_root (GTK_WIDGET (self->page))), NULL, NULL,
                              NULL);
}

/* ----- The networks ----- */

static char *
proxy_string (FileSharing *self, const char *property)
{
    g_autoptr(GVariant) value = self->proxy ? g_dbus_proxy_get_cached_property (self->proxy, property) : NULL;

    return value && g_variant_is_of_type (value, G_VARIANT_TYPE_STRING) ? g_variant_dup_string (value, NULL)
                                                                        : NULL;
}

static guint
proxy_status (FileSharing *self)
{
    g_autoptr(GVariant) value = self->proxy ? g_dbus_proxy_get_cached_property (self->proxy, "SharingStatus")
                                            : NULL;

    return value && g_variant_is_of_type (value, G_VARIANT_TYPE_UINT32) ? g_variant_get_uint32 (value)
                                                                        : STATUS_OFFLINE;
}

static void refresh_networks (FileSharing *self);

static void
switched_cb (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), res, &error);
    FileSharing *self = user_data;

    if (!reply && g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (!reply) {
        g_dbus_error_strip_remote_error (error);
        g_warning ("Could not switch File Sharing: %s", error->message);
    }
    /* Also on failure: the switch goes back to what is true */
    self->busy = FALSE;
    refresh_networks (self);
}

static void
call_switch (FileSharing *self, const char *method, GVariant *args)
{
    self->busy = TRUE;
    gtk_widget_set_sensitive (GTK_WIDGET (self->switch_row), FALSE);
    g_dbus_proxy_call (self->proxy, method, args, G_DBUS_CALL_FLAGS_NONE, -1, self->cancellable, switched_cb, self);
}

static void
on_switched (FileSharing *self)
{
    g_autofree char *current = NULL;

    if (self->syncing)
        return;
    if (adw_switch_row_get_active (self->switch_row)) {
        call_switch (self, "EnableService", g_variant_new ("(s)", SERVICE));
    } else {
        current = proxy_string (self, "CurrentNetwork");
        call_switch (self, "DisableService", g_variant_new ("(ss)", SERVICE, current ? current : ""));
    }
}

/* A known network of the list: one of NetworkManager's or one gsd-sharing has */
typedef struct {
    char *uuid;
    char *name;
    const char *icon;
    gboolean on;
    gboolean current;
} Network;

static void
network_free (gpointer data)
{
    Network *net = data;

    g_free (net->uuid);
    g_free (net->name);
    g_free (net);
}

static Network *
find_network (GPtrArray *list, const char *uuid)
{
    for (guint i = 0; i < list->len; i++) {
        Network *net = list->pdata[i];

        if (g_str_equal (net->uuid, uuid))
            return net;
    }
    return NULL;
}

static Network *
add_network (GPtrArray *list, const char *uuid, const char *name, const char *carrier)
{
    Network *net = g_new0 (Network, 1);

    net->uuid = g_strdup (uuid);
    net->name = g_strdup (name && *name ? name : uuid);
    net->icon = g_strcmp0 (carrier, NM_SETTING_WIRELESS_SETTING_NAME) == 0 ? "network-wireless-symbolic"
                                                                            : "network-wired-symbolic";
    g_ptr_array_add (list, net);
    return net;
}

/* The current network first, then by name */
static int
compare_networks (gconstpointer a, gconstpointer b)
{
    const Network *x = *(Network **) a, *y = *(Network **) b;

    if (x->current != y->current)
        return x->current ? -1 : 1;
    return g_utf8_collate (x->name, y->name);
}

/* The saved connections File Sharing can be on for: Wi-Fi networks the phone joins (not its
 * hotspot) and Ethernet (also the USB network); never mobile data */
static void
add_known_networks (FileSharing *self, GPtrArray *list)
{
    const GPtrArray *connections = self->client ? nm_client_get_connections (self->client) : NULL;

    for (guint i = 0; connections && i < connections->len; i++) {
        NMConnection *connection = connections->pdata[i];
        const char *type = nm_connection_get_connection_type (connection);
        const char *uuid = nm_connection_get_uuid (connection);

        if (!uuid || find_network (list, uuid))
            continue;
        if (g_strcmp0 (type, NM_SETTING_WIRELESS_SETTING_NAME) == 0) {
            NMSettingWireless *wireless = nm_connection_get_setting_wireless (connection);

            if (wireless && g_strcmp0 (nm_setting_wireless_get_mode (wireless), NM_SETTING_WIRELESS_MODE_AP) == 0)
                continue;
        } else if (g_strcmp0 (type, NM_SETTING_WIRED_SETTING_NAME) != 0) {
            continue;
        }
        add_network (list, uuid, nm_connection_get_id (connection), type);
    }
}

static void
enable_elsewhere (FileSharing *self, const char *uuid)
{
    g_auto(GStrv) enabled = g_settings_get_strv (self->service_settings, KEY_CONNECTIONS);
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    g_auto(GStrv) list = NULL;

    if (g_strv_contains ((const char *const *) enabled, uuid))
        return;
    g_strv_builder_addv (builder, (const char **) enabled);
    g_strv_builder_add (builder, uuid);
    list = g_strv_builder_end (builder);
    g_settings_set_strv (self->service_settings, KEY_CONNECTIONS, (const char *const *) list);
}

static void
on_network_switched (AdwSwitchRow *row, GParamSpec *pspec, FileSharing *self)
{
    const char *uuid = g_object_get_data (G_OBJECT (row), "uuid");
    g_autofree char *current = NULL;

    if (self->syncing)
        return;
    if (!adw_switch_row_get_active (row)) {
        call_switch (self, "DisableService", g_variant_new ("(ss)", SERVICE, uuid));
        return;
    }
    current = proxy_string (self, "CurrentNetwork");
    if (g_strcmp0 (uuid, current) == 0) {
        call_switch (self, "EnableService", g_variant_new ("(s)", SERVICE));
        return;
    }
    /* Another network: gsd-sharing starts it there when the phone joins it */
    enable_elsewhere (self, uuid);
    refresh_networks (self);
}

static void
show_network_rows (FileSharing *self, GVariant *networks, const char *current)
{
    g_autoptr(GPtrArray) list = g_ptr_array_new_with_free_func (network_free);

    for (guint i = 0; i < self->network_rows->len; i++)
        adw_preferences_group_remove (self->networks_group, self->network_rows->pdata[i]);
    g_ptr_array_set_size (self->network_rows, 0);

    if (networks) {
        GVariantIter iter;
        const char *uuid, *name, *carrier;

        g_variant_iter_init (&iter, networks);
        while (g_variant_iter_next (&iter, "(&s&s&s)", &uuid, &name, &carrier)) {
            if (!find_network (list, uuid))
                add_network (list, uuid, name, carrier)->on = TRUE;
        }
    }
    add_known_networks (self, list);
    for (guint i = 0; i < list->len; i++) {
        Network *net = list->pdata[i];

        net->current = current && g_str_equal (net->uuid, current);
    }
    g_ptr_array_sort (list, compare_networks);

    self->syncing = TRUE;
    for (guint i = 0; i < list->len; i++) {
        Network *net = list->pdata[i];
        GtkWidget *row = adw_switch_row_new ();

        adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), net->name);
        if (net->current)
            adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_("Current network"));
        adw_action_row_add_prefix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name (net->icon));
        adw_switch_row_set_active (ADW_SWITCH_ROW (row), net->on);
        /* Another network can be switched on only through gsd-sharing's settings */
        gtk_widget_set_sensitive (row, networks && !self->busy && (net->on || net->current || self->service_settings));
        g_object_set_data_full (G_OBJECT (row), "uuid", g_strdup (net->uuid), g_free);
        g_signal_connect (row, "notify::active", G_CALLBACK (on_network_switched), self);
        adw_preferences_group_add (self->networks_group, row);
        g_ptr_array_add (self->network_rows, row);
    }
    self->syncing = FALSE;
    gtk_widget_set_visible (GTK_WIDGET (self->networks_group), self->network_rows->len > 0);
}

/* Everything from gsd-sharing's answer: @networks the a(sss) of ListNetworks, NULL when it did
 * not answer */
static void
show_networks (FileSharing *self, GVariant *networks)
{
    g_autofree char *current = proxy_string (self, "CurrentNetwork");
    g_autofree char *current_name = proxy_string (self, "CurrentNetworkName");
    g_autofree char *subtitle = NULL;
    guint status = proxy_status (self);
    gboolean on = FALSE, usable;

    if (networks && current && *current) {
        GVariantIter iter;
        const char *uuid;

        g_variant_iter_init (&iter, networks);
        while (g_variant_iter_next (&iter, "(&s&s&s)", &uuid, NULL, NULL))
            on = on || g_str_equal (uuid, current);
    }
    show_network_rows (self, networks, current && *current ? current : NULL);

    if (!self->ready)
        subtitle = NULL;
    else if (!networks)
        subtitle = g_strdup (P_("Not available"));
    else if (!current || !*current || status == STATUS_OFFLINE)
        subtitle = g_strdup (P_("Not connected to a network"));
    else if (status == STATUS_DISABLED_MOBILE_BROADBAND)
        subtitle = g_strdup (P_("Not over mobile data"));
    else if (status == STATUS_DISABLED_LOW_SECURITY)
        subtitle = g_strdup (P_("Not on an open Wi-Fi network"));
    else
        subtitle = g_strdup_printf (P_("Current network: %s"),
                                    current_name && *current_name ? current_name : current);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->switch_row), subtitle ? subtitle : "");

    /* Off again also where it may not be switched on */
    usable = networks && current && *current && (status == STATUS_AVAILABLE || on);
    self->syncing = TRUE;
    adw_switch_row_set_active (self->switch_row, on);
    self->syncing = FALSE;
    gtk_widget_set_sensitive (GTK_WIDGET (self->switch_row), usable && !self->busy);

    cc_list_row_set_secondary_label (CC_LIST_ROW (self->nav_row), on ? _("On") : _("Off"));
    self->on = on;
    refresh_address (self);
}

static void
listed_cb (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_proxy_call_finish (G_DBUS_PROXY (source), res, &error);
    g_autoptr(GVariant) networks = NULL;
    FileSharing *self = user_data;

    if (!reply) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        /* gsd-sharing is not running */
        g_debug ("No networks from gsd-sharing: %s", error->message);
        show_networks (self, NULL);
        return;
    }
    networks = g_variant_get_child_value (reply, 0);
    show_networks (self, networks);
}

static void
refresh_networks (FileSharing *self)
{
    if (!self->proxy) {
        show_networks (self, NULL);
        return;
    }
    g_dbus_proxy_call (self->proxy, "ListNetworks", g_variant_new ("(s)", SERVICE), G_DBUS_CALL_FLAGS_NONE, -1,
                       self->cancellable, listed_cb, self);
}

static void
got_client (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    NMClient *client = nm_client_new_finish (res, &error);
    FileSharing *self = user_data;

    if (!client) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        /* The list then has only the networks gsd-sharing knows */
        g_debug ("No NetworkManager: %s", error->message);
        return;
    }
    self->client = client;
    g_signal_connect_swapped (client, "connection-added", G_CALLBACK (refresh_networks), self);
    g_signal_connect_swapped (client, "connection-removed", G_CALLBACK (refresh_networks), self);
    refresh_networks (self);
}

static void
got_proxy (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    GDBusProxy *proxy = g_dbus_proxy_new_for_bus_finish (res, &error);
    FileSharing *self = user_data;

    if (!proxy) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            return;
        g_debug ("No proxy for gsd-sharing: %s", error->message);
    }
    self->proxy = proxy;
    self->ready = TRUE;
    if (proxy) {
        /* A network joined or left, gsd-sharing started or stopped */
        g_signal_connect_swapped (proxy, "g-properties-changed", G_CALLBACK (refresh_networks), self);
        g_signal_connect_swapped (proxy, "notify::g-name-owner", G_CALLBACK (refresh_networks), self);
    }
    refresh_networks (self);
}

/* ----- The page ----- */

static void refresh_no_password (FileSharing *self);

static gboolean
tick (gpointer data)
{
    refresh_address (data);
    return G_SOURCE_CONTINUE;
}

static void
on_page_showing (FileSharing *self)
{
    g_autofree char *name = cc_hostname_get_display_hostname (cc_hostname_get_default ());
    g_autofree char *about = NULL;
    g_autofree char *text = NULL;

    /* Translators: %s is the hostname of the user's device (GNOME's string) */
    about = g_strdup_printf (_("File sharing allows sharing the Public folder with other devices on the current "
                               "network. This device will be visible as “%s”."),
                             name ? name : "");
    text = g_strdup_printf ("%s %s", about, P_("The name is set under System › About."));
    adw_preferences_page_set_description (self->prefs, text);

    refresh_address (self);
    refresh_no_password (self);
    if (!self->timeout_id)
        self->timeout_id = g_timeout_add_seconds (REFRESH_SECONDS, tick, self);
    refresh_networks (self);
}

static void
on_page_hidden (FileSharing *self)
{
    g_clear_handle_id (&self->timeout_id, g_source_remove);
}

static gboolean
require_get (GValue *value, GVariant *variant, gpointer user_data)
{
    g_value_set_boolean (value, g_str_equal (g_variant_get_string (variant, NULL), "always"));
    return TRUE;
}

static GVariant *
require_set (const GValue *value, const GVariantType *type, gpointer user_data)
{
    return g_variant_new_string (g_value_get_boolean (value) ? "always" : "never");
}

static gboolean
has_password (void)
{
    g_autofree char *passwd = share_file ("passwd");
    g_autofree char *text = NULL;
    gsize len = 0;

    return g_file_get_contents (passwd, &text, &len, NULL) && len > 0;
}

/* Apache asks for a password then but has none to compare with: nobody gets in */
static void
refresh_no_password (FileSharing *self)
{
    gtk_widget_set_visible (self->no_password_row,
                            adw_switch_row_get_active (self->require_row) && !has_password ());
}

static void
on_password_changed (GtkEditable *entry, GParamSpec *pspec, FileSharing *self)
{
    cc_plinius_file_sharing_write_password (gtk_editable_get_text (entry));
    refresh_no_password (self);
}

static GtkWidget *
new_group (FileSharing *self, const char *title)
{
    GtkWidget *group = adw_preferences_group_new ();

    if (title)
        adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (group), title);
    adw_preferences_page_add (self->prefs, ADW_PREFERENCES_GROUP (group));
    return group;
}

static void
build_page (FileSharing *self, const char *tag)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *group, *row, *require, *entry;

    self->prefs = ADW_PREFERENCES_PAGE (adw_preferences_page_new ());

    /* The switch, the address, the folder */
    group = new_group (self, NULL);
    row = adw_switch_row_new ();
    self->switch_row = ADW_SWITCH_ROW (row);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), _("_File Sharing"));
    adw_preferences_row_set_use_underline (ADW_PREFERENCES_ROW (row), TRUE);
    gtk_widget_set_sensitive (row, FALSE);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);
    g_signal_connect_swapped (row, "notify::active", G_CALLBACK (on_switched), self);

    row = adw_action_row_new ();
    self->address_row = ADW_ACTION_ROW (row);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), _("File Sharing _Address"));
    adw_preferences_row_set_use_underline (ADW_PREFERENCES_ROW (row), TRUE);
    adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
    gtk_widget_add_css_class (row, "property");
    self->copy_button = gtk_button_new_from_icon_name ("edit-copy-symbolic");
    gtk_widget_set_valign (self->copy_button, GTK_ALIGN_CENTER);
    gtk_widget_set_tooltip_text (self->copy_button, _("Copy"));
    gtk_widget_add_css_class (self->copy_button, "flat");
    g_signal_connect_swapped (self->copy_button, "clicked", G_CALLBACK (on_copy_clicked), self);
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), self->copy_button);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);

    row = adw_action_row_new ();
    self->no_password_row = row;
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("No Password Set"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row),
                                 P_("No computer gets in until a password is set under Security"));
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("dialog-warning-symbolic"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);

    group = new_group (self, NULL);
    row = adw_button_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), _("_Open Public Folder"));
    adw_preferences_row_set_use_underline (ADW_PREFERENCES_ROW (row), TRUE);
    adw_button_row_set_end_icon_name (ADW_BUTTON_ROW (row), "adw-external-link-symbolic");
    g_signal_connect_swapped (row, "activated", G_CALLBACK (on_public_folder_activated), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);
    /* Not without a Public folder in user-dirs.dirs (gnome-user-share shares none then) */
    gtk_widget_set_visible (group, g_get_user_special_dir (G_USER_DIRECTORY_PUBLIC_SHARE) != NULL);

    /* The password */
    group = new_group (self, _("Security"));
    require = adw_switch_row_new ();
    self->require_row = ADW_SWITCH_ROW (require);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (require), _("_Require Password"));
    adw_preferences_row_set_use_underline (ADW_PREFERENCES_ROW (require), TRUE);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (require), P_("Computers sign in as “guest”"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), require);
    self->settings = g_settings_new (SCHEMA);
    g_settings_bind_with_mapping (self->settings, "require-password", require, "active", G_SETTINGS_BIND_DEFAULT,
                                  require_get, require_set, NULL, NULL);

    entry = adw_password_entry_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (entry), _("_Password"));
    adw_preferences_row_set_use_underline (ADW_PREFERENCES_ROW (entry), TRUE);
    g_object_bind_property (require, "active", entry, "sensitive", G_BINDING_SYNC_CREATE);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), entry);
    /* The password cannot be read back: dots for one that is set, nothing without (before the
     * signal, so this does not write one) */
    gtk_editable_set_text (GTK_EDITABLE (entry), has_password () ? "password" : "");
    g_signal_connect (entry, "notify::text", G_CALLBACK (on_password_changed), self);
    g_signal_connect_swapped (require, "notify::active", G_CALLBACK (refresh_no_password), self);
    refresh_no_password (self);

    /* The other networks it is on */
    self->networks_group = ADW_PREFERENCES_GROUP (new_group (self, _("Networks")));
    adw_preferences_group_set_description (
        self->networks_group, P_("File Sharing starts by itself on the networks switched on here, only for computers "
                                 "on that network: never from the internet or over mobile data."));
    gtk_widget_set_visible (GTK_WIDGET (self->networks_group), FALSE);

    self->toast_overlay = ADW_TOAST_OVERLAY (adw_toast_overlay_new ());
    adw_toast_overlay_set_child (self->toast_overlay, GTK_WIDGET (self->prefs));
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), GTK_WIDGET (self->toast_overlay));
    self->page = adw_navigation_page_new_with_tag (toolbar, _("File Sharing"), tag);
    g_signal_connect_swapped (self->page, "showing", G_CALLBACK (on_page_showing), self);
    g_signal_connect_swapped (self->page, "hidden", G_CALLBACK (on_page_hidden), self);

    refresh_address (self);
}

static void
file_sharing_free (gpointer data)
{
    FileSharing *self = data;

    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_handle_id (&self->timeout_id, g_source_remove);
    if (self->proxy)
        g_signal_handlers_disconnect_by_data (self->proxy, self);
    g_clear_object (&self->proxy);
    g_clear_object (&self->settings);
    g_clear_object (&self->service_settings);
    if (self->client)
        g_signal_handlers_disconnect_by_data (self->client, self);
    g_clear_object (&self->client);
    g_ptr_array_unref (self->network_rows);
    g_free (self->host);
    g_free (self);
}

void
cc_plinius_file_sharing_add (CcPanel *panel, GtkWidget *nav_row, const char *tag)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, SCHEMA, TRUE) : NULL;
    const char *host = g_get_host_name ();
    g_autoptr(GSettingsSchema) service_schema = NULL;
    FileSharing *self;

    if (!schema) {
        gtk_widget_set_visible (nav_row, FALSE);
        return;
    }

    self = g_new0 (FileSharing, 1);
    self->nav_row = nav_row;
    self->cancellable = g_cancellable_new ();
    self->network_rows = g_ptr_array_new ();
    service_schema = g_settings_schema_source_lookup (source, SERVICE_SCHEMA, TRUE);
    if (service_schema)
        self->service_settings = g_settings_new_full (service_schema, NULL, SERVICE_PATH);
    self->host = strchr (host, '.') ? g_strdup (host) : g_strconcat (host, ".local", NULL);
    g_object_set_data_full (G_OBJECT (panel), "plinius-file-sharing", self, file_sharing_free);

    build_page (self, tag);
    cc_panel_add_subpage (panel, tag, self->page);
    show_networks (self, NULL);

    /* The overview's On or Off is read anew whenever it shows */
    g_signal_connect_swapped (panel, "showing", G_CALLBACK (refresh_networks), self);
    g_bus_get (G_BUS_TYPE_SYSTEM, self->cancellable, got_system_bus, self);
    nm_client_new_async (self->cancellable, got_client, self);
    g_dbus_proxy_new_for_bus (G_BUS_TYPE_SESSION, G_DBUS_PROXY_FLAGS_DO_NOT_AUTO_START, NULL, SHARING_NAME,
                              SHARING_PATH, SHARING_NAME, self->cancellable, got_proxy, self);
}

void
cc_plinius_file_sharing_write_password (const char *password)
{
    g_autofree char *dir = g_build_filename (g_get_user_config_dir (), "user-share", NULL);
    g_autofree char *file = share_file ("passwd");
    g_autofree char *to_hash = NULL;
    g_autofree char *digest = NULL;
    g_autofree char *line = NULL;
    g_autoptr(GError) error = NULL;

    /* Removed first also for a new password: GLib keeps the mode of a file it replaces, and
     * GNOME wrote it readable by everyone */
    if (g_unlink (file) != 0 && errno != ENOENT && errno != ENOTDIR) {
        g_warning ("Could not remove %s: %s", file, g_strerror (errno));
        return;
    }
    if (!password || !*password)
        return;
    if (g_mkdir_with_parents (dir, 0700) != 0) {
        g_warning ("Could not create %s: %s", dir, g_strerror (errno));
        return;
    }
    /* Apache's htdigest format, as mod_auth_digest reads it */
    to_hash = g_strdup_printf ("%s:%s:%s", USER, REALM, password);
    digest = g_compute_checksum_for_string (G_CHECKSUM_MD5, to_hash, -1);
    line = g_strdup_printf ("%s:%s:%s\n", USER, REALM, digest);
    if (!g_file_set_contents_full (file, line, -1, G_FILE_SET_CONTENTS_CONSISTENT, 0600, &error))
        g_warning ("Could not write %s: %s", file, error->message);
}
