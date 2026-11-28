# phoc-plinius 0041: on the desktop on a TV or over VNC a floating window keeps its top inside
# the virtual screen's usable area, so it neither opens nor slides under the taskbar and its
# title bar stays in reach. The function 0041 adds to view.c runs here as it is in the patch,
# compiled against GLib with stand-ins for the layout, the outputs and the view.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PATCH = next((PKG / "phoc-plinius").glob("0041-view-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct wlr_box { int x, y, width, height; };
struct wlr_output { void *data; };
struct wlr_output_layout_output { int x, y; };
typedef struct { const char *name; struct wlr_output *wlr_output; struct wlr_box usable_area;
                 struct wlr_output_layout_output l; int width, height; } PhocOutput;
typedef struct { double scale; } PhocViewPrivate;
typedef struct { PhocViewPrivate priv; struct wlr_box geom; gboolean floating; int output; } PhocView;
typedef struct { int layout; } PhocDesktop;

#define PHOC_OUTPUT(p) ((PhocOutput *) (p))

static PhocDesktop desktop;
static struct wlr_output wlr_outputs[2];
static PhocOutput outputs[2];

static void *phoc_server_get_default (void) { return NULL; }
static PhocDesktop *phoc_server_get_desktop (void *server) { return &desktop; }
static PhocViewPrivate *phoc_view_get_instance_private (PhocView *v) { return &v->priv; }
static gboolean phoc_view_is_floating (PhocView *v) { return v->floating; }
static void phoc_view_get_geometry (PhocView *v, struct wlr_box *box) { *box = v->geom; }
static PhocOutput *phoc_view_get_output (PhocView *v) { return v->output < 0 ? NULL : &outputs[v->output]; }
static const char *phoc_output_get_name (PhocOutput *o) { return o->name; }
static struct wlr_output *
wlr_output_layout_output_at (int layout, double x, double y)
{
  for (int i = 0; i < 2; i++) {
    PhocOutput *o = &outputs[i];
    if (x >= o->l.x && x < o->l.x + o->width && y >= o->l.y && y < o->l.y + o->height)
      return o->wlr_output;
  }
  return NULL;
}
static const struct wlr_output_layout_output *
wlr_output_layout_get (int layout, struct wlr_output *wlr_output)
{
  PhocOutput *o = wlr_output->data;
  return o->width ? &o->l : NULL;
}

@HELPER@

static gboolean
view_output_is_phone (PhocOutput *output)
{
  return output && g_str_has_prefix (output->name, "DSI-");
}

/* argv: bar (top, bottom, none, gone) x y geom_x geom_y floating scale output(-1, 0, 1) */
int
main (int argc, char **argv)
{
  PhocView view = { { atof (argv[7]) }, { atoi (argv[4]), atoi (argv[5]), 800, 600 },
                    atoi (argv[6]), atoi (argv[8]) };
  double x = atof (argv[2]), y = atof (argv[3]);

  outputs[0] = (PhocOutput) { "DSI-1", &wlr_outputs[0], { 0, 30, 477, 990 }, { 0, 0 }, 477, 1059 };
  outputs[1] = (PhocOutput) { "HEADLESS-1", &wlr_outputs[1], { 0, 42, 1920, 1038 }, { 1100, 0 },
                              1920, 1080 };
  if (strcmp (argv[1], "bottom") == 0)
    outputs[1].usable_area = (struct wlr_box) { 0, 0, 1920, 1038 };
  else if (strcmp (argv[1], "none") == 0)
    outputs[1].usable_area = (struct wlr_box) { 0, 0, 1920, 0 };
  else if (strcmp (argv[1], "gone") == 0)
    outputs[1].width = 0;  /* left the layout */
  for (int i = 0; i < 2; i++)
    wlr_outputs[i].data = &outputs[i];
  view_keep_in_usable_area (&view, &x, &y);
  printf ("%g %g\n", x, y);
  return 0;
}
"""


def helper():
    """The function 0041 adds in front of phoc_view_move_resize()."""
    text = PATCH.read_text()
    hunk = ("\n" + text.split("+++ b/src/view.c\n", 1)[1]).split("\n@@")[1]
    added = "\n".join(l[1:] for l in hunk.splitlines()[1:] if l.startswith("+"))
    # Its call at the top of phoc_view_move_resize() closes the hunk
    return added.rsplit("\n  view_keep_in_usable_area (self, &x, &y);", 1)[0]


@pytest.fixture(scope="module")
def keep(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-bar-clearance")
    src = out / "harness.c"
    src.write_text(HARNESS.replace("@HELPER@", helper()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"])

    def keep(x, y, bar="top", geom=(0, 0), floating=1, scale=1, output=1):
        r = subprocess.run([str(exe), bar, str(x), str(y), str(geom[0]), str(geom[1]),
                            str(floating), str(scale), str(output)],
                           capture_output=True, text=True, check=True)
        return tuple(float(v) for v in r.stdout.split())
    return keep


def test_a_window_opened_under_the_top_bar_comes_below_it(keep):
    # Centered and higher than the free area, its top was above the screen's usable area
    assert keep(1300, -40) == (1300, 42)
    assert keep(1300, 10) == (1300, 42)


def test_the_title_bar_of_a_window_with_a_shadow_ends_at_the_bar(keep):
    # The surface starts with its client-side shadow above the window geometry
    assert keep(1300, 0, geom=(24, 24)) == (1300, 18)


def test_moving_stops_at_the_bar_and_leaves_it_free_otherwise(keep):
    assert keep(1500, 300) == (1500, 300)
    assert keep(1500, 42) == (1500, 42)


def test_with_the_bar_at_the_bottom_the_title_stays_in_reach(keep):
    assert keep(1500, 0, bar="bottom") == (1500, 0)
    # At most to 48 pixels above the bar, wherever it is let go
    assert keep(1500, 1030, bar="bottom") == (1500, 1038 - 48)
    assert keep(1500, -20, bar="bottom") == (1500, 0)


def test_scaled_windows_count_in_layout_pixels(keep):
    # Phoc shrinks oversized windows: their box times the scale is the layout
    assert keep(1300, 0, scale=0.5) == (1300, 84)


@pytest.mark.parametrize("why, args", [
    ("maximized, tiled or fullscreen", dict(floating=0)),
    ("on the phone's panel", dict(output=0)),
])
def test_other_windows_are_left_alone(keep, why, args):
    x, y = (100, -5) if args.get("output") == 0 else (1300, -40)
    assert keep(x, y, **args) == (x, y), why


def test_the_view_s_screen_when_its_top_is_off_every_screen(keep):
    # Above the layout no output is under the top edge: its own screen counts
    assert keep(1300, -300) == (1300, 42)
    # Without a screen, or one without a usable area or out of the layout, nothing changes
    assert keep(-5000, -300, output=-1) == (-5000, -300)
    assert keep(1300, -40, bar="none") == (1300, -40)
    assert keep(1300, -40, bar="gone") == (1300, -40)


def test_move_and_move_resize_both_keep_it():
    text = PATCH.read_text()
    assert re.search(r"phoc_view_move_resize \(PhocView \*self, double x, double y, "
                     r"uint32_t width, uint32_t height\)\n \{\n\+  view_keep_in_usable_area "
                     r"\(self, &x, &y\);", text)
    assert re.search(r"\+  view_keep_in_usable_area \(self, &x, &y\);\n   if \(self->box.x == x "
                     r"&& self->box.y == y\)", text)
    assert "Co-Authored-By" in text
