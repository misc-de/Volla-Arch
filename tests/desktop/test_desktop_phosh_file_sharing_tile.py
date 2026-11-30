# phosh-plinius 0131: the File Sharing quick setting. It is on while gsd-sharing lists the current
# network for gnome-user-share's WebDAV service; a tap switches it off (DisableService for the
# current network, also from the lock screen) or on (EnableService, only unlocked and only where
# gsd-sharing allows it); a long press opens Settings > Remote Access > File Sharing. The tile's
# is_on (), update () and on_clicked () run as they are, compiled against GLib with a proxy and a
# shell that only record what is done; 0132 translates its words in every language, and the tile
# is among the quick settings of phosh-plinius' defaults.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PHOSH = PKG / "phosh-plinius"
DIR = "plugins/file-sharing-quick-setting"
SOURCE = f"{DIR}/file-sharing-quick-setting.c"
TILE_PATCH = next(PHOSH.glob("0131-plugins-File-Sharing-quick-setting.patch"))
PO_PATCH = next(PHOSH.glob("0132-po-The-File-Sharing-quick-setting.patch"))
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

typedef struct { GVariant *values; } GDBusProxy;
typedef struct { int unused; } PhoshShell;
typedef struct { int unused; } PhoshStatusIcon;
typedef struct {
  PhoshStatusIcon *info;
  GDBusProxy *proxy;
  void *cancellable;
  gboolean on;
} PhoshFileSharingQuickSetting;
#define PHOSH_QUICK_SETTING(x) (x)

static PhoshShell the_shell;
static gboolean locked;

static PhoshShell *phosh_shell_get_default (void) { return &the_shell; }
static gboolean phosh_shell_get_locked (PhoshShell *shell) { return shell == &the_shell && locked; }
static void phosh_quick_setting_set_active (PhoshFileSharingQuickSetting *self, gboolean active)
{ printf ("active %d\n", active); }
static void phosh_status_icon_set_info (PhoshStatusIcon *icon, const char *info)
{ printf ("info %s\n", info); }

static GVariant *
g_dbus_proxy_get_cached_property (GDBusProxy *proxy, const char *name)
{
  return g_variant_lookup_value (proxy->values, name, NULL);
}

static void
call (PhoshFileSharingQuickSetting *self, const char *method, GVariant *params)
{
  g_autoptr (GVariant) owned = g_variant_ref_sink (params);
  g_autofree char *text = g_variant_print (owned, FALSE);

  printf ("call %s %s\n", method, text);
}

#include TILE_FUNCTIONS

int
main (int argc, char **argv)
{
  PhoshStatusIcon icon;
  PhoshFileSharingQuickSetting self = { &icon, NULL, NULL, FALSE };
  GDBusProxy proxy;
  g_autoptr (GVariant) networks = NULL;

  /* CMD LOCKED PROPERTIES NETWORKS: PROPERTIES a{sv} as text ("" = no gsd-sharing), NETWORKS
   * ListNetworks' a(sss) as text ("" = no answer); "update" shows them, "click" first shows them,
   * then taps */
  locked = atoi (argv[2]);
  if (*argv[3]) {
    proxy.values = g_variant_parse (G_VARIANT_TYPE_VARDICT, argv[3], NULL, NULL, NULL);
    self.proxy = &proxy;
  }
  if (*argv[4])
    networks = g_variant_parse (G_VARIANT_TYPE ("a(sss)"), argv[4], NULL, NULL, NULL);
  update (&self, networks);
  if (strcmp (argv[1], "click") == 0) {
    printf ("tap\n");
    on_clicked (&self);
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    return tmp_path_factory.mktemp("file-sharing-tile")


@pytest.fixture(scope="module")
def harness(tree):
    source = patched(SOURCE, tree / "tree")
    start = source.index("static char *\nproxy_string")
    end = source.index("\n\nstatic void\non_listed (")
    defines = "".join(line + "\n" for line in source.splitlines()
                      if re.match(r"#define (SERVICE|STATUS_AVAILABLE) ", line))
    (tree / "functions.c").write_text(defines + source[start:end] + "\n")
    (tree / "harness.c").write_text(HARNESS)
    return compile_c(tree / "harness", [tree / "harness.c"],
                     flags=[f'-DTILE_FUNCTIONS="{tree / "functions.c"}"'], pkgs=["glib-2.0"])


def run(harness, cmd, props, networks, locked=False):
    r = subprocess.run([str(harness), cmd, "1" if locked else "0", props, networks],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def props(current="uuid-home", status=3):
    return f"{{'CurrentNetwork': <'{current}'>, 'SharingStatus': <uint32 {status}>}}"


HOME = "[('uuid-home', 'Home', '802-11-wireless')]"
OFFICE = "[('uuid-office', 'Office', '802-11-wireless')]"
BOTH = "[('uuid-office', 'Office', '802-11-wireless'), ('uuid-home', 'Home', '802-11-wireless')]"
SERVICE = "gnome-user-share-webdav"


@pytest.mark.parametrize("p, networks, active", [
    (props(), HOME, 1),
    (props(), BOTH, 1),
    (props(), OFFICE, 0),                  # on elsewhere, not here
    (props(), "[]", 0),
    (props(), "", 0),                      # gsd-sharing did not answer
    (props(current=""), HOME, 0),          # no network
    ("{}", HOME, 0),                       # no current network known
    ("", "", 0),                           # no gsd-sharing on the bus
])
def test_on_while_the_current_network_is_listed(harness, p, networks, active):
    assert run(harness, "update", p, networks) == [f"active {active}", "info File Sharing"]


@pytest.mark.parametrize("locked", [False, True])
def test_a_tap_switches_it_off_also_when_locked(harness, locked):
    assert run(harness, "click", props(status=1), BOTH, locked)[-1] == \
        f"call DisableService ('{SERVICE}', 'uuid-home')"


def test_a_tap_switches_it_on(harness):
    assert run(harness, "click", props(), OFFICE)[-1] == f"call EnableService ('{SERVICE}',)"


@pytest.mark.parametrize("p, locked", [
    (props(), True),                       # nobody opens the phone to the network when locked
    (props(status=0), False),              # offline
    (props(status=1), False),              # mobile data
    (props(status=2), False),              # an open Wi-Fi network
    ("{'CurrentNetwork': <'uuid-home'>}", False),                                 # no status
    ("{'CurrentNetwork': <'uuid-home'>, 'SharingStatus': <'3'>}", False),         # of another type
    (props(current=""), False),            # no network
    ("{'CurrentNetwork': <3>}", False),
    ("", False),                           # no gsd-sharing
])
def test_a_tap_does_nothing_where_it_may_not_go_on(harness, p, locked):
    assert run(harness, "click", p, "[]", locked)[-1] == "tap"


def test_the_tiles_page_and_defaults(tree):
    ui = patched(f"{DIR}/qs.ui", tree / "ui")
    assert "<property name=\"long-press-action-name\">panel.launch-panel</property>" in ui
    assert ("<property name=\"long-press-action-target\">(&quot;desktop-vnc&quot;, "
            "[&lt;&quot;plinius-files&quot;&gt;])</property>") in ui
    # Built with the other quick settings (plugins/meson.build is upstream's, only the hunk here)
    assert "+  'file-sharing-quick-setting',\n" in TILE_PATCH.read_text()
    override = (PHOSH / "91-phosh-plinius.gschema.override").read_text()
    assert "'file-sharing-quick-setting'" in re.search(r"^quick-settings=.*$", override, re.M).group(0)
    # The page it opens is the one of gnome-control-center-plinius
    vnc = (PKG / "gnome-control-center-plinius" / "cc-desktop-vnc-panel.c").read_text()
    assert '#define TAG_FILES "plinius-files"' in vnc


def test_every_word_is_translated(tree):
    source = patched(SOURCE, tree / "words")
    plugin = patched(f"{DIR}/file-sharing-quick-setting.desktop.in.in", tree / "words")
    words = set(re.findall(r'_\("([^"]+)"\)', source))
    words |= {m for m in re.findall(r"^(?:Name|Comment)=(.*)$", plugin, re.M)}
    assert words == {"File Sharing", "File Sharing Quick Setting",
                     "The Public folder for computers on the current network (gnome-user-share)"}
    text = PO_PATCH.read_text()
    for lang in LANGUAGES:
        part = text.split(f"diff --git a/po/{lang}.po ")[1].split("diff --git")[0]
        added = dict(re.findall(r'^\+msgid "(.*)"\n\+msgstr "(.*)"$', part, re.M))
        assert set(added) == words, lang
        assert all(added.values()), lang
