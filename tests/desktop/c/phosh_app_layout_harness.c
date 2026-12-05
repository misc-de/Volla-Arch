/*
 * phosh-plinius: plinius-app-layout.c (the pages of the app grid) as it is in the patch, driven by
 * commands on stdin, one per line; each prints one line:
 *
 *   shown ID...                 the apps the grid shows (default order)        -> ok
 *   all ID...                   every app the grid knows, for sync             -> ok
 *   size N                      apps per page                                  -> ok
 *   load GVARIANT               plinius_app_layout_load (text form, "@aas []") -> changed 0|1
 *   load-raw GVARIANT           the same with any type                         -> changed 0|1
 *   save                        plinius_app_layout_save                        -> its text form
 *   custom                      plinius_app_layout_is_custom                   -> 0|1
 *   reset                       plinius_app_layout_reset                       -> ok
 *   sync                        plinius_app_layout_sync with "all"             -> changed 0|1
 *   pages                       plinius_app_layout_get_pages with "shown"      -> a b | c | ...
 *   lookup ID                   on those pages                                 -> PAGE POS | none
 *   move ID PAGE POS            plinius_app_layout_move with "shown"           -> changed 0|1
 */
#include "plinius-app-layout.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static GStrv
words_after (char **words)
{
  return g_strdupv (words + 1);
}


static void
print_pages (GPtrArray *pages)
{
  GString *out = g_string_new (NULL);

  for (guint p = 0; p < pages->len; p++) {
    GPtrArray *page = g_ptr_array_index (pages, p);

    if (p > 0)
      g_string_append (out, " |");
    for (guint i = 0; i < page->len; i++)
      g_string_append_printf (out, "%s%s", out->len ? " " : "", (char *) g_ptr_array_index (page, i));
  }
  printf ("%s\n", out->len ? out->str : "-");
  g_string_free (out, TRUE);
}


int
main (void)
{
  g_autoptr (PliniusAppLayout) layout = plinius_app_layout_new ();
  g_auto (GStrv) shown = g_new0 (char *, 1);
  g_auto (GStrv) all = g_new0 (char *, 1);
  guint size = 4;
  char line[8192];

  /* NULL is tolerated */
  plinius_app_layout_free (NULL);

  while (fgets (line, sizeof line, stdin)) {
    g_auto (GStrv) words = NULL;
    const char *cmd;

    g_strchomp (line);
    if (*line == '\0')
      continue;
    words = g_strsplit (line, " ", -1);
    cmd = words[0];

    if (g_str_equal (cmd, "shown")) {
      g_strfreev (shown);
      shown = words_after (words);
      printf ("ok\n");
    } else if (g_str_equal (cmd, "all")) {
      g_strfreev (all);
      all = words_after (words);
      printf ("ok\n");
    } else if (g_str_equal (cmd, "size")) {
      size = (guint) atoi (words[1]);
      printf ("ok\n");
    } else if (g_str_equal (cmd, "load") || g_str_equal (cmd, "load-raw")) {
      g_autoptr (GError) err = NULL;
      const char *text = line + strlen (cmd) + 1;
      g_autoptr (GVariant) v = g_variant_parse (g_str_equal (cmd, "load") ?
                                                G_VARIANT_TYPE ("aas") : NULL,
                                                text, NULL, NULL, &err);
      if (v == NULL) {
        printf ("parse error: %s\n", err->message);
        continue;
      }
      printf ("changed %d\n", plinius_app_layout_load (layout, v));
    } else if (g_str_equal (cmd, "load-null")) {
      printf ("changed %d\n", plinius_app_layout_load (layout, NULL));
    } else if (g_str_equal (cmd, "save")) {
      g_autoptr (GVariant) v = g_variant_ref_sink (plinius_app_layout_save (layout));
      g_autofree char *text = g_variant_print (v, TRUE);

      printf ("%s\n", text);
    } else if (g_str_equal (cmd, "custom")) {
      printf ("%d\n", plinius_app_layout_is_custom (layout));
    } else if (g_str_equal (cmd, "reset")) {
      plinius_app_layout_reset (layout);
      printf ("ok\n");
    } else if (g_str_equal (cmd, "sync")) {
      printf ("changed %d\n", plinius_app_layout_sync (layout, (const char * const *) all));
    } else if (g_str_equal (cmd, "sync-null")) {
      printf ("changed %d\n", plinius_app_layout_sync (layout, NULL));
    } else if (g_str_equal (cmd, "pages")) {
      g_autoptr (GPtrArray) pages = plinius_app_layout_get_pages (layout,
                                                                  (const char * const *) shown,
                                                                  size);
      print_pages (pages);
    } else if (g_str_equal (cmd, "lookup")) {
      g_autoptr (GPtrArray) pages = plinius_app_layout_get_pages (layout,
                                                                  (const char * const *) shown,
                                                                  size);
      guint page = 0, pos = 0;

      if (plinius_app_layout_lookup (layout, pages, words[1], &page, &pos))
        printf ("%u %u\n", page, pos);
      else
        printf ("none\n");
    } else if (g_str_equal (cmd, "move")) {
      printf ("changed %d\n",
              plinius_app_layout_move (layout, (const char * const *) shown, size, words[1],
                                       (guint) atoi (words[2]), (guint) atoi (words[3])));
    } else {
      printf ("unknown command %s\n", cmd);
    }
    fflush (stdout);
  }

  return 0;
}
