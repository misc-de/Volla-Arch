/*
 * cc-android-panel.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include "shell/cc-panel.h"

G_BEGIN_DECLS

#define CC_TYPE_ANDROID_PANEL (cc_android_panel_get_type ())
G_DECLARE_FINAL_TYPE (CcAndroidPanel, cc_android_panel, CC, ANDROID_PANEL, CcPanel)

void cc_android_panel_static_init_func (void);

G_END_DECLS
