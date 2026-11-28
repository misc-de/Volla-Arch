#!/bin/sh
# Bluetooth for the bar as waybar JSON: off, on, or with connected devices (the class picks the
# icon). bluetoothctl waits forever without bluetoothd: timeout
if ! timeout 3 bluetoothctl show 2>/dev/null | grep -q 'Powered: yes'; then
	class=off
elif timeout 3 bluetoothctl devices Connected 2>/dev/null | grep -q '^Device '; then
	class=connected
else
	class=on
fi
printf '{"text": "▣", "class": "%s"}\n' "$class"
