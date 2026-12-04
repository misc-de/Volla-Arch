/*
 * cc-password-store-dialog.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

#include "cc-list-row.h"

G_BEGIN_DECLS

#define CC_TYPE_PASSWORD_STORE_DIALOG (cc_password_store_dialog_get_type ())
G_DECLARE_FINAL_TYPE (CcPasswordStoreDialog, cc_password_store_dialog, CC, PASSWORD_STORE_DIALOG, AdwDialog)

CcPasswordStoreDialog *cc_password_store_dialog_new (void);
/* plinius-login-keyring is installed */
gboolean               cc_password_store_dialog_is_available (void);
/* The current user's Password Store opens with a password of its own, not with the PIN */
gboolean               cc_password_store_dialog_has_own_password (void);
/* Sets the row's label: PIN or Own Password */
void                   cc_password_store_dialog_update_row (CcListRow *row);

G_END_DECLS
