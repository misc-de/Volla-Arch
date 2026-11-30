# phoc-plinius 0049: a floating window on a second screen (the desktop on a TV) that sizes itself
# below a desktop's size or beyond the usable area is asked for a size in between. Firefox
# restoring a session opened its windows in the phone's size it keeps, or larger than the screen,
# and ignored the first configure. The user's own resizing stays, dialogs keep their size, and
# after three asks the app's own size does. The functions 0049 adds to view.c run here as they
# are in the patch, compiled against GLib with stand-ins for the layout, the outputs and the view.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PATCH = next((PKG / "phoc-plinius").glob("0049-view-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct wlr_box { int x, y, width, height; };
struct wlr_output { void *data; };
typedef struct { const char *name; struct wlr_output *wlr_output; struct wlr_box usable_area;
                 struct wlr_box layout; } PhocOutput;
typedef struct { double scale; guint desktop_size_asks; gboolean user_sized; } PhocViewPrivate;
typedef struct { PhocViewPrivate priv; struct wlr_box box, geom; gboolean configure_pending,
                 floating, mapped; void *parent; int output; int asked; struct wlr_box ask; }
  PhocView;
typedef struct { int layout; } PhocDesktop;

#define VIEW_DESKTOP_MIN_WIDTH_SHARE  (2.0 / 3.0)
#define VIEW_DESKTOP_MIN_HEIGHT_SHARE (3.0 / 4.0)

static PhocDesktop desktop_;
static struct wlr_output wlr_outputs[2];
static PhocOutput outputs[2];

static void *phoc_server_get_default (void) { return NULL; }
static PhocDesktop *phoc_server_get_desktop (void *server) { return &desktop_; }
static PhocViewPrivate *phoc_view_get_instance_private (PhocView *v) { return &v->priv; }
static gboolean phoc_view_is_floating (PhocView *v) { return v->floating; }
static gboolean phoc_view_is_mapped (PhocView *v) { return v->mapped; }
static void phoc_view_get_geometry (PhocView *v, struct wlr_box *box) { *box = v->geom; }
static PhocOutput *phoc_view_get_output (PhocView *v) { return v->output < 0 ? NULL : &outputs[v->output]; }
static gboolean wlr_box_empty (const struct wlr_box *b) { return b->width <= 0 || b->height <= 0; }
static void
wlr_output_layout_get_box (int layout, struct wlr_output *wlr_output, struct wlr_box *box)
{
  *box = ((PhocOutput *) wlr_output->data)->layout;
}
static gboolean
view_output_is_phone (PhocOutput *output)
{
  return output && g_str_has_prefix (output->name, "DSI-");
}
static void
phoc_view_move_resize (PhocView *self, double x, double y, guint32 width, guint32 height)
{
  self->asked++;
  self->ask = (struct wlr_box) { x, y, width, height };
}

@FUNCTIONS@

/* argv: x y width height [flags…]: pending user dialog phone none unmapped tiled
 *       noarea gone geom asks=N scale=S */
int
main (int argc, char **argv)
{
  PhocView view = { { 1.0, 0, FALSE }, { atoi (argv[1]), atoi (argv[2]), atoi (argv[3]),
                    atoi (argv[4]) }, { 0, 0, 0, 0 }, FALSE, TRUE, TRUE, NULL, 1 };

  outputs[0] = (PhocOutput) { "DSI-1", &wlr_outputs[0], { 0, 30, 477, 990 }, { 0, 0, 477, 1059 } };
  /* The desktop on a TV with its 48 pixel taskbar at the top */
  outputs[1] = (PhocOutput) { "HEADLESS-9", &wlr_outputs[1], { 0, 48, 1920, 1032 },
                              { 1100, 0, 1920, 1080 } };
  for (int i = 0; i < 2; i++)
    wlr_outputs[i].data = &outputs[i];

  for (int i = 5; i < argc; i++) {
    if (!strcmp (argv[i], "pending")) view.configure_pending = TRUE;
    else if (!strcmp (argv[i], "user")) view_set_user_sized (&view);
    else if (!strcmp (argv[i], "dialog")) view.parent = &view;
    else if (!strcmp (argv[i], "phone")) view.output = 0;
    else if (!strcmp (argv[i], "none")) view.output = -1;
    else if (!strcmp (argv[i], "unmapped")) view.mapped = FALSE;
    else if (!strcmp (argv[i], "tiled")) view.floating = FALSE;
    else if (!strcmp (argv[i], "noarea")) outputs[1].usable_area = (struct wlr_box) { 0, 0, 0, 0 };
    else if (!strcmp (argv[i], "gone")) outputs[1].layout = (struct wlr_box) { 0, 0, 0, 0 };
    else if (!strcmp (argv[i], "geom")) view.geom = (struct wlr_box) { 26, 23, 0, 0 };
    else if (!strncmp (argv[i], "asks=", 5)) view.priv.desktop_size_asks = atoi (argv[i] + 5);
    else if (!strncmp (argv[i], "scale=", 6)) view.priv.scale = atof (argv[i] + 6);
    else return 2;
  }
  view_keep_desktop_size (&view);
  if (view.asked)
    printf ("%d %d %d %d %u\n", view.ask.x, view.ask.y, view.ask.width, view.ask.height,
            view.priv.desktop_size_asks);
  else
    printf ("-\n");
  return 0;
}
"""

# Usable area of the TV: x 1100–3020, y 48–1080 (1920×1032); a desktop's size 1280×774
MIN_W, MIN_H = 1280, 774


def functions():
    """view_keep_desktop_size() and view_set_user_sized() as 0049 adds them to view.c."""
    text = PATCH.read_text().split("+++ b/src/view.c\n", 1)[1].split("\ndiff --git", 1)[0]
    added = "\n".join(l[1:] for l in text.splitlines() if l.startswith("+"))
    start = added.index("/* How often a window that keeps")
    end = added.index("\nvoid\nview_update_position") if "view_update_position" in added \
        else len(added)
    return added[start:end]


@pytest.fixture(scope="module")
def keep(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-desktop-size")
    src = out / "harness.c"
    src.write_text(HARNESS.replace("@FUNCTIONS@", functions()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"])

    def keep(x, y, width, height, *flags):
        r = subprocess.run([str(exe), str(x), str(y), str(width), str(height), *flags],
                           capture_output=True, text=True, check=True)
        if r.stdout.strip() == "-":
            return None
        return tuple(int(v) for v in r.stdout.split())
    return keep


def test_a_window_in_the_phone_s_size_gets_a_desktop_s_size_in_place(keep):
    # Firefox restoring 498×1084 at the top left of the TV: wider and as high as the screen allows
    assert keep(1100, 48, 498, 1084) == (1100, 48, MIN_W, 1032, 1)
    # Narrow only: the height stays
    assert keep(1300, 100, 476, 900) == (1300, 100, MIN_W, 900, 1)


def test_a_window_larger_than_the_screen_is_fitted_and_centered(keep):
    # 1953×1103 at 1112,60 reached past the screen's edges
    assert keep(1112, 60, 1953, 1103) == (1100, 48, 1920, 1032, 1)


def test_a_box_that_no_longer_fits_comes_centered(keep):
    w, h = MIN_W, MIN_H
    assert keep(2500, 600, 400, 400) == (1100 + (1920 - w) // 2, 48 + (1032 - h) // 2, w, h, 1)


def test_the_client_side_shadow_is_left_around_the_window(keep):
    # The surface starts 26/23 pixels before the window geometry
    assert keep(1100 - 26, 48 - 23, 498, 1084, "geom") == (1100 - 26, 48 - 23, MIN_W, 1032, 1)


def test_a_fitting_window_is_left_alone(keep):
    assert keep(1100, 48, 1920, 1032) is None
    assert keep(1300, 200, MIN_W, MIN_H) is None


@pytest.mark.parametrize("flag", ["pending", "user", "dialog", "phone", "none", "unmapped",
                                  "tiled", "gone", "asks=3"])
def test_others_are_left_alone(keep, flag):
    # A configure still out, the user's own size, a dialog, the phone's panel, no screen, not
    # shown yet, maximized/tiled/fullscreen, a screen out of the layout, three asks done
    assert keep(1100, 48, 498, 1084, flag) is None


def test_the_third_ask_is_the_last(keep):
    assert keep(1100, 48, 498, 1084, "asks=2") == (1100, 48, MIN_W, 1032, 3)


def test_without_a_usable_area_the_whole_screen_counts(keep):
    assert keep(1100, 0, 498, 1084, "noarea") == (1100, 0, 1280, 1080, 1)


def test_a_zero_scale_counts_as_one(keep):
    assert keep(1100 - 26, 48 - 23, 498, 1084, "geom", "scale=0") == (1100 - 26, 25, MIN_W, 1032, 1)


def test_commit_and_resize_hook_it_in():
    text = PATCH.read_text()
    assert re.search(r"   view_ask_float_size_again \(view\);\n\+  view_keep_desktop_size \(view\);",
                     text)
    assert re.search(r"   phoc_cursor_set_mode \(cursor, PHOC_CURSOR_RESIZE\);\n"
                     r"\+  view_set_user_sized \(view\);", text)
    # A new placement on the screen starts over
    assert re.search(r"\+  priv->desktop_size_asks = 0;\n\+  priv->user_sized = FALSE;", text)
    assert "Co-Authored-By" in text
