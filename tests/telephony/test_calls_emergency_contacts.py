# gnome-calls-plinius 0005: the emergency contacts phosh shows on the lock screen.
#
# handle_get_emergency_contacts () of the prepared tree (from the source cache) is compiled for the
# host with add_emergency_contact () and add_country_contacts (), against GLib and small stand-ins
# for the origins and the country table. The contacts are the numbers of the network's country,
# else of the SIM's; the origin's own list (oFono: 112, 911 and the national numbers of the SIM
# and the network) only when neither country has numbers.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

CALLS = PKG / "gnome-calls-plinius"
PATCH = next(CALLS.glob("0005-emergency-calls-*.patch"))

HARNESS = r"""
#include <gio/gio.h>
#include <stdio.h>
#include <string.h>

typedef enum {
  CALLS_EMERGENCY_CONTACT_SOURCE_UNKNOWN  = 0,
  CALLS_EMERGENCY_CONTACT_SOURCE_LOCATION = (1 << 0),
  CALLS_EMERGENCY_CONTACT_SOURCE_SIM      = (1 << 1),
} CallsEmergencyContactSource;

/* An origin: network country, SIM country, its own emergency numbers */
#define CALLS_TYPE_ORIGIN (calls_origin_get_type ())
G_DECLARE_FINAL_TYPE (CallsOrigin, calls_origin, CALLS, ORIGIN, GObject)
struct _CallsOrigin {
  GObject  parent;
  char    *network;
  char    *sim;
  GStrv    numbers;
};
G_DEFINE_TYPE (CallsOrigin, calls_origin, G_TYPE_OBJECT)
static void
calls_origin_finalize (GObject *object)
{
  CallsOrigin *self = CALLS_ORIGIN (object);
  g_free (self->network);
  g_free (self->sim);
  g_strfreev (self->numbers);
  G_OBJECT_CLASS (calls_origin_parent_class)->finalize (object);
}
static void calls_origin_class_init (CallsOriginClass *klass)
{
  G_OBJECT_CLASS (klass)->finalize = calls_origin_finalize;
}
static void calls_origin_init (CallsOrigin *self) { }

static const char *calls_origin_get_network_country_code (CallsOrigin *o) { return o->network; }
static const char *calls_origin_get_country_code (CallsOrigin *o) { return o->sim; }
static GStrv calls_origin_get_emergency_numbers (CallsOrigin *o) { return g_strdupv (o->numbers); }

/* The country table: "de" and "at" 112, "us" 911, "xx" known without numbers */
static GStrv
calls_emergency_call_types_get_numbers_by_country_code (const char *country_code)
{
  g_autofree char *lcode = NULL;

  if (country_code == NULL)
    return NULL;
  lcode = g_ascii_strdown (country_code, -1);
  if (g_str_equal (lcode, "de") || g_str_equal (lcode, "at"))
    return g_strsplit ("112", ",", -1);
  if (g_str_equal (lcode, "us"))
    return g_strsplit ("911", ",", -1);
  if (g_str_equal (lcode, "xx"))
    return g_new0 (char *, 1);
  return NULL;
}

static char *
calls_emergency_call_type_get_name (const char *number, const char *country_code)
{
  if (country_code && (g_str_equal (number, "112") || g_str_equal (number, "911")))
    return g_strdup_printf ("Police (%s)", country_code);
  return NULL;
}

typedef struct {
  GListModel *origins;
} CallsEmergencyCallsManager;
typedef CallsEmergencyCallsManager CallsDBusEmergencyCalls;
#define CALLS_EMERGENCY_CALLS_MANAGER(o) ((CallsEmergencyCallsManager *) (o))

static void
calls_dbus_emergency_calls_complete_get_emergency_contacts (CallsDBusEmergencyCalls *object,
                                                            GDBusMethodInvocation   *invocation,
                                                            GVariant                *contacts)
{
  GVariantIter iter;
  const char *id, *name;
  gint32 source;

  g_variant_ref_sink (contacts);
  g_variant_iter_init (&iter, contacts);
  while (g_variant_iter_next (&iter, "(&s&si@a{sv})", &id, &name, &source, NULL))
    printf ("%s|%s|%d\n", id, name, source);
  g_variant_unref (contacts);
}

@CODE@

int
main (int argc, char *argv[])
{
  CallsEmergencyCallsManager manager;
  GListStore *store = g_list_store_new (CALLS_TYPE_ORIGIN);

  /* Each argument an origin: network/sim/number,number ("-" for none) */
  for (int i = 1; i < argc; i++) {
    g_auto (GStrv) parts = g_strsplit (argv[i], "/", 3);
    CallsOrigin *origin = g_object_new (CALLS_TYPE_ORIGIN, NULL);

    origin->network = g_str_equal (parts[0], "-") ? NULL : g_strdup (parts[0]);
    origin->sim = g_str_equal (parts[1], "-") ? NULL : g_strdup (parts[1]);
    origin->numbers = g_str_equal (parts[2], "-") ? NULL : g_strsplit (parts[2], ",", -1);
    g_list_store_append (store, origin);
    g_object_unref (origin);
  }

  manager.origins = G_LIST_MODEL (store);
  handle_get_emergency_contacts ((CallsDBusEmergencyCalls *) &manager, NULL);
  g_object_unref (store);
  return 0;
}
"""


def block(text, start, end):
    """From start up to and including the first end after it"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("gnome-calls-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "calls"


@pytest.fixture(scope="module")
def contacts(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("contacts")
    text = (prepared / "src/calls-emergency-calls-manager.c").read_text()
    code = "\n".join((
        "#define CONTACT_FORMAT \"(ssia{sv})\"",
        "#define CONTACTS_FORMAT \"a\" CONTACT_FORMAT",
        block(text, "static void\nadd_emergency_contact (", "\n}\n"),
        block(text, "static gboolean\nadd_country_contacts (", "\n}\n"),
        block(text, "static gboolean\nhandle_get_emergency_contacts (", "\n}\n"),
    ))
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [src], pkgs=["gio-2.0"])

    def run(*origins):
        r = subprocess.run([str(program), *origins], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return [tuple(line.split("|")) for line in r.stdout.splitlines()]
    return run


LOCATION, SIM, UNKNOWN = "1", "2", "0"


def test_pkgbuild_applies_the_patch_after_0004():
    pkgbuild = (CALLS / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d calls -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[:5] == ["0001", "0002", "0003", "0004", "0005"]
    assert PATCH.name in pkgbuild


def test_in_germany_only_112_not_110_and_911_of_the_modem(contacts):
    assert contacts("de/de/112,110,911") == [("112", "Police (de)", LOCATION)]


def test_abroad_the_numbers_of_the_network_s_country(contacts):
    assert contacts("us/de/112,110,911") == [("911", "Police (us)", LOCATION)]


def test_without_the_network_s_country_those_of_the_sim(contacts):
    assert contacts("-/de/112,110,911") == [("112", "Police (de)", SIM)]


def test_a_network_country_without_numbers_falls_back_to_the_sim(contacts):
    assert contacts("xx/at/112,133") == [("112", "Police (at)", SIM)]
    assert contacts("zz/de/112,110") == [("112", "Police (de)", SIM)]


def test_the_modem_s_list_only_when_neither_country_has_numbers(contacts):
    assert contacts("-/-/112,110,911") == [("112", "112", UNKNOWN), ("110", "110", UNKNOWN),
                                           ("911", "911", UNKNOWN)]


def test_two_sim_slots_list_a_number_once(contacts):
    assert contacts("de/de/112,110,911", "de/de/112,110") == [("112", "Police (de)", LOCATION)]


def test_a_slot_without_a_known_country_beside_one_in_germany(contacts):
    # The second slot knows no country: its modem list comes in, 112 only once
    assert contacts("de/de/112,110", "-/-/112,999") == [("112", "Police (de)", LOCATION),
                                                       ("999", "999", UNKNOWN)]


def test_no_origin_no_contacts(contacts):
    assert contacts() == []
