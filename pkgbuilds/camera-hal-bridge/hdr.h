// SPDX-License-Identifier: MIT
// An HDR photo of our own: exposure fusion of a bracket of JPEGs (see hdr.c).
#ifndef CAMERA_HAL_BRIDGE_HDR_H
#define CAMERA_HAL_BRIDGE_HDR_H

#include <stddef.h>
#include <stdint.h>

#define HDR_MAX_FRAMES 5

struct hdr_frame {
	const uint8_t *jpeg;
	size_t size;
	double exposure; /* exposure time × ISO, in any unit as long as it is the same for all */
};

struct hdr_result {
	int shift_x[HDR_MAX_FRAMES], shift_y[HDR_MAX_FRAMES]; /* found offset of each frame to ref */
	double ghost[HDR_MAX_FRAMES]; /* share of the picture where a frame differs from ref */
};

/* Fuses n frames of one scene (2 ≤ n ≤ HDR_MAX_FRAMES, any order of exposures) into one JPEG of
 * the given quality. Frame ref is the reference: the others are aligned to it, where something
 * moved between the frames only ref counts, and its EXIF (orientation, GPS, camera data) is the
 * EXIF of the result. On success *out is a malloc'd JPEG of *out_size bytes. Returns 0, -EINVAL
 * for frames that are not JPEGs of the same size and subsampling, -ENOMEM. */
int hdr_fuse(const struct hdr_frame *frames, int n, int ref, int quality, uint8_t **out, size_t *out_size,
	     struct hdr_result *result);

#endif
