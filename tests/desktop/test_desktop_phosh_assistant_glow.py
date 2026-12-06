# phosh-plinius 0142: light around the notch while the voice assistant (plinius-ai) listens (a
# wobbling rim) or works out the answer (waves pulsing outward, no spinner). The drawing and the
# fading of src/assistant-glow.c are taken from the patch as they are and compiled into
# c/phosh_assistant_glow_harness.c, which paints into a cairo image and reads pixels back. The
# state comes from plinius-ai on the session bus: names and states are checked against its script.

import math
import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0142-assistant-glow-*.patch"))
HARNESS = Path(__file__).parent / "c/phosh_assistant_glow_harness.c"
ASSISTANT = PKG / "plinius-ai/plinius-ai-assistant.py"

# The notch as on the phone: a hole of 15 logical px radius, the light reaching 18 px beyond it
SIZE, CENTER, INNER, SPREAD = 66, 33, 15, 18


def added(path):
    """The lines 0142 adds to path"""
    part = PATCH.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines() if line.startswith("+"))


GLOW = added("src/assistant-glow.c")


def block(start, end):
    a = GLOW.index(start)
    return GLOW[a:GLOW.index(end, a)]


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("assistant-glow")
    (d / "defines.c").write_text(block("#define GLOW_SPREAD", "\n\nstruct _PhoshAssistantGlow") + "\n")
    (d / "paint.c").write_text(block("/* The assistant's colour", "static gboolean\non_draw"))
    (d / "fade.c").write_text(block("/* One step of @level", "/* Runs as long as anything shows"))
    return compile_c(d / "harness", [HARNESS],
                     flags=[f'-DGLOW_DEFINES="{d / "defines.c"}"', f'-DGLOW_PAINT="{d / "paint.c"}"',
                            f'-DGLOW_FADE="{d / "fade.c"}"', "-lm"],
                     pkgs=["cairo", "glib-2.0"])


def run(harness, *args):
    r = subprocess.run([str(harness), *map(str, args)], capture_output=True, text=True, check=True)
    return r.stdout


def defines(harness):
    return {k: int(v) for k, v in (line.split() for line in run(harness, "defines").splitlines())}


def paint(harness, listening, working, t, points):
    out = run(harness, "paint", SIZE, SIZE, CENTER, CENTER, INNER, SPREAD, listening, working, t,
              *(f"{x},{y}" for x, y in points))
    return {(int(x), int(y)): tuple(map(int, rest))
            for x, y, *rest in (line.split() for line in out.splitlines())}


def at(radius, degrees):
    a = math.radians(degrees)
    return (math.floor(CENTER + radius * math.sin(a)), math.floor(CENTER - radius * math.cos(a)))


def distance(p):
    """From the notch's centre (a pixel corner) to the pixel's centre"""
    return math.hypot(p[0] + 0.5 - CENTER, p[1] + 0.5 - CENTER)


def mirrored(p):
    """The pixel and its seven images under the square's turns and mirrors around the centre"""
    ox, oy = p[0] + 0.5 - CENTER, p[1] + 0.5 - CENTER
    images = {(sx * a, sy * b) for a, b in ((ox, oy), (oy, ox)) for sx in (1, -1) for sy in (1, -1)}
    return sorted((int(CENTER + x - 0.5), int(CENTER + y - 0.5)) for x, y in images)


def alpha(harness, listening, working, t, points):
    px = paint(harness, listening, working, t, points)
    return [px[p][0] for p in points]


AROUND = [at(INNER + 3, d) for d in range(0, 360, 30)]
CORNERS = [(0, 0), (SIZE - 1, 0), (0, SIZE - 1), (SIZE - 1, SIZE - 1)]


def test_constants_fit_the_notch(harness):
    d = defines(harness)
    assert d["GLOW_SPREAD"] == SPREAD
    assert d["FADE_US"] == 250000 and d["WAVES"] >= 2 and d["WAVE_US"] >= 800000


def test_idle_paints_nothing(harness):
    assert set(alpha(harness, 0, 0, 1.3, AROUND + CORNERS + [(CENTER, CENTER)])) == {0}


def test_old_frames_are_wiped(harness):
    # The surface keeps its last frame: each one starts clear, a fading glow leaves no rest
    assert "CAIRO_OPERATOR_SOURCE" in block("static void\npaint_glow", "static gboolean")


@pytest.mark.parametrize("t", [0, 0.4, 1.7])
def test_listening_lights_the_rim_in_the_assistants_colour(harness, t):
    px = paint(harness, 1, 0, t, AROUND + CORNERS)
    for p in AROUND:
        a, r, g, b = px[p]
        assert a > 60, p  # all round the hole
        assert b == 255 and b > r and b > g  # light blue to violet
    assert {px[p][0] for p in CORNERS} == {0}  # a rim, not a square


@pytest.mark.parametrize("t", [0, 0.9, 2.3])
def test_listening_ends_within_its_reach(harness, t):
    # The rim reaches at most 0.98 of the spread: nothing beyond, so the surface edge cuts nothing
    beyond = [(x, y) for x in range(SIZE) for y in range(SIZE) if distance((x, y)) >= INNER + SPREAD]
    assert len(beyond) > 100 and set(alpha(harness, 1, 0, t, beyond)) == {0}


def test_listening_wobbles(harness):
    ring = [at(INNER + 0.7 * SPREAD, d) for d in range(0, 360, 15)]
    now = alpha(harness, 1, 0, 0.0, ring)
    later = alpha(harness, 1, 0, 0.5, ring)
    assert len(set(now)) > 2  # not round: further out on some sides than on others
    assert now != later  # and moving
    # what the waves' evenness test would catch: the rim differs between mirror images
    images = mirrored(at(INNER + 0.7 * SPREAD, 20))
    a = alpha(harness, 1, 0, 0.0, images)
    assert max(a) - min(a) > 20


def test_working_pulses_outward_evenly(harness):
    d = defines(harness)
    wave = d["WAVE_US"] / 1e6
    radii = [INNER + SPREAD * f for f in (0.25, 0.5, 0.75)]

    def ring(t, radius):
        return alpha(harness, 0, 1, t, [at(radius, deg) for deg in range(0, 360, 20)])

    # The same all round at every moment: a pulse, nothing that turns like a spinner
    for t in (0.1, 0.37, 0.8):
        for radius in radii:
            for deg in (0, 20, 45, 70):
                images = mirrored(at(radius, deg))
                a = alpha(harness, 0, 1, t, images)
                assert max(a) - min(a) <= 2, (t, radius, deg, images, a)

    # The waves move outward: with two of them, one is half way out at the start and the other
    # has reached a quarter of the way after a quarter of a wave
    mid, quarter = INNER + SPREAD / 2, INNER + SPREAD / 4
    assert ring(0, mid)[0] > ring(wave / 8, mid)[0]
    assert ring(wave / 4, quarter)[0] > ring(wave / 8, quarter)[0]
    # and fade as they go
    assert ring(0.35 * wave, INNER + 0.35 * SPREAD)[0] > ring(0.85 * wave, INNER + 0.85 * SPREAD)[0]


def test_working_breathes_at_the_notch(harness):
    d = defines(harness)
    wave = d["WAVE_US"] / 1e6
    near = [at(INNER + 1, deg) for deg in range(0, 360, 45)]
    # the base glow (breath) plus a wave passing: sampled where no wave is near
    full = alpha(harness, 0, 1, wave / 4 + 0.15 * wave, near)
    low = alpha(harness, 0, 1, 3 * wave / 4 + 0.15 * wave, near)
    assert min(full) > 0 and min(low) > 0 and full != low


@pytest.mark.parametrize("listening, working", [(1, 0), (0, 1)])
def test_a_look_fades_with_its_weight(harness, listening, working):
    p = [at(INNER + 2, 90)]
    full = alpha(harness, listening, working, 0.3, p)[0]
    half = alpha(harness, listening / 2, working / 2, 0.3, p)[0]
    assert 0 < half < full


def test_both_looks_at_once_while_changing(harness):
    # From listening into working both show for a moment, each with its share
    p = AROUND[:4]
    both = alpha(harness, 0.5, 0.5, 0.3, p)
    assert all(b > 0 for b in both)


@pytest.mark.parametrize("level, want, step, result", [
    (0, 1, 0.25, 0.25), (0.9, 1, 0.25, 1), (1, 0, 0.3, 0.7), (0.1, 0, 0.3, 0), (0.5, 1, 0, 0.5)])
def test_fade_steps_toward_the_target(harness, level, want, step, result):
    assert float(run(harness, "fade", level, want, step)) == pytest.approx(result)


def test_png_for_a_look(harness, tmp_path):
    png = tmp_path / "glow.png"
    run_args = map(str, (SIZE, SIZE, CENTER, CENTER, INNER, SPREAD, 1, 0, 0))
    subprocess.run([str(harness), "paint", *run_args], check=True, env={"GLOW_PNG": str(png)})
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("args", [["paint", "10"], ["paint", 9, 9, 4, 4, 2, 2, 1, 0, 0, "20,1"],
                                  ["paint", 9, 9, 4, 4, 2, 2, 1, 0, 0, "x"], ["nothing"]])
def test_harness_refuses_bad_arguments(harness, args):
    assert subprocess.run([str(harness), *map(str, args)], capture_output=True).returncode == 2


# --- wiring: the bus names and states of plinius-ai, the shell, the build -----------------------------------
def c_define(name):
    m = re.search(rf'^#define {name}\s+"([^"]+)"', GLOW, re.M)
    assert m, name
    return m.group(1)


def test_names_match_the_assistant():
    script = ASSISTANT.read_text()
    assert f'ASSISTANT_NAME = "{c_define("ASSISTANT_NAME")}"' in script
    assert f'ASSISTANT_PATH = "{c_define("ASSISTANT_PATH")}"' in script
    assert f"<interface name='{c_define('ASSISTANT_INTERFACE')}'>" in script
    assert "<property name='State' type='s' access='read'/>" in script
    assert 'g_dbus_proxy_get_cached_property (self->proxy, "State")' in GLOW


def test_states_match_the_assistant():
    said = set(re.findall(r'set_phase\("(\w+)"\)', ASSISTANT.read_text()))
    shown = set(re.findall(r'g_str_equal \(s, "(\w+)"\)', GLOW))
    assert said == {"idle", "listening", "working"} and shown == {"listening", "working"}
    assert 'const char *s = "idle";' in GLOW  # anything else, and no assistant, is idle


def test_watching_starts_no_assistant_and_takes_no_input():
    assert "G_DBUS_PROXY_FLAGS_DO_NOT_AUTO_START" in GLOW
    assert "notify::g-name-owner" in GLOW  # an assistant that stops takes its light along
    region = block("static void\non_surface_realized", "static void\ndestroy_surface")
    assert "cairo_region_create ()" in region and "gtk_widget_input_shape_combine_region" in region
    assert '"layer", ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY' in GLOW and '"exclusive-zone", -1' in GLOW


def test_turns_with_the_screen_like_the_camera_glow():
    assert "phosh_camera_glow_get_turned_hole (monitor, &upright, &hole)" in GLOW
    header = added("src/camera-glow.h")
    assert re.search(r"gboolean\s+phosh_camera_glow_get_turned_hole \(PhoshMonitor\s+\*monitor,", header)
    assert '"configured", G_CALLBACK (on_monitor_configured)' in GLOW


def test_shell_builds_and_owns_it():
    shell = added("src/shell.c")
    assert '#include "assistant-glow.h"' in shell
    assert "priv->assistant_glow = phosh_assistant_glow_new ();" in shell
    assert "g_clear_object (&priv->assistant_glow);" in shell
    assert "'assistant-glow.c'," in added("src/meson.build")


def test_pkgbuild_applies_the_patch():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    assert f'patch -d phosh -Np1 -i "$srcdir/{PATCH.name}"' in pkgbuild
    assert f"\t{PATCH.name}\n" in pkgbuild
