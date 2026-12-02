#!/bin/bash
# Collects the AppArmor messages of the phone's profiles (plinius-apparmor) from its journal and
# sums them up per profile and access, as the input for completing a profile before it goes to
# enforce. In complain mode the kernel logs apparmor="ALLOWED", in enforce apparmor="DENIED".
#
# Two ways into the journal: journald's audit socket (_TRANSPORT=audit, whole, enabled by
# plinius-apparmor 0.1-10) and the kernel log (SYSLOG_IDENTIFIER=kernel through plinius-kmsg),
# where the kernel drops most of them by its rate limit while no audit daemon runs. A record
# that came both ways counts once: same boot, same audit serial.
#
# Usage: tools/aa-denials.sh [SINCE] [PROFILE]
#   SINCE    journalctl --since value, default "-7days"
#   PROFILE  only this profile (e.g. plinius.cupsd)
# PHONE (default root@10.15.19.82, USB), PHONE_SSH_OPTS for the connection.
#
# Prints, per profile: count, operation, requested access, object (path, capability, network
# family, signal or ptrace peer). Only names and modes, never file contents.
set -euo pipefail

since=${1:--7days}
only=${2:-}
phone=${PHONE:-root@10.15.19.82}
# shellcheck disable=SC2086
ssh ${PHONE_SSH_OPTS:--o HostKeyAlias=10.15.19.82} "$phone" \
	"journalctl --since '$since' --no-pager -o json --output-fields=MESSAGE,_BOOT_ID,_AUDIT_ID,_TRANSPORT _TRANSPORT=audit + SYSLOG_IDENTIFIER=kernel | grep -F 'apparmor=' || true" |
	python3 -c '
import collections, json, re, sys
only = sys.argv[1]
field = lambda k, l: (re.search(k + r"=(\"[^\"]*\"|\S+)", l) or [None, ""])[1].strip("\"")
count = collections.Counter()
seen = set()
for raw in sys.stdin:
    try:
        entry = json.loads(raw)
    except ValueError:
        continue
    line = entry.get("MESSAGE") or ""
    if isinstance(line, list):  # journald gives a message that is no UTF-8 as its bytes
        line = bytes(line).decode("utf-8", "replace")
    kind = field("apparmor", line)
    prof = field("profile", line)
    if kind not in ("ALLOWED", "DENIED") or not prof.startswith("plinius."):
        continue
    if only and prof != only:
        continue
    serial = entry.get("_AUDIT_ID") or (re.search(r"audit\([0-9.]+:([0-9]+)\)", line) or [None, None])[1]
    if serial:
        key = (entry.get("_BOOT_ID"), str(serial))
        if key in seen:
            continue
        seen.add(key)
    op = field("operation", line)
    mask = field("requested_mask", line) or field("requested", line)
    obj = field("name", line) or field("capname", line) or field("family", line) or field("peer", line) or field("signal", line)
    if field("sock_type", line):
        obj += " " + field("sock_type", line)
    count[(prof, kind, op, mask, obj)] += 1
last = None
for (prof, kind, op, mask, obj), n in sorted(count.items()):
    if prof != last:
        print(f"\n## {prof}")
        last = prof
    print(f"{n:6}  {kind:7} {op:14} {mask:6} {obj}")
if not count:
    print("no AppArmor messages of plinius profiles in this period")
' "$only"
