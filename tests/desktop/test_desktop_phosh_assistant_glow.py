# phosh-plinius 0142: light at the notch while the voice assistant (plinius-ai) listens (a beam
# to both sides that moves with the voice like an equalizer) or works out the answer (a wobbling
# rim); white in dark mode. The drawing, the fading, the loudness the bars follow and the beam's
# length of src/assistant-glow.c are taken from the patch as they are and compiled into
# c/phosh_assistant_glow_harness.c, which paints into a cairo image and reads pixels back. The
# state and the loudness come from plinius-ai on the session bus: names, states and the signal
# are checked against its script.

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

# The notch as on the phone: a hole of 15 logical px radius, the rim reaching 18 px beyond it, the
# beam 37 px (half a centimetre) to each side. The centre sits on a pixel corner.
W, H, CX, CY = 200, 56, 100, 24
INNER, SPREAD, REACH = 15, 18, 37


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


def paint(harness, points, listening=0, working=0, level=0, t=0.3, dark=False, vertical=False,
          size=(W, H), center=(CX, CY)):
    out = run(harness, "paint", *size, *center, INNER, SPREAD, REACH, int(vertical), listening, working,
              level, t, int(dark), *(f"{x},{y}" for x, y in points))
    return {(int(x), int(y)): tuple(map(int, rest))
            for x, y, *rest in (line.split() for line in out.splitlines())}


def alpha(harness, points, **kw):
    px = paint(harness, points, **kw)
    return [px[p][0] for p in points]


def at(radius, degrees):
    a = math.radians(degrees)
    return (math.floor(CX + radius * math.sin(a)), math.floor(CY - radius * math.cos(a)))


def distance(p):
    """From the notch's centre (a pixel corner) to the pixel's centre"""
    return math.hypot(p[0] + 0.5 - CX, p[1] + 0.5 - CY)


AROUND = [at(INNER + 3, d) for d in range(0, 360, 30)]
BEAM_ROW = CY  # the beam is 1.5 px thick around CY: rows CY - 1 and CY
NEAR = [(CX + INNER + 2, BEAM_ROW), (CX - INNER - 3, BEAM_ROW)]  # just outside the hole, both sides


def bar_pixels(harness, level, t=0.3):
    """How many pixels above the beam the bars light"""
    points = [(x, y) for x in range(CX + INNER, CX + INNER + REACH) for y in range(CY - 10, CY - 1)]
    return sum(a > 40 for a in alpha(harness, points, listening=1, level=level, t=t))


# --- constants -------------------------------------------------------------------------------------------
def test_constants(harness):
    d = defines(harness)
    assert d["GLOW_SPREAD"] == SPREAD and d["BEAM_MM"] == 5 and d["BEAM_FALLBACK"] == REACH
    assert d["FADE_US"] == 250000 and d["LEVEL_FALL_US"] == 300000 and d["LEVEL_STALE_US"] == 200000
    assert d["BAR_MAX"] + 1 < SPREAD + INNER  # the bars stay inside the surface the rim needs anyway


def test_idle_paints_nothing(harness):
    points = AROUND + NEAR + [(0, 0), (W - 1, H - 1), (CX, CY)]
    assert set(alpha(harness, points, t=1.3)) == {0}


def test_old_frames_are_wiped(harness):
    # The surface keeps its last frame: each one starts clear, a fading look leaves no rest
    assert "CAIRO_OPERATOR_SOURCE" in block("static void\npaint_glow", "static gboolean")


# --- listening: the beam ---------------------------------------------------------------------------------
def test_the_beam_runs_a_centimetre_to_both_sides(harness):
    a = alpha(harness, NEAR, listening=1)
    assert min(a) > 150  # bright at the camera
    # dimmer towards its end, nothing beyond
    mid = alpha(harness, [(CX + INNER + REACH // 2, BEAM_ROW), (CX - INNER - REACH // 2 - 1, BEAM_ROW)],
                listening=1)
    assert all(0 < m < min(a) for m in mid)
    beyond = [(x, y) for x in list(range(0, CX - INNER - REACH - 1)) + list(range(CX + INNER + REACH + 1, W))
              for y in range(H)]
    assert set(alpha(harness, beyond, listening=1, level=1)) == {0}


def test_silence_leaves_a_thin_beam(harness):
    above = [(x, CY - 4) for x in range(CX + INNER, CX + INNER + REACH, 3)]
    assert set(alpha(harness, above, listening=1, level=0)) == {0}
    assert bar_pixels(harness, 0) == 0


def test_the_bars_stand_with_the_voice(harness):
    quiet, loud = bar_pixels(harness, 0.2), bar_pixels(harness, 1)
    assert 0 < quiet < loud
    # tallest at the camera, short at the far end
    near = alpha(harness, [(x, CY - 6) for x in range(CX + INNER + 2, CX + INNER + 22)], listening=1, level=1)
    far = alpha(harness, [(x, CY - 6) for x in range(CX + INNER + REACH - 20, CX + INNER + REACH)], listening=1,
                level=1)
    assert max(near) > 100 and max(far) == 0


def test_the_bars_move(harness):
    column = [(x, CY - 5) for x in range(CX + INNER + 2, CX + INNER + 40)]
    assert alpha(harness, column, listening=1, level=0.8, t=0.1) != alpha(harness, column, listening=1, level=0.8, t=0.25)


def test_the_bars_stay_in_their_band(harness):
    d = defines(harness)
    outside = [(x, y) for x in range(CX - INNER - REACH, CX + INNER + REACH)
               for y in list(range(0, CY - d["BAR_MAX"] - 1)) + list(range(CY + d["BAR_MAX"] + 1, H))
               if distance((x, y)) > INNER]
    assert set(alpha(harness, outside, listening=1, level=1, t=0.7)) == {0}


@pytest.mark.parametrize("t", [0.1, 0.55])
def test_both_sides_move_alike(harness, t):
    right = [(x, y) for x in range(CX + INNER, CX + INNER + REACH, 2) for y in range(CY - 9, CY + 9, 2)]
    left = [(2 * CX - 1 - x, y) for x, y in right]  # mirrored around the centre (a pixel corner)
    assert alpha(harness, right, listening=1, level=0.9, t=t) == alpha(harness, left, listening=1, level=0.9, t=t)


def test_turned_screen_runs_the_beam_up_and_down(harness):
    size, center = (56, 200), (24, 100)
    along = [(24, 100 + INNER + 2), (24, 100 - INNER - 3)]
    across = [(24 + INNER + 2, 100), (24 - INNER - 3, 100)]
    assert min(alpha(harness, along, listening=1, vertical=True, size=size, center=center)) > 150
    assert set(alpha(harness, across, listening=1, vertical=True, size=size, center=center)) == {0}


# --- working: the wobbling rim -------------------------------------------------------------------------------
@pytest.mark.parametrize("t", [0, 0.4, 1.7])
def test_thinking_wobbles_around_the_camera(harness, t):
    px = paint(harness, AROUND + [(CX + INNER + SPREAD + 6, BEAM_ROW)], working=1, t=t)
    assert all(px[p][0] > 60 for p in AROUND)  # all round the hole
    assert px[(CX + INNER + SPREAD + 6, BEAM_ROW)][0] == 0  # no beam while it thinks


@pytest.mark.parametrize("t", [0, 0.9, 2.3])
def test_the_rim_ends_within_its_reach(harness, t):
    beyond = [(x, y) for x in range(W) for y in range(H) if distance((x, y)) >= INNER + SPREAD]
    assert set(alpha(harness, beyond, working=1, t=t)) == {0}


def test_the_rim_wobbles(harness):
    ring = [p for p in (at(INNER + 0.7 * SPREAD, d) for d in range(0, 360, 15)) if 0 <= p[1] < H]
    now, later = alpha(harness, ring, working=1, t=0), alpha(harness, ring, working=1, t=0.5)
    assert len(set(now)) > 2 and now != later  # not round, and moving


# --- colour, fading ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("look", [{"listening": 1, "level": 0.5}, {"working": 1}])
def test_light_blue_to_violet_and_white_in_dark_mode(harness, look):
    p = NEAR[:1] if "listening" in look else AROUND[:1]
    a, r, g, b = paint(harness, p, **look)[p[0]]
    assert a > 0 and b == 255 and b > r and b > g
    a, r, g, b = paint(harness, p, dark=True, **look)[p[0]]
    assert a > 0 and (r, g, b) == (255, 255, 255)


@pytest.mark.parametrize("look, p", [("listening", NEAR[0]), ("working", AROUND[3])])
def test_a_look_fades_with_its_weight(harness, look, p):
    full = alpha(harness, [p], **{look: 1})[0]
    half = alpha(harness, [p], **{look: 0.5})[0]
    assert 0 < half < full


def test_both_looks_at_once_while_changing(harness):
    a = alpha(harness, [NEAR[0], AROUND[0]], listening=0.5, working=0.5)
    assert all(x > 0 for x in a)


@pytest.mark.parametrize("level, want, step, result", [
    (0, 1, 0.25, 0.25), (0.9, 1, 0.25, 1), (1, 0, 0.3, 0.7), (0.1, 0, 0.3, 0), (0.5, 1, 0, 0.5)])
def test_fade_steps_toward_the_target(harness, level, want, step, result):
    assert float(run(harness, "fade", level, want, step)) == pytest.approx(result)


@pytest.mark.parametrize("shown, target, step, result", [
    (0.1, 0.8, 0.1, 0.8),    # a louder voice shows at once
    (0.8, 0.2, 0.1, 0.7),    # a quieter one falls slowly
    (0.25, 0.2, 0.1, 0.2),   # but never below what is heard
    (0.5, 0.5, 0.1, 0.5)])
def test_bars_rise_at_once_and_fall_slowly(harness, shown, target, step, result):
    assert float(run(harness, "level", shown, target, step)) == pytest.approx(result)


@pytest.mark.parametrize("px, mm, scale, reach", [
    (1080, 64, 2.265625, 37.24),   # the phone: 1080 px on 64 mm at 2.27
    (1440, 70, 3, 34.29),
    (1080, 0, 2.265625, REACH),    # no size told
    (1080, 1, 2.265625, REACH),    # nonsense sizes
    (1080, 600, 2.265625, REACH),
    (0, 64, 2, REACH), (1080, 64, 0, REACH)])
def test_half_a_centimetre_in_logical_pixels(harness, px, mm, scale, reach):
    assert float(run(harness, "reach", px, mm, scale)) == pytest.approx(reach, abs=0.01)


def test_png_for_a_look(harness, tmp_path):
    png = tmp_path / "glow.png"
    args = map(str, (W, H, CX, CY, INNER, SPREAD, REACH, 0, 1, 0, 0.5, 0, 0))
    subprocess.run([str(harness), "paint", *args], check=True, env={"GLOW_PNG": str(png)})
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("args", [["paint", "10"], ["paint", 9, 9, 4, 4, 2, 2, 3, 0, 1, 0, 0, 0, 0, "20,1"],
                                  ["paint", 9, 9, 4, 4, 2, 2, 3, 0, 1, 0, 0, 0, 0, "x"], ["nothing"]])
def test_harness_refuses_bad_arguments(harness, args):
    assert subprocess.run([str(harness), *map(str, args)], capture_output=True).returncode == 2


# --- wiring: the bus names, states and loudness of plinius-ai, dark mode, the shell, the build ------------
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


def test_loudness_matches_the_assistant():
    assert "<signal name='Level'><arg name='level' type='d'/></signal>" in ASSISTANT.read_text()
    handler = block("static void\non_assistant_signal", "static void\non_proxy_ready")
    assert 'g_str_equal (signal_name, "Level")' in handler and 'G_VARIANT_TYPE ("(d)")' in handler
    assert "!self->want_listening" in handler  # loudness counts only while it listens
    assert '"g-signal", G_CALLBACK (on_assistant_signal)' in GLOW


def test_dark_mode_follows_the_setting():
    assert 'INTERFACE_SCHEMA    "org.gnome.desktop.interface"' in GLOW
    assert '"changed::color-scheme"' in GLOW and "G_DESKTOP_COLOR_SCHEME_PREFER_DARK" in GLOW


def test_watching_starts_no_assistant_and_takes_no_input():
    assert "G_DBUS_PROXY_FLAGS_DO_NOT_AUTO_START" in GLOW
    assert "notify::g-name-owner" in GLOW  # an assistant that stops takes its light along
    region = block("static void\non_surface_realized", "static void\ndestroy_surface")
    assert "cairo_region_create ()" in region and "gtk_widget_input_shape_combine_region" in region
    assert '"layer", ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY' in GLOW and '"exclusive-zone", -1' in GLOW


def test_the_surface_holds_rim_and_beam_and_turns_with_the_screen():
    assert "phosh_camera_glow_get_turned_hole (monitor, &upright, &hole)" in GLOW
    assert re.search(r"gboolean\s+phosh_camera_glow_get_turned_hole \(PhoshMonitor\s+\*monitor,",
                     added("src/camera-glow.h"))
    assert '"configured", G_CALLBACK (on_monitor_configured)' in GLOW
    assert "gdk_rectangle_union (&box, &beam, &box);" in GLOW
    assert "beam_reach_for (monitor->width, monitor->width_mm, scale)" in GLOW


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
