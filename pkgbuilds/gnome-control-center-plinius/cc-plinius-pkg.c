/*
 * cc-plinius-pkg.c
 *
 * Plinius: what the pages that install a package of their own through plinius-pkg share (the
 * speech model of the microphone key, the voices of Speech). The pages run
 * "pkexec plinius-pkg install|remove PACKAGE" themselves and keep their rows; this file has the
 * parts that were the same in each: the size pacman names, the progress of the download in
 * pacman's cache, the end of the run and the message after a failure.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-pkg"

#include "cc-plinius-pkg.h"

#include <glib/gstdio.h>
#include <string.h>

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

/* "Download Size : 487.21 MiB" from pacman -Si, in bytes; 0 if not found */
guint64
cc_plinius_pkg_download_size (const char *pacman_si)
{
    g_auto(GStrv) lines = g_strsplit (pacman_si, "\n", -1);

    for (char **l = lines; *l; l++) {
        const char *colon;
        char *end;
        double value;

        if (!g_str_has_prefix (*l, "Download Size") || !(colon = strchr (*l, ':')))
            continue;
        value = g_ascii_strtod (colon + 1, &end);
        while (*end == ' ')
            end++;
        if (g_str_has_prefix (end, "GiB"))
            value *= 1024.0 * 1024.0 * 1024.0;
        else if (g_str_has_prefix (end, "MiB"))
            value *= 1024.0 * 1024.0;
        else if (g_str_has_prefix (end, "KiB"))
            value *= 1024.0;
        return (guint64) value;
    }
    return 0;
}

/* Size of @package's file in pacman's cache @cache, complete or still downloading; a package
 * whose name only starts the same (…-thorsten-high for …-thorsten) does not count */
guint64
cc_plinius_pkg_cached_size (const char *cache, const char *package)
{
    g_autoptr(GDir) dir = g_dir_open (cache, 0, NULL);
    g_autofree char *prefix = g_strconcat (package, "-", NULL);
    const char *name;
    guint64 size = 0;

    if (dir == NULL)
        return 0;
    while ((name = g_dir_read_name (dir))) {
        g_autofree char *path = NULL;
        GStatBuf st;

        if (!g_str_has_prefix (name, prefix) || !g_ascii_isdigit (name[strlen (prefix)]) ||
            g_str_has_suffix (name, ".sig") || g_str_has_suffix (name, ".sig.part"))
            continue;
        path = g_build_filename (cache, name, NULL);
        if (g_stat (path, &st) == 0)
            size = MAX (size, (guint64) st.st_size);
    }
    return size;
}

/* Asks pacman about @package ("pacman -Si", English field names and units whatever the system
 * language); @callback finishes it with g_subprocess_communicate_utf8_finish (). FALSE when
 * pacman could not be started (then @callback is never called) */
gboolean
cc_plinius_pkg_query_size (const char *package, GCancellable *cancellable, GAsyncReadyCallback callback,
                           gpointer user_data)
{
    g_autoptr(GSubprocessLauncher) launcher = NULL;
    g_autoptr(GSubprocess) process = NULL;

    launcher = g_subprocess_launcher_new (G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_SILENCE);
    g_subprocess_launcher_setenv (launcher, "LC_ALL", "C", TRUE);
    process = g_subprocess_launcher_spawn (launcher, NULL, "pacman", "-Si", package, NULL);
    if (process == NULL)
        return FALSE;
    g_subprocess_communicate_utf8_async (process, NULL, cancellable, callback, user_data);
    return TRUE;
}

/* The exit status of a plinius-pkg run (started with its output on a pipe, stderr merged and
 * read with g_subprocess_communicate_utf8_async ()), 1 if it could not be read; what it said
 * goes to the log when it failed. *@cancelled: the page went away meanwhile, nothing to do */
int
cc_plinius_pkg_finish (GSubprocess *process, GAsyncResult *result, gboolean *cancelled)
{
    g_autoptr(GError) error = NULL;
    g_autofree char *out = NULL;
    int status;

    *cancelled = FALSE;
    if (!g_subprocess_communicate_utf8_finish (process, result, &out, NULL, &error)) {
        if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) {
            *cancelled = TRUE;
            return 1;
        }
        status = 1;
    } else {
        status = g_subprocess_get_if_exited (process) ? g_subprocess_get_exit_status (process) : 1;
    }
    if (status != 0 && out && *g_strstrip (out))
        g_warning ("plinius-pkg ended with %d: %s", status, out);
    else if (status != 0)
        g_warning ("plinius-pkg ended with %d", status);
    return status;
}

/* A failure the user should see, on @parent, unless they just closed the authentication dialog */
void
cc_plinius_pkg_show_error (GtkWidget *parent, int status, const char *heading)
{
    const char *message;
    AdwDialog *alert;

    if (status == CC_PLINIUS_PKG_PKEXEC_DISMISSED || status == CC_PLINIUS_PKG_PKEXEC_DENIED)
        return;

    switch (status) {
    case CC_PLINIUS_PKG_DB_NEWER:
    case CC_PLINIUS_PKG_FILE_GONE:
        message = P_("Update the system in Software first, then try again.");
        break;
    case CC_PLINIUS_PKG_BUSY:
        message = P_("Another software installation is running. Try again when it is done.");
        break;
    default:
        message = P_("Check the internet connection and try again.");
        break;
    }
    alert = adw_alert_dialog_new (heading, message);
    adw_alert_dialog_add_response (ADW_ALERT_DIALOG (alert), "close", P_("_Close"));
    adw_dialog_present (alert, parent);
}
