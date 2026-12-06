/*
 * Harness for phosh-plinius 0142 (src/assistant-glow.c): the drawing of the light at the notch,
 * the fading between the looks, the loudness the bars follow and the beam's length, taken from
 * the patch as they are (GLOW_DEFINES: the #defines, GLOW_PAINT: glow_color … paint_glow,
 * GLOW_FADE: fade).
 *
 *   harness paint W H CX CY INNER SPREAD REACH VERTICAL LISTENING WORKING LEVEL T DARK [X,Y …]
 *       paints into a W × H ARGB surface and prints "X Y A R G B" (0 … 255, not premultiplied)
 *       for each point; with GLOW_PNG set in the environment the picture goes there too
 *   harness fade LEVEL WANT STEP        prints the next level of a look
 *   harness level SHOWN TARGET STEP     prints the loudness the bars show next
 *   harness reach WIDTH_PX WIDTH_MM SCALE
 *                                       prints the beam's length in logical px
 *   harness defines                     prints the constants: "GLOW_SPREAD 18" …
 */

#include <cairo.h>
#include <glib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include GLOW_DEFINES
#include GLOW_PAINT
#include GLOW_FADE

static double
arg (const char *s)
{
  return g_ascii_strtod (s, NULL);
}

static int
paint (int argc, char **argv)
{
  int w, h;
  cairo_surface_t *surface;
  cairo_t *cr;
  const char *png = g_getenv ("GLOW_PNG");

  if (argc < 15)
    return 2;

  w = atoi (argv[2]);
  h = atoi (argv[3]);
  surface = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, w, h);
  cr = cairo_create (surface);
  paint_glow (cr, arg (argv[4]), arg (argv[5]), arg (argv[6]), arg (argv[7]), arg (argv[8]),
              atoi (argv[9]), arg (argv[10]), arg (argv[11]), arg (argv[12]), arg (argv[13]),
              atoi (argv[14]));
  cairo_destroy (cr);
  cairo_surface_flush (surface);

  for (int i = 15; i < argc; i++) {
    int x, y;
    guint32 px;
    int a, r, g, b;

    if (sscanf (argv[i], "%d,%d", &x, &y) != 2 || x < 0 || y < 0 || x >= w || y >= h) {
      cairo_surface_destroy (surface);
      return 2;
    }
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
    printf ("%.6f\n", fade (arg (argv[2]), atoi (argv[3]), arg (argv[4])));
    return 0;
  }

  if (argc == 5 && g_str_equal (argv[1], "level")) {
    printf ("%.6f\n", follow_level (arg (argv[2]), arg (argv[3]), arg (argv[4])));
    return 0;
  }

  if (argc == 5 && g_str_equal (argv[1], "reach")) {
    printf ("%.6f\n", beam_reach_for (atoi (argv[2]), atoi (argv[3]), arg (argv[4])));
    return 0;
  }

  if (argc == 2 && g_str_equal (argv[1], "defines")) {
    printf ("GLOW_SPREAD %d\nBEAM_MM %d\nBEAM_FALLBACK %d\nBAR_MAX %d\nBAR_STEP %d\nFADE_US %d\n"
            "LEVEL_FALL_US %d\nLEVEL_STALE_US %d\nRIM_LAYERS %d\n",
            GLOW_SPREAD, BEAM_MM, BEAM_FALLBACK, BAR_MAX, BAR_STEP, FADE_US, LEVEL_FALL_US,
            LEVEL_STALE_US, RIM_LAYERS);
    return 0;
  }

  return 2;
}
