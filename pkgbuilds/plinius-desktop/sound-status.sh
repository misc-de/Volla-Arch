#!/bin/sh
# Volume of the output in use for the bar as waybar JSON; the CSS class picks the icon
volume=$(pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null | sed -n 's|^Volume:[^/]*/ *\([0-9]*\)%.*|\1|p' | head -1)
mute=$(pactl get-sink-mute @DEFAULT_SINK@ 2>/dev/null)
volume=${volume:-0}
if [ "$mute" = "Mute: yes" ] || [ "$volume" -eq 0 ]; then class=muted
elif [ "$volume" -lt 34 ]; then class=low
elif [ "$volume" -lt 67 ]; then class=medium
elif [ "$volume" -le 100 ]; then class=high
else class=overamplified; fi
printf '{"text": "▣", "class": "%s"}\n' "$class"
