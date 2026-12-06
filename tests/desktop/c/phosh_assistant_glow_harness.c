/*
 * Harness for phosh-plinius 0142 (src/assistant-glow.c): the drawing of the light around the notch
 * and the fading between the looks, taken from the patch as they are (GLOW_DEFINES: the #defines,
 * GLOW_PAINT: glow_color … paint_glow, GLOW_FADE: fade).
 *
 *   harness paint W H CX CY INNER SPREAD LISTENING WORKING T [X,Y …]
 *       paints into a W × H ARGB surface and prints "X Y A R G B" (0 … 255, not premultiplied)
 *       for each point; with GLOW_PNG set in the environment the picture goes there too
 *   harness fade LEVEL WANT STEP
 *       prints the next level
 *   harness defines
 *       prints the constants: "GLOW_SPREAD 18" …
 */

#include <cairo.h>
#include <glib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include GLOW_DEFINES
#include GLOW_PAINT
#include GLOW_FADE

static int
paint (int argc, char **argv)
{
  int w, h;
  cairo_surface_t *surface;
  cairo_t *cr;
  const char *png = g_getenv ("GLOW_PNG");

  if (argc < 11)
    return 2;

  w = atoi (argv[2]);
  h = atoi (argv[3]);
  surface = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, w, h);
  cr = cairo_create (surface);
  paint_glow (cr, g_ascii_strtod (argv[4], NULL), g_ascii_strtod (argv[5], NULL),
              g_ascii_strtod (argv[6], NULL), g_ascii_strtod (argv[7], NULL),
              g_ascii_strtod (argv[8], NULL), g_ascii_strtod (argv[9], NULL),
              g_ascii_strtod (argv[10], NULL));
  cairo_destroy (cr);
  cairo_surface_flush (surface);

  for (int i = 11; i < argc; i++) {
    int x, y;
    guint32 px;
    int a, r, g, b;

    if (sscanf (argv[i], "%d,%d", &x, &y) != 2 || x < 0 || y < 0 || x >= w || y >= h)
      return 2;
    px = *(guint32 *) (cairo_image_surface_get_data (surface) + y * cairo_image_surface_get_stride (surface) + 4 * x);
    a = px >> 24;
    r = (px >> 16) & 0xff;
    g = (px >> 8) & 0xff;
    b = px & 0xff;
    if (a) {
      r = MIN (255, r * 255 / a);
      g = MIN (255, g * 255 / a);
      b = MIN (255, b * 255 / a);
    }
    printf ("%d %d %d %d %d %d\n", x, y, a, r, g, b);
  }

  if (png)
    cairo_surface_write_to_png (surface, png);
  cairo_surface_destroy (surface);
  return 0;
}

int
main (int argc, char **argv)
{
  if (argc > 1 && g_str_equal (argv[1], "paint"))
    return paint (argc, argv);

  if (argc == 5 && g_str_equal (argv[1], "fade")) {
    printf ("%.6f\n", fade (g_ascii_strtod (argv[2], NULL), atoi (argv[3]), g_ascii_strtod (argv[4], NULL)));
    return 0;
  }

  if (argc == 2 && g_str_equal (argv[1], "defines")) {
    printf ("GLOW_SPREAD %d\nFADE_US %d\nWAVE_US %d\nWAVES %d\nRIM_LAYERS %d\n",
            GLOW_SPREAD, FADE_US, WAVE_US, WAVES, RIM_LAYERS);
    return 0;
  }

  return 2;
}
