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
# PHONE (default root@10.15.19.82, USB), PHONE_SSH_OPTS for the connection.
#
# The logger (tools/bus-audit-logger.py) only watches: which program (uid, AppArmor label,
# program path, systemd unit) calls which method of oFono and ModemManager, and which Wayland
# client not on phoc's list binds a privileged global. No arguments, no numbers or texts.
# Its unit and script live in /etc/systemd/system and /var/lib, which no package owns: an update
# leaves them alone, the enabled unit starts again after every restart.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=tools/lib.sh
. "$here/lib.sh"

phone=${PHONE:-root@10.15.19.82}
# Below /var/lib, where only root writes: the unit runs the script there as root at every start,
# so nobody else may have made or changed the directory
remote_dir=/var/lib/plinius-busaudit
unit=plinius-busaudit.service
local_dir=${BUSAUDIT_LOCAL_DIR:-$here/../build/bus-audit}

on_phone() {
	# shellcheck disable=SC2086
	ssh ${PHONE_SSH_OPTS:--o HostKeyAlias=10.15.19.82} "$phone" "$@"
}

case ${1:-} in
start)
	days=${2:-7}
	[[ $days =~ ^[0-9]+$ ]] && [ "$days" -ge 1 ] && [ "$days" -le 31 ] ||
		die "DAYS must be 1 to 31, not $days"
	on_phone "[ ! -L $remote_dir ] && install -d -m 0700 -o root -g root $remote_dir &&
[ \"\$(stat -c %u:%g:%a:%F $remote_dir)\" = '0:0:700:directory' ] &&
cat > $remote_dir/busaudit.py.new && chmod 0700 $remote_dir/busaudit.py.new &&
mv -f $remote_dir/busaudit.py.new $remote_dir/busaudit.py" < "$here/bus-audit-logger.py" ||
		die "$remote_dir on the phone is not a directory of root's alone; nothing installed"
	on_phone "echo \$(( \$(date +%s) + $days * 86400 )) > $remote_dir/until
cat > /etc/systemd/system/$unit <<'EOF'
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
EOF
systemctl daemon-reload && systemctl enable -q $unit && systemctl restart $unit && sleep 2 && systemctl is-active $unit"
	msg "logger runs on the phone for $days days, also after updates and restarts"
	;;
status)
	on_phone "systemctl is-active $unit || true; date -d @\$(cat $remote_dir/until) '+until %F %T'; ls -l $remote_dir/*.txt 2>/dev/null || echo 'no log yet'"
	;;
fetch)
	mkdir -p "$local_dir"
	files=$(on_phone "cd $remote_dir 2>/dev/null && ls *.txt 2>/dev/null || true")
	[ -n "$files" ] || die "no log on the phone"
	active=0
	on_phone "systemctl is-active -q $unit" && active=1
	for f in $files; do
		[[ $f =~ ^busaudit-[0-9]{8}-[0-9]{6}\.txt$ ]] || die "unexpected file $f on the phone"
		on_phone "cat $remote_dir/$f" > "$local_dir/$f"
		remote_sum=$(on_phone "sha256sum < $remote_dir/$f" | cut -d' ' -f1)
		local_sum=$(sha256sum < "$local_dir/$f" | cut -d' ' -f1)
		# A log still being written differs a moment later: it stays on the phone anyway
		if [ "$active" = 1 ]; then
			msg "$f: copied, the logger still runs, it stays on the phone"
		elif [ "$remote_sum" = "$local_sum" ]; then
			on_phone "rm -f $remote_dir/$f"
			msg "$f: copied and removed from the phone"
		else
			die "$f: copy differs, left on the phone"
		fi
	done
	[ "$active" = 1 ] || on_phone "rmdir $remote_dir 2>/dev/null || true"
	# shellcheck disable=SC2086
	python3 -I "$here/bus-audit-logger.py" --report $(printf "$local_dir/%s " $files)
	;;
stop)
	on_phone "systemctl disable --now $unit 2>/dev/null || true; rm -f /etc/systemd/system/$unit $remote_dir/busaudit.py $remote_dir/until; systemctl daemon-reload; ls $remote_dir 2>/dev/null || true"
	msg "logger stopped and removed; fetch takes the log"
	;;
*)
	sed -n '6,11p' "$0" >&2
	exit 2
	;;
esac
