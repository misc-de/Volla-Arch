# phosh-plinius 0136: the torch in the quick settings starts at a third of its slider (33 %) as
# long as no brightness was picked (org.plinius.torch brightness = 0), then at the last one.
#
# get_torch_brightness () and phosh_torch_manager_get_scaled_brightness () of the prepared
# torch-manager.c are compiled for the host against a stand-in manager and a stand-in for the
# key, so the level the torch switches on with and the slider's position for it are checked.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0136-torch-manager-*.patch"))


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


def test_pkgbuild_applies_the_patch_after_the_notch_tap():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0135") + 1] == "0136"
    assert PATCH.name in pkgbuild


HARNESS = r"""
#include <glib-object.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
  int brightness, min_brightness, max_brightness, last_brightness;
  void *settings;
} PhoshTorchManager;

static int key;
#define TORCH_KEY_BRIGHTNESS "brightness"
#define g_settings_get_int(s, k) (g_str_equal ((k), "brightness") ? key : -1)
#define PHOSH_IS_TORCH_MANAGER(s) ((s) != NULL)

@CODE@

int
main (int argc, char **argv)
{
  /* min max key [last] — without a key ("-") there is no org.plinius.torch schema */
  PhoshTorchManager m = { .min_brightness = atoi (argv[1]), .max_brightness = atoi (argv[2]) };
  static int schema;

  if (strcmp (argv[3], "-") != 0) {
    m.settings = &schema;
    key = atoi (argv[3]);
  }
  if (argc > 4)
    m.last_brightness = atoi (argv[4]);
  m.brightness = get_torch_brightness (&m);
  printf ("%d %.2f\n", m.brightness, phosh_torch_manager_get_scaled_brightness (&m));
  return 0;
}
"""


@pytest.fixture(scope="module")
def torch(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("torch")
    text = (prepared / "src/torch-manager.c").read_text()
    code = (block(text, "/* Plinius: the slider's position the torch starts at",
                  "return MAX (brightness, self->min_brightness);\n}\n") + "\n" +
            block(text, "double\nphosh_torch_manager_get_scaled_brightness", "\n}\n"))
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"], flags=["-lm"])


def start(program, *args):
    r = subprocess.run([str(program), *map(str, args)], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    level, scaled = r.stdout.split()
    return int(level), float(scaled)


def test_first_start_at_a_third_of_the_slider(torch):
    # The phone's torch (plinius-torch): levels 1 … 10, nothing picked yet
    assert start(torch, 1, 10, 0) == (4, 0.33)


def test_the_last_picked_brightness_wins(torch):
    assert start(torch, 1, 10, 2) == (2, 0.11)
    assert start(torch, 1, 10, 10) == (10, 1.0)
    assert start(torch, 1, 10, 1) == (1, 0.01)


def test_above_the_led_s_maximum_the_brightest(torch):
    assert start(torch, 1, 10, 11)[0] == 10


@pytest.mark.parametrize("lo, hi, level", [(1, 2, 1), (1, 4, 2), (1, 20, 7), (12, 255, 92)])
def test_a_third_on_other_leds_as_plinius_assist_has_it(torch, lo, hi, level):
    # The same levels as tests/daemons-hw/test_dhw_assist.py expects of the assistant button
    assert start(torch, lo, hi, 0)[0] == level


def test_without_the_schema_the_last_brightness_of_this_run(torch):
    assert start(torch, 1, 10, "-") == (4, 0.33)
    assert start(torch, 1, 10, "-", 7)[0] == 7
