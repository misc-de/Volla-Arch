#!/bin/sh
# Scrolling over the bar's sound icon: the output in use 5 % louder or quieter, at most 100 %
step=5
volume=$(pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null | sed -n 's|^Volume:[^/]*/ *\([0-9]*\)%.*|\1|p' | head -1)
volume=${volume:-0}
case $1 in
	up) volume=$((volume + step)); [ "$volume" -le 100 ] || volume=100 ;;
	down) volume=$((volume - step)); [ "$volume" -ge 0 ] || volume=0 ;;
	*) echo "usage: volume.sh up|down" >&2; exit 2 ;;
esac
pactl set-sink-mute @DEFAULT_SINK@ 0
pactl set-sink-volume @DEFAULT_SINK@ "$volume%"
# The icon shows it at once (the module's "signal")
pkill -RTMIN+8 -x waybar
exit 0
