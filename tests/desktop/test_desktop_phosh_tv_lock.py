# phosh-plinius 0125: when the phone locked, Phosh switched every monitor off and let only the
# built-in panel doze. The virtual screen of the desktop on a TV (or over VNC) went off as well and
# got no frame any more, so the TV kept showing the desktop's last picture while the phone was
# locked. A virtual screen next to the built-in panel now stays on and shows the lock shield.
#
# phosh_monitor_manager_set_power_save_mode () and its helper are compiled for the host as they are
# in the prepared tree (monitor-manager.c), against GLib with small stand-ins for the monitors.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0125-monitor-manager-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_pkgbuild_applies_it_after_the_unlock_page():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0124") + 1] == "0125"
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-tv-lock")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh" / "src"


HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <string.h>

typedef enum {
  PHOSH_MONITOR_POWER_SAVE_MODE_OFF = 0,
  PHOSH_MONITOR_POWER_SAVE_MODE_ON  = 1,
  PHOSH_MONITOR_POWER_SAVE_MODE_DOZE = 2,
} PhoshMonitorPowerSaveMode;

typedef enum {
  PHOSH_MONITOR_CONNECTOR_TYPE_Unknown,
  PHOSH_MONITOR_CONNECTOR_TYPE_DSI,
  PHOSH_MONITOR_CONNECTOR_TYPE_HDMIA,
  PHOSH_MONITOR_CONNECTOR_TYPE_VIRTUAL,
} PhoshMonitorConnectorType;

typedef struct {
  const char *name;
  PhoshMonitorConnectorType conn_type;
  PhoshMonitorPowerSaveMode mode;
} PhoshMonitor;

typedef struct {
  GPtrArray *monitors;
  gboolean   doze_allowed;
} PhoshMonitorManager;

#define PHOSH_IS_MONITOR_MANAGER(o) ((o) != NULL)

static gboolean
phosh_monitor_is_builtin (PhoshMonitor *self)
{
  return self->conn_type == PHOSH_MONITOR_CONNECTOR_TYPE_DSI;
}

static void
phosh_monitor_set_power_save_mode (PhoshMonitor *self, PhoshMonitorPowerSaveMode mode)
{
  self->mode = mode;
}

@CODE@

static PhoshMonitorConnectorType
type_of (const char *name)
{
  if (g_str_has_prefix (name, "DSI-"))
    return PHOSH_MONITOR_CONNECTOR_TYPE_DSI;
  if (g_str_has_prefix (name, "HDMI-A-"))
    return PHOSH_MONITOR_CONNECTOR_TYPE_HDMIA;
  if (g_str_has_prefix (name, "HEADLESS-") || g_str_has_prefix (name, "WL-"))
    return PHOSH_MONITOR_CONNECTOR_TYPE_VIRTUAL;
  return PHOSH_MONITOR_CONNECTOR_TYPE_Unknown;
}

/* argv: mode (off, on, doze), doze allowed (0/1), then the monitors' names */
int
main (int argc, char **argv)
{
  PhoshMonitorManager manager = { g_ptr_array_new (), atoi (argv[2]) };
  PhoshMonitorPowerSaveMode mode = strcmp (argv[1], "on") == 0 ? PHOSH_MONITOR_POWER_SAVE_MODE_ON :
    strcmp (argv[1], "doze") == 0 ? PHOSH_MONITOR_POWER_SAVE_MODE_DOZE :
    PHOSH_MONITOR_POWER_SAVE_MODE_OFF;
  const char *names[] = { "off", "on", "doze" };

  for (int i = 3; i < argc; i++) {
    PhoshMonitor *monitor = g_new0 (PhoshMonitor, 1);

    monitor->name = argv[i];
    monitor->conn_type = type_of (argv[i]);
    monitor->mode = PHOSH_MONITOR_POWER_SAVE_MODE_ON;
    g_ptr_array_add (manager.monitors, monitor);
  }

  phosh_monitor_manager_set_power_save_mode (&manager, mode);

  for (guint i = 0; i < manager.monitors->len; i++) {
    PhoshMonitor *monitor = g_ptr_array_index (manager.monitors, i);

    printf ("%s%s=%s", i ? " " : "", monitor->name, names[monitor->mode]);
  }
  printf ("\n");
  return 0;
}
"""


@pytest.fixture(scope="module")
def power(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("power")
    text = (prepared / "monitor-manager.c").read_text()
    code = block(text, "static gboolean\nplinius_stays_on", "/* Plinius stays on end */")
    code += "\n" + block(text, "void\nphosh_monitor_manager_set_power_save_mode (PhoshMonitorManager",
                         "\n}\n")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code).replace("#include <string.h>",
                                                           "#include <string.h>\n#include <stdlib.h>"))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def test_locked_with_the_tv_desktop_the_tv_stays_on_and_the_panel_dozes(power):
    assert run(power, "off", "1", "DSI-1", "HEADLESS-6") == "DSI-1=doze HEADLESS-6=on"


def test_without_the_always_on_display_the_panel_goes_off_and_the_tv_stays_on(power):
    assert run(power, "off", "0", "DSI-1", "HEADLESS-6") == "DSI-1=off HEADLESS-6=on"


def test_a_real_external_monitor_goes_off_as_before(power):
    assert run(power, "off", "1", "DSI-1", "HDMI-A-1") == "DSI-1=doze HDMI-A-1=off"


def test_without_a_built_in_panel_a_virtual_screen_goes_off_as_before(power):
    # A nested or headless session: its only screen is virtual
    assert run(power, "off", "1", "WL-1") == "WL-1=off"
    assert run(power, "off", "1", "HEADLESS-1", "HDMI-A-1") == "HEADLESS-1=off HDMI-A-1=off"


def test_waking_up_turns_everything_on(power):
    assert run(power, "on", "1", "DSI-1", "HEADLESS-6", "HDMI-A-1") == \
        "DSI-1=on HEADLESS-6=on HDMI-A-1=on"
