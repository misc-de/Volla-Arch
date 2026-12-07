# phoc-plinius 0051: the phone's screen shown on a PC (PhoneBridge) taps through a virtual
# touchscreen (uinput). While the always-on display dozed, phoc dropped those taps like the panel's
# own (0016), and the PC showed the clock with no way to wake the phone.
#
# A touch from a virtual touchscreen (its udev device under /sys/devices/virtual) on a dozing or
# disabled output now counts as activity, which wakes it; the touch itself still goes nowhere.
# The panel's own touches stay ignored. seat.c's touch_is_virtual () and handle_touch_down () are
# compiled for the host as they are in the prepared tree, against GLib with small stand-ins for
# wlroots, libinput, libudev and the rest of phoc.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "phoc-plinius"
PATCH = next(PHOC.glob("0051-seat-*.patch"))

PANEL = "/sys/devices/platform/soc/11013000.spi3/spi_master/spi3/spi3.0/input/input4/event4"
UINPUT = "/sys/devices/virtual/input/input9/event9"


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def test_pkgbuild_applies_it_after_0050_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0050") + 1] == "0051"
    assert pkgbuild.count(PATCH.name) == 2      # source and prepare()
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 23


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-virtual-touch")
    try:
        r = run_prepare("phoc-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc" / "src"


HARNESS = r"""
#include <glib.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define wl_container_of(ptr, sample, member) \
  (__typeof__ (sample)) ((char *) (ptr) - offsetof (__typeof__ (*sample), member))

struct wl_listener { void *notify; };
struct wlr_input_device { char *name; int libinput; const char *syspath; };
struct wlr_touch { struct wlr_input_device base; };
struct wlr_touch_down_event { struct wlr_touch *touch; gint32 touch_id; };
struct wlr_output { char *name; };
struct libinput_device { struct wlr_input_device *dev; };
struct udev_device { const char *syspath; };
typedef struct { struct wlr_output *wlr_output; int awake; } PhocOutput;
typedef struct { GHashTable *input_output_map; } PhocDesktop;
typedef struct { int unused; } PhocSeat;
typedef struct { int unused; struct wl_listener touch_down; PhocSeat *seat; } PhocCursor;

static PhocDesktop desktop;
static struct libinput_device handle;
static struct udev_device udev_dev;
static int activity, touches_down, udev_refs;

static void *phoc_server_get_default (void) { return NULL; }
static PhocDesktop *phoc_server_get_desktop (void *server) { return &desktop; }
static gboolean phoc_output_is_awake (PhocOutput *o) { return o->awake; }
static void phoc_seat_notify_activity (PhocSeat *s) { activity++; }
static void phoc_cursor_handle_touch_down (PhocCursor *c, struct wlr_touch_down_event *e)
{
  touches_down++;
}
static gboolean wlr_input_device_is_libinput (struct wlr_input_device *d) { return d->libinput; }
static struct libinput_device *wlr_libinput_get_device_handle (struct wlr_input_device *d)
{
  handle.dev = d;
  return &handle;
}
static struct udev_device *libinput_device_get_udev_device (struct libinput_device *h)
{
  if (!h->dev->syspath)
    return NULL;
  udev_dev.syspath = h->dev->syspath;
  udev_refs++;
  return &udev_dev;
}
static const char *udev_device_get_syspath (struct udev_device *u) { return u->syspath; }
static struct udev_device *udev_device_unref (struct udev_device *u) { udev_refs--; return NULL; }

@CODE@

/*
 * argv: the output's state (awake, dozing, none: the touchscreen is mapped to no output),
 * libinput (1/0), the touchscreen's sysfs path ("-": no udev device)
 */
int
main (int argc, char **argv)
{
  struct wlr_output wlr_output = { "DSI-1" };
  PhocOutput output = { &wlr_output, strcmp (argv[1], "awake") == 0 };
  struct wlr_touch touch = { { "touch", atoi (argv[2]), strcmp (argv[3], "-") ? argv[3] : NULL } };
  struct wlr_touch_down_event event = { &touch, 0 };
  PhocSeat seat = { 0 };
  PhocCursor cursor = { 0, { NULL }, &seat };

  desktop.input_output_map = g_hash_table_new (g_str_hash, g_str_equal);
  if (strcmp (argv[1], "none") != 0)
    g_hash_table_insert (desktop.input_output_map, "touch", &output);
  handle_touch_down (&cursor.touch_down, &event);
  printf ("activity=%d down=%d refs=%d\n", activity, touches_down, udev_refs);
  return 0;
}
"""


@pytest.fixture(scope="module")
def harness(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("touch-wake")
    text = (prepared / "seat.c").read_text()
    assert "#include <libudev.h>\n" in text
    code = block(text, "static gboolean\ntouch_is_virtual",
                 "  phoc_cursor_handle_touch_down (cursor, event);\n}")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def tap(harness, state, libinput, syspath):
    r = subprocess.run([str(harness), state, str(libinput), syspath], capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_a_tap_from_the_pc_wakes_the_always_on_display_and_goes_nowhere(harness):
    assert tap(harness, "dozing", 1, UINPUT) == "activity=1 down=0 refs=0"


def test_the_panel_s_own_touch_on_the_always_on_display_stays_ignored(harness):
    # A pocket must not wake the phone: there only the panel's double-tap gesture does
    assert tap(harness, "dozing", 1, PANEL) == "activity=0 down=0 refs=0"


def test_a_touchscreen_without_libinput_or_udev_device_counts_as_the_panel(harness):
    assert tap(harness, "dozing", 0, UINPUT) == "activity=0 down=0 refs=0"
    assert tap(harness, "dozing", 1, "-") == "activity=0 down=0 refs=0"


def test_on_an_awake_screen_every_touch_goes_on_as_before(harness):
    assert tap(harness, "awake", 1, UINPUT) == "activity=1 down=1 refs=0"
    assert tap(harness, "awake", 1, PANEL) == "activity=1 down=1 refs=0"


def test_a_touchscreen_mapped_to_no_output_goes_on_as_before(harness):
    assert tap(harness, "none", 1, UINPUT) == "activity=1 down=1 refs=0"


def test_the_patch_keeps_0016_s_rule_for_the_panel(prepared):
    text = (prepared / "seat.c").read_text()
    down = block(text, "static void\nhandle_touch_down", "\n}\n")
    assert "if (output && !phoc_output_is_awake (output)) {" in down
    assert 'g_debug ("Touch event ignored since output \'%s\' is disabled or dozing.",' in down
