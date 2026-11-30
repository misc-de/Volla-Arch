/*
 * cc-plinius-file-sharing.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

#include "shell/cc-panel.h"

G_BEGIN_DECLS

/* File Sharing as a page @tag of @panel (Remote Access), @nav_row (a CcListRow of its overview
 * opening the page) saying On or Off; without gnome-user-share the row is hidden, no page made */
void cc_plinius_file_sharing_add (CcPanel    *panel,
                                  GtkWidget  *nav_row,
                                  const char *tag);

void cc_plinius_file_sharing_write_password (const char *password);

G_END_DECLS
