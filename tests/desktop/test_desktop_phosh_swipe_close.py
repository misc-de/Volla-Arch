# phosh-plinius 0146: with a quick setting's status page open (or many notifications) the
# content of the unfolded panel scrolls, and only the handle at the very bottom drags the panel
# (calc_drag_handle_offset () gives 0). A swipe up that starts with the content already scrolled
# to its end closes the panel ("setting-done", which the top panel folds on).
#
# content_scrolls (), on_swipe_close_begin (), on_swipe_close_update () and setup_swipe_close ()
# of the prepared settings.c are compiled for the host against GTK's own headers; the widgets'
# sizes, the scroll position and the signal are stand-ins.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0146-settings-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def test_pkgbuild_applies_the_patch_after_the_camera_button():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0145") + 1] == "0146"
    assert PATCH.name in pkgbuild


HARNESS = r"""
#include <gtk/gtk.h>
#include <stdio.h>
#include <string.h>

typedef struct {
  gboolean    on_lockscreen;
  GtkBox     *box;
  GtkWidget  *scrolled_window;
  GtkGesture *swipe_close;
  gboolean    swipe_at_end;
} PhoshSettings;

enum { SETTING_DONE, N_SIGNALS };
static guint signals[N_SIGNALS];

/* The content (box) and the visible part of it (scrolled window, adjustment's page) */
static int box_height = 2000, view_height = 1500;
static double value;
static int done, claimed;

static int
height (void *widget)
{
  return widget == (void *) &box_height ? box_height : view_height;
}

/* Stand-ins only: setup_swipe_close () is compiled against GTK, never run */
#undef GTK_WIDGET
#define GTK_WIDGET(w) ((GtkWidget *) (w))
#undef GTK_SCROLLED_WINDOW
#define GTK_SCROLLED_WINDOW(w) ((GtkScrolledWindow *) (w))
#define gtk_widget_get_allocated_height(w) height ((void *) (w))
#define gtk_scrolled_window_get_vadjustment(sw) ((GtkAdjustment *) &value)
#define gtk_adjustment_get_value(a) (value)
#define gtk_adjustment_get_upper(a) ((double) box_height)
#define gtk_adjustment_get_page_size(a) ((double) view_height)
#define gtk_gesture_set_state(g, s) ((void) (claimed += (s) == GTK_EVENT_SEQUENCE_CLAIMED))
#define g_signal_emit(instance, id, detail) ((void) (done += (id) == signals[SETTING_DONE]))

@CODE@

int
main (int argc, char **argv)
{
  PhoshSettings s = { .box = (GtkBox *) &box_height, .scrolled_window = (GtkWidget *) &view_height };
  GtkGesture *gesture = (GtkGesture *) &s; /* only handed on */
  void (*setup) (PhoshSettings *) = setup_swipe_close;

  (void) setup;
  for (int i = 1; i < argc; i++) {
    double x, y;

    if (!strcmp (argv[i], "lockscreen"))
      s.on_lockscreen = TRUE;
    else if (sscanf (argv[i], "content:%d", &box_height) == 1)
      ;
    else if (sscanf (argv[i], "view:%d", &view_height) == 1)
      ;
    else if (sscanf (argv[i], "scrolled:%lf", &value) == 1)
      ;
    else if (!strcmp (argv[i], "begin"))
      on_swipe_close_begin (&s, 100, 1000);
    else if (sscanf (argv[i], "move:%lf,%lf", &x, &y) == 2)
      on_swipe_close_update (&s, x, y, gesture);
    else
      return 2;
  }
  printf ("done=%d claimed=%d\n", done, claimed);
  return 0;
}
"""


@pytest.fixture(scope="module")
def swipe(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("swipe-close")
    text = (prepared / "src/settings.c").read_text()
    code = block(text, "#define SWIPE_CLOSE_DISTANCE",
                 "G_CALLBACK (on_swipe_close_update), self, G_CONNECT_SWAPPED);\n}\n")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gtk+-3.0"])


def run(program, *steps):
    r = subprocess.run([str(program), *steps], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return {k: int(v) for k, v in (w.split("=") for w in r.stdout.split())}


# 2000 px of content in a view of 1500: scrolled to its end at 500
AT_END = "scrolled:500"


def test_a_swipe_up_at_the_end_closes_the_panel(swipe):
    assert run(swipe, AT_END, "begin", "move:0,-20", "move:3,-60") == {"done": 1, "claimed": 1}


def test_not_before_60_px(swipe):
    assert run(swipe, AT_END, "begin", "move:0,-59") == {"done": 0, "claimed": 0}


def test_one_close_per_swipe(swipe):
    assert run(swipe, AT_END, "begin", "move:0,-80", "move:0,-300")["done"] == 1


def test_a_swipe_that_scrolls_the_content_only_scrolls(swipe):
    # Not at the end when it starts: the content scrolls up to its end, the panel stays
    assert run(swipe, "scrolled:0", "begin", "move:0,-300")["done"] == 0
    assert run(swipe, "scrolled:498", "begin", "move:0,-300")["done"] == 0
    # The content reached its end during the swipe: still the same swipe
    assert run(swipe, "scrolled:200", "begin", AT_END, "move:0,-300")["done"] == 0


def test_the_last_pixel_counts_as_the_end(swipe):
    assert run(swipe, "scrolled:499", "begin", "move:0,-100")["done"] == 1


def test_the_next_swipe_at_the_end_closes(swipe):
    assert run(swipe, "scrolled:200", "begin", "move:0,-300", AT_END, "begin",
               "move:0,-100")["done"] == 1


def test_a_swipe_down_or_sideways_does_not(swipe):
    assert run(swipe, AT_END, "begin", "move:0,200")["done"] == 0
    # More sideways than twice up: a slider or a notification swiped away
    assert run(swipe, AT_END, "begin", "move:60,-100")["done"] == 0
    assert run(swipe, AT_END, "begin", "move:-60,-120")["done"] == 1


def test_content_that_fits_is_left_to_the_compositor(swipe):
    # The whole area below the quick settings drags the panel there already
    assert run(swipe, "content:1500", "begin", "move:0,-300")["done"] == 0
    assert run(swipe, "content:900", "begin", "move:0,-300")["done"] == 0


def test_not_on_the_lock_screen(swipe):
    assert run(swipe, "lockscreen", AT_END, "begin", "move:0,-300")["done"] == 0


def test_the_gesture_is_set_up_and_freed(prepared):
    text = (prepared / "src/settings.c").read_text()
    init = block(text, "phosh_settings_init (PhoshSettings *self)\n{", "\n}\n")
    assert "setup_swipe_close (self);" in init
    dispose = block(text, "phosh_settings_dispose (GObject *object)\n{", "\n}\n")
    assert "g_clear_object (&self->swipe_close);" in dispose
    setup = block(text, "setup_swipe_close (PhoshSettings *self)\n{", "\n}\n")
    # Touch only, ahead of the content (capture), without taking the touch from it
    assert "gtk_gesture_single_set_touch_only" in setup and "GTK_PHASE_CAPTURE" in setup
