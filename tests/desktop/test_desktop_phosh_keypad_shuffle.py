# phosh-plinius 0134 and 91-phosh-plinius.gschema.override: the lock screen's PIN keypad in a
# random order. The override switches Phosh's shuffle-keypad on for the Phosh session; 0134 shuffles
# again each time the unlock page is left, not only when the lock screen is made and after a wrong
# PIN.
#
# carousel_page_changed_cb () of the prepared lockscreen.c is compiled for the host against small
# stand-ins that count what it does; the keypad's own distribute_buttons () and swap_buttons ()
# (keypad.c, as Phosh has them) against a stand-in grid of 3 x 4 cells, so the orders they make
# are checked for real. The override is compiled with the real schema of the prepared tree.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
SHUFFLE = next(PHOSH.glob("0134-lockscreen-*.patch"))
OVERRIDE = PHOSH / "91-phosh-plinius.gschema.override"
SORTED = "0:1,3 1:0,0 2:1,0 3:2,0 4:0,1 5:1,1 6:2,1 7:0,2 8:1,2 9:2,2"


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args, env=None):
    return subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30,
                          env=env)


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


def test_pkgbuild_applies_the_patch_last_and_installs_the_override():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0133") + 1] == "0134"
    assert SHUFFLE.name in pkgbuild
    assert ('install -Dm644 "$srcdir/91-phosh-plinius.gschema.override" -t '
            '"$pkgdir/usr/share/glib-2.0/schemas"') in pkgbuild


# ---------------------------------------------------------------------------------------------
# lockscreen.c: leaving the unlock page shuffles

PAGE_HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct _PhoshLockscreen PhoshLockscreen;
typedef struct _HdyCarousel HdyCarousel;
typedef struct _GtkWidget GtkWidget;
@ENUM@

typedef struct {
  GtkWidget *entry_pin, *keypad;
  guint idle_timer;
  gint64 last_input;
  gboolean require_unlock;
} PhoshLockscreenPrivate;

static PhoshLockscreenPrivate the_priv;
static PhoshLockscreenPage current;
static int distributed, cleared, focused, unlocked, notified, insensitive;

#define LOCKSCREEN_IDLE_SECONDS 5
static PhoshLockscreenPrivate *phosh_lockscreen_get_instance_private (PhoshLockscreen *s) { return &the_priv; }
static gboolean is_osk_visible (void) { return FALSE; }
static PhoshLockscreenPage phosh_lockscreen_get_page (PhoshLockscreen *s) { return current; }
static void focus_pin_entry (PhoshLockscreen *s, gboolean osk) { focused++; }
static gboolean keypad_check_idle (PhoshLockscreen *s) { return G_SOURCE_REMOVE; }
static void gtk_widget_set_sensitive (GtkWidget *w, gboolean on) { if (!on) insensitive++; }
static void clear_input (PhoshLockscreen *s, gboolean all) { cleared++; }
#define PHOSH_KEYPAD(w) (w)
static void phosh_keypad_distribute (GtkWidget *keypad) { if (keypad == the_priv.keypad) distributed++; }
enum { LOCKSCREEN_UNLOCK, N_SIGNALS };
static guint signals[N_SIGNALS];
#define g_signal_emit(obj, sig, detail) (unlocked++)
enum { PROP_0, PROP_PAGE, N_PROPS };
static GParamSpec *props[N_PROPS];
#undef G_OBJECT
#define G_OBJECT(o) (o)
#define g_object_notify_by_pspec(obj, pspec) (notified++)

@CODE@

int
main (int argc, char **argv)
{
  static int keypad;

  the_priv.keypad = (GtkWidget *) &keypad;
  /* Pairs of arguments: the page the carousel came to, require-unlock */
  for (int i = 1; i + 1 < argc; i += 2) {
    current = g_str_equal (argv[i], "unlock") ? PHOSH_LOCKSCREEN_PAGE_UNLOCK :
              g_str_equal (argv[i], "extra") ? PHOSH_LOCKSCREEN_PAGE_EXTRA : PHOSH_LOCKSCREEN_PAGE_INFO;
    the_priv.require_unlock = atoi (argv[i + 1]);
    carousel_page_changed_cb (NULL, 0, NULL);
  }
  printf ("distributed=%d cleared=%d focused=%d unlocked=%d notified=%d insensitive=%d\n",
          distributed, cleared, focused, unlocked, notified, insensitive);
  return 0;
}
"""


@pytest.fixture(scope="module")
def page(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("page")
    text = (prepared / "src/lockscreen.c").read_text()
    header = (prepared / "src/lockscreen.h").read_text()
    enum = block(header, "typedef enum {", "} PhoshLockscreenPage;")
    code = block(text, "static void\ncarousel_page_changed_cb (PhoshLockscreen *self,", "\n}\n")
    src = d / "harness.c"
    src.write_text(PAGE_HARNESS.replace("@ENUM@", enum).replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"])


def counts(program, *pages, require_unlock=1):
    # argv: page, require_unlock, page, require_unlock ...
    args = []
    for p in pages:
        args += [p, str(require_unlock)]
    out = run(program, *args).stdout.split()
    return {k: int(v) for k, v in (w.split("=") for w in out)}


def test_leaving_the_unlock_page_shuffles(page):
    c = counts(page, "info")
    assert c["distributed"] == 1 and c["cleared"] == 1 and c["insensitive"] == 1
    assert c["notified"] == 1
    # To the extra page (calls, media) as well: the keypad is out of sight there too
    assert counts(page, "extra")["distributed"] == 1


def test_showing_the_unlock_page_does_not_shuffle(page):
    # In sight the digits keep their place: they never jump under the finger
    c = counts(page, "unlock")
    assert c["distributed"] == 0 and c["focused"] == 1 and c["cleared"] == 0
    assert c["unlocked"] == 0 and c["notified"] == 1


def test_each_visit_of_the_unlock_page_gets_its_own_order(page):
    c = counts(page, "unlock", "info", "unlock", "info", "unlock")
    assert c["distributed"] == 2 and c["focused"] == 3


def test_without_require_unlock_nothing_is_shuffled(page):
    c = counts(page, "unlock", require_unlock=0)
    assert c["unlocked"] == 1 and c["distributed"] == 0 and c["notified"] == 0


def test_the_wrong_pin_still_shuffles(prepared):
    # Phosh's own: after a wrong PIN, next to the shake of the entry
    text = (prepared / "src/lockscreen.c").read_text()
    branch = block(text, "phosh_lockscreen_shake_pin_entry (self);\n",
                   "phosh_keypad_distribute (PHOSH_KEYPAD (priv->keypad));")
    assert branch.count("\n") == 1


# ---------------------------------------------------------------------------------------------
# keypad.c: the orders distribute_buttons () makes

KEYPAD_HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct { int digit; } GtkWidget;
typedef struct { GtkWidget *cell[3][4]; GtkWidget *buttons[10]; gboolean shuffle; } PhoshKeypad;
#define GTK_GRID(g) (g)
#define GTK_CONTAINER(g) (g)
#define PHOSH_IS_KEYPAD(k) ((k) != NULL)

static GtkWidget *
gtk_grid_get_child_at (PhoshKeypad *g, int c, int r)
{
  return g->cell[c][r];
}

static void
gtk_container_remove (PhoshKeypad *g, GtkWidget *w)
{
  for (int c = 0; c < 3; c++)
    for (int r = 0; r < 4; r++)
      if (g->cell[c][r] == w) {
        g->cell[c][r] = NULL;
        return;
      }
  fprintf (stderr, "removed a widget that is not in the grid\n");
  exit (3);
}

static void
gtk_grid_attach (PhoshKeypad *g, GtkWidget *w, int c, int r, int width, int height)
{
  if (g->cell[c][r] != NULL || width != 1 || height != 1) {
    fprintf (stderr, "attached onto a taken cell %d,%d\n", c, r);
    exit (3);
  }
  g->cell[c][r] = w;
}

@CODE@

static void
print_layout (PhoshKeypad *k)
{
  for (int d = 0; d < 10; d++)
    for (int c = 0; c < 3; c++)
      for (int r = 0; r < 4; r++)
        if (k->cell[c][r] == k->buttons[d])
          printf ("%s%d:%d,%d", d ? " " : "", d, c, r);
  printf ("\n");
}

int
main (int argc, char **argv)
{
  static GtkWidget digits[10], start, end;
  PhoshKeypad k = { 0 };

  /* The keypad as its template makes it: digits in order, the actions beside the 0 */
  for (int d = 0; d < 10; d++) {
    digits[d].digit = d;
    k.buttons[d] = &digits[d];
    k.cell[btn_pos[d][0]][btn_pos[d][1]] = &digits[d];
  }
  k.cell[0][3] = &start;
  k.cell[2][3] = &end;
  k.shuffle = atoi (argv[1]);
  for (int i = 0; i < atoi (argv[2]); i++) {
    phosh_keypad_distribute (&k);
    print_layout (&k);
  }
  if (k.cell[0][3] != &start || k.cell[2][3] != &end)
    return 4;
  return 0;
}
"""


@pytest.fixture(scope="module")
def keypad(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("keypad")
    text = (prepared / "src/keypad.c").read_text()
    code = "\n".join([
        block(text, "#define NUM_DIGITS", "}};"),
        block(text, "static void\nswap_buttons (PhoshKeypad *self, int pos_a, int pos_b)", "\n}\n"),
        block(text, "static void\ndistribute_buttons (PhoshKeypad *self, gboolean shuffle)", "\n}\n"),
        block(text, "void\nphosh_keypad_distribute (PhoshKeypad *self)", "\n}\n")])
    src = d / "harness.c"
    src.write_text(KEYPAD_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"])


def layouts(program, shuffle, times):
    r = run(program, str(int(shuffle)), str(times))
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_shuffled_every_digit_once_on_the_digit_cells(keypad):
    cells = sorted(w.split(":")[1] for w in SORTED.split())
    for layout in layouts(keypad, True, 200):
        words = layout.split()
        assert [w.split(":")[0] for w in words] == [str(d) for d in range(10)]
        # The ten digit cells, each once; the actions beside the 0 stay (exit code 0)
        assert sorted(w.split(":")[1] for w in words) == cells


def test_shuffled_orders_differ(keypad):
    seen = layouts(keypad, True, 200)
    # 10! orders: 200 shuffles bring (almost) only new ones, and every digit gets around
    assert len(set(seen)) >= 195
    for d in range(10):
        places = {w.split(":")[1] for layout in seen for w in layout.split()
                  if w.startswith(f"{d}:")}
        assert len(places) == 10, d


def test_without_shuffle_the_digits_keep_their_order(keypad):
    assert layouts(keypad, False, 3) == [SORTED] * 3


# ---------------------------------------------------------------------------------------------
# The override: on for the Phosh session

def test_override_switches_shuffle_on_for_phosh(prepared, tmp_path):
    if shutil.which("glib-compile-schemas") is None or shutil.which("gsettings") is None:
        pytest.skip("no glib-compile-schemas/gsettings")
    xml = (prepared / "data/mobi.phosh.shell.gschema.xml").read_text()
    schema = block(xml, '<schema id="mobi.phosh.shell.lockscreen"', "</schema>")
    assert "<default>false</default>" in block(schema, '<key name="shuffle-keypad"', "</key>")
    (tmp_path / "test.lockscreen.gschema.xml").write_text(f"<schemalist>{schema}</schemalist>")
    shutil.copy(OVERRIDE, tmp_path / OVERRIDE.name)
    r = subprocess.run(["glib-compile-schemas", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    values = {}
    for desktop in ("Phosh:GNOME", "GNOME"):
        env = {"PATH": "/usr/bin:/bin", "GSETTINGS_SCHEMA_DIR": str(tmp_path),
               "GSETTINGS_BACKEND": "memory", "XDG_CURRENT_DESKTOP": desktop}
        values[desktop] = run(shutil.which("gsettings"), "get", "mobi.phosh.shell.lockscreen",
                              "shuffle-keypad", env=env).stdout.strip()
    assert values == {"Phosh:GNOME": "true", "GNOME": "false"}
