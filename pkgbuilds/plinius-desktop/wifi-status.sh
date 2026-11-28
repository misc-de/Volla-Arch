#!/bin/sh
# Network state for the bar as waybar JSON; the CSS class picks the icon: the Wi-Fi signal, or
# without Wi-Fi the mobile network's while mobile data are on (oFono's strength)
level() {
	if [ "$1" -ge 80 ]; then echo excellent
	elif [ "$1" -ge 55 ]; then echo good
	elif [ "$1" -ge 30 ]; then echo ok
	elif [ "$1" -ge 5 ]; then echo weak
	else echo none; fi
}

# The strength of the SIM that carries mobile data, empty without one
mobile_strength() {
	for modem in $(busctl --system call org.ofono / org.ofono.Manager GetModems 2>/dev/null |
			grep -o '"/[A-Za-z0-9_]*"' | tr -d '"'); do
		busctl --system call org.ofono "$modem" org.ofono.ConnectionManager GetProperties \
			2>/dev/null | grep -q '"Attached" b true' || continue
		busctl --system call org.ofono "$modem" org.ofono.NetworkRegistration GetProperties \
			2>/dev/null | sed -n 's/.*"Strength" y \([0-9]*\).*/\1/p'
		return
	done
}

line=$(nmcli -t -f IN-USE,SIGNAL dev wifi list --rescan no 2>/dev/null | grep '^\*' | head -1)
if [ -n "$line" ]; then
	class=$(level "${line#*:}")
elif nmcli -t -f TYPE,STATE dev 2>/dev/null | grep -q '^gsm:connected$'; then
	strength=$(mobile_strength)
	if [ -n "$strength" ]; then class=cell-$(level "$strength"); else class=cell-none; fi
else
	class=offline
fi
printf '{"text": "▣", "class": "%s"}\n' "$class"
