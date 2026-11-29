# phosh-plinius 0122/0123: while a second screen shows the desktop (TV, VNC) Phosh is docked, and the
# phone stays a phone.
#
# 0122: a start from the phone's app grid gets its splash: phosh_shell_get_show_splash () of the
# prepared tree (shell.c), compiled for the host as it is, against small stand-ins for the shell,
# its docked manager and its monitors.
# 0123: scrolling through the running apps raises a window that is on the phone's own panel, not one
# on the other screen: on_page_changed () of the prepared tree (overview.c), compiled the same way
# against stand-ins for the carousel, the toplevels and the shell.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
SPLASH = next(PHOSH.glob("0122-shell-*.patch"))
RAISE = next(PHOSH.glob("0123-overview-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_pkgbuild_applies_both_patches_after_the_lock_screen_s_content():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    at = applied.index("0121")
    assert applied[at + 1:at + 3] == ["0122", "0123"]
    for patch in (SPLASH, RAISE):
        assert patch.name in pkgbuild


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-docked")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


# ---------------------------------------------------------------------------------------------
# shell.c: whether a start gets a splash

SPLASH_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { int id; } PhoshMonitor;
typedef struct { int unused; } PhoshShell;
typedef struct { gboolean enabled; } PhoshDockedManager;
typedef struct { PhoshDockedManager *docked_manager; } PhoshShellPrivate;

#define PHOSH_IS_SHELL(o) ((o) != NULL)
#define PHOSH_IS_DOCKED_MANAGER(o) ((o) != NULL)
enum { PHOSH_SHELL_DEBUG_FLAG_ALWAYS_SPLASH = 1 << 3 };

static int debug_flags;
static PhoshDockedManager docked_manager;
static PhoshShellPrivate shell_priv = { &docked_manager };
static PhoshMonitor phone = { 1 }, tv = { 2 };
static PhoshMonitor *builtin, *primary;

static PhoshShellPrivate *phosh_shell_get_instance_private (PhoshShell *self) { return &shell_priv; }
static gboolean phosh_docked_manager_get_enabled (PhoshDockedManager *self) { return self->enabled; }
static PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *self) { return builtin; }
static PhoshMonitor *phosh_shell_get_primary_monitor (PhoshShell *self) { return primary; }

static PhoshMonitor *
monitor (const char *name)
{
  if (strcmp (name, "phone") == 0)
    return &phone;
  if (strcmp (name, "tv") == 0)
    return &tv;
  return NULL;
}

@CODE@

/* argv: docked (0/1), built-in monitor, primary monitor (phone, tv, none), always-splash flag */
int
main (int argc, char **argv)
{
  PhoshShell shell;

  docked_manager.enabled = atoi (argv[1]);
  builtin = monitor (argv[2]);
  primary = monitor (argv[3]);
  debug_flags = atoi (argv[4]) ? PHOSH_SHELL_DEBUG_FLAG_ALWAYS_SPLASH : 0;
  printf ("%s\n", phosh_shell_get_show_splash (&shell) ? "splash" : "none");
  return 0;
}
"""


@pytest.fixture(scope="module")
def splash(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("splash")
    text = (prepared / "src/shell.c").read_text()
    code = block(text, "static gboolean\nplinius_splash_on_phone", "/* Plinius splash end */")
    code += "\n" + block(text, "gboolean\nphosh_shell_get_show_splash (PhoshShell *self)\n{",
                         "\n}\n")
    src = d / "harness.c"
    src.write_text(SPLASH_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_without_a_second_screen_every_start_gets_its_splash(splash):
    assert run(splash, "0", "phone", "phone", "0") == "splash"


def test_docked_a_start_on_the_phone_gets_its_splash(splash):
    # The desktop on the TV or over VNC: the phone keeps its overview and its app grid
    assert run(splash, "1", "phone", "phone", "0") == "splash"


def test_docked_with_the_second_screen_primary_there_is_none(splash):
    # The overview and the splash would be on the other screen, where windows float
    assert run(splash, "1", "phone", "tv", "0") == "none"


def test_docked_without_a_built_in_panel_stays_without_one(splash):
    # A laptop or desktop with Phosh: upstream's way
    assert run(splash, "1", "none", "tv", "0") == "none"
    assert run(splash, "1", "none", "none", "0") == "none"


def test_the_debug_flag_still_forces_the_splash(splash):
    assert run(splash, "1", "none", "tv", "1") == "splash"


def test_the_splash_shows_on_the_primary_monitor(prepared):
    # The check above is only right as long as the splash goes where the shell's primary monitor is
    text = (prepared / "src/splash.c").read_text()
    assert "monitor = phosh_shell_get_primary_monitor (phosh_shell_get_default ());" in text
    assert '"wl-output", phosh_monitor_get_wl_output (monitor),' in text


# ---------------------------------------------------------------------------------------------
# overview.c: what scrolling through the running apps raises

RAISE_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct wl_output { int id; };
struct wl_seat { int id; };
static struct wl_output phone_output = { 1 }, tv_output = { 2 };
static struct wl_seat the_seat = { 1 };

typedef struct { struct wl_output *wl_output; } PhoshMonitor;
typedef struct { struct wl_output *output; int activated; } PhoshToplevel;
typedef struct { PhoshToplevel *toplevel; gboolean has_focus; int grabbed; } PhoshActivity;
typedef struct { int unused; } PhoshOverview;
typedef struct { PhoshActivity *activity; } PhoshOverviewPrivate;
typedef struct { int unused; } HdyCarousel;
typedef struct { int unused; } PhoshShell;
typedef struct { int unused; } PhoshWayland;
typedef void GtkWidget;

#define PHOSH_IS_OVERVIEW(o) ((o) != NULL)
#define HDY_IS_CAROUSEL(o) ((o) != NULL)
#define GTK_CONTAINER(o) (o)
#define GTK_WIDGET(o) (o)
#define PHOSH_ACTIVITY(o) ((PhoshActivity *) (o))
enum { PHOSH_STATE_OVERVIEW = 1 << 1 };
enum { FOCUSED_ACTIVITY_CHANGED, N_SIGNALS };
static guint signals[N_SIGNALS];

static PhoshShell shell;
static PhoshWayland wayland;
static PhoshOverviewPrivate overview_priv;
static PhoshMonitor phone = { &phone_output };
static PhoshMonitor *builtin;
static gboolean docked;
static int shell_state;
static PhoshActivity *activities[3];
static PhoshActivity *emitted;

static PhoshOverviewPrivate *phosh_overview_get_instance_private (PhoshOverview *self) { return &overview_priv; }
static PhoshShell *phosh_shell_get_default (void) { return &shell; }
static int phosh_shell_get_state (PhoshShell *self) { return shell_state; }
static gboolean phosh_shell_get_docked (PhoshShell *self) { return docked; }
static PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *self) { return builtin; }
static PhoshWayland *phosh_wayland_get_default (void) { return &wayland; }
static struct wl_seat *phosh_wayland_get_wl_seat (PhoshWayland *self) { return &the_seat; }

static gboolean
phosh_toplevel_is_on_output (PhoshToplevel *self, struct wl_output *output)
{
  return self->output == output;
}

static void
phosh_toplevel_activate (PhoshToplevel *self, struct wl_seat *seat)
{
  if (seat == &the_seat)
    self->activated++;
}

static PhoshToplevel *
phosh_overview_get_toplevel_from_activity (PhoshOverview *self, PhoshActivity *activity)
{
  return activity->toplevel;
}

static GList *
gtk_container_get_children (HdyCarousel *carousel)
{
  GList *list = NULL;

  for (int i = 0; i < 3; i++)
    list = g_list_append (list, activities[i]);
  return list;
}

static gboolean gtk_widget_has_focus (PhoshActivity *activity) { return activity->has_focus; }
static void gtk_widget_grab_focus (PhoshActivity *activity) { activity->grabbed++; }

#define g_signal_emit(instance, signal, detail, arg) \
  do { if ((signal) == signals[FOCUSED_ACTIVITY_CHANGED]) emitted = (arg); } while (0)

@CODE@

/*
 * argv: docked (0/1), built-in panel (phone, none), overview open (0/1), page, then what the three
 * cards hold: "phone", "tv", "focused" (on the phone, the card has the focus) or "starting" (an
 * app still starting, no window yet)
 */
int
main (int argc, char **argv)
{
  PhoshOverview overview;
  HdyCarousel carousel;
  PhoshToplevel toplevels[3];
  PhoshActivity cards[3];

  docked = atoi (argv[1]);
  builtin = strcmp (argv[2], "phone") == 0 ? &phone : NULL;
  shell_state = atoi (argv[3]) ? PHOSH_STATE_OVERVIEW : 0;
  for (int i = 0; i < 3; i++) {
    const char *where = argv[5 + i];

    toplevels[i] = (PhoshToplevel) { strcmp (where, "tv") == 0 ? &tv_output : &phone_output, 0 };
    cards[i] = (PhoshActivity) { strcmp (where, "starting") == 0 ? NULL : &toplevels[i],
                                 strcmp (where, "focused") == 0, 0 };
    activities[i] = &cards[i];
  }

  on_page_changed (&overview, (guint) atoi (argv[4]), &carousel);

  for (int i = 0; i < 3; i++)
    printf ("%d", toplevels[i].activated);
  printf (" focus=%d emitted=%d current=%d\n",
          cards[atoi (argv[4]) < 0 ? 0 : atoi (argv[4])].grabbed,
          emitted ? (int) (emitted - cards) : -1,
          overview_priv.activity ? (int) (overview_priv.activity - cards) : -1);
  return 0;
}
"""


@pytest.fixture(scope="module")
def scroll(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("raise")
    text = (prepared / "src/overview.c").read_text()
    code = block(text, "static gboolean\nplinius_raise_on_scroll", "/* Plinius raise end */")
    code += "\n" + block(text, "static void\non_page_changed (PhoshOverview *self, guint index, "
                         "HdyCarousel *carousel)\n{", "\n}\n")
    src = d / "harness.c"
    src.write_text(RAISE_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_without_a_second_screen_the_card_in_view_is_raised(scroll):
    assert run(scroll, "0", "phone", "1", "1", "phone", "phone", "phone") == \
        "010 focus=1 emitted=1 current=1"


def test_a_card_that_already_has_the_focus_is_not_asked_again(scroll):
    assert run(scroll, "0", "phone", "1", "1", "phone", "focused", "phone") == \
        "010 focus=0 emitted=1 current=1"


def test_docked_a_window_on_the_phone_is_raised(scroll):
    # Folding the overview then shows this app, not the one active last
    assert run(scroll, "1", "phone", "1", "2", "tv", "phone", "phone") == \
        "001 focus=1 emitted=2 current=2"


def test_docked_a_window_on_the_other_screen_stays_there(scroll):
    # phoc would bring it to the phone: only tapping its card does that
    assert run(scroll, "1", "phone", "1", "0", "tv", "phone", "phone") == \
        "000 focus=0 emitted=-1 current=-1"


def test_docked_without_a_built_in_panel_nothing_is_raised(scroll):
    # Upstream's way on a laptop or desktop
    assert run(scroll, "1", "none", "1", "1", "phone", "phone", "phone") == \
        "000 focus=0 emitted=-1 current=-1"


def test_a_closed_overview_and_an_app_still_starting_raise_nothing(scroll):
    assert run(scroll, "1", "phone", "0", "1", "phone", "phone", "phone") == \
        "000 focus=0 emitted=-1 current=-1"
    assert run(scroll, "1", "phone", "1", "1", "phone", "starting", "phone") == \
        "000 focus=0 emitted=-1 current=-1"


def test_an_empty_carousel_raises_nothing(scroll):
    assert run(scroll, "1", "phone", "1", "-1", "phone", "phone", "phone") == \
        "000 focus=0 emitted=-1 current=-1"



def test_phosh_s_own_overview_test_has_stubs_for_what_0123_asks(prepared):
    # tests/test-overview links overview.c against stubs instead of the shell and the toplevels:
    # without these it doesn't link and the package doesn't build
    shell = (prepared / "tests/stubs/phosh.c").read_text()
    toplevel = (prepared / "tests/stubs/toplevel.c").read_text()
    assert "phosh_shell_get_builtin_monitor (PhoshShell *self)\n{\n  return NULL;\n}" in shell
    assert "phosh_toplevel_is_on_output (PhoshToplevel *self, struct wl_output *output)" in toplevel
