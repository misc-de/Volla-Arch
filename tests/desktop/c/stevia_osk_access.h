/* Accessors of the dictation harness to PosOskWidget's internals (stevia_osk_access.c) */
#pragma once

#include "pos-osk-widget.h"
#include "pos-osk-key.h"

gboolean   plinius_test_osk_bottom_row (PosOskWidget *self, int layer, GPtrArray **keys,
                                        double *width);
gboolean   plinius_test_osk_is_dictation_key (PosOskKey *key);
PosOskKey *plinius_test_osk_dictation_key (PosOskWidget *self);
void       plinius_test_osk_dictation_state (PosOskWidget *self, guint *activity, double *level,
                                             double *shown_level, gboolean *ticking,
                                             gboolean *active);
gboolean   plinius_test_osk_dictation_step (PosOskWidget *self, gint64 dt_us);
