#!/bin/sh
# The bar's message icon as waybar JSON: the number of unread notifications next to it, as
# desk-notifications.py --daemon counts them
count=$(cat "${XDG_RUNTIME_DIR:-/tmp}/plinius-desktop-screen/notifications-unread" 2>/dev/null)
case $count in
	''|*[!0-9]*) count=0 ;;
esac
if [ "$count" -gt 0 ]; then
	printf '{"text": "%s", "class": "unread"}\n' "$count"
else
	printf '{"text": "▣", "class": "none"}\n'
fi
