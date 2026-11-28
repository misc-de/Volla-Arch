#!/bin/sh
# On a TV: one pixel of the bar changes every second. The screencast only gets a frame when
# something on the screen changes; without this an idle desktop left the TV black for up to a
# minute (the clock shows no seconds)
while :; do
	printf '{"text": " ", "class": "a"}\n'
	sleep 1
	printf '{"text": " ", "class": "b"}\n'
	sleep 1
done
