/*
 * datausage.h: what plinius-datausage and its BPF programs (datausage.bpf.c) share.
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <linux/types.h>

/* Interfaces of mobile data counted at once (one SIM carries data, a few spare) */
#define DU_MAX_MOBILE 8
/* cgroups with traffic over mobile data kept at once; the least recently used one goes first */
#define DU_MAX_CGROUPS 4096

/* Value of the usage map: bytes of one cgroup over mobile data */
struct du_bytes {
    __u64 rx;
    __u64 tx;
};
