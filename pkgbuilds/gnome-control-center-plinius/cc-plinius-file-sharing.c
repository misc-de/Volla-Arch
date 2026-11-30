/*
 * cc-plinius-file-sharing.c
 *
 * Plinius: File Sharing (Connections › Sharing) as it works with gnome-user-share, which shares
 * the Public folder over WebDAV on the Wi-Fi networks chosen on the page.
 *
 * The address: gnome-user-share's Apache listens on a port it picks at every start (passed as
 * -C "Listen N", its pid in ~/.config/user-share/pid) and is announced over mDNS. GNOME shows
 * dav://<host name> without the port, with which no computer gets there. The row shows
 * dav://<Avahi's name of the phone>:<port> while the server runs (Avahi's name, as a second
 * phone on the network makes it plinius-2.local), checked every 2 seconds while the row is on
 * the screen, and a hint while it does not run; the copy button works only with an address.
 *
 * The password: GNOME writes it only if ~/.config/user-share is there (gnome-user-share makes
 * it at its first start, so a password set before was lost) and readable by everyone. Here the
 * directory is made and the file is 0600 (replaced, not rewritten: GLib would keep GNOME's 0644);
 * an empty password removes the file (while a password is required nobody gets in then). The
 * entry shows dots only when a password was set; GNOME shows them always and so pretends one.
 *
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-file-sharing"

#include "cc-plinius-file-sharing.h"

#include <errno.h>
#include <string.h>

#include <glib/gstdio.h>

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define PROC "/proc"
/* As gnome-user-share's dav_user_2.4.conf and GNOME's file-share-properties.c */
#define REALM "Please log in as the user guest"
#define USER "guest"
#define REFRESH_SECONDS 2

/* Kept on the address row */
typedef struct {
    AdwActionRow *row;
    GtkWidget *copy_button;
    GCancellable *cancellable;
    char *host;        /* the phone's name on the network, e.g. plinius.local */
    guint timeout_id;
} PliniusFileSharing;

static char *
share_file (const char *name)
{
    return g_build_filename (g_get_user_config_dir (), "user-share", name, NULL);
}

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
refresh (PliniusFileSharing *self)
{
    guint port = server_port ();
    g_autofree char *address = NULL;

    if (port)
        address = g_strdup_printf ("dav://%s:%u", self->host, port);
    adw_action_row_set_subtitle (self->row, address ? address : P_("Shown while File Sharing is on"));
    gtk_widget_set_sensitive (self->copy_button, address != NULL);
}

static void
got_host (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), res, &error);
    PliniusFileSharing *self = user_data;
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
    refresh (self);
}

static void
got_bus (GObject *source, GAsyncResult *res, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GDBusConnection) bus = g_bus_get_finish (res, &error);
    PliniusFileSharing *self = user_data;

    if (!bus) {
        if (!g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
            g_debug ("No system bus: %s", error->message);
        return;
    }
    g_dbus_connection_call (bus, "org.freedesktop.Avahi", "/", "org.freedesktop.Avahi.Server",
                            "GetHostNameFqdn", NULL, G_VARIANT_TYPE ("(s)"),
                            G_DBUS_CALL_FLAGS_NO_AUTO_START, 2000, self->cancellable, got_host, self);
}

static gboolean
tick (gpointer data)
{
    refresh (data);
    return G_SOURCE_CONTINUE;
}

static void
on_map (PliniusFileSharing *self)
{
    refresh (self);
    if (!self->timeout_id)
        self->timeout_id = g_timeout_add_seconds (REFRESH_SECONDS, tick, self);
}

static void
on_unmap (PliniusFileSharing *self)
{
    g_clear_handle_id (&self->timeout_id, g_source_remove);
}

static void
file_sharing_free (gpointer data)
{
    PliniusFileSharing *self = data;

    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_handle_id (&self->timeout_id, g_source_remove);
    g_free (self->host);
    g_free (self);
}

void
cc_plinius_file_sharing_setup (AdwActionRow *address_row, GtkWidget *copy_button, GtkEditable *password_entry)
{
    PliniusFileSharing *self = g_new0 (PliniusFileSharing, 1);
    g_autofree char *passwd = share_file ("passwd");
    g_autofree char *text = NULL;
    gsize len = 0;
    const char *host = g_get_host_name ();

    self->row = address_row;
    self->copy_button = copy_button;
    self->cancellable = g_cancellable_new ();
    self->host = strchr (host, '.') ? g_strdup (host) : g_strconcat (host, ".local", NULL);
    g_object_set_data_full (G_OBJECT (address_row), "plinius-file-sharing", self, file_sharing_free);

    g_signal_connect_swapped (address_row, "map", G_CALLBACK (on_map), self);
    g_signal_connect_swapped (address_row, "unmap", G_CALLBACK (on_unmap), self);
    refresh (self);
    g_bus_get (G_BUS_TYPE_SYSTEM, self->cancellable, got_bus, self);

    /* The password cannot be read back: dots for one that is set, nothing without */
    gtk_editable_set_text (password_entry,
                           g_file_get_contents (passwd, &text, &len, NULL) && len > 0 ? "password" : "");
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
