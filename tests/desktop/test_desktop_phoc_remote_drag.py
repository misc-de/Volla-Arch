# phoc-plinius 0044: with the desktop on a TV, plinius-remote is a touchpad on the phone. Its finger
# stays on the phone's screen while the button it makes drags a window on the TV. phoc took that
# finger for the one moving the window, so the window followed the pointer and the finger in turn
# and jumped between two places with every frame.
#
# A move or resize now remembers the touch that began it (seat.c: seat_grab_touch_id ()), and only
# that touch drives it and ends it (cursor.c: the cursor's part of a touch motion, the touch up,
# phoc_cursor_set_mode () and phoc_cursor_set_grab_touch_id ()). Each is compiled for the host as it
# is in the prepared tree, against GLib with small stand-ins for wlroots and the rest of phoc.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "phoc-plinius"
PATCH = next(PHOC.glob("0044-seat-cursor-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_pkgbuild_applies_it_after_0043_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0043") + 1] == "0044"
    assert PATCH.name in pkgbuild
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 16


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-drag")
    try:
        r = run_prepare("phoc-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc" / "src"


# ---------------------------------------------------------------------------------------------
# seat.c: which touch, if any, begins a move or resize

SEAT_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct { gint32 touch_id; } PhocSeat;
typedef struct { guint32 last_button_serial, last_touch_serial; } PhocSeatPrivate;
static PhocSeatPrivate seat_priv;
static PhocSeatPrivate *phoc_seat_get_instance_private (PhocSeat *s) { return &seat_priv; }

@CODE@

/* argv: the seat's touch (-1: none), the last button serial, the last touch serial */
int
main (int argc, char **argv)
{
  PhocSeat seat = { atoi (argv[1]) };

  seat_priv.last_button_serial = atoi (argv[2]);
  seat_priv.last_touch_serial = atoi (argv[3]);
  printf ("%d\n", seat_grab_touch_id (&seat));
  return 0;
}
"""


@pytest.fixture(scope="module")
def seat(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("seat")
    code = block((prepared / "seat.c").read_text(), "static int32_t\nseat_grab_touch_id",
                 "/* Plinius grab end */")
    src = d / "harness.c"
    src.write_text(SEAT_HARNESS.replace("@CODE@", code.replace("int32_t", "gint32")))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_the_remote_s_button_after_its_finger_begins_a_pointer_move(seat):
    # Finger down on the remote's window (touch serial 10), then its button (serial 12)
    assert run(seat, "3", "12", "10") == "-1"


def test_a_finger_on_a_window_s_title_bar_begins_a_touch_move(seat):
    assert run(seat, "3", "12", "15") == "3"


def test_without_a_finger_on_the_screen_it_is_the_pointer(seat):
    assert run(seat, "-1", "12", "15") == "-1"
    assert run(seat, "-1", "0", "0") == "-1"


def test_a_touch_before_any_button_begins_a_touch_move(seat):
    assert run(seat, "0", "0", "4") == "0"


def test_both_begin_move_and_begin_resize_ask_it(prepared):
    text = (prepared / "seat.c").read_text()
    # A resize also marks the window as sized by the user (0049) before the grab
    for mode, between in (("PHOC_CURSOR_MOVE", ""),
                          ("PHOC_CURSOR_RESIZE", "  view_set_user_sized (view);\n")):
        assert (f"  int32_t touch_id = seat_grab_touch_id (seat);\n\n"
                f"  phoc_cursor_set_mode (cursor, {mode});\n"
                f"{between}"
                f"  phoc_cursor_set_grab_touch_id (cursor, touch_id);\n"
                f"  if (touch_id != -1)\n"
                f"    wlr_cursor_warp (cursor->cursor, NULL, seat->touch_x, seat->touch_y);\n") in text


# ---------------------------------------------------------------------------------------------
# cursor.c: what a touch does to a move or resize

CURSOR_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef enum {
  PHOC_CURSOR_PASSTHROUGH = 0,
  PHOC_CURSOR_MOVE = 1,
  PHOC_CURSOR_RESIZE = 2,
} PhocCursorMode;

struct wlr_cursor { double x, y; };
struct wlr_touch_point { void *surface; };
struct wlr_touch_up_event { guint32 time_msec; gint32 touch_id; };
struct wlr_touch_motion_event { guint32 time_msec; gint32 touch_id; };
typedef struct { int touch_id; double lx, ly; } PhocTouchPoint;
typedef struct { void *seat; gint32 touch_id; double touch_x, touch_y; void *drag_icon; } PhocSeat;
typedef struct { struct wlr_cursor *cursor; PhocSeat *seat; } PhocCursor;
typedef struct {
  struct { void *view; } view_state;
  PhocCursorMode mode;
  gint32 grab_touch_id;
} PhocCursorPrivate;

#define PHOC_IS_CURSOR(o) ((o) != NULL)
enum { PHOC_EVENT_TOUCH_END = 3 };

static PhocCursorPrivate cursor_priv;
static PhocTouchPoint points[4];
static struct wlr_touch_point seat_points[4];
static int submitted, focus_updates, moves, sent_up;

static PhocCursorPrivate *phoc_cursor_get_instance_private (PhocCursor *c) { return &cursor_priv; }

static PhocTouchPoint *
phoc_cursor_get_touch_point (PhocCursor *self, int touch_id)
{
  return touch_id >= 0 && touch_id < 4 ? &points[touch_id] : NULL;
}

static void handle_gestures_for_event_at (PhocCursor *c, double lx, double ly, int kind, void *e,
                                          size_t size) { }
static void phoc_cursor_remove_touch_point (PhocCursor *c, int touch_id) { }
static struct wlr_touch_point *wlr_seat_touch_get_point (void *seat, int touch_id)
{
  return &seat_points[touch_id];
}
static void phoc_cursor_submit_pending_view_state_change (PhocCursor *c) { submitted++; }
static void phoc_cursor_update_focus (PhocCursor *c) { focus_updates++; }
static void send_touch_up (PhocSeat *s, void *surface, struct wlr_touch_up_event *e) { sent_up++; }
static void wlr_cursor_warp (struct wlr_cursor *c, void *dev, double lx, double ly)
{
  c->x = lx;
  c->y = ly;
}
static void phoc_cursor_update_position (PhocCursor *c, guint32 time) { moves++; }
static void phoc_drag_icon_update_position (void *icon) { }

@CODE@

/* What the cursor's part of a touch motion does, as in phoc_cursor_handle_touch_motion () */
static void
touch_motion (PhocCursor *self, struct wlr_touch_motion_event *event, double lx, double ly)
{
  PhocCursorPrivate *priv = phoc_cursor_get_instance_private (self);

@MOTION@
}

/*
 * argv: mode (move, resize, none), the touch that began it (-1: a button did), the seat's touch,
 * then steps: "mN:x,y" moves touch N to x,y, "uN" lifts it, "p" sets the mode to passthrough
 */
int
main (int argc, char **argv)
{
  struct wlr_cursor wlr_cursor = { 1600, 300 };
  PhocSeat seat = { NULL, atoi (argv[3]), 0, 0, NULL };
  PhocCursor cursor = { &wlr_cursor, &seat };

  phoc_cursor_set_mode (&cursor, strcmp (argv[1], "move") == 0 ? PHOC_CURSOR_MOVE :
                        strcmp (argv[1], "resize") == 0 ? PHOC_CURSOR_RESIZE :
                        PHOC_CURSOR_PASSTHROUGH);
  phoc_cursor_set_grab_touch_id (&cursor, atoi (argv[2]));

  for (int i = 4; i < argc; i++) {
    int id = argv[i][1] - '0';

    if (argv[i][0] == 'm') {
      struct wlr_touch_motion_event e = { 0, id };
      double x, y;

      sscanf (argv[i] + 3, "%lf,%lf", &x, &y);
      points[id] = (PhocTouchPoint) { id, x, y };
      touch_motion (&cursor, &e, x, y);
    } else if (argv[i][0] == 'u') {
      struct wlr_touch_up_event e = { 0, id };

      phoc_cursor_handle_touch_up (&cursor, &e);
    } else if (argv[i][0] == 'p') {
      phoc_cursor_set_mode (&cursor, PHOC_CURSOR_PASSTHROUGH);
    }
  }

  printf ("mode=%d grab=%d cursor=%.0f,%.0f moves=%d ended=%d sent_up=%d seat_touch=%d\n",
          cursor_priv.mode, cursor_priv.grab_touch_id, wlr_cursor.x, wlr_cursor.y, moves,
          focus_updates, sent_up, seat.touch_id);
  return 0;
}
"""


@pytest.fixture(scope="module")
def cursor(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("cursor")
    text = (prepared / "cursor.c").read_text()
    code = "\n".join([
        block(text, "void\nphoc_cursor_handle_touch_up (PhocCursor", "\n}\n"),
        block(text, "void\nphoc_cursor_set_mode (PhocCursor *self, PhocCursorMode mode)\n{", "\n}\n"),
        block(text, "void\nphoc_cursor_set_grab_touch_id (PhocCursor *self, int32_t touch_id)\n{",
              "\n}\n"),
    ])
    motion = block(text, "  if (event->touch_id == self->seat->touch_id) {\n    self->seat->touch_x = lx;",
                   "\n  }\n")
    src = d / "harness.c"
    src.write_text(CURSOR_HARNESS.replace("@CODE@", code.replace("int32_t", "gint32"))
                   .replace("@MOTION@", motion))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_the_remote_s_finger_doesnt_move_a_window_its_button_drags(cursor):
    # The window on the TV follows the remote's pointer; the finger on the phone is left alone
    out = run(cursor, "move", "-1", "0", "m0:300,600", "m0:310,640")
    assert out == "mode=1 grab=-1 cursor=1600,300 moves=0 ended=0 sent_up=0 seat_touch=0"


def test_lifting_the_remote_s_finger_leaves_the_end_to_the_button(cursor):
    out = run(cursor, "move", "-1", "0", "m0:300,600", "u0")
    assert out == "mode=1 grab=-1 cursor=1600,300 moves=0 ended=0 sent_up=1 seat_touch=-1"


def test_a_window_dragged_by_its_finger_follows_it_and_ends_with_it(cursor):
    out = run(cursor, "move", "0", "0", "m0:200,40", "m0:220,90")
    assert out == "mode=1 grab=0 cursor=220,90 moves=2 ended=0 sent_up=0 seat_touch=0"
    out = run(cursor, "move", "0", "0", "m0:200,40", "u0")
    assert out == "mode=0 grab=-1 cursor=200,40 moves=1 ended=1 sent_up=1 seat_touch=-1"


def test_a_second_finger_neither_drives_nor_ends_a_finger_s_resize(cursor):
    out = run(cursor, "resize", "0", "0", "m1:50,50", "u1")
    assert out == "mode=2 grab=0 cursor=1600,300 moves=0 ended=0 sent_up=1 seat_touch=0"


def test_passthrough_forgets_the_touch(cursor):
    out = run(cursor, "move", "0", "0", "p", "m0:200,40")
    assert out == "mode=0 grab=-1 cursor=1600,300 moves=0 ended=0 sent_up=0 seat_touch=0"


def test_without_a_move_a_touch_only_goes_to_the_client(cursor):
    out = run(cursor, "none", "-1", "0", "m0:200,40", "u0")
    assert out == "mode=0 grab=-1 cursor=1600,300 moves=0 ended=0 sent_up=1 seat_touch=-1"


def test_the_button_s_release_forgets_the_touch_too(prepared):
    text = (prepared / "cursor.c").read_text()
    assert ("    if (state == WLR_BUTTON_RELEASED && priv->mode != PHOC_CURSOR_PASSTHROUGH) {\n"
            "      if (priv->view_state.view)\n"
            "        phoc_cursor_submit_pending_view_state_change (self);\n"
            "      priv->mode = PHOC_CURSOR_PASSTHROUGH;\n"
            "      priv->grab_touch_id = -1;\n") in text
    # A new cursor starts without a touch
    assert "  priv->grab_touch_id = -1;\n  priv->touch_points = g_hash_table_new_full" in text


# ---------------------------------------------------------------------------------------------
# 0045, view.c: a task bar's request to minimize a window on another screen than the click brings
# it over (waybar's minimize-raise in the desktop's task bar, with the active window on the phone)

MINIMIZE = next(PHOC.glob("0045-view-*.patch"))

MINIMIZE_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { const char *name; } PhocOutput;
typedef struct { gboolean has_last_press; double last_press_lx, last_press_ly; } PhocSeat;
typedef struct { PhocOutput *output; gboolean minimized; int focused; PhocOutput *moved_to; } PhocView;
typedef struct { PhocSeat *seat; } PhocInput;
typedef struct { int unused; } PhocServer;
typedef struct { int unused; } PhocDesktop;
typedef struct { PhocView *view; struct { int unused; } toplevel_handle_request_minimize; } PhocViewPrivate;
struct wlr_foreign_toplevel_handle_v1_minimized_event { void *toplevel; gboolean minimized; };
struct wl_listener { int unused; };

static PhocOutput phone = { "DSI-1" }, tv = { "HEADLESS-6" };
static PhocServer server;
static PhocDesktop desktop;
static PhocInput input;
static PhocViewPrivate view_priv;

static PhocServer *phoc_server_get_default (void) { return &server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &desktop; }
static PhocInput *phoc_server_get_input (PhocServer *s) { return &input; }
static PhocSeat *phoc_input_get_last_active_seat (PhocInput *i) { return i->seat; }
/* The phone at 0,0 476x1058, the TV at 1100,0 1920x1080 */
static PhocOutput *
phoc_desktop_layout_get_output (PhocDesktop *d, double lx, double ly)
{
  if (lx >= 0 && lx < 476 && ly >= 0 && ly < 1058)
    return &phone;
  if (lx >= 1100 && lx < 3020 && ly >= 0 && ly < 1080)
    return &tv;
  return NULL;
}
static PhocOutput *phoc_view_get_output (PhocView *v) { return v->output; }
static void phoc_view_set_minimized (PhocView *v, gboolean minimized) { v->minimized = minimized; }
static void phoc_seat_set_focus_view (PhocSeat *s, PhocView *v) { v->focused++; }
static void
phoc_view_move_to_output_of_last_press (PhocView *v, PhocSeat *s)
{
  PhocOutput *target = phoc_desktop_layout_get_output (&desktop, s->last_press_lx, s->last_press_ly);

  if (target) {
    v->moved_to = target;
    v->output = target;
  }
}
#define PHOC_VIEW_SELF(priv) ((priv)->view)
#define wl_container_of(ptr, sample, member) (&view_priv)

@CODE@

/* argv: the view's screen (phone, tv), where the last press was (phone, tv, none), minimize (1/0) */
int
main (int argc, char **argv)
{
  PhocView view = { strcmp (argv[1], "tv") == 0 ? &tv : &phone, FALSE, 0, NULL };
  PhocSeat seat = { strcmp (argv[2], "none") != 0,
                    strcmp (argv[2], "tv") == 0 ? 1500 : 200, 300 };
  struct wlr_foreign_toplevel_handle_v1_minimized_event event = { NULL, atoi (argv[3]) };
  struct wl_listener listener;

  input.seat = &seat;
  view_priv.view = &view;
  handle_toplevel_handle_request_minimize (&listener, &event);
  printf ("minimized=%d focused=%d on=%s moved=%s\n", view.minimized, view.focused,
          view.output->name, view.moved_to ? view.moved_to->name : "-");
  return 0;
}
"""


@pytest.fixture(scope="module")
def minimize(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("minimize")
    text = (prepared / "view.c").read_text()
    code = "\n".join([
        block(text, "static PhocOutput *\nview_output_of_last_press (PhocSeat *seat)\n{", "\n}\n"),
        block(text, "static gboolean\nview_minimize_brings_over", "/* Plinius minimize end */"),
        block(text, "static void\nhandle_toplevel_handle_request_minimize (struct wl_listener",
              "\n}\n"),
    ])
    src = d / "harness.c"
    src.write_text(MINIMIZE_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_the_pkgbuild_applies_0045_after_0044():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0044") + 1] == "0045"
    assert MINIMIZE.name in pkgbuild
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 17


def test_a_click_in_the_tv_s_task_bar_brings_a_window_from_the_phone(minimize):
    assert run(minimize, "phone", "tv", "1") == "minimized=0 focused=1 on=HEADLESS-6 moved=HEADLESS-6"


def test_a_click_on_the_active_window_of_the_tv_minimizes_it(minimize):
    assert run(minimize, "tv", "tv", "1") == "minimized=1 focused=0 on=HEADLESS-6 moved=-"


def test_without_a_press_it_minimizes_as_asked(minimize):
    assert run(minimize, "phone", "none", "1") == "minimized=1 focused=0 on=DSI-1 moved=-"


def test_back_from_the_task_bar_it_comes_to_the_click_s_screen(minimize):
    assert run(minimize, "phone", "tv", "0") == "minimized=0 focused=1 on=HEADLESS-6 moved=HEADLESS-6"
