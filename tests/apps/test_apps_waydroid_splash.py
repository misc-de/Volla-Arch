# Android apps start with Phosh's splash (icon and spinner) until their window is up.
#
# waydroid-plinius 0009: Waydroid's launcher and the launchers the session writes for the Android
# apps have StartupNotify (Phosh shows a splash only then) and X-Plinius-StartupTimeout=90. The
# launchers come from updateDesktopFile () of the prepared tree, run against a stand-in session.
# phosh-plinius 0127: X-Plinius-StartupTimeout gives a launch more time before it counts as slow
# or failed; on_startup_timeout () and get_startup_limit () of the prepared tree (app-tracker.c),
# compiled for the host against stand-ins for the tracker and its signals, with real
# GDesktopAppInfo.
# phosh-plinius 0129/0130: while Android boots for the app, the splash says so below its spinner
# (X-Plinius-StartsAndroid, Android's session id.waydro.Session not on the session bus);
# check_android () and on_android_session_checked () of the prepared tree (splash.c), compiled
# against a stand-in for the splash, asking a private session bus.

import configparser
import os
import re
import shutil
import subprocess
import sys

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

WAYDROID = PKG / "waydroid-plinius"
PHOSH = PKG / "phosh-plinius"
SPLASH = next(WAYDROID.glob("0009-user_manager-*.patch"))
LIMIT = next(PHOSH.glob("0127-app-tracker-*.patch"))
NOTICE = next(PHOSH.glob("0129-splash-*.patch"))
WORDS = next(PHOSH.glob("0130-po-*.patch"))
LANGS = ["de", "es", "fr", "it", "nl", "pl", "pt", "pt_BR", "ru"]


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def applied(pkg, prefix):
    pkgbuild = (pkg / "PKGBUILD").read_text()
    return re.findall(prefix + r' -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)


def test_waydroid_applies_its_patch_after_the_storage():
    order = applied(WAYDROID, r'patch -d "\$_pkgname"')
    assert order[order.index("0008") + 1] == "0009"
    assert SPLASH.name in (WAYDROID / "PKGBUILD").read_text()


def test_phosh_applies_its_patch_after_the_emergency_button():
    order = applied(PHOSH, r"patch -d phosh")
    assert order[order.index("0126") + 1] == "0127"
    assert LIMIT.name in (PHOSH / "PKGBUILD").read_text()


def test_phosh_applies_the_splash_s_words_after_the_virtual_screen():
    order = applied(PHOSH, r"patch -d phosh")
    at = order.index("0128")
    assert order[at + 1:at + 3] == ["0129", "0130"]
    for patch in (NOTICE, WORDS):
        assert patch.name in (PHOSH / "PKGBUILD").read_text()


# ---------------------------------------------------------------------------------------------
# Waydroid: the launchers

@pytest.fixture(scope="module")
def waydroid(tmp_path_factory):
    work = tmp_path_factory.mktemp("waydroid-splash")
    try:
        r = run_prepare("waydroid-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "waydroid"


def desktop_entry(path):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    cp.read(path)
    return cp["Desktop Entry"]


def test_waydroid_s_own_launcher_starts_with_a_splash(waydroid):
    entry = desktop_entry(waydroid / "data/Waydroid.desktop")
    assert entry["StartupNotify"] == "true"
    assert entry["X-Plinius-StartupTimeout"] == "90"
    assert entry["X-Plinius-StartsAndroid"] == "true"
    # The window of the full UI is "Waydroid": the name of this launcher ends its splash
    assert entry["Exec"] == "waydroid"


@pytest.fixture(scope="module")
def launchers(waydroid, tmp_path_factory):
    """The launchers updateDesktopFile () writes for an app and for one of Android's own"""
    home = tmp_path_factory.mktemp("home")
    text = (waydroid / "tools/services/user_manager.py").read_text()
    code = block(text, "    def updateDesktopFile(appInfo):", "desktop_file.save_to_file(str(desktop_file_path))\n")
    code = "\n".join(line[4:] for line in code.splitlines())
    system_apps = block(text, "    system_apps = [", "]\n")
    system_apps = "\n".join(line[4:] for line in system_apps.splitlines())
    helpers = block(text, "    def glib_key_file_get_string_list", "            return False\n")
    helpers = "\n".join(line[4:] for line in helpers.splitlines())
    script = f"""
import sys
from pathlib import Path
from contextlib import suppress
from gi.repository import GLib
apps_dir = Path(sys.argv[1]) / "applications"
apps_dir.mkdir()
waydroid_data_icons_dir = Path(sys.argv[1]) / "icons"
{system_apps}
def prepend_list(old_list, new_list):
    for s in reversed(new_list):
        if s not in old_list:
            old_list.insert(0, s)
{helpers}
{code}
updateDesktopFile({{"packageName": "org.example.notes", "name": "Notes",
                   "categories": ["android.intent.category.LAUNCHER"]}})
updateDesktopFile({{"packageName": "com.android.settings", "name": "Settings",
                   "categories": ["android.intent.category.LAUNCHER"]}})
"""
    r = subprocess.run([sys.executable, "-I", "-c", script, str(home)], capture_output=True,
                       text=True, timeout=60)
    if r.returncode != 0 and "No module named 'gi'" in r.stderr:
        pytest.skip("no python-gobject on the host")
    assert r.returncode == 0, r.stderr
    return home / "applications"


def test_an_android_app_s_launcher_starts_with_a_splash(launchers):
    entry = desktop_entry(launchers / "waydroid.org.example.notes.desktop")
    assert entry["StartupNotify"] == "true"
    # Android may still be booting: a minute and more
    assert entry["X-Plinius-StartupTimeout"] == "90"
    assert entry["X-Plinius-StartsAndroid"] == "true"
    assert entry["Exec"] == "waydroid app launch org.example.notes"


def test_android_s_own_apps_stay_hidden(launchers):
    entry = desktop_entry(launchers / "waydroid.com.android.settings.desktop")
    assert entry["NoDisplay"] == "true"
    assert entry["StartupNotify"] == "true"


def test_the_patch_says_why_the_splash_ends():
    # The hwcomposer names an app's window waydroid.<package>, the launcher's name: Phosh's 0066
    # ends the splash when a window of the launcher's app comes up
    assert "waydroid.<package>" in SPLASH.read_text()


# ---------------------------------------------------------------------------------------------
# Phosh: how long a launch may take

@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-splash")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


HARNESS = r"""
#include <gio/gio.h>
#include <gio/gdesktopappinfo.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define APP_TRACKER_MAX_INITIAL_TOPLEVEL_TIMEOUT 30
#define STARTUP_TIMEOUT 5

typedef struct { GHashTable *apps; } PhoshAppTracker;
#define PHOSH_IS_APP_TRACKER(o) ((o) != NULL)
enum { APP_FAILED, N_SIGNALS };
static guint signals[N_SIGNALS];
static int failed;
/* The tracker's signal: only whether it came */
#define g_signal_emit(obj, sig, detail, ...) ((void) (sig), failed++)

@DEFINES@

@STATE@

static void check_flatpak_state (PhoshAppState *state) {}

@CODE@

/* argv: launcher file, process (alive, gone, none); prints the limit, the seconds waited when the
 * launch counted as failed and how many ticks of the timeout that took */
int
main (int argc, char **argv)
{
  g_autoptr (GDesktopAppInfo) info = g_desktop_app_info_new_from_filename (argv[1]);
  PhoshAppTracker tracker = { g_hash_table_new (g_str_hash, g_str_equal) };
  PhoshAppState state = { 0 };
  int ticks = 0;

  if (!info)
    return 2;
  state.startup_id = (char *) "id";
  state.info = info;
  state.tracker = &tracker;
  state.timeout.interval = STARTUP_TIMEOUT;
  state.timeout.limit = get_startup_limit (info);
  g_hash_table_insert (tracker.apps, state.startup_id, &state);
  if (strcmp (argv[2], "alive") == 0) {
    state.pid = getpid ();
  } else if (strcmp (argv[2], "gone") == 0) {
    pid_t child = fork ();
    if (child == 0)
      _exit (0);
    waitpid (child, NULL, 0);
    state.pid = child;
  }

  while (ticks < 1000) {
    ticks++;
    if (on_startup_timeout (&state) == G_SOURCE_REMOVE)
      break;
  }
  printf ("%u %u %d %d\n", state.timeout.limit, state.timeout.waited, ticks, failed);
  return 0;
}
"""


@pytest.fixture(scope="module")
def tracker(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("tracker")
    text = (phosh / "src/app-tracker.c").read_text()
    defines = block(text, "/* Startup timeout when we track the spawning process */",
                    "#define STARTUP_MAX_TIMEOUT 300\n")
    state = block(text, "typedef enum {\n  PHOSH_APP_TRACKER_STATE_FLAG_UNKNOWN", "} PhoshAppStateFlags;\n")
    state += "\n" + block(text, "typedef struct  {\n  gint64   pid;", "} PhoshAppState;\n")
    code = block(text, "static gboolean\non_startup_timeout (gpointer data)\n{", "\n}\n")
    code = block(text, "static guint\nget_startup_limit (GDesktopAppInfo *info)\n{", "\n}\n") + "\n" + code
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@DEFINES@", defines).replace("@STATE@", state)
                   .replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gio-unix-2.0"])


def launcher(tmp_path, timeout=None):
    path = tmp_path / "waydroid.org.example.notes.desktop"
    lines = ["[Desktop Entry]", "Type=Application", "Name=Notes", "Exec=true", "StartupNotify=true"]
    if timeout is not None:
        lines.append(f"X-Plinius-StartupTimeout={timeout}")
    path.write_text("\n".join(lines) + "\n")
    return path


def run(tracker, path, process):
    r = subprocess.run([str(tracker), str(path), process], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    limit, waited, ticks, failed = map(int, r.stdout.split())
    assert failed == 1
    return limit, waited, ticks


def test_without_the_key_a_running_launch_fails_after_30_s_as_upstream(tracker, tmp_path):
    assert run(tracker, launcher(tmp_path), "alive") == (27, 30, 6)


def test_with_90_s_a_running_launch_waits_for_android_to_boot(tracker, tmp_path):
    # The process of "waydroid app launch" runs the session while Android boots
    assert run(tracker, launcher(tmp_path, 90), "alive") == (90, 90, 18)


def test_a_finished_launch_gets_one_more_tick_however_long_the_limit(tracker, tmp_path):
    # Android was up: "waydroid app launch" ends at once, the window comes within a tick
    assert run(tracker, launcher(tmp_path, 90), "gone") == (90, 95, 2)
    assert run(tracker, launcher(tmp_path), "gone") == (27, 32, 2)


def test_a_launch_without_a_process_keeps_the_short_timeout(tracker, tmp_path):
    # Neither a PID nor a D-Bus name nor a flatpak: one tick, as upstream
    assert run(tracker, launcher(tmp_path, 90), "none")[2] == 1


@pytest.mark.parametrize("value", ["10", "301", "1000", "ninety", "-5", "", "90s"])
def test_a_value_out_of_range_keeps_the_27_s(tracker, tmp_path, value):
    assert run(tracker, launcher(tmp_path, value), "alive")[0] == 27


@pytest.mark.parametrize("value, limit", [("27", 27), ("300", 300), ("120", 120)])
def test_values_from_27_to_300_count(tracker, tmp_path, value, limit):
    assert run(tracker, launcher(tmp_path, value), "alive")[0] == limit


# ---------------------------------------------------------------------------------------------
# Phosh: the splash says that Android starts

NOTICE_HARNESS = r"""
#include <gio/gio.h>
#include <gio/gdesktopappinfo.h>
#include <stdio.h>
#include <string.h>

/* The splash: a plain GObject; its box below the spinner: whether it is shown (-1: never set) */
typedef GObject PhoshSplash;
G_DEFINE_AUTOPTR_CLEANUP_FUNC (PhoshSplash, g_object_unref)
#define PHOSH_SPLASH(o) ((PhoshSplash *) (o))
typedef struct { GAppInfo *info; int *box_android; GCancellable *cancel; } PhoshSplashPrivate;
static int shown = -1;
static PhoshSplashPrivate priv = { NULL, &shown, NULL };
static PhoshSplashPrivate *phosh_splash_get_instance_private (PhoshSplash *self) { return &priv; }
#define gtk_widget_set_visible(w, v) (*(w) = (v))

@CODE@

static GMainLoop *loop;
static gboolean gone;

static void on_acquired (GDBusConnection *c, const char *name, gpointer data) { g_main_loop_quit (loop); }
static void on_gone (gpointer data, GObject *was) { gone = TRUE; g_main_loop_quit (loop); }
static gboolean on_timeout (gpointer data) { g_main_loop_quit (loop); return G_SOURCE_REMOVE; }

/* argv: launcher, Android (runs, off), what happens to the splash (waits, closes);
 * prints whether the box shows (-1: untouched) and whether the bus was asked */
int
main (int argc, char **argv)
{
  PhoshSplash *self;

  loop = g_main_loop_new (NULL, FALSE);
  priv.info = G_APP_INFO (g_desktop_app_info_new_from_filename (argv[1]));
  if (!priv.info)
    return 2;
  if (strcmp (argv[2], "runs") == 0) {
    g_bus_own_name (G_BUS_TYPE_SESSION, "id.waydro.Session", G_BUS_NAME_OWNER_FLAGS_NONE, NULL,
                    on_acquired, NULL, NULL, NULL);
    g_main_loop_run (loop);
  }

  self = g_object_new (G_TYPE_OBJECT, NULL);
  g_object_weak_ref (self, on_gone, NULL);
  check_android (self);
  /* The splash closes before the answer: its dispose cancels the question */
  if (strcmp (argv[3], "closes") == 0 && priv.cancel)
    g_cancellable_cancel (priv.cancel);
  g_object_unref (self);
  g_timeout_add_seconds (10, on_timeout, NULL);
  if (!gone)
    g_main_loop_run (loop);
  printf ("%d %s %s\n", shown, priv.cancel ? "asked" : "not-asked", gone ? "freed" : "leaked");
  return 0;
}
"""


@pytest.fixture(scope="module")
def notice(phosh, tmp_path_factory):
    if shutil.which("dbus-run-session") is None:
        pytest.skip("no dbus-run-session")
    d = tmp_path_factory.mktemp("notice")
    text = (phosh / "src/splash.c").read_text()
    code = block(text, "/* The D-Bus name Android's session (Waydroid) holds",
                 "                          g_object_ref (self));\n}\n")
    src = d / "harness.c"
    src.write_text(NOTICE_HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gio-unix-2.0"])


def ask(notice, tmp_path, android, splash, starts_android=True):
    path = tmp_path / "waydroid.org.example.notes.desktop"
    lines = ["[Desktop Entry]", "Type=Application", "Name=Notes", "Exec=true", "StartupNotify=true"]
    if starts_android:
        lines.append("X-Plinius-StartsAndroid=true")
    path.write_text("\n".join(lines) + "\n")
    # Every warning would end the harness: none is expected, a closed splash included
    env = dict(os.environ, G_DEBUG="fatal-warnings")
    r = subprocess.run(["dbus-run-session", "--", str(notice), str(path), android, splash],
                       capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def test_while_android_is_off_the_splash_says_it_starts(notice, tmp_path):
    assert ask(notice, tmp_path, "off", "waits") == ["1", "asked", "freed"]


def test_while_android_runs_the_splash_stays_as_it_was(notice, tmp_path):
    assert ask(notice, tmp_path, "runs", "waits") == ["0", "asked", "freed"]


def test_an_app_that_needs_no_android_does_not_ask(notice, tmp_path):
    assert ask(notice, tmp_path, "off", "waits", starts_android=False) == \
        ["-1", "not-asked", "freed"]


def test_a_splash_closed_before_the_answer_is_left_alone(notice, tmp_path):
    assert ask(notice, tmp_path, "off", "closes") == ["-1", "asked", "freed"]


def test_the_words_sit_below_the_spinner_hidden_until_asked(phosh):
    ui = (phosh / "src/ui/splash.ui").read_text()
    box = ui.index('id="box_android"')
    assert ui.index("GtkSpinner") < box
    assert '<property name="visible">0</property>' in ui[box:box + 200]
    assert 'translatable="yes">Starting the Android environment…<' in ui
    assert 'translatable="yes">This can take up to a minute.<' in ui
    assert "src/ui/splash.ui" in (phosh / "po/POTFILES.in").read_text().split()


@pytest.mark.parametrize("lang", LANGS)
def test_the_words_are_translated(phosh, lang):
    po = (phosh / "po" / f"{lang}.po").read_text()
    for msgid in ("Starting the Android environment…", "This can take up to a minute."):
        m = re.search(r'\nmsgid "' + re.escape(msgid) + r'"\nmsgstr "([^"]+)"', po)
        assert m and m.group(1) != msgid, (lang, msgid)
    if shutil.which("msgfmt"):
        r = subprocess.run(["msgfmt", "-c", "-o", "/dev/null", str(phosh / "po" / f"{lang}.po")],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_german_says_it_as_agreed(phosh):
    po = (phosh / "po/de.po").read_text()
    assert 'msgstr "Android-Umgebung wird gestartet …"' in po
    assert 'msgstr "Das kann bis zu einer Minute dauern."' in po
