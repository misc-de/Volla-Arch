# libhybris 0007: the window of a surface that eglTerminate ends is released, so a surface address
# the driver hands out again is free in libhybris' surface-to-window map.
#
# Before the patch, eglCreateWindowSurface aborted in egl_helper_push_mapping() (assertion
# `!egl_helper_has_mapping(surface)`) when a program ended its display without eglDestroySurface
# and the driver reused the freed surface's address. On the phone a native program hit that on the
# third round, and SDL3 programs that fall back from one renderer to another (Simutrans) aborted.
#
# eglCreateWindowSurface, eglDestroySurface and eglTerminate of the prepared tree (from the source
# cache) are compiled for the host with the patched helper.cpp, against a stand-in for Android's
# EGL that behaves as measured on the phone: it counts eglInitialize calls (only the last
# eglTerminate ends the display, eglQueryString then returns NULL with EGL_NOT_INITIALIZED) and
# gives a new surface the lowest free address. A small command language drives it; each window
# the window system releases is printed.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HYBRIS = PKG / "libhybris"
PATCH = next(HYBRIS.glob("0007-egl-release-the-windows-of-surfaces-*.patch"))

HARNESS = r"""
#include <EGL/egl.h>
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "helper.h"

/* Stand-ins for libhybris' tracing, logging and symbol lookup */
#define HYBRIS_DLSYSM(name, fptr, sym) do { } while (0)
#define HYBRIS_TRACE_BEGIN(...) do { } while (0)
#define HYBRIS_TRACE_END(...) do { } while (0)
#define HYBRIS_WARN(fmt, ...) fprintf(stderr, "WARN " fmt "\n", __VA_ARGS__)
#define ANDROID_NATIVE_WINDOW_MAGIC 0x5f776e64

struct ANativeWindow { struct { int magic; } common; int id; int released; };
struct _EGLDisplay { int unused; };
static struct _EGLDisplay the_display;
static struct _EGLDisplay *hybris_egl_display_get_mapping(EGLDisplay dpy) { (void) dpy; return &the_display; }

/* Window system: numbers the windows, prints each release */
static int windows;
static int ws_terminated;
static void ws_Terminate(struct _EGLDisplay *dpy) { (void) dpy; ws_terminated++; }
static EGLNativeWindowType ws_CreateWindow(EGLNativeWindowType win, struct _EGLDisplay *dpy)
{
	(void) win; (void) dpy;
	struct ANativeWindow *w = calloc(1, sizeof *w);
	w->common.magic = ANDROID_NATIVE_WINDOW_MAGIC;
	w->id = ++windows;
	return (EGLNativeWindowType) w;
}
static void ws_DestroyWindow(EGLNativeWindowType win)
{
	struct ANativeWindow *w = (struct ANativeWindow *) win;
	printf("released %d%s\n", w->id, w->released++ ? " again" : "");
}

/* Android's EGL as measured: counted initialization, lowest free surface address */
#define DISPLAYS 3
#define SLOTS 8
static int init_count[DISPLAYS];
static char surfaces[SLOTS];
static int slot_display[SLOTS];
static EGLint driver_error = EGL_SUCCESS;

static int display_index(EGLDisplay dpy)
{
	intptr_t i = (intptr_t) dpy;
	return i >= 1 && i < DISPLAYS ? (int) i : -1;
}

static EGLSurface driver_create(EGLDisplay dpy, EGLConfig config, EGLNativeWindowType win, const EGLint *attribs)
{
	(void) config; (void) win; (void) attribs;
	int d = display_index(dpy);
	if (d < 0 || !init_count[d]) {
		driver_error = EGL_NOT_INITIALIZED;
		return EGL_NO_SURFACE;
	}
	for (int i = 0; i < SLOTS; i++)
		if (!slot_display[i]) {
			slot_display[i] = d;
			return &surfaces[i];
		}
	driver_error = EGL_BAD_ALLOC;
	return EGL_NO_SURFACE;
}

static EGLBoolean driver_destroy(EGLDisplay dpy, EGLSurface surface)
{
	(void) dpy;
	slot_display[(char *) surface - surfaces] = 0;
	return EGL_TRUE;
}

static EGLBoolean driver_terminate(EGLDisplay dpy)
{
	int d = display_index(dpy);
	if (d < 0) {
		driver_error = EGL_BAD_DISPLAY;
		return EGL_FALSE;
	}
	if (init_count[d] && --init_count[d] == 0)
		for (int i = 0; i < SLOTS; i++)
			if (slot_display[i] == d)
				slot_display[i] = 0;
	return EGL_TRUE;
}

static const char *driver_query_string(EGLDisplay dpy, EGLint name)
{
	(void) name;
	int d = display_index(dpy);
	if (d < 0 || !init_count[d]) {
		driver_error = d < 0 ? EGL_BAD_DISPLAY : EGL_NOT_INITIALIZED;
		return NULL;
	}
	return "Android";
}

static EGLint driver_get_error(void)
{
	EGLint e = driver_error;
	driver_error = EGL_SUCCESS;
	return e;
}

static EGLSurface (*_eglCreateWindowSurface)(EGLDisplay, EGLConfig, EGLNativeWindowType, const EGLint *) = driver_create;
static EGLBoolean (*_eglDestroySurface)(EGLDisplay, EGLSurface) = driver_destroy;
static EGLBoolean (*_eglTerminate)(EGLDisplay) = driver_terminate;
static const char *(*_eglQueryString)(EGLDisplay, EGLint) = driver_query_string;
static EGLint (*_eglGetError)(void) = driver_get_error;

@CODE@

/* Commands: init D | create D | destroy D N | terminate D | mapped N | error | vanish N
 * (D: display 1 or 2, 9 is no display; N: the N-th surface created, from 0) */
int main(int argc, char **argv)
{
	EGLSurface created[64];
	int n = 0;
	for (int i = 1; i < argc; i++) {
		const char *cmd = argv[i];
		if (!strcmp(cmd, "init")) {
			init_count[atoi(argv[++i])]++;
		} else if (!strcmp(cmd, "create")) {
			EGLDisplay dpy = (EGLDisplay) (intptr_t) atoi(argv[++i]);
			EGLSurface s = eglCreateWindowSurface(dpy, NULL, (EGLNativeWindowType) 0, NULL);
			created[n] = s;
			if (s == EGL_NO_SURFACE)
				printf("surface %d none\n", n);
			else
				printf("surface %d slot %d window %d\n", n, (int) ((char *) s - surfaces),
				       ((struct ANativeWindow *) egl_helper_get_mapping(s))->id);
			n++;
		} else if (!strcmp(cmd, "destroy")) {
			EGLDisplay dpy = (EGLDisplay) (intptr_t) atoi(argv[++i]);
			eglDestroySurface(dpy, created[atoi(argv[++i])]);
		} else if (!strcmp(cmd, "terminate")) {
			EGLDisplay dpy = (EGLDisplay) (intptr_t) atoi(argv[++i]);
			printf("terminate %d\n", eglTerminate(dpy));
		} else if (!strcmp(cmd, "mapped")) {
			int k = atoi(argv[++i]);
			printf("mapped %d %d\n", k, egl_helper_has_mapping(created[k]));
		} else if (!strcmp(cmd, "error")) {
			printf("error 0x%x\n", driver_get_error());
		} else if (!strcmp(cmd, "vanish")) {
			/* The driver frees a surface on a path that bypasses libhybris */
			slot_display[(char *) created[atoi(argv[++i])] - surfaces] = 0;
		} else {
			fprintf(stderr, "unknown command %s\n", cmd);
			return 2;
		}
	}
	printf("ws_terminate %d\n", ws_terminated);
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
    d = tmp_path_factory.mktemp("egl-surfaces")
    text = (prepared / "egl/egl.c").read_text()
    code = "\n".join((
        block(text, "EGLSurface eglCreateWindowSurface(EGLDisplay dpy,", "\n}\n"),
        block(text, "EGLBoolean eglDestroySurface(EGLDisplay dpy,", "\n}\n"),
        block(text, "EGLBoolean eglTerminate(EGLDisplay dpy)", "\n}\n"),
    ))
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    inc = ["-I", str(prepared / "include"), "-I", str(prepared / "egl")]
    helper = compile_c(d / "helper.o", [prepared / "egl/helper.cpp"], flags=["-c", *inc], cc="g++")
    program = compile_c(d / "harness", [src, helper], flags=[*inc, "-lstdc++"])

    def run(*cmds):
        r = subprocess.run([str(program), *cmds], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines(), r.stderr
    return run


def released(lines):
    return [line for line in lines if line.startswith("released")]


def test_pkgbuild_applies_the_patch_after_the_shader_cache():
    pkgbuild = (HYBRIS / "PKGBUILD").read_text()
    applied = re.findall(r"patch -Np1 -i \.\./(\d{4})-", pkgbuild)
    assert applied[:7] == ["0001", "0002", "0003", "0004", "0005", "0006", "0007"]
    assert PATCH.name in pkgbuild


def test_terminate_without_destroy_then_the_same_address_again(egl):
    # As on the phone: three rounds of initialize, create, terminate; the driver reuses the address
    rounds = []
    for _ in range(3):
        rounds += ["init", "1", "create", "1", "terminate", "1"]
    out, err = egl(*rounds)
    assert [line for line in out if line.startswith("surface")] == [
        "surface 0 slot 0 window 1", "surface 1 slot 0 window 2", "surface 2 slot 0 window 3"]
    assert released(out) == ["released 1", "released 2", "released 3"]
    assert "WARN" not in err


def test_a_counted_terminate_keeps_the_windows_until_the_last(egl):
    out, _ = egl("init", "1", "init", "1", "create", "1",
                 "terminate", "1", "mapped", "0", "terminate", "1", "mapped", "0")
    assert out[1:5] == ["terminate 1", "mapped 0 1", "released 1", "terminate 1"]
    assert out[5] == "mapped 0 0"


def test_destroyed_surfaces_are_released_once(egl):
    out, _ = egl("init", "1", "create", "1", "create", "1", "destroy", "1", "0", "terminate", "1")
    assert released(out) == ["released 1", "released 2"]


def test_terminate_leaves_the_windows_of_another_display(egl):
    out, _ = egl("init", "1", "init", "2", "create", "1", "create", "2",
                 "terminate", "1", "mapped", "0", "mapped", "1", "terminate", "2")
    assert out[2:6] == ["released 1", "terminate 1", "mapped 0 0", "mapped 1 1"]
    assert released(out) == ["released 1", "released 2"]


def test_the_probe_leaves_no_error_behind(egl):
    # eglQueryString on the ended display records EGL_NOT_INITIALIZED; the caller must not see it
    out, _ = egl("init", "1", "create", "1", "terminate", "1", "error")
    assert "error 0x3000" in out


def test_a_failed_terminate_releases_nothing(egl):
    out, _ = egl("init", "1", "create", "1", "terminate", "9", "mapped", "0", "error")
    assert "terminate 0" in out and "mapped 0 1" in out
    # The driver's EGL_BAD_DISPLAY stays for the caller
    assert "error 0x3008" in out
    assert released(out) == []


def test_terminate_still_ends_the_window_system_display(egl):
    out, _ = egl("init", "1", "terminate", "1", "terminate", "9")
    assert out[-1] == "ws_terminate 2"


def test_a_surface_freed_elsewhere_is_forgotten_without_aborting(egl):
    out, err = egl("init", "1", "create", "1", "vanish", "0", "create", "1", "destroy", "1", "1")
    assert out[:2] == ["surface 0 slot 0 window 1", "surface 1 slot 0 window 2"]
    # The old window is not released (its display may be gone), the new one is
    assert released(out) == ["released 2"]
    assert "freed without eglDestroySurface or eglTerminate" in err


def test_a_failed_create_releases_its_window(egl):
    out, _ = egl("create", "1")
    assert out[:2] == ["released 1", "surface 0 none"]
