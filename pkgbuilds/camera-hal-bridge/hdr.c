// SPDX-License-Identifier: MIT
// An HDR photo of our own from a bracket of JPEGs: exposure fusion after Mertens, Kautz and Van
// Reeth ("Exposure Fusion", 2007). Each frame gets a weight per pixel for local contrast,
// colourfulness and how well exposed it is; the frames are blended with these weights over a
// Laplacian pyramid, so that seams between frames vanish into the coarse levels.
//
// The camera's own HDR does nothing on the Volla Phone Plinius (measured 2026-12-10, see
// docs/HARDWARE.md), but the HAL takes three stills with fixed exposure time and ISO in 0.4 s.
//
// Working in the JPEG's own YCbCr planes keeps colour conversion and memory down: luma at full
// size, the weights at half size, which is also the size of the chroma planes of a 4:2:0 JPEG.
// For a 16 megapixel bracket of three it needs about 250 MB while it runs.
//
// Handheld frames are aligned by a translation from median threshold bitmaps (Ward, 2003), which
// do not care about the different exposures. Something that moved between the frames would show
// twice; where a frame disagrees with the reference by more than the exposure explains (the
// relation between the two is measured from the frames themselves), only the reference counts.
#include "hdr.h"

#include <errno.h>
#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <turbojpeg.h>

#define MAX_LEVELS 8
#define MTB_MIN_SIZE 16	  /* the coarsest level of the alignment */
#define MTB_COARSE_RANGE 4 /* search radius there; one pixel on the finer levels */
#define MTB_NOISE 4	  /* pixels this close to the median take no part in the alignment */
#define VALID_LOW 8	  /* below or above, a pixel says nothing about the scene */
#define VALID_HIGH 247
#define GHOST_TOLERANCE 24 /* code values a frame may miss the reference by before it counts as moved */
#define GHOST_SOFTNESS 8.0

struct planes {
	int width, height;    /* of the picture; planes may be padded beyond */
	int n;		      /* 1 (grey) or 3 */
	int w[3], h[3];	      /* size of each plane */
	uint8_t *p[3];
};

struct frame {
	struct planes yuv;
	uint8_t *grid_y;      /* luma at grid size (half), aligned to the reference */
	uint8_t *grid_cb, *grid_cr; /* chroma at grid size, aligned */
	float *weight;	      /* at grid size */
	int dx, dy;	      /* shift in luma pixels: frame (x + dx, y + dy) is reference (x, y) */
};

/* --- small helpers -------------------------------------------------------------------------- */

static inline int clampi(int v, int lo, int hi)
{
	return v < lo ? lo : v > hi ? hi : v;
}

static void planes_free(struct planes *p)
{
	for (int i = 0; i < 3; i++)
		free(p->p[i]);
	memset(p, 0, sizeof(*p));
}

/* Decodes a JPEG into its own planes. -EINVAL for anything but grey, 4:2:0 or 4:4:4. */
static int decode(tjhandle tj, const uint8_t *jpeg, size_t size, struct planes *out, int *subsamp)
{
	memset(out, 0, sizeof(*out));
	if (tj3DecompressHeader(tj, jpeg, size) != 0)
		return -EINVAL;
	int w = tj3Get(tj, TJPARAM_JPEGWIDTH), h = tj3Get(tj, TJPARAM_JPEGHEIGHT);
	*subsamp = tj3Get(tj, TJPARAM_SUBSAMP);
	if (w < 16 || h < 16 || (*subsamp != TJSAMP_420 && *subsamp != TJSAMP_444 && *subsamp != TJSAMP_GRAY))
		return -EINVAL;
	out->width = w;
	out->height = h;
	out->n = *subsamp == TJSAMP_GRAY ? 1 : 3;
	int strides[3];
	for (int i = 0; i < out->n; i++) {
		out->w[i] = strides[i] = tj3YUVPlaneWidth(i, w, *subsamp);
		out->h[i] = tj3YUVPlaneHeight(i, h, *subsamp);
		out->p[i] = malloc((size_t)out->w[i] * out->h[i]);
		if (!out->p[i]) {
			planes_free(out);
			return -ENOMEM;
		}
	}
	if (tj3DecompressToYUVPlanes8(tj, jpeg, size, out->p, strides) != 0) {
		planes_free(out);
		return -EINVAL;
	}
	return 0;
}

/* Halves a plane by averaging 2×2 blocks (edges repeated), reading it shifted by (dx, dy) */
static void halve_u8(const uint8_t *src, int w, int h, int dx, int dy, uint8_t *dst, int gw, int gh)
{
	for (int y = 0; y < gh; y++) {
		const uint8_t *r0 = src + (size_t)clampi(2 * y + dy, 0, h - 1) * w;
		const uint8_t *r1 = src + (size_t)clampi(2 * y + 1 + dy, 0, h - 1) * w;
		for (int x = 0; x < gw; x++) {
			int x0 = clampi(2 * x + dx, 0, w - 1), x1 = clampi(2 * x + 1 + dx, 0, w - 1);
			dst[(size_t)y * gw + x] = (uint8_t)((r0[x0] + r0[x1] + r1[x0] + r1[x1] + 2) >> 2);
		}
	}
}

/* A plane read shifted by (dx, dy), edges repeated, into dst of the same size */
static void shift_u8(const uint8_t *src, int w, int h, int dx, int dy, uint8_t *dst)
{
	for (int y = 0; y < h; y++) {
		const uint8_t *row = src + (size_t)clampi(y + dy, 0, h - 1) * w;
		for (int x = 0; x < w; x++)
			dst[(size_t)y * w + x] = row[clampi(x + dx, 0, w - 1)];
	}
}

/* --- alignment ------------------------------------------------------------------------------ */

struct bitmap_level {
	int w, h;
	uint8_t *threshold, *exclusion; /* above the median; far enough from it to count */
};

static int median_u8(const uint8_t *p, size_t n)
{
	size_t hist[256] = {0};
	for (size_t i = 0; i < n; i++)
		hist[p[i]]++;
	size_t sum = 0;
	for (int v = 0; v < 256; v++)
		if ((sum += hist[v]) * 2 >= n)
			return v;
	return 255;
}

/* Median threshold bitmaps of a luma plane and its halvings, finest first. 0 levels on failure. */
static int bitmaps(const uint8_t *y, int w, int h, struct bitmap_level *levels)
{
	int n = 0;
	uint8_t *cur = (uint8_t *)y;
	int cw = w, ch = h;
	for (;;) {
		struct bitmap_level *l = &levels[n];
		size_t size = (size_t)cw * ch;
		l->w = cw;
		l->h = ch;
		l->threshold = malloc(size);
		l->exclusion = malloc(size);
		if (!l->threshold || !l->exclusion) {
			free(l->threshold);
			free(l->exclusion);
			n = -n - 1;
			break;
		}
		int median = median_u8(cur, size);
		for (size_t i = 0; i < size; i++) {
			l->threshold[i] = cur[i] > median;
			l->exclusion[i] = abs(cur[i] - median) > MTB_NOISE;
		}
		n++;
		int nw = (cw + 1) / 2, nh = (ch + 1) / 2;
		if (n == MAX_LEVELS || nw < MTB_MIN_SIZE || nh < MTB_MIN_SIZE)
			break;
		uint8_t *next = malloc((size_t)nw * nh);
		if (!next) {
			n = -n - 1;
			break;
		}
		halve_u8(cur, cw, ch, 0, 0, next, nw, nh);
		if (cur != y)
			free(cur);
		cur = next;
		cw = nw;
		ch = nh;
	}
	if (cur != y)
		free(cur);
	if (n < 0) {
		for (int i = 0; i < -n - 1; i++) {
			free(levels[i].threshold);
			free(levels[i].exclusion);
		}
		return 0;
	}
	return n;
}

static void bitmaps_free(struct bitmap_level *levels, int n)
{
	for (int i = 0; i < n; i++) {
		free(levels[i].threshold);
		free(levels[i].exclusion);
	}
}

/* Pixels where the two bitmaps disagree, b read shifted by (sx, sy), per pixel compared */
static double mtb_error(const struct bitmap_level *a, const struct bitmap_level *b, int sx, int sy)
{
	size_t wrong = 0, counted = 0;
	for (int y = 0; y < a->h; y++) {
		int by = y + sy;
		if (by < 0 || by >= b->h)
			continue;
		for (int x = 0; x < a->w; x++) {
			int bx = x + sx;
			if (bx < 0 || bx >= b->w)
				continue;
			size_t ia = (size_t)y * a->w + x, ib = (size_t)by * b->w + bx;
			if (a->exclusion[ia] && b->exclusion[ib]) {
				counted++;
				wrong += a->threshold[ia] != b->threshold[ib];
			}
		}
	}
	return counted ? (double)wrong / counted : 1.0;
}

/* The shift of frame against ref, in pixels of the given level 0, coarse to fine: up to
 * (MTB_COARSE_RANGE + 1) × 2^(n - 1) - 1, for 16 megapixels about ±320 grid pixels */
static void align(const struct bitmap_level *ref, const struct bitmap_level *frame, int n, int *dx, int *dy)
{
	int sx = 0, sy = 0;
	for (int l = n - 1; l >= 0; l--) {
		sx *= 2;
		sy *= 2;
		double best = 2;
		int bx = sx, by = sy;
		/* wider at the coarsest level, where it costs little: the range doubles with each level */
		int r = l == n - 1 ? MTB_COARSE_RANGE : 1;
		for (int oy = -r; oy <= r; oy++)
			for (int ox = -r; ox <= r; ox++) {
				double e = mtb_error(&ref[l], &frame[l], sx + ox, sy + oy);
				/* ties go to the smaller move */
				if (e < best - 1e-9 || (fabs(e - best) <= 1e-9 && abs(sx + ox) + abs(sy + oy) < abs(bx) + abs(by))) {
					best = e;
					bx = sx + ox;
					by = sy + oy;
				}
			}
		sx = bx;
		sy = by;
	}
	*dx = sx;
	*dy = sy;
}

/* --- weights -------------------------------------------------------------------------------- */

/* What frame's luma means in the reference's luma: the mean reference value for each frame value
 * over the pixels both see well, gaps filled in between, kept rising */
static void comparametric(const uint8_t *frame, const uint8_t *ref, size_t n, float map[256])
{
	double sum[256] = {0};
	size_t count[256] = {0};
	for (size_t i = 0; i < n; i++)
		if (ref[i] >= VALID_LOW && ref[i] <= VALID_HIGH) {
			sum[frame[i]] += ref[i];
			count[frame[i]]++;
		}
	int last = -1;
	for (int v = 0; v < 256; v++) {
		if (!count[v])
			continue;
		map[v] = (float)(sum[v] / count[v]);
		if (last < 0)
			for (int u = 0; u < v; u++)
				map[u] = map[v];
		else
			for (int u = last + 1; u < v; u++)
				map[u] = map[last] + (map[v] - map[last]) * (u - last) / (v - last);
		last = v;
	}
	if (last < 0)
		for (int v = 0; v < 256; v++)
			map[v] = (float)v;
	else
		for (int u = last + 1; u < 256; u++)
			map[u] = map[last];
	for (int v = 1; v < 256; v++)
		if (map[v] < map[v - 1])
			map[v] = map[v - 1];
}

/* Mertens' weight at grid size: contrast (Laplacian of luma), colourfulness (distance of the
 * chroma from grey) and well-exposedness (luma near the middle), each with a floor so that a flat
 * grey area still prefers the frame that exposes it well. map: this frame in the reference's
 * values, or NULL for the reference itself. Returns the share of pixels taken as moved. */
static double weights(struct frame *f, const uint8_t *ref_y, const float *map, int gw, int gh)
{
	static const double sigma2 = 2 * 0.2 * 0.2;
	size_t moved = 0;
	for (int y = 0; y < gh; y++)
		for (int x = 0; x < gw; x++) {
			size_t i = (size_t)y * gw + x;
			int v = f->grid_y[i];
			int up = f->grid_y[(size_t)clampi(y - 1, 0, gh - 1) * gw + x];
			int down = f->grid_y[(size_t)clampi(y + 1, 0, gh - 1) * gw + x];
			int left = f->grid_y[(size_t)y * gw + clampi(x - 1, 0, gw - 1)];
			int right = f->grid_y[(size_t)y * gw + clampi(x + 1, 0, gw - 1)];
			double contrast = abs(4 * v - up - down - left - right) / 255.0;
			double colour = 0;
			if (f->grid_cb) {
				double cb = f->grid_cb[i] - 128.0, cr = f->grid_cr[i] - 128.0;
				colour = sqrt(cb * cb + cr * cr) / 128.0;
			}
			double t = v / 255.0 - 0.5;
			double w = (contrast + 0.02) * (colour + 0.2) * exp(-t * t / sigma2);
			if (map) {
				int r = ref_y[i];
				if (r >= VALID_LOW && r <= VALID_HIGH && v >= VALID_LOW && v <= VALID_HIGH) {
					double miss = fabs(map[v] - r) - GHOST_TOLERANCE;
					if (miss > 0) {
						double m = exp(-(miss / GHOST_SOFTNESS) * (miss / GHOST_SOFTNESS));
						w *= m;
						moved += m < 0.5;
					}
				}
			}
			f->weight[i] = (float)(w + 1e-9);
		}
	return (double)moved / ((size_t)gw * gh);
}

/* --- pyramids ------------------------------------------------------------------------------- */

static inline int half(int v)
{
	return (v + 1) / 2;
}

/* Blur with the binomial 1 4 6 4 1 and keep every second pixel: w×h → half(w)×half(h). tmp holds
 * half(w)×h floats. */
static void down(const float *src, int w, int h, float *dst, float *tmp)
{
	int w2 = half(w), h2 = half(h);
	for (int y = 0; y < h; y++) {
		const float *r = src + (size_t)y * w;
		for (int x = 0; x < w2; x++) {
			int c = 2 * x;
			tmp[(size_t)y * w2 + x] = (r[clampi(c - 2, 0, w - 1)] + 4 * r[clampi(c - 1, 0, w - 1)] + 6 * r[c] +
						   4 * r[clampi(c + 1, 0, w - 1)] + r[clampi(c + 2, 0, w - 1)]) / 16;
		}
	}
	for (int y = 0; y < h2; y++) {
		int c = 2 * y;
		const float *a = tmp + (size_t)clampi(c - 2, 0, h - 1) * w2, *b = tmp + (size_t)clampi(c - 1, 0, h - 1) * w2,
			    *m = tmp + (size_t)c * w2, *d = tmp + (size_t)clampi(c + 1, 0, h - 1) * w2,
			    *e = tmp + (size_t)clampi(c + 2, 0, h - 1) * w2;
		for (int x = 0; x < w2; x++)
			dst[(size_t)y * w2 + x] = (a[x] + 4 * b[x] + 6 * m[x] + 4 * d[x] + e[x]) / 16;
	}
}

/* The same for a plane of bytes */
static void down_u8(const uint8_t *src, int w, int h, float *dst, float *tmp)
{
	int w2 = half(w);
	for (int y = 0; y < h; y++) {
		const uint8_t *r = src + (size_t)y * w;
		for (int x = 0; x < w2; x++) {
			int c = 2 * x;
			tmp[(size_t)y * w2 + x] = (r[clampi(c - 2, 0, w - 1)] + 4 * r[clampi(c - 1, 0, w - 1)] + 6 * r[c] +
						   4 * r[clampi(c + 1, 0, w - 1)] + r[clampi(c + 2, 0, w - 1)]) / 16.0f;
		}
	}
	int h2 = half(h);
	for (int y = 0; y < h2; y++) {
		int c = 2 * y;
		const float *a = tmp + (size_t)clampi(c - 2, 0, h - 1) * w2, *b = tmp + (size_t)clampi(c - 1, 0, h - 1) * w2,
			    *m = tmp + (size_t)c * w2, *d = tmp + (size_t)clampi(c + 1, 0, h - 1) * w2,
			    *e = tmp + (size_t)clampi(c + 2, 0, h - 1) * w2;
		for (int x = 0; x < w2; x++)
			dst[(size_t)y * w2 + x] = (a[x] + 4 * b[x] + 6 * m[x] + 4 * d[x] + e[x]) / 16;
	}
}

/* The expansion that goes with down(), along rows only: ws×hs → w×hs into wide */
static void expand_rows(const float *src, int ws, int hs, float *wide, int w)
{
	for (int y = 0; y < hs; y++) {
		const float *r = src + (size_t)y * ws;
		float *o = wide + (size_t)y * w;
		for (int x = 0; x < w; x++) {
			int c = x / 2;
			if (x % 2 == 0)
				o[x] = (r[clampi(c - 1, 0, ws - 1)] + 6 * r[c] + r[clampi(c + 1, 0, ws - 1)]) / 8;
			else
				o[x] = (r[c] + r[clampi(c + 1, 0, ws - 1)]) / 2;
		}
	}
}

/* Row y of the expansion to height h, from rows expanded by expand_rows() */
static void expand_row(const float *wide, int w, int hs, int y, float *out)
{
	int c = y / 2;
	if (y % 2 == 0) {
		const float *a = wide + (size_t)clampi(c - 1, 0, hs - 1) * w, *m = wide + (size_t)c * w,
			    *b = wide + (size_t)clampi(c + 1, 0, hs - 1) * w;
		for (int x = 0; x < w; x++)
			out[x] = (a[x] + 6 * m[x] + b[x]) / 8;
	} else {
		const float *a = wide + (size_t)c * w, *b = wide + (size_t)clampi(c + 1, 0, hs - 1) * w;
		for (int x = 0; x < w; x++)
			out[x] = (a[x] + b[x]) / 2;
	}
}

struct pyramid {
	int n;
	int w[MAX_LEVELS + 1], h[MAX_LEVELS + 1];
	float *level[MAX_LEVELS + 1];
};

static void pyramid_free(struct pyramid *p)
{
	for (int i = 0; i < p->n; i++)
		free(p->level[i]);
	memset(p, 0, sizeof(*p));
}

static bool pyramid_alloc(struct pyramid *p, int w, int h, int n)
{
	memset(p, 0, sizeof(*p));
	p->n = n;
	for (int i = 0; i < n; i++) {
		p->w[i] = w;
		p->h[i] = h;
		p->level[i] = calloc((size_t)w * h, sizeof(float));
		if (!p->level[i]) {
			pyramid_free(p);
			return false;
		}
		w = half(w);
		h = half(h);
	}
	return true;
}

/* A Gaussian pyramid whose level 0 is given */
static bool gaussian(struct pyramid *p, const float *base, int w, int h, int n)
{
	if (!pyramid_alloc(p, w, h, n))
		return false;
	memcpy(p->level[0], base, sizeof(float) * w * h);
	float *tmp = malloc(sizeof(float) * half(w) * h);
	if (!tmp) {
		pyramid_free(p);
		return false;
	}
	for (int i = 1; i < n; i++)
		down(p->level[i - 1], p->w[i - 1], p->h[i - 1], p->level[i], tmp);
	free(tmp);
	return true;
}

/* Adds one frame's plane, weighted, to the fused Laplacian pyramid out. The weights are the
 * Gaussian pyramid wp of the frame's grid weights; for a plane twice the grid size (luma, or
 * chroma of 4:4:4) level 0 has its weights expanded from wp's level 0 and level k uses wp's
 * level k - 1. */
static int blend_plane(const uint8_t *plane, int w, int h, int dx, int dy, bool doubled, const struct pyramid *wp,
		       struct pyramid *out)
{
	int res = -ENOMEM;
	int n = out->n;
	uint8_t *shifted = malloc((size_t)w * h);
	float *cur = NULL, *next = malloc(sizeof(float) * half(w) * half(h));
	float *tmp = malloc(sizeof(float) * half(w) * h);
	float *wide = malloc(sizeof(float) * w * half(h));
	float *row = malloc(sizeof(float) * w), *wrow = malloc(sizeof(float) * w);
	float *wwide = doubled ? malloc(sizeof(float) * w * wp->h[0]) : NULL;
	if (!shifted || !next || !tmp || !wide || !row || !wrow || (doubled && !wwide))
		goto out;
	shift_u8(plane, w, h, dx, dy, shifted);
	if (doubled)
		expand_rows(wp->level[0], wp->w[0], wp->h[0], wwide, w);
	for (int l = 0; l < n; l++) {
		int lw = out->w[l], lh = out->h[l];
		const float *weight = doubled ? (l ? wp->level[l - 1] : NULL) : wp->level[l];
		float *dst = out->level[l];
		if (l == n - 1) {
			/* the top keeps the blurred picture itself */
			for (size_t i = 0; i < (size_t)lw * lh; i++)
				dst[i] += (l ? cur[i] : shifted[i]) * weight[i];
			break;
		}
		int nw = half(lw), nh = half(lh);
		if (l == 0)
			down_u8(shifted, lw, lh, next, tmp);
		else
			down(cur, lw, lh, next, tmp);
		expand_rows(next, nw, nh, wide, lw);
		for (int y = 0; y < lh; y++) {
			expand_row(wide, lw, nh, y, row);
			const float *wr;
			if (weight)
				wr = weight + (size_t)y * lw;
			else {
				expand_row(wwide, lw, wp->h[0], y, wrow);
				wr = wrow;
			}
			float *d = dst + (size_t)y * lw;
			if (l == 0) {
				const uint8_t *s = shifted + (size_t)y * lw;
				for (int x = 0; x < lw; x++)
					d[x] += (s[x] - row[x]) * wr[x];
			} else {
				const float *s = cur + (size_t)y * lw;
				for (int x = 0; x < lw; x++)
					d[x] += (s[x] - row[x]) * wr[x];
			}
		}
		/* next becomes cur; the old cur is big enough for the level after */
		float *t = cur;
		cur = next;
		next = t ? t : malloc(sizeof(float) * half(nw) * half(nh));
		if (!next)
			goto out;
	}
	res = 0;
out:
	free(shifted);
	free(cur);
	free(next);
	free(tmp);
	free(wide);
	free(row);
	free(wrow);
	free(wwide);
	return res;
}

/* The fused plane from its Laplacian pyramid, into bytes */
static int collapse(struct pyramid *p, uint8_t *dst)
{
	for (int l = p->n - 2; l >= 0; l--) {
		int w = p->w[l], h = p->h[l];
		float *wide = malloc(sizeof(float) * w * p->h[l + 1]), *row = malloc(sizeof(float) * w);
		if (!wide || !row) {
			free(wide);
			free(row);
			return -ENOMEM;
		}
		expand_rows(p->level[l + 1], p->w[l + 1], p->h[l + 1], wide, w);
		for (int y = 0; y < h; y++) {
			expand_row(wide, w, p->h[l + 1], y, row);
			float *d = p->level[l] + (size_t)y * w;
			for (int x = 0; x < w; x++)
				d[x] += row[x];
		}
		free(wide);
		free(row);
	}
	for (size_t i = 0; i < (size_t)p->w[0] * p->h[0]; i++) {
		float v = p->level[0][i] + 0.5f;
		dst[i] = v <= 0 ? 0 : v >= 255 ? 255 : (uint8_t)v;
	}
	return 0;
}

/* --- JPEG markers --------------------------------------------------------------------------- */

/* The next marker segment at *pos of a JPEG header: its marker and its whole length with the
 * marker; false at the scan, at the end or at anything malformed */
static bool next_segment(const uint8_t *j, size_t size, size_t pos, int *marker, size_t *len)
{
	if (pos + 4 > size || j[pos] != 0xff)
		return false;
	*marker = j[pos + 1];
	if (*marker == 0xda || *marker == 0xd9)
		return false;
	*len = 2 + ((size_t)j[pos + 2] << 8 | j[pos + 3]);
	return *len >= 4 && pos + *len <= size;
}

/* The fused JPEG with the reference's APP1 segments (EXIF, XMP) in place of the encoder's JFIF
 * header: what the camera wrote about the photo stays with it */
static int splice_exif(const uint8_t *ref, size_t ref_size, const uint8_t *enc, size_t enc_size, uint8_t **out,
		       size_t *out_size)
{
	if (ref_size < 4 || enc_size < 4 || ref[0] != 0xff || ref[1] != 0xd8 || enc[0] != 0xff || enc[1] != 0xd8)
		return -EINVAL;
	uint8_t *o = malloc(ref_size + enc_size);
	if (!o)
		return -ENOMEM;
	size_t n = 0;
	o[n++] = 0xff;
	o[n++] = 0xd8;
	int marker;
	size_t len;
	for (size_t pos = 2; next_segment(ref, ref_size, pos, &marker, &len); pos += len)
		if (marker == 0xe1) {
			memcpy(o + n, ref + pos, len);
			n += len;
		}
	size_t pos = 2;
	while (next_segment(enc, enc_size, pos, &marker, &len) && marker == 0xe0)
		pos += len;
	memcpy(o + n, enc + pos, enc_size - pos);
	n += enc_size - pos;
	*out = o;
	*out_size = n;
	return 0;
}

/* --- the whole -------------------------------------------------------------------------------- */

int hdr_fuse(const struct hdr_frame *frames, int n, int ref, int quality, uint8_t **out, size_t *out_size,
	     struct hdr_result *result)
{
	if (n < 2 || n > HDR_MAX_FRAMES || ref < 0 || ref >= n || !out || !out_size)
		return -EINVAL;
	struct frame f[HDR_MAX_FRAMES];
	memset(f, 0, sizeof(f));
	struct bitmap_level ref_bits[MAX_LEVELS], bits[MAX_LEVELS];
	int n_ref_bits = 0;
	struct pyramid fused[3], wp;
	memset(fused, 0, sizeof(fused));
	memset(&wp, 0, sizeof(wp));
	uint8_t *planes_out[3] = {NULL, NULL, NULL};
	unsigned char *enc = NULL;
	size_t enc_size = 0;
	int res = -ENOMEM, subsamp = -1;
	if (result)
		memset(result, 0, sizeof(*result));

	tjhandle tj = tj3Init(TJINIT_DECOMPRESS);
	if (!tj)
		return -ENOMEM;
	for (int i = 0; i < n; i++) {
		int s;
		if (!frames[i].jpeg || frames[i].exposure <= 0) {
			res = -EINVAL;
			goto out;
		}
		res = decode(tj, frames[i].jpeg, frames[i].size, &f[i].yuv, &s);
		if (res)
			goto out;
		if (i && (s != subsamp || f[i].yuv.width != f[0].yuv.width || f[i].yuv.height != f[0].yuv.height)) {
			res = -EINVAL;
			goto out;
		}
		subsamp = s;
	}
	tj3Destroy(tj);
	tj = NULL;

	int width = f[0].yuv.width, height = f[0].yuv.height;
	int w = f[0].yuv.w[0], h = f[0].yuv.h[0]; /* luma plane, maybe padded */
	int gw = half(w), gh = half(h);
	size_t gsize = (size_t)gw * gh;
	bool chroma_doubled = subsamp == TJSAMP_444; /* chroma at luma size; at grid size for 4:2:0 */

	/* Align every frame to the reference at grid size; the shift in luma pixels is even, so it is
	 * a whole one in the chroma of 4:2:0 */
	res = -ENOMEM;
	for (int i = 0; i < n; i++) {
		f[i].grid_y = malloc(gsize);
		if (!f[i].grid_y)
			goto out;
		halve_u8(f[i].yuv.p[0], w, h, 0, 0, f[i].grid_y, gw, gh);
	}
	n_ref_bits = bitmaps(f[ref].grid_y, gw, gh, ref_bits);
	if (!n_ref_bits)
		goto out;
	for (int i = 0; i < n; i++) {
		if (i == ref)
			continue;
		int nb = bitmaps(f[i].grid_y, gw, gh, bits);
		if (!nb)
			goto out;
		int gx, gy;
		align(ref_bits, bits, nb < n_ref_bits ? nb : n_ref_bits, &gx, &gy);
		bitmaps_free(bits, nb);
		f[i].dx = 2 * gx;
		f[i].dy = 2 * gy;
		halve_u8(f[i].yuv.p[0], w, h, f[i].dx, f[i].dy, f[i].grid_y, gw, gh);
	}

	/* Weights at grid size, then made to add up to one per pixel */
	for (int i = 0; i < n; i++) {
		f[i].weight = malloc(sizeof(float) * gsize);
		if (!f[i].weight)
			goto out;
		if (f[i].yuv.n == 3) {
			f[i].grid_cb = malloc(gsize);
			f[i].grid_cr = malloc(gsize);
			if (!f[i].grid_cb || !f[i].grid_cr)
				goto out;
			if (chroma_doubled) {
				halve_u8(f[i].yuv.p[1], w, h, f[i].dx, f[i].dy, f[i].grid_cb, gw, gh);
				halve_u8(f[i].yuv.p[2], w, h, f[i].dx, f[i].dy, f[i].grid_cr, gw, gh);
			} else {
				shift_u8(f[i].yuv.p[1], gw, gh, f[i].dx / 2, f[i].dy / 2, f[i].grid_cb);
				shift_u8(f[i].yuv.p[2], gw, gh, f[i].dx / 2, f[i].dy / 2, f[i].grid_cr);
			}
		}
		float map[256];
		if (i != ref)
			comparametric(f[i].grid_y, f[ref].grid_y, gsize, map);
		double moved = weights(&f[i], f[ref].grid_y, i == ref ? NULL : map, gw, gh);
		if (result) {
			result->shift_x[i] = f[i].dx;
			result->shift_y[i] = f[i].dy;
			result->ghost[i] = moved;
		}
	}
	for (size_t p = 0; p < gsize; p++) {
		float sum = 0;
		for (int i = 0; i < n; i++)
			sum += f[i].weight[p];
		for (int i = 0; i < n; i++)
			f[i].weight[p] /= sum;
	}

	/* Levels: until the grid's coarsest level is about 8 pixels */
	int grid_levels = 1;
	while (grid_levels < MAX_LEVELS && (gw >> grid_levels) >= 8 && (gh >> grid_levels) >= 8)
		grid_levels++;
	int nplanes = f[0].yuv.n;
	for (int c = 0; c < nplanes; c++) {
		bool doubled = c == 0 || chroma_doubled;
		if (!pyramid_alloc(&fused[c], f[0].yuv.w[c], f[0].yuv.h[c], doubled ? grid_levels + 1 : grid_levels))
			goto out;
	}
	for (int i = 0; i < n; i++) {
		if (!gaussian(&wp, f[i].weight, gw, gh, grid_levels))
			goto out;
		for (int c = 0; c < nplanes; c++) {
			bool doubled = c == 0 || chroma_doubled;
			int sx = doubled ? f[i].dx : f[i].dx / 2, sy = doubled ? f[i].dy : f[i].dy / 2;
			res = blend_plane(f[i].yuv.p[c], f[i].yuv.w[c], f[i].yuv.h[c], sx, sy, doubled, &wp, &fused[c]);
			if (res)
				goto out;
		}
		pyramid_free(&wp);
		planes_free(&f[i].yuv); /* the EXIF comes from the reference's JPEG, not from here */
		res = -ENOMEM;
	}
	int strides[3];
	for (int c = 0; c < nplanes; c++) {
		strides[c] = fused[c].w[0];
		planes_out[c] = malloc((size_t)fused[c].w[0] * fused[c].h[0]);
		if (!planes_out[c] || collapse(&fused[c], planes_out[c]))
			goto out;
		pyramid_free(&fused[c]);
	}

	tj = tj3Init(TJINIT_COMPRESS);
	if (!tj || tj3Set(tj, TJPARAM_SUBSAMP, subsamp) || tj3Set(tj, TJPARAM_QUALITY, quality) ||
	    tj3CompressFromYUVPlanes8(tj, (const unsigned char *const *)planes_out, width, strides, height, &enc,
				      &enc_size)) {
		res = tj ? -EIO : -ENOMEM;
		goto out;
	}
	res = splice_exif(frames[ref].jpeg, frames[ref].size, enc, enc_size, out, out_size);

out:
	if (tj)
		tj3Destroy(tj);
	tj3Free(enc);
	for (int i = 0; i < n; i++) {
		planes_free(&f[i].yuv);
		free(f[i].grid_y);
		free(f[i].grid_cb);
		free(f[i].grid_cr);
		free(f[i].weight);
	}
	bitmaps_free(ref_bits, n_ref_bits);
	for (int c = 0; c < 3; c++) {
		pyramid_free(&fused[c]);
		free(planes_out[c]);
	}
	pyramid_free(&wp);
	return res;
}
