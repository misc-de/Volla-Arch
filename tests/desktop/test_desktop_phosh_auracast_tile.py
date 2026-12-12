# phosh-plinius 0147: the Share Audio quick setting. It is on while plinius-auracast's broadcast
# runs and then shows the password (if there is one) in place of its name; without the daemon on
# the bus it is off. A tap stops a running broadcast (also from the lock screen) or starts one
# (only unlocked), one call at a time, with a timeout that covers WirePlumber's restart; a long
# press opens Settings > Bluetooth > Share Audio. update () and on_clicked () run as they are,
# compiled against GLib with a proxy and a shell that only record what is done; 0148 translates
# the tile's words in every language, and the tile is among the quick settings of phosh-plinius'
# defaults.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PHOSH = PKG / "phosh-plinius"
DIR = "plugins/auracast-quick-setting"
SOURCE = f"{DIR}/auracast-quick-setting.c"
TILE_PATCH = next(PHOSH.glob("0147-plugins-Share-Audio-quick-setting.patch"))
PO_PATCH = next(PHOSH.glob("0148-po-The-Share-Audio-quick-setting-in-every-language.patch"))
LANGUAGES = ("de", "es", "fr", "it", "nl", "pl", "pt", "pt_BR", "ru")


def patched(path, work):
    """A file of the plugin as the patches leave it (git apply, only that path)."""
    work.mkdir(exist_ok=True)
    for patch in sorted(PHOSH.glob("0*.patch")):
        if f"b/{path}" in patch.read_text(errors="replace"):
            subprocess.run(["git", "apply", f"--include={path}", str(patch)], cwd=work,
                           check=True, capture_output=True)
    return (work / path).read_text()


HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define _(s) (s)
#define G_DBUS_CALL_FLAGS_NONE 0

typedef struct { GVariant *values; } GDBusProxy;
typedef struct { int unused; } PhoshShell;
typedef struct { int unused; } PhoshStatusIcon;
typedef struct {
  PhoshStatusIcon *info;
  GDBusProxy *proxy;
  void *cancellable;
  gboolean busy;
} PhoshAuracastQuickSetting;
#define PHOSH_QUICK_SETTING(x) (x)

static PhoshShell the_shell;
static gboolean locked;

static PhoshShell *phosh_shell_get_default (void) { return &the_shell; }
static gboolean phosh_shell_get_locked (PhoshShell *shell) { return shell == &the_shell && locked; }
static void phosh_quick_setting_set_active (PhoshAuracastQuickSetting *self, gboolean active)
{ printf ("active %d\n", active); }
static void phosh_status_icon_set_info (PhoshStatusIcon *icon, const char *info)
{ printf ("info %s\n", info); }

static GVariant *
g_dbus_proxy_get_cached_property (GDBusProxy *proxy, const char *name)
{
  return g_variant_lookup_value (proxy->values, name, NULL);
}

static void
g_dbus_proxy_call (GDBusProxy *proxy, const char *method, GVariant *params, int flags, int timeout,
                   void *cancellable, void *callback, void *data)
{
  printf ("call %s %d\n", method, timeout);
}

static void on_called (void *source, void *res, void *data) {}

#include TILE_FUNCTIONS

int
main (int argc, char **argv)
{
  PhoshStatusIcon icon;
  PhoshAuracastQuickSetting self = { &icon, NULL, NULL, FALSE };
  GDBusProxy proxy;

  /* CMD LOCKED PROPERTIES: PROPERTIES a{sv} as text ("" = no proxy yet); "update" shows them,
   * "click" taps once, "twice" taps twice */
  locked = atoi (argv[2]);
  if (*argv[3]) {
    proxy.values = g_variant_parse (G_VARIANT_TYPE_VARDICT, argv[3], NULL, NULL, NULL);
    self.proxy = &proxy;
  }
  update (&self);
  if (strcmp (argv[1], "update") != 0) {
    printf ("tap\n");
    on_clicked (&self);
  }
  if (strcmp (argv[1], "twice") == 0) {
    printf ("tap\n");
    on_clicked (&self);
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    return tmp_path_factory.mktemp("auracast-tile")


@pytest.fixture(scope="module")
def harness(tree):
    source = patched(SOURCE, tree / "tree")
    start = source.index("static gboolean\nproxy_bool")
    called = source.index("\n\nstatic void\non_called (")
    clicked = source.index("static void\non_clicked (")
    end = source.index("\n\nstatic void\non_proxy_ready (")
    (tree / "functions.c").write_text(source[start:called] + "\n\n" + source[clicked:end] + "\n")
    (tree / "harness.c").write_text(HARNESS)
    return compile_c(tree / "harness", [tree / "harness.c"],
                     flags=[f'-DTILE_FUNCTIONS="{tree / "functions.c"}"'], pkgs=["glib-2.0"])


def run(harness, cmd, props, locked=False):
    r = subprocess.run([str(harness), cmd, "1" if locked else "0", props],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def props(active=True, code="K7QX2M9P"):
    return f"{{'Available': <true>, 'Active': <{str(active).lower()}>, 'Code': <'{code}'>}}"


@pytest.mark.parametrize("p, shown", [
    (props(), ["active 1", "info K7QX2M9P"]),             # the password, to tell the listeners
    (props(code=""), ["active 1", "info Share Audio"]),   # public
    (props(active=False), ["active 0", "info Share Audio"]),  # a code of before is not shown
    ("{'Active': <'yes'>}", ["active 0", "info Share Audio"]),
    ("{'Active': <true>, 'Code': <3>}", ["active 1", "info Share Audio"]),
    ("{}", ["active 0", "info Share Audio"]),             # the daemon is not running
    ("", ["active 0", "info Share Audio"]),               # no proxy yet
])
def test_on_while_the_broadcast_runs(harness, p, shown):
    assert run(harness, "update", p) == shown


@pytest.mark.parametrize("locked", [False, True])
def test_a_tap_stops_it_also_when_locked(harness, locked):
    assert run(harness, "click", props(), locked)[-1] == "call Stop 30000"


def test_a_tap_starts_it(harness):
    assert run(harness, "click", props(active=False))[-1] == "call Start 30000"
    # The daemon is not running yet: the call starts it
    assert run(harness, "click", "{}")[-1] == "call Start 30000"


def test_nobody_starts_it_from_the_lock_screen(harness):
    assert run(harness, "click", props(active=False), locked=True)[-1] == "tap"


def test_one_call_at_a_time(harness):
    assert run(harness, "twice", props(active=False))[-2:] == ["call Start 30000", "tap"]


def test_no_proxy_no_call(harness):
    assert run(harness, "click", "")[-1] == "tap"


def test_the_tiles_page_and_defaults(tree):
    ui = patched(f"{DIR}/qs.ui", tree / "ui")
    assert "<property name=\"long-press-action-name\">panel.launch-panel</property>" in ui
    assert ("<property name=\"long-press-action-target\">(&quot;bluetooth&quot;, "
            "[&lt;&quot;plinius-share-audio&quot;&gt;])</property>") in ui
    assert "+  'auracast-quick-setting',\n" in TILE_PATCH.read_text()
    override = (PHOSH / "91-phosh-plinius.gschema.override").read_text()
    assert "'auracast-quick-setting'" in re.search(r"^quick-settings=.*$", override, re.M).group(0)
    source = patched(SOURCE, tree / "ui")
    # Hidden without the daemon, which the tile does not start by itself
    assert '#define DAEMON "/usr/lib/plinius-auracast/plinius-auracast-daemon"' in source
    assert "G_DBUS_PROXY_FLAGS_DO_NOT_AUTO_START_AT_CONSTRUCTION" in source
    pkgbuild = (PKG / "plinius-auracast" / "PKGBUILD").read_text()
    assert '"$pkgdir/usr/lib/plinius-auracast/plinius-auracast-daemon"' in pkgbuild


def test_every_word_is_translated(tree):
    source = patched(SOURCE, tree / "words")
    plugin = patched(f"{DIR}/auracast-quick-setting.desktop.in.in", tree / "words")
    words = set(re.findall(r'_\("([^"]+)"\)', source))
    words |= {m for m in re.findall(r"^(?:Name|Comment)=(.*)$", plugin, re.M)}
    assert words == {"Share Audio", "Share Audio Quick Setting",
                     "The phone's sound for Auracast earbuds, hearing aids and speakers nearby (plinius-auracast)"}
    text = PO_PATCH.read_text()
    for lang in LANGUAGES:
        part = text.split(f"diff --git a/po/{lang}.po ")[1].split("diff --git")[0]
        added = dict(re.findall(r'^\+msgid "(.*)"\n\+msgstr "(.*)"$', part, re.M))
        assert set(added) == words, lang
        assert all(added.values()), lang
