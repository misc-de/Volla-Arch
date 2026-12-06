# libhybris 0008: eglGetConfigs and eglChooseConfig offer no window configs whose buffers cannot go
# to the compositor.
#
# Without android_wlegl, window buffers go out as linear dma-bufs (0004), which knows gralloc's 8888
# and 565 formats only. Android's EGL also offers window configs in RGBA_FP16 and RGBA_1010102. GTK 4
# picked the FP16 one as soon as a window showed a 16-bit PNG icon (GNOME Settings, searching the
# app catalog), and the first frame aborted: "no dma-buf for a 1079x1476 buffer of format 22".
#
# The two functions of the prepared tree (from the source cache) are compiled for the host against a
# stand-in for Android's EGL with the kinds of configs the phone has. A small command language
# drives it and prints the configs each call returns.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HYBRIS = PKG / "libhybris"
PATCH = next(HYBRIS.glob("0008-egl-offer-no-window-configs-*.patch"))

HARNESS = r"""
#include <EGL/egl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FP_ATTRIB
#define HAL_PIXEL_FORMAT_RGBA_8888 1
#define HAL_PIXEL_FORMAT_RGBX_8888 2
#define HAL_PIXEL_FORMAT_RGB_565 4
#define HAL_PIXEL_FORMAT_BGRA_8888 5

static EGLint hybris_error = EGL_SUCCESS;
static void __eglHybrisSetError(EGLint error) { hybris_error = error; }

/* Android's EGL: config i has a surface type and a native visual (gralloc format) */
#define FP16 0x16
#define RGBA_1010102 0x2b
static struct { EGLint type, format; } table[] = {
	{ EGL_WINDOW_BIT | EGL_PBUFFER_BIT, HAL_PIXEL_FORMAT_RGBA_8888 },  /* 0 */
	{ EGL_WINDOW_BIT | EGL_PBUFFER_BIT, FP16 },                        /* 1 */
	{ EGL_WINDOW_BIT, RGBA_1010102 },                                  /* 2 */
	{ EGL_WINDOW_BIT, HAL_PIXEL_FORMAT_RGB_565 },                      /* 3 */
	{ EGL_PBUFFER_BIT, FP16 },                                         /* 4 */
	{ EGL_WINDOW_BIT, 0 },                                             /* 5 */
	{ EGL_WINDOW_BIT, HAL_PIXEL_FORMAT_RGBX_8888 },                    /* 6 */
	{ EGL_WINDOW_BIT, HAL_PIXEL_FORMAT_BGRA_8888 },                    /* 7 */
};
#define N_CONFIGS ((EGLint) (sizeof(table) / sizeof(table[0])))
#define CONFIG(i) ((EGLConfig) (intptr_t) ((i) + 1))
#define INDEX(c) ((int) (intptr_t) (c) - 1)
#define GOOD_DISPLAY ((EGLDisplay) (intptr_t) 1)

/* Which configs the driver matches: all, or those listed in the attribute list as
 * EGL_CONFIG_ID entries (the stand-in's way to pick a subset) */
static int matches(const EGLint *attribs, int i)
{
	int any = 0;
	for (const EGLint *a = attribs; a && *a != EGL_NONE; a += 2)
		if (a[0] == EGL_CONFIG_ID) {
			any = 1;
			if (a[1] == i)
				return 1;
		}
	return !any;
}

static EGLint failing_attribute;
static EGLBoolean driver_choose(EGLDisplay dpy, const EGLint *attribs, EGLConfig *configs, EGLint size, EGLint *num)
{
	if (dpy != GOOD_DISPLAY || !num || (configs && size < 0)) {
		hybris_error = dpy != GOOD_DISPLAY ? EGL_BAD_DISPLAY : EGL_BAD_PARAMETER;
		return EGL_FALSE;
	}
	EGLint n = 0;
	for (int i = 0; i < N_CONFIGS; i++)
		if (matches(attribs, i)) {
			if (configs && n < size)
				configs[n] = CONFIG(i);
			n++;
		}
	*num = configs && n > size ? size : n;
	return EGL_TRUE;
}

static EGLBoolean driver_get(EGLDisplay dpy, EGLConfig *configs, EGLint size, EGLint *num)
{
	return driver_choose(dpy, NULL, configs, size, num);
}

EGLBoolean eglGetConfigAttrib(EGLDisplay dpy, EGLConfig config, EGLint attribute, EGLint *value)
{
	int i = INDEX(config);
	(void) dpy;
	if (attribute == failing_attribute)
		return EGL_FALSE;
	if (attribute == EGL_SURFACE_TYPE)
		*value = table[i].type;
	else if (attribute == EGL_NATIVE_VISUAL_ID)
		*value = table[i].format;
	else
		return EGL_FALSE;
	return EGL_TRUE;
}

#define HYBRIS_DLSYSM(name, fptr, sym) \
	do { *(fptr) = !strcmp(sym, "eglGetConfigs") ? (void *) driver_get : (void *) driver_choose; } while (0)

@CODE@

/* Commands: choose|get SIZE [IDS...] - | nullnum | negative | baddisplay | attribfail type|format
 * SIZE -1 asks for the count only (configs NULL) */
int main(int argc, char **argv)
{
	for (int i = 1; i < argc; i++) {
		const char *cmd = argv[i];
		if (!strcmp(cmd, "choose") || !strcmp(cmd, "get")) {
			EGLint size = atoi(argv[++i]);
			EGLint attribs[64], k = 0;
			while (i + 1 < argc && strcmp(argv[i + 1], "-")) {
				attribs[k++] = EGL_CONFIG_ID;
				attribs[k++] = atoi(argv[++i]);
			}
			i++;
			attribs[k] = EGL_NONE;
			EGLConfig configs[64];
			EGLint num = -7;
			EGLBoolean ok = !strcmp(cmd, "choose")
				? eglChooseConfig(GOOD_DISPLAY, attribs, size < 0 ? NULL : configs, size < 0 ? 0 : size, &num)
				: eglGetConfigs(GOOD_DISPLAY, size < 0 ? NULL : configs, size < 0 ? 0 : size, &num);
			printf("%s %d num %d:", cmd, ok, num);
			for (EGLint c = 0; size >= 0 && c < num; c++)
				printf(" %d", INDEX(configs[c]));
			printf("\n");
		} else if (!strcmp(cmd, "nullnum")) {
			EGLConfig configs[4];
			EGLBoolean a = eglChooseConfig(GOOD_DISPLAY, NULL, configs, 4, NULL);
			EGLBoolean b = eglGetConfigs(GOOD_DISPLAY, configs, 4, NULL);
			printf("nullnum %d %d error 0x%x\n", a, b, hybris_error);
		} else if (!strcmp(cmd, "negative")) {
			EGLConfig configs[4];
			EGLint num = -7;
			EGLBoolean a = eglChooseConfig(GOOD_DISPLAY, NULL, configs, -1, &num);
			EGLBoolean b = eglGetConfigs(GOOD_DISPLAY, configs, -1, &num);
			printf("negative %d %d num %d error 0x%x\n", a, b, num, hybris_error);
		} else if (!strcmp(cmd, "baddisplay")) {
			EGLConfig configs[4];
			EGLint num = -7;
			EGLBoolean a = eglChooseConfig((EGLDisplay) 0, NULL, configs, 4, &num);
			EGLBoolean b = eglGetConfigs((EGLDisplay) 0, configs, 4, &num);
			printf("baddisplay %d %d num %d error 0x%x\n", a, b, num, hybris_error);
		} else if (!strcmp(cmd, "attribfail")) {
			const char *which = argv[++i];
			failing_attribute = !strcmp(which, "type") ? EGL_SURFACE_TYPE : EGL_NATIVE_VISUAL_ID;
		} else {
			fprintf(stderr, "unknown command %s\n", cmd);
			return 2;
		}
	}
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
        r = run_prepare("libhybris", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "libhybris" / "hybris"


@pytest.fixture(scope="module")
def egl(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("egl-configs")
    text = (prepared / "egl/egl.c").read_text()
    # From the driver's pointers up to the end of eglChooseConfig
    code = text[text.index("static EGLBoolean (*_eglGetConfigs)"):]
    code = code[:code.index("\n}\n", code.index("EGLBoolean eglChooseConfig(")) + 3]
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [src], flags=["-I", str(prepared / "include")])

    def run(*cmds):
        r = subprocess.run([str(program), *cmds], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def test_pkgbuild_applies_the_patch_last():
    pkgbuild = (HYBRIS / "PKGBUILD").read_text()
    applied = re.findall(r"patch -Np1 -i \.\./(\d{4})-", pkgbuild)
    assert applied == ["0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008"]
    assert PATCH.name in pkgbuild


def test_the_formats_kept_are_those_window_buffers_go_out_in(prepared):
    # The dma-buf path of 0004 converts exactly these gralloc formats; both lists must agree
    common = (prepared / "platforms/wayland/wayland_window_common.cpp").read_text()
    converted = set(re.findall(r"case (HAL_PIXEL_FORMAT_\w+):", block(common, "drm_format_of(", "\n}\n")))
    egl_c = (prepared / "egl/egl.c").read_text()
    kept = set(re.findall(r"case (HAL_PIXEL_FORMAT_\w+):", block(egl_c, "_window_format_shareable(", "\n}\n")))
    assert kept == converted


def test_fp16_and_1010102_window_configs_are_not_offered(egl):
    # As on the phone: 8888, FP16, 1010102, 565, ... in the driver's order
    assert egl("choose", "16", "-") == ["choose 1 num 6: 0 3 4 5 6 7"]
    assert egl("get", "16", "-") == ["get 1 num 6: 0 3 4 5 6 7"]


def test_a_request_for_fp16_only_finds_nothing(egl):
    # GTK asks for a float config; with none it stays with its 8-bit config
    assert egl("choose", "4", "1", "2", "-") == ["choose 1 num 0:"]


def test_the_count_query_counts_the_offered_configs(egl):
    assert egl("choose", "-1", "-") == ["choose 1 num 6:"]
    assert egl("get", "-1", "-") == ["get 1 num 6:"]
    assert egl("choose", "-1", "1", "3", "-") == ["choose 1 num 1:"]


def test_a_short_array_gets_the_first_configs(egl):
    assert egl("choose", "2", "-") == ["choose 1 num 2: 0 3"]
    assert egl("get", "0", "-") == ["get 1 num 0:"]


def test_pbuffer_only_and_formatless_configs_stay(egl):
    assert egl("choose", "8", "4", "5", "-") == ["choose 1 num 2: 4 5"]


def test_a_config_whose_attributes_cannot_be_read_stays(egl):
    # Only what is known to be unshareable is hidden
    assert egl("attribfail", "type", "choose", "4", "1", "2", "-") == ["choose 1 num 2: 1 2"]
    assert egl("attribfail", "format", "choose", "4", "1", "2", "-") == ["choose 1 num 2: 1 2"]


def test_errors_of_the_driver_come_through(egl):
    out = egl("nullnum", "negative", "baddisplay")
    assert out[0] == "nullnum 0 0 error 0x300c"   # EGL_BAD_PARAMETER
    assert out[1] == "negative 0 0 num -7 error 0x300c"
    assert out[2] == "baddisplay 0 0 num -7 error 0x3008"  # EGL_BAD_DISPLAY
