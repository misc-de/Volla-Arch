/*
 * Stevia's PosOskWidget (src/pos-osk-widget.c of the prepared tree, with our patches) as one
 * translation unit of the dictation harness, plus a few accessors to its internals: the keys of
 * a layer's bottom row, the state of the microphone key's animation and one step of it.
 * Compiled instead of libpos.a's pos-osk-widget.o (the linker takes no object from the archive
 * whose symbols are all defined here).
 */

#include "pos-osk-widget.c"

#include "stevia_osk_access.h"

/* The bottom row of a layer: its keys and the sum of their widths */
gboolean
plinius_test_osk_bottom_row (PosOskWidget *self, int l, GPtrArray **keys, double *width)
{
  PosOskWidgetKeyboardLayer *layer = pos_osk_widget_get_keyboard_layer (self, l);
  PosOskWidgetRow *row;
  double sum = 0.0;

  if (layer->n_rows == 0)
    return FALSE;
  row = pos_osk_widget_get_layer_row (self, l, layer->n_rows - 1);
  if (row->keys == NULL)
    return FALSE;
  for (guint k = 0; k < row->keys->len; k++)
    sum += pos_osk_key_get_width (g_ptr_array_index (row->keys, k));
  *keys = row->keys;
  *width = sum;
  return TRUE;
}


gboolean
plinius_test_osk_is_dictation_key (PosOskKey *key)
{
  return is_dictation_key (key);
}


/* The microphone key of the shown layer (NULL while it is hidden) */
PosOskKey *
plinius_test_osk_dictation_key (PosOskWidget *self)
{
  return get_dictation_key (self);
}


void
plinius_test_osk_dictation_state (PosOskWidget *self, guint *activity, double *level,
                                  double *shown_level, gboolean *ticking, gboolean *active)
{
  *activity = self->dictation_activity;
  *level = self->dictation_level;
  *shown_level = self->dictation_shown_level;
  *ticking = self->dictation_tick != 0;
  *active = self->dictation_active;
}


/*
 * One step of the animation as the frame clock would make it, dt_us after the last one.
 * Returns whether the animation goes on (FALSE also without a frame clock).
 */
gboolean
plinius_test_osk_dictation_step (PosOskWidget *self, gint64 dt_us)
{
  GdkFrameClock *clock = gtk_widget_get_frame_clock (GTK_WIDGET (self));
  guint id = self->dictation_tick;
  gboolean more;

  if (clock == NULL || id == 0)
    return FALSE;
  /* The step takes the time since the last one from the clock: put the last one back */
  self->dictation_frame = gdk_frame_clock_get_frame_time (clock) - dt_us;
  more = on_dictation_tick (GTK_WIDGET (self), clock, NULL);
  /* GTK removes a callback that returns G_SOURCE_REMOVE; called by hand, so do we */
  if (!more)
    gtk_widget_remove_tick_callback (GTK_WIDGET (self), id);
  return more;
}
