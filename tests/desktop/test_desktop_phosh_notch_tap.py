# phosh-plinius 0135: only a tap on and around the notch opens the notch search, not a swipe down
# that starts there. The folded bar follows the finger while it is pulled down, so the click
# gesture alone took such a swipe for a tap.
#
# is_on_notch (), on_click_gesture_pressed (), is_notch_tap (), released_cb () and
# phosh_top_panel_dragged () of the prepared top-panel.c are compiled for the host against small
# stand-ins: a fake clock, the drag state of the surface and a counter for "notch-tapped".

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0135-top-panel-*.patch"))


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


def test_pkgbuild_applies_the_patch_after_the_keypad_shuffle():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0134") + 1] == "0135"
    assert PATCH.name in pkgbuild


HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct _GtkWidget GtkWidget;
typedef struct _GtkGestureMultiPress GtkGestureMultiPress;
typedef struct _PhoshLayoutManager PhoshLayoutManager;
typedef struct _PhoshDragSurface PhoshDragSurface;
typedef struct { int x, y, width, height; } GdkRectangle;
@ENUMS@
#define PHOSH_TOP_BAR_HEIGHT 32

typedef struct {
  PhoshTopPanelState state;
  gboolean           on_lockscreen;
  gboolean           notch_tap_armed;
  gint64             notch_press_time;
  GtkWidget         *menu_system;
  GtkWidget         *arrow;
  void              *background;
} PhoshTopPanel;

static PhoshDragSurfaceState drag_state;
static gint64 now;
static gboolean has_notch = TRUE, touch = TRUE, menu_visible;
static int taps, activated, popdowns;

#define PHOSH_TOP_PANEL(s) ((PhoshTopPanel *) (s))
#define PHOSH_DRAG_SURFACE(s) ((PhoshDragSurface *) (s))
#define GTK_WIDGET(w) ((GtkWidget *) (w))
#define GTK_GESTURE_SINGLE(g) (g)
#define GTK_POPOVER(w) (w)
#define GTK_WINDOW(w) (w)
#define PHOSH_ARROW(w) (w)
#define g_get_monotonic_time() (now)

static void *phosh_shell_get_default (void) { return NULL; }
static PhoshLayoutManager *phosh_shell_get_layout_manager (void *shell) { return NULL; }
/* The notch of the phone's bar: 200 px wide in the middle of 1080 */
static gboolean
phosh_layout_manager_get_top_bar_notch (PhoshLayoutManager *lm, GdkRectangle *notch)
{
  if (has_notch)
    *notch = (GdkRectangle) { .x = 440, .y = 0, .width = 200, .height = 32 };
  return has_notch;
}
static int gtk_widget_get_allocated_width (GtkWidget *w) { return 1080; }
static PhoshDragSurfaceState phosh_drag_surface_get_drag_state (PhoshDragSurface *s) { return drag_state; }
static gboolean gtk_widget_is_visible (GtkWidget *w) { return menu_visible; }
static void gtk_popover_popdown (GtkWidget *w) { popdowns++; menu_visible = FALSE; }
static gboolean phosh_util_gesture_is_touch (GtkGestureMultiPress *g) { return touch; }
static void gtk_window_get_size (void *w, int *width, int *height) { *width = 1080; *height = 600; }
static void phosh_arrow_set_progress (GtkWidget *a, double p) {}
static void phosh_top_panel_bg_set_transparency (void *bg, double t) {}

enum { ACTIVATED, NOTCH_TAPPED, N_SIGNALS };
static guint signals[N_SIGNALS] = { 1, 2 };
#define g_signal_emit(obj, sig, detail) ((sig) == signals[NOTCH_TAPPED] ? taps++ : activated++)

@CODE@

int
main (int argc, char **argv)
{
  PhoshTopPanel panel = { .state = PHOSH_TOP_PANEL_STATE_FOLDED };

  drag_state = PHOSH_DRAG_SURFACE_STATE_FOLDED;
  for (int i = 1; i < argc; i++) {
    const char *a = argv[i];

    if (g_str_has_prefix (a, "press:"))
      on_click_gesture_pressed (&panel, 1, atof (a + 6), 10);
    else if (g_str_has_prefix (a, "press2:"))
      on_click_gesture_pressed (&panel, 2, atof (a + 7), 10);
    else if (g_str_has_prefix (a, "release:"))
      released_cb (&panel, 1, atof (a + 8), 10, NULL);
    else if (g_str_has_prefix (a, "wait:"))
      now += atoi (a + 5) * G_TIME_SPAN_MILLISECOND;
    else if (g_str_equal (a, "dragged"))
      phosh_top_panel_dragged ((PhoshDragSurface *) &panel, -100);
    else if (g_str_equal (a, "state:dragged"))
      drag_state = PHOSH_DRAG_SURFACE_STATE_DRAGGED;
    else if (g_str_equal (a, "state:animated"))
      drag_state = PHOSH_DRAG_SURFACE_STATE_ANIMATED;
    else if (g_str_equal (a, "state:folded"))
      drag_state = PHOSH_DRAG_SURFACE_STATE_FOLDED;
    else if (g_str_equal (a, "unfolded"))
      panel.state = PHOSH_TOP_PANEL_STATE_UNFOLDED;
    else if (g_str_equal (a, "lockscreen"))
      panel.on_lockscreen = TRUE;
    else if (g_str_equal (a, "mouse"))
      touch = FALSE;
    else if (g_str_equal (a, "menu"))
      menu_visible = TRUE;
    else if (g_str_equal (a, "no-notch"))
      has_notch = FALSE;
    else
      return 2;
  }
  printf ("taps=%d activated=%d popdowns=%d\n", taps, activated, popdowns);
  return 0;
}
"""


@pytest.fixture(scope="module")
def panel(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("notch-tap")
    text = (prepared / "src/top-panel.c").read_text()
    enums = (block((prepared / "src/top-panel.h").read_text(), "typedef enum {",
                   "} PhoshTopPanelState;") + "\n" +
             block((prepared / "src/drag-surface.h").read_text(),
                   "typedef enum _PhoshDragSurfaceState {", "} PhoshDragSurfaceState;"))
    code = (block(text, "/* Plinius: how far next to the notch a tap still counts",
                  "g_signal_emit (self, signals[NOTCH_TAPPED], 0);\n}\n") + "\n" +
            block(text, "static double\nease_in_quintic",
                  "phosh_top_panel_bg_set_transparency (self->background, transparency);\n}\n"))
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@ENUMS@", enums).replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"])


def run(program, *steps):
    r = subprocess.run([str(program), *steps], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return {k: int(v) for k, v in (w.split("=") for w in r.stdout.split())}


def taps(program, *steps):
    return run(program, *steps)["taps"]


def test_a_tap_on_the_notch_opens_the_search(panel):
    assert taps(panel, "press:540", "wait:80", "release:540") == 1


def test_a_tap_just_next_to_the_notch_counts_too(panel):
    # 32 px either side of the notch (440 … 640)
    assert taps(panel, "press:410", "release:410") == 1
    assert taps(panel, "press:670", "release:670") == 1


def test_a_tap_elsewhere_on_the_bar_does_not(panel):
    assert taps(panel, "press:100", "release:100") == 0
    assert taps(panel, "press:1000", "release:1000") == 0


def test_a_swipe_down_from_the_notch_does_not(panel):
    # The compositor drags the bar: the finger stays at the same place within the bar
    assert taps(panel, "press:540", "wait:30", "state:dragged", "dragged", "wait:200",
                "release:540") == 0


def test_a_swipe_that_only_moved_the_bar_does_not(panel):
    # The bar moved (dragged) but the compositor's state is already folded again on release
    assert taps(panel, "press:540", "dragged", "release:540") == 0


def test_a_swipe_still_dragging_on_release_does_not(panel):
    # Drag state reached the panel, but no margin yet
    assert taps(panel, "press:540", "state:dragged", "release:540") == 0
    assert taps(panel, "press:540", "state:animated", "release:540") == 0


def test_the_next_tap_after_a_swipe_counts_again(panel):
    assert taps(panel, "press:540", "state:dragged", "dragged", "release:540", "state:folded",
                "press:540", "release:540") == 1


def test_a_long_press_does_not(panel):
    assert taps(panel, "press:540", "wait:500", "release:540") == 1
    assert taps(panel, "press:540", "wait:501", "release:540") == 0


def test_press_and_release_both_on_the_notch(panel):
    # Pressed beside, let go on the notch, and the other way round
    assert taps(panel, "press:100", "release:540") == 0
    assert taps(panel, "press:540", "release:100") == 0


def test_a_release_without_a_press_does_not(panel):
    assert taps(panel, "release:540") == 0
    # One press, one tap: a second release finds nothing armed
    assert taps(panel, "press:540", "release:540", "release:540") == 1


def test_the_second_press_of_a_double_tap_does_not(panel):
    assert taps(panel, "press:540", "release:540", "press2:540", "release:540") == 1


def test_not_on_the_unfolded_panel_or_the_lock_screen(panel):
    assert taps(panel, "unfolded", "press:540", "release:540") == 0
    assert taps(panel, "lockscreen", "press:540", "release:540") == 0


def test_without_a_notch_the_middle_of_the_bar_counts(panel):
    # 80 px in the middle of 1080 (500 … 580) and 32 px either side
    assert taps(panel, "no-notch", "press:470", "release:470") == 1
    assert taps(panel, "no-notch", "press:460", "release:460") == 0


def test_an_open_system_menu_is_closed_first(panel):
    r = run(panel, "menu", "press:540", "release:540")
    assert r == {"taps": 0, "activated": 0, "popdowns": 1}


def test_the_mouse_activates_the_panel_instead(panel):
    r = run(panel, "mouse", "press:540", "release:540")
    assert r == {"taps": 0, "activated": 1, "popdowns": 0}


def test_dragged_and_animated_states_disarm_and_the_press_is_connected(prepared):
    text = (prepared / "src/top-panel.c").read_text()
    case = block(text, "  case PHOSH_DRAG_SURFACE_STATE_ANIMATED:\n"
                       "  case PHOSH_DRAG_SURFACE_STATE_DRAGGED:\n", "break;")
    assert "self->notch_tap_armed = FALSE;" in case
    init = block(text, "gtk_widget_init_template (GTK_WIDGET (self));", "G_CONNECT_SWAPPED);")
    assert '"pressed"' in init and "on_click_gesture_pressed" in init
