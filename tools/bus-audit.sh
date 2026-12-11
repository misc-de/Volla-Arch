#!/bin/bash
# The inventory before the narrower oFono rule and phoc's enforce mode (docs/PLAN-SANDBOX.md B2,
# phoc log week): installs a passive logger on the phone that runs as root, survives updates and
# restarts and ends by itself, fetches its log and sums it up.
#
# Usage: tools/bus-audit.sh start [DAYS]   logger on, ends by itself after DAYS (default 7)
#        tools/bus-audit.sh status         whether it runs, until when, size of its log
#        tools/bus-audit.sh fetch          log → build/bus-audit/, removed from the phone after
#                                          the copy checked out once the logger has ended
#        tools/bus-audit.sh stop           logger off and gone (the log stays until fetch)
# PHONE (default plinius@10.15.19.82, USB), PHONE_SSH_OPTS for the connection.
#
# The phone has no root login: what needs root runs through sudo, which asks for the PIN once
# per command (in a terminal: ssh -t). The logger (tools/bus-audit-logger.py) only watches:
# which program (uid, AppArmor label, program path, systemd unit) calls which method of oFono and
# ModemManager, and which Wayland client not on phoc's list binds a privileged global. No
# arguments, no numbers or texts. Its unit and script live in /etc/systemd/system and /var/lib,
# which no package owns: an update leaves them alone, the enabled unit starts again after every
# restart.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=tools/lib.sh
. "$here/lib.sh"

phone=${PHONE:-plinius@10.15.19.82}
# Below /var/lib, where only root writes: the unit runs the script there as root at every start,
# so nobody else may have made or changed the directory
remote_dir=/var/lib/plinius-busaudit
unit=plinius-busaudit.service
local_dir=${BUSAUDIT_LOCAL_DIR:-$here/../build/bus-audit}

on_phone() {
	# shellcheck disable=SC2086
	ssh ${PHONE_SSH_OPTS:--o HostKeyAlias=10.15.19.82} "$phone" "$@"
}

# as_root: the shell script on stdin, run by root on the phone. It travels inside the command
# line, so the terminal stays free for sudo's question; nothing of it lands in a file plinius
# could change before root runs it
as_root() {
	local script run=sudo tty=/dev/tty
	script=$(base64 -w0)
	[ "${phone%%@*}" != root ] || run=
	# ssh -t wants the terminal on its stdin, which here held the script
	{ : < /dev/tty; } 2>/dev/null || tty=/dev/null
	# shellcheck disable=SC2086
	ssh -t ${PHONE_SSH_OPTS:--o HostKeyAlias=10.15.19.82} "$phone" \
		"echo $script | base64 -d | $run sh -eu" < "$tty"
}

case ${1:-} in
start)
	days=${2:-7}
	[[ $days =~ ^[0-9]+$ ]] && [ "$days" -ge 1 ] && [ "$days" -le 31 ] ||
		die "DAYS must be 1 to 31, not $days"
	logger=$(base64 -w0 < "$here/bus-audit-logger.py")
	as_root <<EOF || die "not installed (wrong PIN, or $remote_dir on the phone is not a directory of root's alone)"
[ ! -L $remote_dir ]
install -d -m 0700 -o root -g root $remote_dir
[ "\$(stat -c %u:%g:%a:%F $remote_dir)" = '0:0:700:directory' ]
echo $logger | base64 -d > $remote_dir/busaudit.py.new
chmod 0700 $remote_dir/busaudit.py.new
mv -f $remote_dir/busaudit.py.new $remote_dir/busaudit.py
echo \$(( \$(date +%s) + $days * 86400 )) > $remote_dir/until
cat > /etc/systemd/system/$unit <<'UNIT'
[Unit]
Description=Who uses oFono, ModemManager and phoc's privileged globals (tools/bus-audit.sh, temporary)
After=dbus.service
# However often the bus goes away (an update of dbus-broker), it starts again
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/bin/python3 -I $remote_dir/busaudit.py
Restart=on-failure
RestartSec=10
Nice=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q $unit
systemctl restart $unit
sleep 2
systemctl is-active $unit
EOF
	msg "logger runs on the phone for $days days, also after updates and restarts"
	;;
status)
	as_root <<EOF
systemctl is-active $unit || true
[ ! -e $remote_dir/until ] || date -d @\$(cat $remote_dir/until) '+until %F %T'
ls -l $remote_dir/*.txt 2>/dev/null || echo 'no log yet'
EOF
	;;
fetch)
	mkdir -p "$local_dir"
	# Root hands the logs to plinius in a directory of its own making: copied while the logger
	# still writes, moved once it has ended. The terminal carries sudo's question and the answer,
	# so the answer is a marked line
	out=$(as_root <<'EOF' | tee /dev/stderr
cd /var/lib/plinius-busaudit 2>/dev/null || { echo 'busaudit-fetch none'; exit 0; }
active=0
systemctl is-active -q plinius-busaudit.service && active=1
d=$(mktemp -d /var/tmp/busaudit-fetch.XXXXXX)
n=0
for f in busaudit-*.txt; do
	[ -f "$f" ] || continue
	if [ $active = 1 ]; then cp "$f" "$d/"; else mv "$f" "$d/"; fi
	n=$((n + 1))
done
[ $active = 1 ] || rmdir /var/lib/plinius-busaudit 2>/dev/null || true
chown -R "${SUDO_UID:-0}:${SUDO_GID:-0}" "$d"
[ $n -gt 0 ] || { rmdir "$d"; d=none; }
echo "busaudit-fetch $d $active"
EOF
	) || die "nothing fetched (wrong PIN?)"
	read -r staging active < <(tr -d '\r' <<< "$out" | sed -n 's/^busaudit-fetch //p' | tail -n1) || true
	[ -n "${staging:-}" ] && [ "$staging" != none ] || die "no log on the phone"
	[[ $staging =~ ^/var/tmp/busaudit-fetch\.[A-Za-z0-9]+$ ]] || die "unexpected directory $staging"
	files=$(on_phone "ls $staging")
	kept=0
	for f in $files; do
		[[ $f =~ ^busaudit-[0-9]{8}-[0-9]{6}\.txt$ ]] || die "unexpected file $f on the phone"
		on_phone "cat $staging/$f" > "$local_dir/$f"
		remote_sum=$(on_phone "sha256sum < $staging/$f" | cut -d' ' -f1)
		local_sum=$(sha256sum < "$local_dir/$f" | cut -d' ' -f1)
		if [ "$remote_sum" = "$local_sum" ]; then
			on_phone "rm -f $staging/$f"
			if [ "$active" = 1 ]; then
				msg "$f: copied, the logger still runs, it stays on the phone"
			else
				msg "$f: copied and removed from the phone"
			fi
		else
			kept=1
			msg "$f: copy differs, left on the phone in $staging"
		fi
	done
	[ "$kept" = 1 ] && die "a copy differs, see above"
	on_phone "rmdir $staging"
	# shellcheck disable=SC2086
	python3 -I "$here/bus-audit-logger.py" --report $(printf "$local_dir/%s " $files)
	;;
stop)
	as_root <<EOF
systemctl disable --now $unit 2>/dev/null || true
rm -f /etc/systemd/system/$unit $remote_dir/busaudit.py $remote_dir/until
systemctl daemon-reload
ls $remote_dir 2>/dev/null || true
EOF
	msg "logger stopped and removed; fetch takes the log"
	;;
*)
	sed -n '6,11p' "$0" >&2
	exit 2
	;;
esac
