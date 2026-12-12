# phosh-plinius 0149: Do Not Disturb that is already on when Phosh starts keeps the feedback
# profile. Binding org.gnome.desktop.notifications show-banners to the status page used to switch
# feedbackd to "silent" on every start, so sound turned back on by hand was off after a restart.
#
# set_do_not_disturb () and phosh_feedback_status_page_init () of the prepared
# feedback-status-page.c are compiled for the host against a stand-in feedback manager and a
# stand-in for the setting's binding (it sets the page's property from the stored state, as
# g_settings_bind () does), so the profile after a start and after switching by hand is checked.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0149-feedback-status-page-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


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


def test_pkgbuild_applies_the_patch_after_share_audio():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0148") + 1] == "0149"
    assert PATCH.name in pkgbuild


HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <string.h>

typedef int PhoshStatusPage;
typedef int GtkSwitch;
typedef int GtkImage;
typedef int PhoshFeedbackManager;
typedef struct _PhoshFeedbackStatusPage PhoshFeedbackStatusPage;

@STRUCT@

enum { PROP_0, PROP_DO_NOT_DISTURB, PROP_LAST_PROP };
static GParamSpec *props[PROP_LAST_PROP];

/* feedbackd's profile and how often Phosh set it */
static char *profile;
static int sets;
static gboolean show_banners;
static int notified, done;

#define phosh_shell_get_default() NULL
#define phosh_shell_get_feedback_manager(shell) ((PhoshFeedbackManager *) NULL)
static const char *
phosh_feedback_manager_get_profile (PhoshFeedbackManager *manager)
{
  return profile;
}
static void
phosh_feedback_manager_set_profile (PhoshFeedbackManager *manager, const char *new_profile)
{
  g_free (profile);
  profile = g_strdup (new_profile);
  sets++;
}
#define g_object_notify_by_pspec(object, pspec) (notified++)
#define g_signal_emit_by_name(object, name, ...) (done++)

static void set_do_not_disturb (PhoshFeedbackStatusPage *self, gboolean do_not_disturb);

#define GSettings GObject
#define g_settings_new(id) g_object_new (G_TYPE_OBJECT, NULL)
#define PHOSH_NOTIFICATIONS_SCHEMA_ID "org.gnome.desktop.notifications"
#define PHOSH_NOTIFICATIONS_KEY_SHOW_BANNERS "show-banners"
#define G_SETTINGS_BIND_DEFAULT 0
#define G_SETTINGS_BIND_INVERT_BOOLEAN 0
/* Sets the property from the stored state, as g_settings_bind () does through set_property */
#define g_settings_bind(settings, key, object, property, flags) \
  set_do_not_disturb ((object), !show_banners)
#define gtk_widget_init_template(widget) ((void) 0)
#define g_object_bind_property(...) ((void) 0)
#define g_object_bind_property_full(...) ((void) 0)

@CODE@

int
main (int argc, char **argv)
{
  /* show-banners profile, then steps: "dnd-on", "dnd-off" or "user:PROFILE" */
  PhoshFeedbackStatusPage page = { 0 };

  show_banners = atoi (argv[1]);
  profile = g_strdup (argv[2]);
  phosh_feedback_status_page_init (&page);
  printf ("start %s %d %d\n", profile, page.do_not_disturb, done);
  for (int i = 3; i < argc; i++) {
    if (g_str_equal (argv[i], "dnd-on"))
      set_do_not_disturb (&page, TRUE);
    else if (g_str_equal (argv[i], "dnd-off"))
      set_do_not_disturb (&page, FALSE);
    else
      phosh_feedback_manager_set_profile (NULL, argv[i] + strlen ("user:"));
    printf ("%s %s %d\n", argv[i], profile, page.do_not_disturb);
  }
  printf ("sets %d notified %d\n", sets, notified);
  return 0;
}
"""


@pytest.fixture(scope="module")
def page(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("dnd")
    text = (prepared / "src/feedback-status-page.c").read_text()
    code = (block(text, "static void\nset_do_not_disturb", "\n}\n") + "\n" +
            block(text, "static void\nphosh_feedback_status_page_init", "\n}\n"))
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@STRUCT@", block(text, "struct _PhoshFeedbackStatusPage {",
                                                     "\n};"))
                          .replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"], flags=["-include", "stdlib.h"])


def run(program, show_banners, profile, *steps):
    r = subprocess.run([str(program), str(int(show_banners)), profile, *steps],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_start_with_do_not_disturb_on_keeps_the_sound(page):
    out = run(page, False, "full")
    assert out[0] == "start full 1 0"
    assert out[-1] == "sets 0 notified 1"


def test_start_with_do_not_disturb_on_keeps_quiet_and_silent(page):
    assert run(page, False, "quiet")[0] == "start quiet 1 0"
    assert run(page, False, "silent")[0] == "start silent 1 0"


def test_start_with_do_not_disturb_off_changes_nothing(page):
    out = run(page, True, "full")
    assert out[0] == "start full 0 0"
    assert out[-1] == "sets 0 notified 0"


def test_switching_on_by_hand_silences_and_off_restores(page):
    out = run(page, True, "full", "dnd-on", "dnd-off")
    assert out[1:3] == ["dnd-on silent 1", "dnd-off full 0"]
    assert out[-1] == "sets 2 notified 2"


def test_after_a_start_with_it_on_switching_still_works(page):
    # Off first: there is no profile from before to restore, so the sound stays as it is;
    # then on and off again by hand as usual
    out = run(page, False, "full", "dnd-off", "dnd-on", "dnd-off")
    assert out[1:] == ["dnd-off full 0", "dnd-on silent 1", "dnd-off full 0",
                       "sets 2 notified 4"]


def test_a_profile_picked_while_on_is_kept_when_switched_off(page):
    out = run(page, True, "full", "dnd-on", "user:quiet", "dnd-off")
    assert out[1:4] == ["dnd-on silent 1", "user:quiet quiet 1", "dnd-off quiet 0"]
