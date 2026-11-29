# phoc-plinius 0042, with the desktop on a TV and plinius-remote as its touchpad on the phone:
# - a touch on the remote's window does not count as the user being on the phone, so a window
#   opened meanwhile from the desktop opens on the TV (the click the touchpad makes counts);
# - a floating window that answers with another size than asked for stays below the TV's bar
#   (Firefox brought over from the phone in its phone size came to lie under it).
# The code 0042 adds runs here as it is in the patch, compiled against GLib with stand-ins.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PATCH = next((PKG / "phoc-plinius").glob("0042-cursor-view-*.patch"))

PRESS_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { gboolean has_last_press; double last_press_lx, last_press_ly; } PhocSeat;
typedef struct { PhocSeat *seat; } PhocCursor;
typedef struct { const char *app_id; double x, y, w, h; } PhocView;
typedef struct { int unused; } PhocServer;
typedef struct { int unused; } PhocDesktop;

static PhocServer server;
static PhocDesktop desktop;
/* The remote's window on the phone, Firefox on the TV at 1100,0 */
static PhocView views[] = { { "org.plinius.Remote.Desktop", 0, 0, 477, 1059 },
                            { "firefox", 1300, 100, 800, 600 } };

static PhocServer *phoc_server_get_default (void) { return &server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &desktop; }
static const char *phoc_view_get_app_id (PhocView *v) { return v->app_id; }
static gboolean
phoc_server_keeps_keyboard_elsewhere (PhocServer *s, const char *app_id)
{
  return app_id && strcmp (app_id, "org.plinius.Remote.Desktop") == 0;
}
static void *
phoc_desktop_wlr_surface_at (PhocDesktop *d, double lx, double ly, double *sx, double *sy,
                             PhocView **view)
{
  for (guint i = 0; i < G_N_ELEMENTS (views); i++) {
    PhocView *v = &views[i];
    if (lx >= v->x && lx < v->x + v->w && ly >= v->y && ly < v->y + v->h) {
      *sx = lx - v->x;
      *sy = ly - v->y;
      *view = v;
      return v;
    }
  }
  return NULL;
}

@HELPER@

/* argv: pairs of x y, pressed one after the other; prints the remembered press */
int
main (int argc, char **argv)
{
  PhocSeat seat = { FALSE, -1, -1 };
  PhocCursor cursor = { &seat };

  for (int i = 1; i + 1 < argc; i += 2)
    cursor_remember_press (&cursor, atof (argv[i]), atof (argv[i + 1]));
  if (seat.has_last_press)
    printf ("%g %g\n", seat.last_press_lx, seat.last_press_ly);
  else
    printf ("none\n");
  return 0;
}
"""

POSITION_HARNESS = r"""
#include <glib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct { int x, y; } PhocView;

static double bar = 42;

/* Stand-in for 0041's view_keep_in_usable_area(): the top below the bar, x as it is */
static void
view_keep_in_usable_area (PhocView *self, double *x, double *y)
{
  if (*y < bar)
    *y = bar;
}

static void
position (PhocView *self, int x, int y)
{
@ADDED@
  self->x = x;
  self->y = y;
}

/* argv: x y bar; prints where the view comes to lie */
int
main (int argc, char **argv)
{
  PhocView view = { 0, 0 };

  bar = atof (argv[3]);
  position (&view, atoi (argv[1]), atoi (argv[2]));
  printf ("%d %d\n", view.x, view.y);
  return 0;
}
"""


def file_part(name):
    return PATCH.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]


def press_helper():
    """The function 0042 adds in front of phoc_cursor_press_button()."""
    hunk = ("\n" + file_part("src/cursor.c")).split("\n@@")[1]
    return "\n".join(l[1:] for l in hunk.splitlines()[1:] if l.startswith("+"))


def position_lines():
    """The lines 0042 adds at the top of view_update_position()."""
    hunk = next(h for h in ("\n" + file_part("src/view.c")).split("\n@@")
                if "view_update_position (PhocView *self" in h)
    return "\n".join(l[1:] for l in hunk.splitlines()[1:] if l.startswith("+"))


def run(exe, *args):
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, check=True)
    return r.stdout.strip()


@pytest.fixture(scope="module")
def press(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-remote-press")
    src = out / "harness.c"
    src.write_text(PRESS_HARNESS.replace("@HELPER@", press_helper()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"])
    return lambda *points: run(exe, *[c for p in points for c in p])


@pytest.fixture(scope="module")
def position(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-update-position")
    src = out / "harness.c"
    src.write_text(POSITION_HARNESS.replace("@ADDED@", position_lines()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"], flags=["-lm"])
    return lambda x, y, bar=42: tuple(int(v) for v in run(exe, x, y, bar).split())


def test_a_touch_on_the_remote_leaves_the_press_on_the_tv(press):
    # The touchpad's click lands on the TV, then the finger goes on moving on the phone
    assert press((1500, 300), (200, 500), (210, 520)) == "1500 300"


def test_before_any_other_press_a_touch_on_the_remote_counts_as_none(press):
    assert press((200, 500)) == "none"


def test_other_presses_count_wherever_they_are(press):
    assert press((1500, 300), (600, 1500)) == "600 1500"     # the phone, off the remote
    assert press((200, 500), (1400, 200)) == "1400 200"      # on Firefox
    assert press((1400, 200), (2500, 900)) == "2500 900"     # the TV's empty desktop


def test_an_answer_with_another_size_does_not_put_the_window_under_the_bar(position):
    # Asked for 1582x875 at y 82, Firefox committed 942 high: its bottom edge stayed, y 15
    assert position(2417, 15) == (2417, 42)


def test_a_position_below_the_bar_stays(position):
    assert position(2417, 82) == (2417, 82)
    assert position(1300, 42) == (1300, 42)


def test_a_fraction_rounds_down_the_screen_not_under_the_bar(position):
    assert position(1300, 10, bar=42.4) == (1300, 43)


def test_both_presses_and_touches_go_through_it():
    text = PATCH.read_text()
    assert "+  if (state == WLR_BUTTON_PRESSED)\n+    cursor_remember_press (self, lx, ly);" in text
    touch = file_part("src/cursor.c").split("phoc_cursor_handle_touch_down", 1)[1]
    assert "+  cursor_remember_press (self, lx, ly);" in touch
    assert "-  seat->has_last_press = TRUE;" in touch
    # No other place sets the press any more: the helper is the only one
    assert press_helper().count("seat->has_last_press = TRUE;") == 1


def test_the_setting_says_so_and_the_patch_is_complete():
    text = PATCH.read_text()
    schema = file_part("data/mobi.phosh.phoc.gschema.xml")
    assert "+        A touch on them does not count as working on their screen" in schema
    assert re.search(r"\+#include <math.h>\n #include <wlr/types/wlr_subcompositor.h>",
                     file_part("src/view.c"))
    assert "Co-Authored-By" in text
    pkgbuild = (PKG / "phoc-plinius" / "PKGBUILD").read_text()
    assert pkgbuild.count(PATCH.name) == 2       # in source=() and applied in prepare()
