# phoc-plinius 0048: a fullscreen window on the desktop's screen (a TV) fills it from the top.
# phoc_view_set_fullscreen() moved the window before marking it fullscreen, so 0041 still took
# it for a floating one and kept its top below the taskbar: a video sat 48 pixels too low.
# The fullscreen branch runs here as 0048 leaves it, and as it was before, together with
# 0041's view_keep_in_usable_area(), compiled against GLib with stand-ins around them.

import subprocess

import pytest

from conftest import PKG, compile_c
from test_desktop_phoc_bar_clearance import helper as keep_helper

PATCH = next((PKG / "phoc-plinius").glob("0048-view-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>

struct wlr_box { int x, y, width, height; };
struct wlr_output { void *data; };
struct wlr_output_layout_output { int x, y; };
typedef struct { const char *name; struct wlr_output *wlr_output; struct wlr_box usable_area;
                 struct wlr_output_layout_output l; int width, height; } PhocOutput;
typedef struct { double scale; PhocOutput *fullscreen_output; } PhocViewPrivate;
typedef struct { PhocViewPrivate priv; struct wlr_box geom; struct { double x, y; } box;
                 PhocOutput *fullscreen_view_of; } PhocView;
typedef struct { int layout; } PhocDesktop;

#define PHOC_OUTPUT(p) ((PhocOutput *) (p))

static PhocDesktop desktop_;
static struct wlr_output wlr_outputs[2];
static PhocOutput outputs[2];
static PhocView *the_view;

static void *phoc_server_get_default (void) { return NULL; }
static PhocDesktop *phoc_server_get_desktop (void *server) { return &desktop_; }
static PhocViewPrivate *phoc_view_get_instance_private (PhocView *v) { return &v->priv; }
/* As in view.c: floating unless fullscreen (the windows here are never maximized) */
static gboolean phoc_view_is_floating (PhocView *v) { return v->priv.fullscreen_output == NULL; }
static void phoc_view_get_geometry (PhocView *v, struct wlr_box *box) { *box = v->geom; }
static PhocOutput *phoc_view_get_output (PhocView *v) { return &outputs[1]; }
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
  return &((PhocOutput *) wlr_output->data)->l;
}
static void
wlr_output_layout_get_box (int layout, struct wlr_output *wlr_output, struct wlr_box *box)
{
  PhocOutput *o = wlr_output->data;
  *box = (struct wlr_box) { o->l.x, o->l.y, o->width, o->height };
}
static void phoc_output_set_fullscreen_view (PhocOutput *o, PhocView *v) { v->fullscreen_view_of = o; }

@KEEP@

static gboolean
view_output_is_phone (PhocOutput *output)
{
  return output && g_str_has_prefix (output->name, "DSI-");
}

static void
phoc_view_move_resize (PhocView *self, double x, double y, guint32 width, guint32 height)
{
  view_keep_in_usable_area (self, &x, &y);
  self->box.x = x;
  self->box.y = y;
}

static void
fullscreen (PhocView *self, PhocOutput *output)
{
  PhocViewPrivate *priv = &self->priv;
  PhocDesktop *desktop = &desktop_;
  struct wlr_box view_geom;

  phoc_view_get_geometry (self, &view_geom);
@BRANCH@
}

/* argv: geom_x geom_y */
int
main (int argc, char **argv)
{
  PhocView view = { { 1.0, NULL }, { atoi (argv[1]), atoi (argv[2]), 1920, 1080 }, { 1300, 300 } };

  outputs[0] = (PhocOutput) { "DSI-1", &wlr_outputs[0], { 0, 30, 477, 990 }, { 0, 0 }, 477, 1059 };
  /* The desktop on a TV with its 48 pixel taskbar at the top */
  outputs[1] = (PhocOutput) { "HEADLESS-5", &wlr_outputs[1], { 0, 48, 1920, 1032 }, { 1100, 0 },
                              1920, 1080 };
  for (int i = 0; i < 2; i++)
    wlr_outputs[i].data = &outputs[i];
  the_view = &view;
  fullscreen (&view, &outputs[1]);
  printf ("%g %g %d %d\n", view.box.x, view.box.y, view.priv.fullscreen_output == &outputs[1],
          view.fullscreen_view_of == &outputs[1]);
  return 0;
}
"""


def branch(after=True):
    """The fullscreen branch's move as 0048 leaves it (after) or as it was before."""
    hunk = ("\n" + PATCH.read_text().split("+++ b/src/view.c\n", 1)[1]).split("\n@@")[1]
    drop, keep = ("-", "+") if after else ("+", "-")
    lines = [l[1:] for l in hunk.splitlines()[1:]
             if l[:1] in (" ", keep) and not l.startswith("-- ")]
    body = "\n".join(lines)
    # The hunk ends inside the branch: it closes with the fullscreen view
    return body.split("  }\n", 1)[0]


@pytest.fixture(scope="module", params=[True, False], ids=["0048", "before"])
def move(request, tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-fullscreen-top")
    src = out / "harness.c"
    src.write_text(HARNESS.replace("@KEEP@", keep_helper())
                   .replace("@BRANCH@", branch(request.param)))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"])

    def move(geom=(0, 0)):
        r = subprocess.run([str(exe), str(geom[0]), str(geom[1])],
                           capture_output=True, text=True, check=True)
        x, y, marked, shown = r.stdout.split()
        return float(x), float(y), marked == "1", shown == "1"
    move.fixed = request.param
    return move


def test_a_fullscreen_window_fills_the_tv_from_its_top(move):
    x, y, marked, shown = move()
    assert marked and shown
    if move.fixed:
        assert (x, y) == (1100, 0)
    else:
        # Before 0048 the taskbar's 48 pixels pushed it down
        assert (x, y) == (1100, 48)


def test_a_client_side_shadow_is_left_outside_the_screen(move):
    x, y, _marked, _shown = move(geom=(24, 24))
    if move.fixed:
        assert (x, y) == (1100 - 24, -24)
    else:
        assert (x, y) == (1100 - 24, 48 - 24)


def test_the_patch_marks_it_before_the_move():
    text = PATCH.read_text()
    assert "+    priv->fullscreen_output = output;\n     phoc_view_move_resize (self," in text
    assert "-    priv->fullscreen_output = output;\n     phoc_output_set_fullscreen_view" in text
    assert "Co-Authored-By" in text
