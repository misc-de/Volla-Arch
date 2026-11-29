# phosh-plinius 0119-0121: the lock screen at startup and its emergency parts.
#
# 0121: Phosh locks before it has a top bar. The lock screen's content waits until the top bar
# shows the status icons it showed the last time and stayed unchanged for a moment (top-panel.c),
# or until the shell's deadline (shell.c), then fades in (lockscreen.c). Each of the three parts
# is compiled for the host as it is in the patch, against GLib with small stand-ins for GTK and
# the shell.
# 0120: the emergency menu draws the lock screen's background below its content (emergency-menu.c,
# compiled against GTK 3 without a display, drawing into a cairo image).
# 0119: the emergency button in the middle above the fingerprint sensor (update_slide_hint () of
# the prepared tree, from the source cache).
# 0124: the lock screen keeps to the screen's height: the unlock page counts the button's margin
# once (the same function, against a stand-in that counts the margins in the natural height as GTK
# does), and center_unlock_page () centers within the configured height, not the allocation, and
# gives a window that grew past it the configured size back.
# 0126: beside a fingerprint sensor the emergency button sits in the lower left corner, its label
# on up to two lines; without a sensor in the middle of the bottom edge (update_slide_hint ()).

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
CENTER = next(PHOSH.glob("0119-lockscreen-*.patch"))
LOOK = next(PHOSH.glob("0120-emergency-menu-*.patch"))
REVEAL = next(PHOSH.glob("0121-shell-*.patch"))
ONCE = next(PHOSH.glob("0124-lockscreen-*.patch"))
CORNER = next(PHOSH.glob("0126-lockscreen-*.patch"))

# Harness time: the quiet time and one "second" of g_timeout_add_seconds in milliseconds
SETTLE_MS = 150
SECOND_MS = 60


def test_pkgbuild_applies_the_three_patches_after_the_force_quit():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    at = applied.index("0118")
    assert applied[at + 1:at + 4] == ["0119", "0120", "0121"]
    for patch in (CENTER, LOOK, REVEAL):
        assert patch.name in pkgbuild


def file_part(patch, path):
    return patch.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]


def added(patch, path):
    return "\n".join(l[1:] for l in file_part(patch, path).splitlines() if l.startswith("+")) + "\n"


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args, env=None):
    return subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30,
                          env=env)


# ---------------------------------------------------------------------------------------------
# top-panel.c: when the top bar counts as loaded

TOP_HARNESS = r"""
#include <glib-object.h>
#include <glib/gstdio.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { GObject parent; gboolean present; char *icon_name; } FakeInfo;
typedef struct { GObjectClass parent_class; } FakeInfoClass;
G_DEFINE_TYPE (FakeInfo, fake_info, G_TYPE_OBJECT)

static void
fake_info_set_property (GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
  FakeInfo *self = (FakeInfo *) object;

  if (id == 1) {
    self->present = g_value_get_boolean (value);
  } else {
    g_free (self->icon_name);
    self->icon_name = g_value_dup_string (value);
  }
}

static void
fake_info_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  FakeInfo *self = (FakeInfo *) object;

  if (id == 1)
    g_value_set_boolean (value, self->present);
  else
    g_value_set_string (value, self->icon_name);
}

static void
fake_info_class_init (FakeInfoClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->set_property = fake_info_set_property;
  object_class->get_property = fake_info_get_property;
  g_object_class_install_property (object_class, 1,
    g_param_spec_boolean ("present", "", "", FALSE, G_PARAM_READWRITE));
  g_object_class_install_property (object_class, 2,
    g_param_spec_string ("icon-name", "", "", NULL, G_PARAM_READWRITE));
}

static void fake_info_init (FakeInfo *self) { }

typedef GObject GtkWidget;

typedef struct {
  GObject    parent;
  GtkWidget *wwaninfo;
  GtkWidget *wifiinfo;
  GtkWidget *btinfo;
  GtkWidget *batteryinfo;
  GStrv      expected_icons;
  gboolean   loaded;
  guint      settle_id;
  guint      save_icons_id;
} PhoshTopPanel;
typedef struct { GObjectClass parent_class; } PhoshTopPanelClass;
G_DEFINE_TYPE (PhoshTopPanel, phosh_top_panel, G_TYPE_OBJECT)
#define PHOSH_TOP_PANEL(o) ((PhoshTopPanel *) (o))

enum { PROP_0, PROP_LOADED, PROP_LAST_PROP };
static GParamSpec *props[PROP_LAST_PROP];

static void
phosh_top_panel_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_boolean (value, PHOSH_TOP_PANEL (object)->loaded);
}

static void
phosh_top_panel_class_init (PhoshTopPanelClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->get_property = phosh_top_panel_get_property;
  props[PROP_LOADED] = g_param_spec_boolean ("loaded", "", "", FALSE,
                                             G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY);
  g_object_class_install_properties (object_class, PROP_LAST_PROP, props);
}

static void phosh_top_panel_init (PhoshTopPanel *self) { }

#define g_timeout_add_seconds(s, f, d) g_timeout_add ((s) * SECOND_MS, f, d)

@CODE@

static gboolean
quit_cb (gpointer loop)
{
  g_main_loop_quit (loop);
  return G_SOURCE_REMOVE;
}

static void
wait_ms (int ms)
{
  GMainLoop *loop = g_main_loop_new (NULL, FALSE);

  g_timeout_add (ms, quit_cb, loop);
  g_main_loop_run (loop);
  g_main_loop_unref (loop);
}

static int notifies;

static void
on_loaded (GObject *object, GParamSpec *pspec, gpointer data)
{
  notifies++;
}

static GObject *
info (PhoshTopPanel *self, const char *name)
{
  if (g_str_equal (name, "wwan"))
    return self->wwaninfo;
  if (g_str_equal (name, "wifi"))
    return self->wifiinfo;
  if (g_str_equal (name, "bt"))
    return self->btinfo;
  return self->batteryinfo;
}

int
main (int argc, char **argv)
{
  PhoshTopPanel *self = g_object_new (phosh_top_panel_get_type (), NULL);
  int icons = 0;

  self->wwaninfo = g_object_new (fake_info_get_type (), NULL);
  self->wifiinfo = g_object_new (fake_info_get_type (), NULL);
  self->btinfo = g_object_new (fake_info_get_type (), NULL);
  self->batteryinfo = g_object_new (fake_info_get_type (), NULL);
  g_signal_connect (self, "notify::loaded", G_CALLBACK (on_loaded), NULL);

  for (int i = 1; i < argc; i++) {
    const char *a = argv[i];

    if (g_str_equal (a, "setup")) {
      setup_loaded (self);
    } else if (g_str_equal (a, "nobt")) {
      self->btinfo = NULL;
    } else if (g_str_has_prefix (a, "wait=")) {
      wait_ms (atoi (a + 5));
    } else if (g_str_has_prefix (a, "on=")) {
      g_object_set (info (self, a + 3), "present", TRUE, NULL);
    } else if (g_str_has_prefix (a, "off=")) {
      g_object_set (info (self, a + 4), "present", FALSE, NULL);
    } else if (g_str_has_prefix (a, "icon=")) {
      g_autofree char *name = g_strdup_printf ("icon-%d", ++icons);

      g_object_set (info (self, a + 5), "icon-name", name, NULL);
    } else if (g_str_equal (a, "print")) {
      g_autofree char *path = get_icons_file ();
      g_autofree char *contents = NULL;

      if (g_file_get_contents (path, &contents, NULL, NULL))
        g_strdelimit (contents, "\n", '|');
      printf ("loaded=%d notifies=%d file=%s\n", self->loaded, notifies,
              contents ? contents : "<none>");
    } else {
      fprintf (stderr, "unknown step %s\n", a);
      return 2;
    }
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def top_bar(tmp_path_factory):
    d = tmp_path_factory.mktemp("top-bar")
    code = block(added(REVEAL, "src/top-panel.c"), "#define TOP_BAR_SETTLE_MS",
                 "  on_top_bar_icon_changed (self);\n}\n")
    code, n = re.subn(r"(#define TOP_BAR_SETTLE_MS\s+)\d+", rf"\g<1>{SETTLE_MS}", code)
    assert n == 1
    src = d / "harness.c"
    src.write_text(TOP_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], flags=[f"-DSECOND_MS={SECOND_MS}"],
                     pkgs=["gobject-2.0"])


@pytest.fixture
def cache(tmp_path):
    d = tmp_path / "cache"
    (d / "plinius").mkdir(parents=True)
    return d


def top(program, cache, *steps):
    r = run(program, *steps, env={"XDG_CACHE_HOME": str(cache), "PATH": "/usr/bin:/bin",
                                  "HOME": str(cache.parent)})
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def icons_file(cache):
    return cache / "plinius" / "top-bar-icons"


def test_without_a_list_the_quiet_time_counts_and_the_list_is_written(top_bar, cache):
    out = top(top_bar, cache, "on=wifi", "on=battery", "setup",
              f"wait={SETTLE_MS // 2}", "print", f"wait={SETTLE_MS}", "print")
    assert out == ["loaded=0 notifies=0 file=<none>", "loaded=1 notifies=1 file=wifi|battery"]


def test_the_bar_waits_for_the_icons_of_the_last_time(top_bar, cache):
    icons_file(cache).write_text("wwan\nwifi\nbattery")
    out = top(top_bar, cache, "on=wifi", "on=battery", "setup", f"wait={SETTLE_MS * 4}", "print",
              "on=wwan", f"wait={SETTLE_MS // 2}", "print", f"wait={SETTLE_MS}", "print")
    assert out == ["loaded=0 notifies=0 file=wwan|wifi|battery",
                   "loaded=0 notifies=0 file=wwan|wifi|battery",
                   "loaded=1 notifies=1 file=wwan|wifi|battery"]


def test_every_change_of_an_icon_starts_the_quiet_time_anew(top_bar, cache):
    icons_file(cache).write_text("wifi")
    step = f"wait={SETTLE_MS * 2 // 3}"
    out = top(top_bar, cache, "on=wifi", "setup", step, "icon=wifi", step, "icon=wwan", step,
              "print", f"wait={SETTLE_MS}", "print")
    assert out == ["loaded=0 notifies=0 file=wifi", "loaded=1 notifies=1 file=wifi"]


def test_once_loaded_a_change_is_saved_for_the_next_start(top_bar, cache):
    icons_file(cache).write_text("wwan\nwifi")
    out = top(top_bar, cache, "on=wwan", "on=wifi", "setup", f"wait={SETTLE_MS * 2}", "print",
              "off=wwan", f"wait={SECOND_MS * 5 // 2}", "print",
              f"wait={SECOND_MS * 4}", "print", "on=bt", f"wait={SECOND_MS * 7}", "print")
    assert out == ["loaded=1 notifies=1 file=wwan|wifi", "loaded=1 notifies=1 file=wwan|wifi",
                   "loaded=1 notifies=1 file=wifi", "loaded=1 notifies=1 file=wifi|bt"]


def test_unknown_names_and_blanks_in_the_list_are_ignored(top_bar, cache):
    icons_file(cache).write_text(" wifi \nmodem\n\nbattery\n")
    out = top(top_bar, cache, "on=wifi", "setup", f"wait={SETTLE_MS * 3}", "print",
              "on=battery", f"wait={SETTLE_MS * 2}", "print")
    assert [l.split()[0] for l in out] == ["loaded=0", "loaded=1"]


def test_an_unchanged_list_is_not_written_again(top_bar, cache):
    icons_file(cache).write_text(" wifi \nmodem\n\nbattery\n")
    top(top_bar, cache, "on=wifi", "on=battery", "setup", f"wait={SETTLE_MS * 2}",
        "icon=wifi", f"wait={SECOND_MS * 7}", "print")
    assert icons_file(cache).read_text() == " wifi \nmodem\n\nbattery\n"


def test_an_icon_that_is_gone_leaves_it_to_the_shell_s_deadline(top_bar, cache):
    icons_file(cache).write_text("bt\nwifi")
    out = top(top_bar, cache, "nobt", "on=wifi", "setup", f"wait={SETTLE_MS * 4}", "print")
    assert out == ["loaded=0 notifies=0 file=bt|wifi"]


def test_a_cache_that_cannot_be_written_doesnt_hold_the_bar_up(top_bar, tmp_path):
    blocked = tmp_path / "cache"
    blocked.write_text("not a directory")
    r = run(top_bar, "on=wifi", "setup", f"wait={SETTLE_MS * 2}", "print",
            env={"XDG_CACHE_HOME": str(blocked), "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["loaded=1 notifies=1 file=<none>"]


def test_the_list_lives_in_the_user_s_cache():
    code = added(REVEAL, "src/top-panel.c")
    assert 'g_build_filename (g_get_user_cache_dir (), "plinius", TOP_BAR_ICONS_FILE, NULL)' in code
    assert re.search(r"#define TOP_BAR_SETTLE_MS\s+1000\b", code)
    # The bar starts waiting when it is made, for the four icons of the hardware
    assert "  setup_loaded (self);" in code
    for name in ("wwaninfo", "wifiinfo", "btinfo"):
        assert f"bind_template_child (widget_class, PhoshTopPanel, {name});" in code


# ---------------------------------------------------------------------------------------------
# shell.c: the deadline and the shell's own flag

SHELL_HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <string.h>

typedef struct { gboolean loaded; } PhoshTopPanel;

static gboolean
phosh_top_panel_get_loaded (PhoshTopPanel *panel)
{
  return panel->loaded;
}

typedef struct { GObject parent; } PhoshShell;
typedef struct { GObjectClass parent_class; } PhoshShellClass;
G_DEFINE_TYPE (PhoshShell, phosh_shell, G_TYPE_OBJECT)
#define PHOSH_SHELL(o) ((PhoshShell *) (o))

typedef struct { gboolean top_bar_loaded; guint top_bar_load_id; } PhoshShellPrivate;
static PhoshShellPrivate the_priv;
#define phosh_shell_get_instance_private(s) (&the_priv)

enum { PROP_0, PROP_TOP_BAR_LOADED, PROP_LAST_PROP };
static GParamSpec *props[PROP_LAST_PROP];

static void
phosh_shell_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_boolean (value, the_priv.top_bar_loaded);
}

static void
phosh_shell_class_init (PhoshShellClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->get_property = phosh_shell_get_property;
  props[PROP_TOP_BAR_LOADED] = g_param_spec_boolean ("top-bar-loaded", "", "", FALSE,
                                                     G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY);
  g_object_class_install_properties (object_class, PROP_LAST_PROP, props);
}

static void phosh_shell_init (PhoshShell *self) { }

@CODE@

static int notifies;

static void
on_notify (GObject *object, GParamSpec *pspec, gpointer data)
{
  notifies++;
}

static gboolean never (gpointer data) { return G_SOURCE_CONTINUE; }

int
main (int argc, char **argv)
{
  PhoshShell *self = g_object_new (phosh_shell_get_type (), NULL);
  PhoshTopPanel panel = { FALSE };

  g_signal_connect (self, "notify::top-bar-loaded", G_CALLBACK (on_notify), NULL);
  the_priv.top_bar_load_id = g_timeout_add_seconds (1000, never, NULL);

  for (int i = 1; i < argc; i++) {
    if (g_str_equal (argv[i], "panel")) {
      on_top_panel_loaded (self, NULL, &panel);
    } else if (g_str_equal (argv[i], "panel-loaded")) {
      panel.loaded = TRUE;
      on_top_panel_loaded (self, NULL, &panel);
    } else if (g_str_equal (argv[i], "deadline")) {
      guint id = the_priv.top_bar_load_id;

      /* What the main loop does when the timeout fires */
      if (id)
        g_source_destroy (g_main_context_find_source_by_id (NULL, id));
      on_top_bar_load_timeout (self);
    }
    printf ("loaded=%d notifies=%d timer=%d\n", the_priv.top_bar_loaded, notifies,
            the_priv.top_bar_load_id != 0);
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def shell(tmp_path_factory):
    d = tmp_path_factory.mktemp("shell")
    code = block(added(REVEAL, "src/shell.c"), "#define TOP_BAR_LOAD_SECONDS",
                 "    set_top_bar_loaded (self);\n}\n")
    src = d / "harness.c"
    src.write_text(SHELL_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"])


def test_a_loaded_top_bar_shows_the_lock_screen_and_ends_the_deadline(shell):
    r = run(shell, "panel", "panel-loaded", "panel-loaded")
    assert r.stdout.splitlines() == ["loaded=0 notifies=0 timer=1", "loaded=1 notifies=1 timer=0",
                                     "loaded=1 notifies=1 timer=0"]


def test_after_the_deadline_the_lock_screen_shows_what_the_bar_has(shell):
    r = run(shell, "panel", "deadline", "panel-loaded")
    assert r.stdout.splitlines() == ["loaded=0 notifies=0 timer=1", "loaded=1 notifies=1 timer=0",
                                     "loaded=1 notifies=1 timer=0"]
    assert "Top bar not loaded after 10 seconds" in r.stderr


def test_the_deadline_starts_with_the_shell():
    code = added(REVEAL, "src/shell.c")
    assert re.search(r"#define TOP_BAR_LOAD_SECONDS 10\b", code)
    constructed = block(code, "  priv->top_bar_load_id = g_timeout_add_seconds_once", ";")
    assert "TOP_BAR_LOAD_SECONDS" in constructed and "on_top_bar_load_timeout" in constructed
    # A top bar made again (another monitor) reports too, one already loaded at once
    assert '"notify::loaded",' in code
    assert "  on_top_panel_loaded (self, NULL, PHOSH_TOP_PANEL (priv->top_panel));" in code
    raw = file_part(REVEAL, "src/shell.c")
    assert "+  g_clear_handle_id (&priv->top_bar_load_id, g_source_remove);\n \n   panels_dispose" in raw


# ---------------------------------------------------------------------------------------------
# lockscreen.c: the content waits and fades in

LOCK_HARNESS = r"""
#include <glib-object.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

typedef struct { gint64 time; } GdkFrameClock;
typedef struct _GtkWidget GtkWidget;
typedef gboolean (*GtkTickCallback) (GtkWidget *, GdkFrameClock *, gpointer);
struct _GtkWidget {
  double          opacity;
  gboolean        sensitive;
  gboolean        mapped;
  GtkTickCallback tick;
  gpointer        tick_data;
};

static gint64 gdk_frame_clock_get_frame_time (GdkFrameClock *clock) { return clock->time; }
static void gtk_widget_set_opacity (GtkWidget *w, double opacity) { w->opacity = opacity; }
static void gtk_widget_set_sensitive (GtkWidget *w, gboolean s) { w->sensitive = s; }
static gboolean gtk_widget_get_mapped (GtkWidget *w) { return w->mapped; }

static guint
gtk_widget_add_tick_callback (GtkWidget *w, GtkTickCallback cb, gpointer data, GDestroyNotify n)
{
  w->tick = cb;
  w->tick_data = data;
  return 7;
}

typedef struct { int dummy; } PhoshLockscreen;
typedef struct {
  GtkWidget *carousel;
  gboolean   content_shown;
  guint      content_fade_id;
  gint64     content_fade_start;
} PhoshLockscreenPrivate;
static PhoshLockscreenPrivate the_priv;
#define phosh_lockscreen_get_instance_private(s) (&the_priv)
#define PHOSH_LOCKSCREEN(o) ((PhoshLockscreen *) (o))

typedef struct { gboolean loaded; } PhoshShell;
static PhoshShell the_shell;
static PhoshShell *phosh_shell_get_default (void) { return &the_shell; }
static gboolean phosh_shell_get_top_bar_loaded (PhoshShell *shell) { return shell->loaded; }

static const char *connected_signal;
static GCallback connected_cb;
#define g_signal_connect_object(i, s, cb, d, f) \
  do { connected_signal = (s); connected_cb = (cb); } while (0)

@CODE@

typedef void (*NotifyCb) (PhoshLockscreen *, GParamSpec *, PhoshShell *);

static void
print (GtkWidget *carousel)
{
  printf ("shown=%d opacity=%.3f sensitive=%d tick=%d fade=%u signal=%s\n",
          the_priv.content_shown, carousel->opacity, carousel->sensitive, carousel->tick != NULL,
          the_priv.content_fade_id, connected_signal ? connected_signal : "-");
}

int
main (int argc, char **argv)
{
  PhoshLockscreen self;
  GtkWidget carousel = { 1.0, TRUE, TRUE, NULL, NULL };
  GdkFrameClock clock = { 1000000 };

  the_priv.carousel = &carousel;
  for (int i = 1; i < argc; i++) {
    const char *a = argv[i];

    if (g_str_equal (a, "loaded")) {
      the_shell.loaded = TRUE;
    } else if (g_str_equal (a, "unmapped")) {
      carousel.mapped = FALSE;
    } else if (g_str_equal (a, "setup")) {
      setup_content (&self);
    } else if (g_str_equal (a, "notify")) {
      ((NotifyCb) connected_cb) (&self, NULL, &the_shell);
    } else if (g_str_equal (a, "call")) {
      show_content (&self, FALSE);
    } else if (g_str_has_prefix (a, "tick=")) {
      gboolean more;

      clock.time = 1000000 + g_ascii_strtoll (a + 5, NULL, 10) * 1000;
      more = carousel.tick (&carousel, &clock, carousel.tick_data);
      printf ("more=%d ", more);
      if (!more)
        carousel.tick = NULL;
    }
    print (&carousel);
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def lock(tmp_path_factory):
    d = tmp_path_factory.mktemp("lock")
    code = block(added(REVEAL, "src/lockscreen.c"), "#define CONTENT_FADE_US",
                 "G_CALLBACK (on_top_bar_loaded), self, G_CONNECT_SWAPPED);\n}\n")
    src = d / "harness.c"
    src.write_text(LOCK_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], flags=["-lm"], pkgs=["gobject-2.0"])


def lock_states(program, *steps):
    r = run(program, *steps)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_a_lock_screen_after_the_start_shows_its_content_at_once(lock):
    assert lock_states(lock, "loaded", "setup") == [
        "shown=0 opacity=1.000 sensitive=1 tick=0 fade=0 signal=-",
        "shown=1 opacity=1.000 sensitive=1 tick=0 fade=0 signal=-"]


def test_at_startup_the_content_waits_hidden_and_untouchable(lock):
    out = lock_states(lock, "setup", "notify", "loaded", "notify", "tick=0", "tick=150", "tick=300")
    # A notification while the bar still loads changes nothing
    assert out[0] == out[1] == out[2]
    out = out[2:]
    assert out[0] == "shown=0 opacity=0.000 sensitive=0 tick=0 fade=0 signal=notify::top-bar-loaded"
    # The shell said loaded: it can be touched at once and fades in over 300 ms
    assert out[1] == "shown=1 opacity=0.000 sensitive=1 tick=1 fade=7 signal=notify::top-bar-loaded"
    assert out[2].startswith("more=1 shown=1 opacity=0.000 ")
    half = float(re.search(r"opacity=([\d.]+)", out[3]).group(1))
    assert out[3].startswith("more=1 ") and 0.8 < half < 0.9
    assert out[4] == "more=0 shown=1 opacity=1.000 sensitive=1 tick=0 fade=0 signal=notify::top-bar-loaded"


def test_a_call_shows_the_content_without_waiting(lock):
    out = lock_states(lock, "setup", "call", "notify")
    assert out[1:] == ["shown=1 opacity=1.000 sensitive=1 tick=0 fade=0 signal=notify::top-bar-loaded"] * 2


def test_an_unmapped_lock_screen_shows_its_content_without_fading(lock):
    out = lock_states(lock, "unmapped", "setup", "loaded", "notify")
    assert out[-1] == "shown=1 opacity=1.000 sensitive=1 tick=0 fade=0 signal=notify::top-bar-loaded"


def test_keys_and_swipes_wait_for_the_content():
    code = added(REVEAL, "src/lockscreen.c")
    assert "  if (!priv->content_shown)\n    return GDK_EVENT_PROPAGATE;\n" in code
    assert ("  if (!priv->content_shown) {\n"
            "    gtk_gesture_set_state (gesture, GTK_EVENT_SEQUENCE_DENIED);") in code
    assert "  show_content (self, FALSE);\n" in code
    assert "  setup_content (self);\n" in code
    assert "gtk_widget_remove_tick_callback (priv->carousel, priv->content_fade_id);" in code


# ---------------------------------------------------------------------------------------------
# emergency-menu.c: the lock screen's background

MENU_HARNESS = r"""
#define G_DISABLE_CAST_CHECKS
#include <gtk/gtk.h>
#include <stdio.h>
#include <string.h>

typedef struct { GdkPixbuf *bg_pixbuf; GdkPixbuf *bg_source; } PhoshEmergencyMenu;
#define PHOSH_EMERGENCY_MENU(o) ((PhoshEmergencyMenu *) (o))

typedef struct { int dummy; } PhoshShell;
typedef struct { int dummy; } PhoshLockscreenManager;
typedef struct { int dummy; } PhoshStyleManager;
typedef struct { GdkPixbuf *pixbuf; } PhoshBackgroundImage;

static PhoshShell the_shell;
static PhoshLockscreenManager the_manager;
static PhoshStyleManager the_style;
static PhoshBackgroundImage the_image;
static gboolean high_contrast, has_image = TRUE;
static int fake_width = 10, fake_height = 20, fake_scale = 1, scaled, parent_draws;
static GdkRGBA bg = { 0, 0, 1, 1 };

static PhoshShell *phosh_shell_get_default (void) { return &the_shell; }
static PhoshLockscreenManager *phosh_shell_get_lockscreen_manager (PhoshShell *s) { return &the_manager; }
static PhoshStyleManager *phosh_shell_get_style_manager (PhoshShell *s) { return &the_style; }
static gboolean phosh_style_manager_is_high_contrast (PhoshStyleManager *m) { return high_contrast; }
static PhoshBackgroundImage *
phosh_lockscreen_manager_get_bg_image (PhoshLockscreenManager *m)
{
  return has_image ? &the_image : NULL;
}
static GdkPixbuf *phosh_background_image_get_pixbuf (PhoshBackgroundImage *i) { return i->pixbuf; }

static GdkPixbuf *
phosh_utils_pixbuf_scale_to_min (GdkPixbuf *src, int min_width, int min_height)
{
  scaled++;
  return gdk_pixbuf_scale_simple (src, min_width, min_height, GDK_INTERP_NEAREST);
}

#define gtk_widget_get_style_context(w) ((GtkStyleContext *) NULL)
#define gtk_widget_get_allocated_width(w) fake_width
#define gtk_widget_get_allocated_height(w) fake_height
#define gtk_widget_get_scale_factor(w) fake_scale

static gboolean
fake_lookup_color (GtkStyleContext *c, const char *name, GdkRGBA *color)
{
  if (strcmp (name, "phosh_bg_color") != 0)
    return FALSE;
  *color = bg;
  return TRUE;
}
#define gtk_style_context_lookup_color fake_lookup_color

static gboolean
parent_draw (GtkWidget *w, cairo_t *cr)
{
  parent_draws++;
  return FALSE;
}
static GtkWidgetClass *phosh_emergency_menu_parent_class;

@CODE@

static GdkPixbuf *
solid (guint32 rgb)
{
  GdkPixbuf *p = gdk_pixbuf_new (GDK_COLORSPACE_RGB, FALSE, 8, 4, 4);

  gdk_pixbuf_fill (p, rgb << 8 | 0xff);
  return p;
}

static void
draw (PhoshEmergencyMenu *menu)
{
  int width = fake_width, height = fake_height;
  cairo_surface_t *surface = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, width, height);
  cairo_t *cr = cairo_create (surface);
  guint32 pixel;

  /* What the compositor would see through a transparent page */
  cairo_set_source_rgba (cr, 0, 1, 0, 1);
  cairo_paint (cr);
  emergency_menu_draw ((GtkWidget *) menu, cr);
  cairo_surface_flush (surface);
  pixel = *(guint32 *) (cairo_image_surface_get_data (surface) +
                        (height / 2) * cairo_image_surface_get_stride (surface) + (width / 2) * 4);
  printf ("pixel=%08x scaled=%d parent=%d size=%dx%d\n", pixel, scaled, parent_draws,
          menu->bg_pixbuf ? gdk_pixbuf_get_width (menu->bg_pixbuf) : 0,
          menu->bg_pixbuf ? gdk_pixbuf_get_height (menu->bg_pixbuf) : 0);
  cairo_destroy (cr);
  cairo_surface_destroy (surface);
}

int
main (int argc, char **argv)
{
  PhoshEmergencyMenu menu = { NULL, NULL };

  phosh_emergency_menu_parent_class = g_new0 (GtkWidgetClass, 1);
  phosh_emergency_menu_parent_class->draw = parent_draw;
  the_image.pixbuf = solid (0xff0000);

  for (int i = 1; i < argc; i++) {
    const char *a = argv[i];

    if (g_str_equal (a, "draw"))
      draw (&menu);
    else if (g_str_equal (a, "hc"))
      high_contrast = TRUE;
    else if (g_str_equal (a, "noimage"))
      has_image = FALSE;
    else if (g_str_equal (a, "translucent"))
      bg.alpha = 0.5;
    else if (g_str_equal (a, "scale2"))
      fake_scale = 2;
    else if (g_str_equal (a, "smaller"))
      fake_width = 8, fake_height = 16;
    else if (g_str_equal (a, "bigger"))
      fake_width = 12, fake_height = 24;
    else if (g_str_equal (a, "newimage"))
      the_image.pixbuf = solid (0xffff00);
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def menu(tmp_path_factory):
    d = tmp_path_factory.mktemp("menu")
    code = block(added(LOOK, "src/emergency-menu.c"), "static GdkPixbuf *\nget_bg_pixbuf",
                 "->draw (widget, cr);\n}\n")
    src = d / "harness.c"
    src.write_text(MENU_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gtk+-3.0"])


def menu_draws(program, *steps):
    r = run(program, *steps)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


RED, YELLOW, BLUE = "ffff0000", "ffffff00", "ff0000ff"


def test_the_menu_lies_on_the_lock_screen_s_image(menu):
    out = menu_draws(menu, "draw", "draw", "smaller", "draw", "bigger", "draw", "newimage", "draw")
    assert out == [f"pixel={RED} scaled=1 parent=1 size=10x20",
                   # The same size: the image is scaled once
                   f"pixel={RED} scaled=1 parent=2 size=10x20",
                   f"pixel={RED} scaled=1 parent=3 size=10x20",
                   f"pixel={RED} scaled=2 parent=4 size=12x24",
                   # A new background image (e.g. the dark variant) is taken
                   f"pixel={YELLOW} scaled=3 parent=5 size=12x24"]


def test_the_image_is_scaled_for_the_screen_s_pixels(menu):
    assert menu_draws(menu, "scale2", "draw") == [f"pixel={RED} scaled=1 parent=1 size=20x40"]


def test_high_contrast_and_no_image_cover_the_screen_in_the_plain_color(menu):
    assert menu_draws(menu, "hc", "draw") == [f"pixel={BLUE} scaled=0 parent=1 size=0x0"]
    assert menu_draws(menu, "noimage", "translucent", "draw") == [
        f"pixel={BLUE} scaled=0 parent=1 size=0x0"]


def test_the_menu_has_no_card_and_no_dimming():
    css = added(LOOK, "src/stylesheet/common.css")
    rule = block(css, "phosh-emergency-menu.phosh-system-modal,", "}")
    assert "phosh-emergency-menu .phosh-system-modal-dialog.fullscreen {" in rule
    assert "background-color: transparent;" in rule
    keys = block(css, ".phosh-emergency-dial cui-keypad > grid > button {\n  border: none;", "}")
    assert "background: none;" in keys and "border-radius: 9999px;" in keys
    assert "  widget_class->draw = emergency_menu_draw;" in added(LOOK, "src/emergency-menu.c")
    header = added(LOOK, "src/lockscreen-manager.h")
    assert "phosh_lockscreen_manager_get_bg_image (PhoshLockscreenManager *self);" in header


# ---------------------------------------------------------------------------------------------
# lockscreen.c of the prepared tree: the emergency button in the middle

SLIDE_HARNESS = r"""
#include <glib.h>
#include <math.h>
#include <stdio.h>

typedef enum { GTK_ALIGN_FILL, GTK_ALIGN_START, GTK_ALIGN_END, GTK_ALIGN_CENTER } GtkAlign;
typedef struct _GtkWidget GtkWidget;
struct _GtkWidget {
  const char *name; int margin_bottom; int height; int margin_top;
  GtkAlign halign; int max_width_chars; GtkWidget *child;
};
#define GTK_WIDGET(w) ((GtkWidget *) (w))
#define GTK_BIN(w) ((GtkWidget *) (w))
#define GTK_LABEL(w) ((GtkWidget *) (w))
#define GTK_IS_LABEL(w) ((w) != NULL)

static void gtk_widget_set_halign (GtkWidget *w, GtkAlign align) { w->halign = align; }
static GtkWidget *gtk_bin_get_child (GtkWidget *w) { return w->child; }
static void gtk_label_set_max_width_chars (GtkWidget *w, int chars) { w->max_width_chars = chars; }

static void gtk_widget_set_margin_bottom (GtkWidget *w, int margin) { w->margin_bottom = margin; }
static int gtk_widget_get_margin_bottom (GtkWidget *w) { return w->margin_bottom; }
static int gtk_widget_get_margin_top (GtkWidget *w) { return w->margin_top; }
/* As GTK 3: the natural height includes the widget's margins */
static void
gtk_widget_get_preferred_height (GtkWidget *w, int *minimum, int *natural)
{
  *natural = w->margin_top + w->height + w->margin_bottom;
}

#define PHOSH_MONITOR_TRANSFORM_NORMAL 0
typedef struct {
  int width, height, height_mm, transform;
  struct { int width; } logical;
} PhoshMonitor;

typedef struct { int dummy; } PhoshShell;
static PhoshShell the_shell;
static PhoshMonitor the_monitor = { 1080, 2400, 129, 0, { 360 } };
static PhoshShell *phosh_shell_get_default (void) { return &the_shell; }
static PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *s) { return &the_monitor; }
static PhoshMonitor *phosh_shell_get_primary_monitor (PhoshShell *s) { return &the_monitor; }

typedef struct { int dummy; } PhoshLockscreen;
typedef struct {
  int        udfps_top;
  gboolean   udfps_active;
  GtkWidget *box_slide_hint;
  GtkWidget *btn_emergency;
  GtkWidget *box_unlock;
} PhoshLockscreenPrivate;
static PhoshLockscreenPrivate the_priv;
#define phosh_lockscreen_get_instance_private(s) (&the_priv)

@DEFINES@

@CODE@

int
main (int argc, char **argv)
{
  PhoshLockscreen self;
  GtkWidget hint = { "hint" }, label = { "label" }, box = { "unlock" };
  GtkWidget button = { "emergency", 0, 52, 0, GTK_ALIGN_CENTER, 0, &label };

  the_priv.box_slide_hint = &hint;
  the_priv.btn_emergency = &button;
  the_priv.box_unlock = &box;
  /* The sensor as biomd gives it: y 2158, radius 95 */
  the_priv.udfps_top = g_ascii_strtoll (argv[1], NULL, 10);
  the_monitor.transform = g_ascii_strtoll (argv[2], NULL, 10);
  /* The fingerprint target shows (biomd identifying) */
  the_priv.udfps_active = argc > 3 && g_ascii_strtoll (argv[3], NULL, 10);
  update_slide_hint (&self);
  printf ("emergency=%d unlock=%d hint=%d place=%s chars=%d\n", button.margin_bottom,
          box.margin_bottom, hint.margin_bottom,
          button.halign == GTK_ALIGN_START ? "left" :
          button.halign == GTK_ALIGN_CENTER ? "middle" : "other",
          label.max_width_chars);
  return 0;
}
"""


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


@pytest.fixture(scope="module")
def slide(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("slide")
    text = (prepared / "src/lockscreen.c").read_text()
    defines = "\n".join(l for l in text.splitlines()
                        if re.match(r"#define (SLIDE_HINT_|UNLOCK_SENSOR|UNLOCK_EMERGENCY|EMERGENCY_)", l))
    code = block(text, "static void\nupdate_slide_hint (PhoshLockscreen *self)", "\n}\n")
    src = d / "harness.c"
    src.write_text(SLIDE_HARNESS.replace("@DEFINES@", defines).replace("@CODE@", code))
    return compile_c(d / "harness", [src], flags=["-lm"], pkgs=["glib-2.0"])


def test_beside_the_sensor_the_button_sits_in_the_lower_left_corner(slide):
    # The unlock page ends above the sensor: 337 px below its top at scale 3 and the 5 mm gap
    # (32 logical px); the button at the bottom edge beside the sensor, its label on two lines
    r = run(slide, str(2158 - 95), "0").stdout.split()
    assert r[:2] == ["emergency=16", "unlock=145"]
    assert r[3:] == ["place=left", "chars=12"]


def test_without_a_sensor_the_button_sits_at_the_bottom_edge(slide):
    r = run(slide, "0", "0").stdout.split()
    assert r[:2] == ["emergency=16", "unlock=80"] and r[3:] == ["place=middle", "chars=-1"]
    # Turned the sensor isn't below the button: the middle of the bottom edge as well
    r = run(slide, str(2158 - 95), "1").stdout.split()
    assert r[:2] == ["emergency=16", "unlock=80"] and r[3:] == ["place=middle", "chars=-1"]


def test_the_button_s_margin_counts_once_however_often_it_is_laid_out(slide):
    # The page ends the button's own 52 px and the 12 px gap above it, not its margin a second
    # time: counted twice the page wanted more than the screen and the lock screen grew past it
    r = run(slide, "0", "0").stdout.split()
    emergency, unlock = (int(v.split("=")[1]) for v in r[:2])
    assert unlock == emergency + 52 + 12


def test_the_slide_hint_moves_above_the_target_while_it_shows(slide):
    # 113 logical px from the sensor's top to the bottom edge and the 14 px gap, less the label's
    # own 32 px; without the target the hint keeps its place
    assert run(slide, str(2158 - 95), "0", "1").stdout.split()[2] == "hint=95"
    assert run(slide, str(2158 - 95), "0", "0").stdout.split()[2] == "hint=0"


def test_pkgbuild_applies_the_fix_after_the_docked_patches():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0123") + 1] == "0124"
    assert ONCE.name in pkgbuild


def test_the_button_starts_in_the_middle_and_its_label_may_wrap(prepared):
    ui = (prepared / "src/ui/lockscreen.ui").read_text()
    button = block(ui, '<object class="GtkButton" id="btn_emergency">', "</object>")
    assert '<property name="halign">center</property>' in button
    assert '<property name="margin-end">16</property>' in button
    text = (prepared / "src/lockscreen.c").read_text()
    constructed = block(text, "static void\nphosh_lockscreen_constructed (GObject *object)", "\n}\n")
    assert "gtk_label_set_line_wrap (GTK_LABEL (emergency_label), TRUE);" in constructed
    assert "gtk_label_set_justify (GTK_LABEL (emergency_label), GTK_JUSTIFY_CENTER);" in constructed


def test_pkgbuild_applies_the_corner_after_the_tv_patch():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0125") + 1] == "0126"
    assert CORNER.name in pkgbuild


# ---------------------------------------------------------------------------------------------
# lockscreen.c of the prepared tree: centering the unlock page within the screen

CENTER_HARNESS = r"""
#include <glib.h>
#include <stdio.h>

typedef struct { int margin_top, margin_bottom, content, allocated; } GtkWidget;
#define GTK_WIDGET(w) ((GtkWidget *) (w))
#define PHOSH_LAYER_SURFACE(w) (w)

static int gtk_widget_get_margin_top (GtkWidget *w) { return w->margin_top; }
static int gtk_widget_get_margin_bottom (GtkWidget *w) { return w->margin_bottom; }
static void gtk_widget_set_margin_top (GtkWidget *w, int margin) { w->margin_top = margin; }
static int gtk_widget_get_allocated_height (GtkWidget *w) { return w->allocated; }
/* As GTK 3: the natural height includes the widget's margins */
static void
gtk_widget_get_preferred_height (GtkWidget *w, int *minimum, int *natural)
{
  *natural = w->margin_top + w->content + w->margin_bottom;
}

typedef struct { GtkWidget widget; int configured; int resized_w, resized_h; } PhoshLockscreen;
#define PHOSH_LOCKSCREEN(p) ((PhoshLockscreen *) (p))
#define GTK_WINDOW(p) ((PhoshLockscreen *) (p))
static int phosh_layer_surface_get_configured_height (PhoshLockscreen *s) { return s->configured; }
static int phosh_layer_surface_get_configured_width (PhoshLockscreen *s) { return 476; }
static void
gtk_window_resize (PhoshLockscreen *s, int width, int height)
{
  s->resized_w = width;
  s->resized_h = height;
}

typedef struct {
  GtkWidget *box_unlock;
  GtkWidget *unlock_page;
  guint      center_unlock_id;
} PhoshLockscreenPrivate;
static PhoshLockscreenPrivate the_priv;
#define phosh_lockscreen_get_instance_private(s) (&the_priv)

@CODE@

/* argv: configured height, lock screen allocation, top margin, bottom margin, content */
int
main (int argc, char **argv)
{
  PhoshLockscreen self = { { 0 } };
  GtkWidget box = { 0 }, page = { 0 };
  int allocated = g_ascii_strtoll (argv[2], NULL, 10);

  self.configured = g_ascii_strtoll (argv[1], NULL, 10);
  self.widget.allocated = allocated;
  page.allocated = allocated;
  box.margin_top = g_ascii_strtoll (argv[3], NULL, 10);
  box.margin_bottom = g_ascii_strtoll (argv[4], NULL, 10);
  box.content = g_ascii_strtoll (argv[5], NULL, 10);
  the_priv.box_unlock = &box;
  the_priv.unlock_page = &page;
  center_unlock_page (&self);
  printf ("top=%d needs=%d resize=%dx%d\n", box.margin_top,
          box.margin_top + box.content + box.margin_bottom, self.resized_w, self.resized_h);
  return 0;
}
"""


@pytest.fixture(scope="module")
def center(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("center")
    text = (prepared / "src/lockscreen.c").read_text()
    code = block(text, "static gboolean\ncenter_unlock_page (gpointer user_data)", "\n}\n")
    src = d / "harness.c"
    src.write_text(CENTER_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_a_lock_screen_grown_past_the_screen_comes_back_to_it(center):
    # Measured on the phone (gdb, phosh -38): configured 1058, allocated 1142, the unlock page's
    # content 634 px above a 258 px margin, the top margin 250 holding the 1142 px
    assert run(center, "1058", "1142", "250", "258", "634").stdout.split() == [
        "top=166", "needs=1058", "resize=476x1058"]


def test_a_window_that_grew_gets_the_screen_s_size_back(center):
    # Measured on the phone with -40: every part asked for 1058 px, the window kept 1142; no
    # configure comes, the compositor's size never changed
    assert run(center, "1058", "1142", "166", "258", "634").stdout.split() == [
        "top=166", "needs=1058", "resize=476x1058"]


def test_on_a_screen_of_its_size_the_page_is_centered_as_before(center):
    # Room for both: as much above as below
    assert run(center, "1058", "1058", "100", "200", "500").stdout.split() == [
        "top=200", "needs=900", "resize=0x0"]
    # Not enough: right above the bottom margin; a window of the screen's size isn't resized
    assert run(center, "1058", "1058", "100", "258", "634").stdout.split() == [
        "top=166", "needs=1058", "resize=0x0"]


def test_before_the_compositor_s_size_the_allocation_counts(center):
    assert run(center, "0", "1142", "250", "258", "634").stdout.split() == [
        "top=250", "needs=1142", "resize=0x0"]

