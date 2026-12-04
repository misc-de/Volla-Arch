/*
 * Stevia's PosEmojiPicker (src/pos-emoji-picker.c of the prepared tree) as a translation unit of
 * the dictation harness, with one accessor: the picker fills its few thousand emoji buttons in
 * an idle, about a second the microphone key's tests do not need.
 */

#include "pos-emoji-picker.c"

void plinius_test_emoji_picker_skip_fill (PosEmojiPicker *self);

void
plinius_test_emoji_picker_skip_fill (PosEmojiPicker *self)
{
  g_clear_handle_id (&self->populate_idle, g_source_remove);
}
