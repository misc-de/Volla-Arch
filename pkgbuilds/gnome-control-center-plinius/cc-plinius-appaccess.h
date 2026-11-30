/* SPDX-License-Identifier: MIT */
#pragma once

#include <gio/gio.h>
#include <adwaita.h>
#include <gtk/gtk.h>

#include "shell/cc-panel.h"

G_BEGIN_DECLS

void cc_plinius_appaccess_update_app_page (CcPanel *panel, GAppInfo *info, GtkWidget *group,
                                           GtkWidget *gnome_camera, GtkWidget *gnome_microphone,
                                           GtkWidget *launch_button);
gboolean cc_plinius_appaccess_is_android_app (GAppInfo *info);
gboolean cc_plinius_appaccess_is_sandboxed_game (GAppInfo *info);
gboolean cc_plinius_appaccess_is_sandboxed (GAppInfo *info);
void     cc_plinius_appaccess_mark_android_row (AdwActionRow *row);

G_END_DECLS
