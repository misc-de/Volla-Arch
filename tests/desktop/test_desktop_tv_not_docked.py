# The desktop on a TV or over VNC no longer docks the phone: the phone stays a phone.
#
# phosh-plinius 0128: the mode manager counts a screen as external hardware only if it is neither
# built in nor virtual (has_external_display () of the prepared tree, compiled for the host
# against GLib with stand-ins for the shell and its monitors).
# phoc-plinius 0046: phoc keeps auto-maximize off itself while a screen in the layout lies beside
# the built-in panel, and back as asked for once it goes (has_screen_beside_builtin (),
# apply_auto_maximize (), update_auto_maximize () and phoc_desktop_set_auto_maximize () of the
# prepared tree, compiled against GLib and wayland-util with stand-ins for the desktop).

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PHOC = PKG / "phoc-plinius"
MODE = next(PHOSH.glob("0128-mode-manager-*.patch"))
BESIDE = next(PHOC.glob("0046-desktop-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def prepared_tree(name, tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp(name)
    try:
        r = run_prepare(name, work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src"


def applied(pkgbuild):
    return re.findall(r'patch -d \S+ -Np1 -i "\$srcdir/(\d{4})-', pkgbuild.read_text())


def test_pkgbuilds_apply_both_patches_last():
    phosh = applied(PHOSH / "PKGBUILD")
    assert phosh[phosh.index("0127") + 1] == "0128" and MODE.name in (PHOSH / "PKGBUILD").read_text()
    phoc = applied(PHOC / "PKGBUILD")
    assert phoc[phoc.index("0045") + 1] == "0046" and BESIDE.name in (PHOC / "PKGBUILD").read_text()


# ---------------------------------------------------------------------------------------------
# phosh: mode-manager.c

MODE_HARNESS = r"""
#include <glib.h>
#include <stdio.h>

typedef enum {
  PHOSH_MONITOR_CONNECTOR_TYPE_Unknown,
  PHOSH_MONITOR_CONNECTOR_TYPE_DSI,
  PHOSH_MONITOR_CONNECTOR_TYPE_HDMIA,
  PHOSH_MONITOR_CONNECTOR_TYPE_VIRTUAL,
} PhoshMonitorConnectorType;
typedef struct { PhoshMonitorConnectorType conn_type; } PhoshMonitor;
typedef struct { int dummy; } PhoshShell;
typedef struct { int n; PhoshMonitor monitors[4]; } PhoshMonitorManager;
typedef struct { PhoshMonitorManager *monitor_manager; } PhoshModeManager;

static PhoshShell the_shell;
static PhoshMonitor *builtin;
static PhoshShell *phosh_shell_get_default (void) { return &the_shell; }
static PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *s) { return builtin; }
static int phosh_monitor_manager_get_num_monitors (PhoshMonitorManager *m) { return m->n; }
static PhoshMonitor *
phosh_monitor_manager_get_monitor (PhoshMonitorManager *m, int i)
{
  return &m->monitors[i];
}

@CODE@

/* argv: the monitors in order; "panel" is the built-in DSI panel, "virtual" a HEADLESS
 * output (the desktop on a TV or over VNC), "hdmi" a monitor on a cable */
int
main (int argc, char **argv)
{
  PhoshMonitorManager manager = { 0 };
  PhoshModeManager self = { &manager };

  for (int i = 1; i < argc; i++) {
    PhoshMonitor *m = &manager.monitors[manager.n++];

    if (g_str_equal (argv[i], "panel")) {
      m->conn_type = PHOSH_MONITOR_CONNECTOR_TYPE_DSI;
      builtin = m;
    } else if (g_str_equal (argv[i], "virtual")) {
      m->conn_type = PHOSH_MONITOR_CONNECTOR_TYPE_VIRTUAL;
    } else {
      m->conn_type = PHOSH_MONITOR_CONNECTOR_TYPE_HDMIA;
    }
  }
  printf ("%s\n", has_external_display (&self) ? "external" : "none");
  return 0;
}
"""


@pytest.fixture(scope="module")
def mode(tmp_path_factory):
    src = prepared_tree("phosh-plinius", tmp_path_factory) / "phosh/src/mode-manager.c"
    code = block(src.read_text(), "static gboolean\nhas_external_display (PhoshModeManager *self)",
                 "\n}\n")
    d = tmp_path_factory.mktemp("mode")
    (d / "harness.c").write_text(MODE_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [d / "harness.c"], pkgs=["glib-2.0"])


def test_the_desktop_on_a_tv_doesnt_dock_the_phone(mode):
    # The phone's panel and the virtual screen of the desktop on a TV or over VNC
    assert run(mode, "panel", "virtual") == ["none"]
    assert run(mode, "virtual", "panel") == ["none"]


def test_the_phone_alone_is_no_external_display(mode):
    assert run(mode, "panel") == ["none"]


def test_a_monitor_on_a_cable_still_docks(mode):
    assert run(mode, "panel", "hdmi") == ["external"]
    assert run(mode, "panel", "virtual", "hdmi") == ["external"]


def test_without_a_built_in_panel_upstream_s_rules_stay(mode):
    # A single virtual screen (automatic tests) is none, a desktop's monitor is one
    assert run(mode, "virtual") == ["none"]
    assert run(mode, "hdmi") == ["external"]
    assert run(mode, "hdmi", "hdmi") == ["external"]


# ---------------------------------------------------------------------------------------------
# phoc: desktop.c

PHOC_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <wayland-util.h>

typedef struct { struct wl_list link; int in_layout; int wlr_output; } PhocOutput;
typedef struct { struct wl_list outputs; void *layout; gboolean maximize; } PhocDesktop;
typedef struct { gboolean maximize_wanted; } PhocDesktopPrivate;
typedef struct { int dummy; } PhocServer;
typedef struct { int dummy; } PhocInput;
typedef struct { int dummy; } PhocView;

enum { PHOC_SERVER_DEBUG_FLAG_AUTO_MAXIMIZE = 1 << 2 };

static PhocDesktopPrivate the_priv;
static PhocServer the_server;
static PhocInput the_input;
static PhocOutput *builtin;
static int debug_flags, applied, applied_enable;

static PhocDesktopPrivate *phoc_desktop_get_instance_private (PhocDesktop *d) { return &the_priv; }
static PhocServer *phoc_server_get_default (void) { return &the_server; }
static PhocInput *phoc_server_get_input (PhocServer *s) { return &the_input; }
static gboolean
phoc_server_check_debug_flags (PhocServer *s, int flags)
{
  return (debug_flags & flags) != 0;
}
static PhocOutput *phoc_desktop_get_builtin_output (PhocDesktop *d) { return builtin; }
static int *phoc_output_get_wlr_output (PhocOutput *o) { return &o->wlr_output; }
static void *
wlr_output_layout_get (void *layout, int *wlr_output)
{
  PhocOutput *o = wl_container_of (wlr_output, o, wlr_output);
  return o->in_layout ? o : NULL;
}

struct toggle_auto_max_data {
  PhocInput *input;
  gboolean   enable;
};
typedef gboolean (*PhocDesktopViewIter) (PhocDesktop *, PhocView *, gpointer);
static gboolean
toggle_auto_max_iterator (PhocDesktop *self, PhocView *view, gpointer user_data)
{
  return TRUE;
}
static void
phoc_desktop_for_each_view (PhocDesktop *self, PhocDesktopViewIter iter, gpointer data)
{
  applied++;
  applied_enable = ((struct toggle_auto_max_data *) data)->enable;
}

@CODE@

/* argv: steps; "panel"/"other" add an output (in the layout), "off:N" takes output N out of
 * the layout, "on:N" puts it back, "want:0/1" is the setting, "layout" a layout change,
 * "debug" the auto-maximize debug flag. Prints the auto-maximize that applies, how often it was
 * applied to the views and with what. */
int
main (int argc, char **argv)
{
  PhocDesktop desktop = { .maximize = FALSE };
  PhocOutput outputs[4] = { 0 };
  int n = 0;

  wl_list_init (&desktop.outputs);
  for (int i = 1; i < argc; i++) {
    if (g_str_equal (argv[i], "panel") || g_str_equal (argv[i], "other")) {
      outputs[n].in_layout = 1;
      wl_list_insert (desktop.outputs.prev, &outputs[n].link);
      if (g_str_equal (argv[i], "panel"))
        builtin = &outputs[n];
      n++;
    } else if (g_str_has_prefix (argv[i], "off:")) {
      outputs[atoi (argv[i] + 4)].in_layout = 0;
    } else if (g_str_has_prefix (argv[i], "on:")) {
      outputs[atoi (argv[i] + 3)].in_layout = 1;
    } else if (g_str_has_prefix (argv[i], "want:")) {
      phoc_desktop_set_auto_maximize (&desktop, atoi (argv[i] + 5));
    } else if (g_str_equal (argv[i], "layout")) {
      update_auto_maximize (&desktop, FALSE);
    } else if (g_str_equal (argv[i], "debug")) {
      debug_flags = PHOC_SERVER_DEBUG_FLAG_AUTO_MAXIMIZE;
    }
  }
  printf ("maximize=%d applied=%d enable=%d\n", desktop.maximize, applied, applied_enable);
  return 0;
}
"""


@pytest.fixture(scope="module")
def beside(tmp_path_factory):
    text = (prepared_tree("phoc-plinius", tmp_path_factory) / "phoc/src/desktop.c").read_text()
    code = "\n".join([
        "static void update_auto_maximize (PhocDesktop *self, gboolean force);",
        block(text, "static gboolean\nhas_screen_beside_builtin (PhocDesktop *self)", "\n}\n"),
        block(text, "static void\napply_auto_maximize (PhocDesktop *self, gboolean enable)", "\n}\n"),
        block(text, "static void\nupdate_auto_maximize (PhocDesktop *self, gboolean force)\n{",
              "\n}\n"),
        block(text, "void\nphoc_desktop_set_auto_maximize (PhocDesktop *self, gboolean enable)",
              "\n}\n"),
    ])
    d = tmp_path_factory.mktemp("beside")
    (d / "harness.c").write_text(PHOC_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [d / "harness.c"], flags=["-include", "stdlib.h"],
                     pkgs=["glib-2.0", "wayland-server"])


def test_the_phone_alone_maximizes_as_asked(beside):
    assert run(beside, "panel", "want:1") == ["maximize=1", "applied=1", "enable=1"]
    assert run(beside, "panel", "want:0") == ["maximize=0", "applied=1", "enable=0"]


def test_beside_the_panel_a_second_screen_floats(beside):
    # Phosh no longer docks for the TV and asks for auto-maximize: it stays off
    assert run(beside, "panel", "other", "want:1") == ["maximize=0", "applied=1", "enable=0"]


def test_a_tv_coming_and_going_switches_it(beside):
    # Comes: the views stay where they are (enable 0); goes: they maximize again
    assert run(beside, "panel", "want:1", "other", "layout") == [
        "maximize=0", "applied=2", "enable=0"]
    assert run(beside, "panel", "want:1", "other", "layout", "off:1", "layout") == [
        "maximize=1", "applied=3", "enable=1"]
    # An output that is known but not in the layout isn't beside the panel
    assert run(beside, "panel", "other", "off:1", "want:1") == ["maximize=1", "applied=1", "enable=1"]


def test_a_layout_change_without_a_new_screen_leaves_the_views_alone(beside):
    assert run(beside, "panel", "want:1", "layout", "layout") == [
        "maximize=1", "applied=1", "enable=1"]


def test_without_a_built_in_panel_the_setting_applies_as_it_is(beside):
    # phoc's own tests run on headless outputs only
    assert run(beside, "other", "other", "want:1") == ["maximize=1", "applied=1", "enable=1"]


def test_the_debug_flag_still_keeps_it_on(beside):
    assert run(beside, "debug", "panel", "other", "want:1") == ["maximize=1", "applied=1", "enable=1"]
