/*
 * cc-plinius-file-sharing.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

G_BEGIN_DECLS

void cc_plinius_file_sharing_setup (AdwActionRow *address_row,
                                    GtkWidget    *copy_button,
                                    GtkEditable  *password_entry);

void cc_plinius_file_sharing_write_password (const char *password);

G_END_DECLS
