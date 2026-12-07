# phoc-plinius 0050: the area a window left is drawn anew on every screen it covered.
# view_update_position () and view_update_size () damaged the view before a change through its
# surfaces only, which already have the new size when the client's answer comes in. Firefox
# brought from the desktop on a TV to the phone had its desktop width (1280 px from x 0) for a
# first frame there and reached onto the TV at x 1100; after it narrowed those 180 pixels stayed.
#
# view_damage_former_box () runs here as 0050 adds it, compiled against GLib and wayland-util
# with stand-ins for the output layout and the outputs' damage.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PHOC = PKG / "phoc-plinius"
PATCH = next(PHOC.glob("0050-view-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <math.h>
#include <stdlib.h>
#include <wayland-util.h>

struct wlr_box { int x, y, width, height; };
struct wlr_output { struct wlr_box layout_box; float scale; int width, height; };
typedef struct { struct wl_list link; struct wlr_output *wlr_output; int lx, ly;
                 const char *name; } PhocOutput;
typedef struct { struct wl_list outputs; int layout; } PhocDesktop;
typedef struct { int unused; } PhocServer;

static PhocServer server;
static PhocDesktop desktop;

static PhocServer *phoc_server_get_default (void) { return &server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &desktop; }
static gboolean wlr_box_empty (const struct wlr_box *b) { return !b || b->width <= 0 || b->height <= 0; }
static gboolean
wlr_output_layout_intersects (int layout, struct wlr_output *o, const struct wlr_box *b)
{
  const struct wlr_box *l = &o->layout_box;
  return b->x < l->x + l->width && l->x < b->x + b->width &&
         b->y < l->y + l->height && l->y < b->y + b->height;
}
static void
phoc_utils_scale_box (struct wlr_box *box, float scale)
{
  /* As in phoc's utils.c (scale_length ()) */
  box->width = round ((box->x + box->width) * scale) - round (box->x * scale);
  box->height = round ((box->y + box->height) * scale) - round (box->y * scale);
  box->x = round (box->x * scale);
  box->y = round (box->y * scale);
}
/* As in output.c: clipped to the output's resolution */
static gboolean
phoc_output_damage_box (PhocOutput *o, const struct wlr_box *b)
{
  int x1 = MAX (b->x, 0), y1 = MAX (b->y, 0);
  int x2 = MIN (b->x + b->width, o->wlr_output->width);
  int y2 = MIN (b->y + b->height, o->wlr_output->height);

  if (x2 <= x1 || y2 <= y1)
    return FALSE;
  printf ("%s %d,%d %dx%d\n", o->name, x1, y1, x2 - x1, y2 - y1);
  return TRUE;
}

@CODE@

/* argv: x y width height of the former box; the phone (scale 2.265625) at 0,0, the TV at 1100,0 */
int
main (int argc, char **argv)
{
  struct wlr_output phone = { { 0, 0, 477, 1059 }, 2.265625, 1080, 2400 };
  struct wlr_output tv = { { 1100, 0, 1920, 1080 }, 1.0, 1920, 1080 };
  PhocOutput outputs[] = { { .wlr_output = &phone, 0, 0, "DSI-1" },
                           { .wlr_output = &tv, 1100, 0, "HEADLESS-2" } };
  struct wlr_box before = { atoi (argv[1]), atoi (argv[2]), atoi (argv[3]), atoi (argv[4]) };

  wl_list_init (&desktop.outputs);
  for (int i = 0; i < 2; i++)
    wl_list_insert (desktop.outputs.prev, &outputs[i].link);
  view_damage_former_box (&before);
  return 0;
}
"""


def added_code():
    """view_damage_former_box () as 0050 adds it to view.c."""
    text = PATCH.read_text()
    added = "\n".join(l[1:] for l in text.splitlines() if l.startswith("+") and not l.startswith("+++"))
    start = added.index("static void\nview_damage_former_box")
    return added[start:added.index("/* Plinius former box end */")]


@pytest.fixture(scope="module")
def damage(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-former-box")
    src = out / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", added_code()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0", "wayland-server"], flags=["-lm"])

    def damage(x, y, width, height):
        r = subprocess.run([str(exe), str(x), str(y), str(width), str(height)],
                           capture_output=True, text=True, timeout=30, check=True)
        return r.stdout.splitlines()
    return damage


def test_a_desktop_wide_first_frame_on_the_phone_is_drawn_anew_on_the_tv_too(damage):
    # Firefox's first frame on the phone: 1280 wide from x 0, below the phone's status bar
    assert damage(0, 30, 1280, 990) == ["DSI-1 0,68 1080x2243", "HEADLESS-2 0,30 180x990"]


def test_a_window_that_left_the_tv_is_drawn_anew_there_only(damage):
    # Its box on the TV before it went: in that screen's own coordinates, at its scale of 1
    assert damage(1420, 177, 1280, 774) == ["HEADLESS-2 320,177 1280x774"]


def test_a_window_on_the_phone_alone_is_drawn_anew_at_the_phone_s_scale(damage):
    assert damage(0, 30, 477, 990) == ["DSI-1 0,68 1080x2243"]


def test_an_empty_box_draws_nothing(damage):
    assert damage(0, 0, 0, 0) == []
    assert damage(1200, 100, 500, 0) == []


def test_a_box_in_the_gap_between_the_screens_draws_nothing(damage):
    assert damage(600, 100, 300, 300) == []


def test_both_updates_damage_the_former_box_before_they_change_it():
    text = PATCH.read_text()
    calls = re.findall(r"   phoc_view_damage_whole \(self\);\n\+  view_damage_former_box \(&before\);\n"
                       r"   self->box\.(\w+) = ", text)
    assert calls == ["x", "width"]
    assert "Co-Authored-By" in text


def test_pkgbuild_applies_it_after_0049_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0049") + 1] == "0050"
    assert PATCH.name in pkgbuild
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 20
