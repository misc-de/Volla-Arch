# camera-hal-bridge's HDR of its own (hdr.c): exposure fusion of a bracket of JPEGs. The scenes
# are made here: a room with a bright window, photographed at three exposures through a tone
# curve like a camera's, with noise, then shifted (a hand that moves), with something that moved
# between the frames, with the camera's EXIF (orientation, GPS) in the reference.
#
# The harness calls hdr_fuse() on JPEG files; every allocation and the libjpeg-turbo calls can be
# made to fail one by one.

import io
import os
from pathlib import Path

import numpy as np
import pytest

from dhw_harness import PKG, build_harness, kv, run

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

SRC = PKG / "camera-hal-bridge" / "hdr.c"

HARNESS = r'''
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <turbojpeg.h>
#include "hdr.h"

/* FAIL=N makes the Nth allocation (counted over malloc and calloc) or libjpeg-turbo call fail */
static long counter, fail_at;
static int fails(void)
{
	return ++counter == fail_at;
}
void *__real_malloc(size_t);
void *__real_calloc(size_t, size_t);
tjhandle __real_tj3Init(int);
int __real_tj3CompressFromYUVPlanes8(tjhandle, const unsigned char *const *, int, const int *, int,
				     unsigned char **, size_t *);
void *__wrap_malloc(size_t n) { return fails() ? NULL : __real_malloc(n); }
void *__wrap_calloc(size_t n, size_t s) { return fails() ? NULL : __real_calloc(n, s); }
tjhandle __wrap_tj3Init(int t) { return fails() ? NULL : __real_tj3Init(t); }
int __wrap_tj3CompressFromYUVPlanes8(tjhandle h, const unsigned char *const *p, int w, const int *s, int ht,
				     unsigned char **b, size_t *n)
{
	return fails() ? -1 : __real_tj3CompressFromYUVPlanes8(h, p, w, s, ht, b, n);
}

#include "hdr.c"

static unsigned char *slurp(const char *path, size_t *size)
{
	FILE *f = fopen(path, "rb");
	if (!f)
		return NULL;
	fseek(f, 0, SEEK_END);
	long n = ftell(f);
	fseek(f, 0, SEEK_SET);
	unsigned char *buf = __real_malloc(n ? n : 1);
	*size = fread(buf, 1, n, f);
	fclose(f);
	return buf;
}

/* hdr OUT REF QUALITY FILE:EXPOSURE ... ; FILE "-" is a missing frame */
int main(int argc, char **argv)
{
	if (argc < 5)
		return 2;
	const char *fail = getenv("FAIL");
	struct hdr_frame frames[8];
	int n = argc - 4;
	for (int i = 0; i < n; i++) {
		char *spec = argv[4 + i], *colon = strrchr(spec, ':');
		*colon = 0;
		frames[i].exposure = atof(colon + 1);
		frames[i].jpeg = strcmp(spec, "-") ? slurp(spec, &frames[i].size) : NULL;
	}
	fail_at = fail ? atol(fail) : 0;
	counter = 0;
	uint8_t *out = NULL;
	size_t size = 0;
	struct hdr_result r;
	int res = hdr_fuse(frames, n, atoi(argv[2]), atoi(argv[3]), &out, &size, argc > 5 ? &r : NULL);
	long used = counter;
	fail_at = 0;
	printf("res=%d\ncalls=%ld\n", res, used);
	if (res == 0) {
		for (int i = 0; i < n && argc > 5; i++)
			printf("shift%d=%d,%d\nghost%d=%.4f\n", i, r.shift_x[i], r.shift_y[i], i, r.ghost[i]);
		FILE *f = fopen(argv[1], "wb");
		fwrite(out, 1, size, f);
		fclose(f);
		free(out);
	}
	return 0;
}
'''

W, H = 640, 480


@pytest.fixture(scope="module")
def hdr(tmp_path_factory):
    d = tmp_path_factory.mktemp("camera-hdr")
    return build_harness(d, "hdr", HARNESS, flags=[f"-I{SRC.parent}", "-lm",
                                                    *(f"-Wl,--wrap={f}" for f in (
                                                        "malloc", "calloc", "tj3Init",
                                                        "tj3CompressFromYUVPlanes8"))],
                         pkgs=("libturbojpeg",), fakes=False)


def scene(seed=1):
    """Linear radiance of a room with a window: dark walls with texture, a bright sky with a tree,
    a red and a blue thing; spans about 1:200"""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    # texture without a period, so that no shift looks like another
    blobs = Image.fromarray(rng.random((H // 16, W // 16)).astype(np.float32), mode="F")
    texture = np.asarray(blobs.resize((W, H), Image.BICUBIC), dtype=np.float32) - 0.5
    room = 0.02 + 0.02 * texture + 0.004 * rng.standard_normal((H, W))
    rgb = np.stack([room, room * 0.9, room * 0.8], axis=2)
    win = (x > 360) & (x < 600) & (y > 60) & (y < 300)
    sky = 1.3 + 0.4 * np.sin(x / 13) * np.cos(y / 9)
    tree = win & ((x - 480) ** 2 / 900 + (y - 200) ** 2 / 2500 < 1)
    for c, k in enumerate((0.9, 1.0, 1.15)):
        rgb[..., c] = np.where(win, sky * k, rgb[..., c])
        rgb[..., c] = np.where(tree, (0.25, 0.5, 0.15)[c] + 0.1 * np.sin(x / 3) * np.sin(y / 3), rgb[..., c])
    red = (x > 60) & (x < 160) & (y > 300) & (y < 420)
    rgb[red] = (0.12, 0.01, 0.01)
    blue = (x > 200) & (x < 300) & (y > 320) & (y < 440)
    rgb[blue] = (0.01, 0.02, 0.14)
    return np.clip(rgb, 1e-4, None)


def shoot(radiance, gain, path, shift=(0, 0), seed=0, exif=None, subsampling=2, mode="RGB"):
    """A camera's JPEG: exposure gain, noise, a filmic tone curve, 8 bits; shift moves the scene
    by (dx, dy) pixels in the picture"""
    rng = np.random.default_rng(seed)
    v = radiance * gain
    v = v + rng.normal(0, 0.002, v.shape) * np.sqrt(np.maximum(v, 0) + 0.01)
    v = np.clip(v, 0, None)
    v = v / (v + 0.18)  # tone curve: saturates
    img = np.clip(v * 1.12 * 255, 0, 255).astype(np.uint8)
    if shift != (0, 0):
        img = np.roll(img, shift=(shift[1], shift[0]), axis=(0, 1))
    im = Image.fromarray(img)
    if mode != "RGB":
        im = im.convert(mode)
    kw = {"quality": 95, "subsampling": subsampling}
    if exif is not None:
        kw["exif"] = exif
    im.save(path, **kw)
    return path


def stats(path):
    y = np.asarray(Image.open(path).convert("L"), dtype=np.float32)
    return {"clip": float((y >= 250).mean() * 100), "crush": float((y <= 5).mean() * 100),
            "mean": float(y.mean())}


def camera_exif():
    e = Image.Exif()
    e[0x0112] = 1  # orientation
    e[0x010F] = "PliniusTestCam"
    gps = e.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (48.0, 8.0, 13.56)
    gps[3] = "E"
    gps[4] = (11.0, 34.0, 31.44)
    return e


def bracket(tmp_path, shifts=((0, 0), (0, 0), (0, 0)), exif=True, **kw):
    rad = scene()
    gains = (0.25, 1.0, 4.0)
    files = []
    for i, (g, s) in enumerate(zip(gains, shifts)):
        files.append(shoot(rad, g, tmp_path / f"f{i}.jpg", shift=s, seed=i + 1,
                           exif=camera_exif() if exif and i == 1 else None, **kw))
    return [f"{f}:{g}" for f, g in zip(files, gains)]


def fuse(hdr, tmp_path, frames, ref=1, quality=92, env=None):
    out = tmp_path / "out.jpg"
    r = run(hdr, out, ref, quality, *frames, env=env, timeout=60)
    return kv(r.stdout), out


def test_fusion_keeps_the_window_and_the_room(hdr, tmp_path):
    frames = bracket(tmp_path)
    v, out = fuse(hdr, tmp_path, frames)
    assert v["res"] == "0"
    mid, dark, bright, fused = (stats(tmp_path / "f1.jpg"), stats(tmp_path / "f0.jpg"),
                                stats(tmp_path / "f2.jpg"), stats(out))
    assert mid["clip"] > 5 and dark["crush"] > 3, (mid, dark)
    # the sky of the dark frame and the room of the bright one
    assert fused["clip"] < mid["clip"] / 4, (fused, mid)
    assert fused["crush"] < dark["crush"] / 4, (fused, dark)
    im = Image.open(out)
    assert im.size == (W, H)
    # detail in the window survives: the tree stands out of the sky
    y = np.asarray(im.convert("L"), dtype=np.float32)
    assert y[200, 480] < y[100, 400] - 10
    # colour stays: red stays red, blue stays blue
    rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
    r = rgb[330:400, 80:140].mean(axis=(0, 1))
    b = rgb[340:420, 220:280].mean(axis=(0, 1))
    assert r[0] > r[1] + 20 and b[2] > b[0] + 10, (r, b)
    assert v["shift0"] == "0,0" and v["shift2"] == "0,0"


def test_the_exif_of_the_reference_goes_with_the_photo(hdr, tmp_path):
    v, out = fuse(hdr, tmp_path, bracket(tmp_path))
    assert v["res"] == "0"
    data = out.read_bytes()
    assert data[:2] == b"\xff\xd8" and data[2:4] == b"\xff\xe1", "EXIF right after SOI"
    assert b"JFIF" not in data[:64], "the encoder's own header is gone"
    e = Image.open(out).getexif()
    assert e[0x010F] == "PliniusTestCam"
    gps = e.get_ifd(0x8825)
    assert gps[1] == "N" and float(gps[2][0]) == 48.0 and gps[3] == "E"


def test_a_reference_without_exif(hdr, tmp_path):
    v, out = fuse(hdr, tmp_path, bracket(tmp_path, exif=False))
    assert v["res"] == "0"
    assert Image.open(out).size == (W, H)
    assert not Image.open(out).getexif()


@pytest.mark.parametrize("shifts", [((6, -4), (0, 0), (-10, 8)), ((0, 0), (0, 0), (40, 22))])
def test_a_moving_hand_is_aligned(hdr, tmp_path, shifts):
    v, out = fuse(hdr, tmp_path, bracket(tmp_path, shifts=shifts))
    assert v["res"] == "0"
    for i in (0, 2):
        dx, dy = map(int, v[f"shift{i}"].split(","))
        # frame content at reference (x, y) is at (x + dx, y + dy) in the frame
        assert abs(dx - shifts[i][0]) <= 2 and abs(dy - shifts[i][1]) <= 2, (i, v[f"shift{i}"])
    # sharp edges stay sharp: the window frame is one edge, not two
    y = np.asarray(Image.open(out).convert("L"), dtype=np.float32)
    edge = np.abs(np.diff(y[150, 340:380]))
    assert edge.max() > 40


def test_something_that_moved_shows_once(hdr, tmp_path):
    rad = scene()
    files = []
    for i, g in enumerate((0.25, 1.0, 4.0)):
        r = rad.copy()
        if i == 2:
            # a person walked into the room for the bright frame
            r[150:350, 40:120] = (0.3, 0.2, 0.15)
        files.append(f"{shoot(r, g, tmp_path / f'm{i}.jpg', seed=i + 1)}:{g}")
    v, out = fuse(hdr, tmp_path, files)
    assert v["res"] == "0"
    assert float(v["ghost2"]) > 0.02 and float(v["ghost0"]) < 0.02, v
    y = np.asarray(Image.open(out).convert("L"), dtype=np.float32)
    ref = np.asarray(Image.open(tmp_path / "m1.jpg").convert("L"), dtype=np.float32)
    bright = np.asarray(Image.open(tmp_path / "m2.jpg").convert("L"), dtype=np.float32)
    inside = (slice(200, 300), slice(60, 100))
    # the fused area is the room as the reference saw it, not the person of the bright frame
    assert abs(y[inside].mean() - ref[inside].mean()) < abs(y[inside].mean() - bright[inside].mean())


@pytest.mark.parametrize("subsampling,mode", [(0, "RGB"), (2, "L")])
def test_other_jpeg_layouts(hdr, tmp_path, subsampling, mode):
    v, out = fuse(hdr, tmp_path, bracket(tmp_path, subsampling=subsampling, mode=mode))
    assert v["res"] == "0"
    im = Image.open(out)
    assert im.size == (W, H) and im.mode == ("L" if mode == "L" else "RGB")
    assert stats(out)["clip"] < stats(tmp_path / "f1.jpg")["clip"] / 4


def test_two_frames_and_another_reference(hdr, tmp_path):
    frames = bracket(tmp_path)
    v, out = fuse(hdr, tmp_path, frames[1:], ref=0)
    assert v["res"] == "0"
    assert stats(out)["crush"] < stats(tmp_path / "f1.jpg")["crush"] + 0.1
    v, out = fuse(hdr, tmp_path, frames, ref=0)
    assert v["res"] == "0"


def test_frames_it_refuses(hdr, tmp_path):
    frames = bracket(tmp_path)
    EINVAL = str(-22)
    assert fuse(hdr, tmp_path, frames[:1], ref=0)[0]["res"] == EINVAL  # one frame is no HDR
    assert fuse(hdr, tmp_path, frames * 2, ref=0)[0]["res"] == EINVAL  # six are too many
    assert fuse(hdr, tmp_path, frames, ref=3)[0]["res"] == EINVAL
    assert fuse(hdr, tmp_path, frames, ref=-1)[0]["res"] == EINVAL
    assert fuse(hdr, tmp_path, [frames[0], "-:1", frames[2]])[0]["res"] == EINVAL
    assert fuse(hdr, tmp_path, [frames[0], frames[1].rsplit(":", 1)[0] + ":0", frames[2]])[0]["res"] == EINVAL
    junk = tmp_path / "junk.jpg"
    junk.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64)
    assert fuse(hdr, tmp_path, [frames[0], f"{junk}:1", frames[2]])[0]["res"] == EINVAL
    small = shoot(scene()[:240, :320], 1.0, tmp_path / "small.jpg")
    assert fuse(hdr, tmp_path, [frames[0], f"{small}:1", frames[2]])[0]["res"] == EINVAL
    tiny = tmp_path / "tiny.jpg"
    Image.new("RGB", (8, 8)).save(tiny)
    assert fuse(hdr, tmp_path, [f"{tiny}:0.25", f"{tiny}:1"])[0]["res"] == EINVAL
    s422 = shoot(scene(), 1.0, tmp_path / "s422.jpg", subsampling=1)
    assert fuse(hdr, tmp_path, [frames[0], f"{s422}:1", frames[2]])[0]["res"] == EINVAL
    other = shoot(scene(), 1.0, tmp_path / "s444.jpg", subsampling=0)
    assert fuse(hdr, tmp_path, [frames[0], f"{other}:1", frames[2]])[0]["res"] == EINVAL
    # a truncated JPEG: the header reads, the data does not
    cut = tmp_path / "cut.jpg"
    cut.write_bytes(Path(frames[1].rsplit(":", 1)[0]).read_bytes()[:2000])
    assert fuse(hdr, tmp_path, [frames[0], f"{cut}:1", frames[2]])[0]["res"] == EINVAL


def test_small_pictures_and_a_flat_one(hdr, tmp_path):
    # the coarsest level of everything: 16×16 is the smallest it takes
    for size in ((16, 16), (17, 33)):
        files = []
        for i, g in enumerate((60, 128, 220)):
            p = tmp_path / f"s{i}.jpg"
            Image.new("RGB", size, (g, g, g)).save(p, quality=95)
            files.append(f"{p}:{1 << i}")
        v, out = fuse(hdr, tmp_path, files)
        assert v["res"] == "0" and Image.open(out).size == size


def test_every_failure_on_the_way_is_reported_and_frees_what_it_got(hdr, tmp_path):
    frames = bracket(tmp_path, shifts=((2, 0), (0, 0), (0, 2)))
    v, _ = fuse(hdr, tmp_path, frames)
    calls = int(v["calls"])
    assert calls > 50
    seen = set()
    for n in range(1, calls + 1):
        r, _ = fuse(hdr, tmp_path, frames, env={**os.environ, "FAIL": str(n)})
        seen.add(r["res"])
        assert r["res"] in (str(-12), str(-5), str(-22)), (n, r)
    assert {str(-12), str(-5)} <= seen
