/*
 * cc-plinius-widgets.h
 *
 * Plinius: small widgets that several of our pages build the same way.
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

G_BEGIN_DECLS

GtkWidget *cc_plinius_pill_new (const char *label, const char *style);
GtkWidget *cc_plinius_wrapped_label_new (const char *text, const char *style);
AdwNavigationPage *cc_plinius_subpage_new (GtkWidget *content, const char *title, const char *tag);
GtkLabel *cc_plinius_value_row_new (AdwPreferencesGroup *group, const char *title, const char *value,
                                    AdwActionRow **row);
GtkWidget *cc_plinius_text_row_new (const char *title, const char *subtitle);

G_END_DECLS
