/*
 * Numbers, times, dates, prices and percentages written out in words, for voices that cannot
 * read digits (Pocket TTS outside English).
 *
 * SPDX-License-Identifier: GPL-3.0-or-later
 */
#ifndef PLINIUS_SPEECH_NUMBERS_H
#define PLINIUS_SPEECH_NUMBERS_H

#include <glib.h>

/*
 * @text with every number in words for @language ("de", "fr", "es", "it", "pt", "nl"; "en" has
 * only its times written out, the English voices read digits). @locale ("pt_PT", "pt_BR")
 * picks between the spellings of a language. A language without rules gets the text back
 * unchanged. Free with g_free().
 */
char *numbers_spell (const char *text, const char *language, const char *locale);

#endif
