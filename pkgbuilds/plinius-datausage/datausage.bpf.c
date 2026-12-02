/*
 * datausage.bpf.c: cgroup BPF programs of plinius-datausage. They count the bytes each cgroup's
 * sockets send and receive over mobile data, so the daemon can tell the usage of each app and
 * service. They never refuse anything: both return 1 for every packet.
 *
 * The daemon attaches them to the root cgroup (a link, so other programs there stay), and puts
 * the interface index of mobile data (ccmni1 and alike) into the "mobile" map; packets on any
 * other interface are not counted. The cgroup is the one of the socket (bpf_skb_cgroup_id), on
 * the way out (egress, after routing: ifindex is the output device) and in (ingress, at the
 * socket: ifindex is the device the packet came in on).
 *
 * Forwarded packets (Android in its container, the hotspot) pass no socket of this system and
 * are not seen here; the daemon counts them on their interfaces.
 *
 * SPDX-License-Identifier: GPL-2.0-only
 */

#include <linux/bpf.h>
#include <bpf/bpf_helpers.h>

#include "datausage.h"

/* Interface index of mobile data -> 1 */
struct {
    __uint (type, BPF_MAP_TYPE_HASH);
    __uint (max_entries, DU_MAX_MOBILE);
    __type (key, __u32);
    __type (value, __u8);
} mobile SEC (".maps");

/* cgroup id -> bytes received and sent over mobile data since the program was loaded */
struct {
    __uint (type, BPF_MAP_TYPE_LRU_HASH);
    __uint (max_entries, DU_MAX_CGROUPS);
    __type (key, __u64);
    __type (value, struct du_bytes);
} usage SEC (".maps");

static __always_inline void
count (struct __sk_buff *skb, int in)
{
    __u32 ifindex = skb->ifindex;
    __u64 id;
    struct du_bytes *bytes, zero = {};

    if (!bpf_map_lookup_elem (&mobile, &ifindex))
        return;
    id = bpf_skb_cgroup_id (skb);
    bytes = bpf_map_lookup_elem (&usage, &id);
    if (!bytes) {
        bpf_map_update_elem (&usage, &id, &zero, BPF_NOEXIST);
        bytes = bpf_map_lookup_elem (&usage, &id);
        if (!bytes)
            return;
    }
    if (in)
        __sync_fetch_and_add (&bytes->rx, skb->len);
    else
        __sync_fetch_and_add (&bytes->tx, skb->len);
}

SEC ("cgroup_skb/ingress")
int
datausage_in (struct __sk_buff *skb)
{
    count (skb, 1);
    return 1;
}

SEC ("cgroup_skb/egress")
int
datausage_out (struct __sk_buff *skb)
{
    count (skb, 0);
    return 1;
}

char LICENSE[] SEC ("license") = "GPL";
