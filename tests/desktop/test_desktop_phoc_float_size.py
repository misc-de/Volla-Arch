# phoc-plinius 0043: a window brought from the phone to the desktop on a TV is asked for the size
# it had there; Firefox answers the end of its maximized state with the size it keeps as its
# normal one (the phone's) and stayed in its phone layout without a title bar. After the client
# answered, phoc asks once more. The function 0043 adds to view.c runs here as it is in the
# patch, compiled against GLib with stand-ins for the view.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PATCH = next((PKG / "phoc-plinius").glob("0043-view-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>

struct wlr_box { int x, y, width, height; };
typedef struct { struct wlr_box float_ask; gboolean float_asked; } PhocViewPrivate;
typedef struct { PhocViewPrivate priv; struct wlr_box box; gboolean configure_pending;
                 gboolean floating; } PhocView;

static int asked;

static PhocViewPrivate *phoc_view_get_instance_private (PhocView *v) { return &v->priv; }
static gboolean phoc_view_is_floating (PhocView *v) { return v->floating; }
static void
phoc_view_move_resize (PhocView *v, double x, double y, guint width, guint height)
{
  asked++;
  printf ("ask %g %g %u %u\n", x, y, width, height);
}

@HELPER@

/* argv: asked(0/1) pending(0/1) floating(0/1) answered_w answered_h, then the same again for
 * a second commit; asks for 1582x875 at 1333,82 */
int
main (int argc, char **argv)
{
  PhocView view = { { { 1333, 82, 1582, 875 }, atoi (argv[1]) } };

  for (int i = 2; i + 3 < argc; i += 4) {
    view.configure_pending = atoi (argv[i]);
    view.floating = atoi (argv[i + 1]);
    view.box.width = atoi (argv[i + 2]);
    view.box.height = atoi (argv[i + 3]);
    view_ask_float_size_again (&view);
  }
  printf ("asked %d still %d\n", asked, view.priv.float_asked);
  return 0;
}
"""


def file_part(name):
    return PATCH.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]


def helper():
    hunk = next(h for h in ("\n" + file_part("src/view.c")).split("\n@@")
                if "view_ask_float_size_again (PhocView *self)" in h)
    return "\n".join(l[1:] for l in hunk.splitlines()[1:] if l.startswith("+"))


@pytest.fixture(scope="module")
def ask(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-float-size")
    src = out / "harness.c"
    src.write_text(HARNESS.replace("@HELPER@", helper()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"])

    def ask(asked, *commits):
        args = [str(asked)] + [str(int(v)) for c in commits for v in c]
        return subprocess.run([str(exe), *args], capture_output=True, text=True,
                              check=True).stdout.splitlines()
    return ask


def test_firefox_answering_with_its_phone_size_is_asked_once_more(ask):
    # (configure pending, floating, answered width, answered height) per commit
    assert ask(1, (0, 1, 498, 942)) == ["ask 1333 82 1582 875", "asked 1 still 0"]


def test_only_once_whatever_the_second_answer(ask):
    assert ask(1, (0, 1, 498, 942), (0, 1, 498, 942)) == ["ask 1333 82 1582 875",
                                                          "asked 1 still 0"]


def test_it_waits_for_the_answer_to_the_configure(ask):
    # A commit of the old buffer before the client took the configure does not count
    assert ask(1, (1, 1, 498, 942)) == ["asked 0 still 1"]
    assert ask(1, (1, 1, 498, 942), (0, 1, 498, 942)) == ["ask 1333 82 1582 875",
                                                          "asked 1 still 0"]


def test_a_window_that_took_the_size_is_left_alone(ask):
    assert ask(1, (0, 1, 1582, 875), (0, 1, 498, 942)) == ["asked 0 still 0"]


def test_nothing_without_an_ask_or_once_no_longer_floating(ask):
    assert ask(0, (0, 1, 498, 942)) == ["asked 0 still 0"]
    # Maximized again (back on the phone) meanwhile: the ask is over
    assert ask(1, (0, 0, 498, 942)) == ["asked 0 still 0"]


def test_the_ask_is_noted_where_the_window_floats_and_checked_after_each_commit():
    view = file_part("src/view.c")
    assert re.search(r"\+    priv->float_asked = TRUE;\n\+    phoc_view_move_resize \(self, "
                     r"priv->float_ask.x, priv->float_ask.y,\n                            "
                     r"box.width, box.height\);", view)
    assert "view_float_on_output (PhocView *self, PhocOutput *output)" in view
    commit = file_part("src/xdg-toplevel.c")
    assert "handle_surface_commit" in commit
    assert "   self->saved_geometry = geometry;\n+\n+  view_ask_float_size_again (view);\n }" \
        in commit
    assert "+void             view_ask_float_size_again           (PhocView *self);" in \
        file_part("src/view-private.h")
    assert "Co-Authored-By" in PATCH.read_text()
    assert (PKG / "phoc-plinius" / "PKGBUILD").read_text().count(PATCH.name) == 2
