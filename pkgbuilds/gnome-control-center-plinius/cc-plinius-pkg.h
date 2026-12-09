/*
 * cc-plinius-pkg.h
 *
 * Plinius: what the pages that install a package of their own through plinius-pkg share (the
 * speech model of the microphone key, the voices of Speech): its exit codes, the download size,
 * the progress in pacman's cache and the messages.
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

G_BEGIN_DECLS

/* Exit codes of plinius-pkg (see the top of the script) and of pkexec */
enum {
    CC_PLINIUS_PKG_DB_NEWER         = 3,
    CC_PLINIUS_PKG_FILE_GONE        = 4,
    CC_PLINIUS_PKG_BUSY             = 9,
    CC_PLINIUS_PKG_PKEXEC_DISMISSED = 126,
    CC_PLINIUS_PKG_PKEXEC_DENIED    = 127,
};

guint64 cc_plinius_pkg_download_size (const char *pacman_si);
guint64 cc_plinius_pkg_cached_size (const char *cache, const char *package);
gboolean cc_plinius_pkg_query_size (const char *package, GCancellable *cancellable,
                                    GAsyncReadyCallback callback, gpointer user_data);
int cc_plinius_pkg_finish (GSubprocess *process, GAsyncResult *result, gboolean *cancelled);
void cc_plinius_pkg_show_error (GtkWidget *parent, int status, const char *heading);

G_END_DECLS
