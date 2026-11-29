# phoc-plinius 0047: a window brought from the phone to the desktop on a TV (or an app's first window
# there) comes in at least a desktop's size: two thirds of the usable width, three quarters of the
# usable height. A remembered size counts above that, a smaller one (an app's minimal size, its
# phone size) grows to it; without one the window comes in that size, centered.
#
# view_lookup_geometry () is compiled for the host as it is in the prepared tree (view.c), against
# GLib with small stand-ins for wlroots' layout and the remembered geometry file.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "phoc-plinius"
PATCH = next(PHOC.glob("0047-view-*.patch"))


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_pkgbuild_applies_it_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert "0047" in applied and applied.index("0047") > applied.index("0045")
    assert PATCH.name in pkgbuild
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 18


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-size")
    try:
        r = run_prepare("phoc-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc" / "src"


HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct wlr_box { int x, y, width, height; };
struct wlr_output { struct wlr_box layout_box; };
typedef struct { struct wlr_output *wlr_output; struct wlr_box usable_area; } PhocOutput;
typedef struct { void *layout; } PhocDesktop;
typedef struct { const char *app_id; } PhocView;
typedef struct { int unused; } PhocServer;

static PhocServer server;
static PhocDesktop desktop;
static const char *geometry_path;

static PhocServer *phoc_server_get_default (void) { return &server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &desktop; }
static const char *phoc_view_get_app_id (PhocView *v) { return v->app_id; }
static gboolean wlr_box_empty (const struct wlr_box *b) { return b->width <= 0 || b->height <= 0; }
static void
wlr_output_layout_get_box (void *layout, struct wlr_output *o, struct wlr_box *out)
{
  *out = o->layout_box;
}
static GKeyFile *
view_geometry_file (const char **path_out)
{
  static GKeyFile *file;

  if (file == NULL) {
    file = g_key_file_new ();
    g_key_file_load_from_file (file, geometry_path, G_KEY_FILE_NONE, NULL);
  }
  return file;
}

@CODE@

/* argv: the geometry file, the app id ("" for none); the TV at 1100,0 1920x1080, bar 48 px on top */
int
main (int argc, char **argv)
{
  struct wlr_output tv = { { 1100, 0, 1920, 1080 } };
  PhocOutput output = { &tv, { 0, 48, 1920, 1032 } };
  PhocView view = { argv[2][0] ? argv[2] : NULL };
  struct wlr_box box = { 0 };
  gboolean found;

  geometry_path = argv[1];
  found = view_lookup_geometry (&view, &output, &box);
  printf ("%d %d,%d %dx%d\n", found, box.x, box.y, box.width, box.height);
  return 0;
}
"""

GEOMETRY = """[org.gnome.Nautilus]
x=2041
y=112
width=360
height=294

[org.gnome.Settings]
x=4621
y=48
width=1555
height=853

[firefox]
x=1099
y=57
width=1920
height=1032

[org.gnome.TextEditor]
x=1179
y=192
width=1186
height=614

[de.cais.Muga]
x=1250
y=100
width=1500
height=900
"""


@pytest.fixture(scope="module")
def lookup(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("lookup")
    text = (prepared / "view.c").read_text()
    defines = "\n".join(l for l in text.splitlines() if l.startswith("#define VIEW_DESKTOP_MIN_"))
    code = defines + "\n" + block(text, "static gboolean\nview_lookup_geometry (PhocView",
                                  "/* Plinius lookup end */")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    (d / "window-geometry.ini").write_text(GEOMETRY)
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"]), d / "window-geometry.ini"


def size(lookup, app_id):
    program, path = lookup
    return run(program, str(path), app_id)


def test_an_app_without_a_remembered_size_comes_in_a_desktop_s_size_centered(lookup):
    # Two thirds of 1920, three quarters of the 1032 below the bar, centered in that area
    assert size(lookup, "org.gnome.Calendar") == "1 1420,177 1280x774"


def test_a_window_without_an_app_id_too(lookup):
    assert size(lookup, "") == "1 1420,177 1280x774"


def test_a_remembered_minimal_size_grows_to_a_desktop_s(lookup):
    # Files at 360x294 at 2041,112: grown to 1280x774 it would reach past the screen, so centered
    assert size(lookup, "org.gnome.Nautilus") == "1 1420,177 1280x774"


def test_a_larger_remembered_size_and_its_place_stay(lookup):
    assert size(lookup, "de.cais.Muga") == "1 1250,100 1500x900"


def test_a_grown_box_that_still_fits_keeps_its_place(lookup):
    # 1186x614 at 1179,192 grows to 1280x774 and still fits there
    assert size(lookup, "org.gnome.TextEditor") == "1 1179,192 1280x774"


def test_a_box_of_another_layout_comes_centered_in_its_size(lookup):
    assert size(lookup, "org.gnome.Settings") == "1 1282,137 1555x853"


def test_a_full_screen_box_is_kept_inside_the_usable_area(lookup):
    # Remembered from x=1099, one pixel off the screen: centered in the area below the bar
    assert size(lookup, "firefox") == "1 1100,48 1920x1032"
