# A stand-in for the voice assistant (plinius-ai) on the test's session bus
# (DBUS_SESSION_BUS_ADDRESS): owns org.plinius.Assistant1 and writes every
# org.plinius.HandsFree1.VoiceRecognition signal to the log as "ADDRESS on|off".
#
# Usage: python3 -I fake_assistant.py LOG
# Prints READY once the name is owned and the signal subscribed.

import sys

from gi.repository import Gio, GLib

log = sys.argv[1]
loop = GLib.MainLoop()


def on_signal(conn, sender, path, iface, name, params, data):
    address, active = params.unpack()
    with open(log, "a") as fh:
        fh.write(f"{address} {'on' if active else 'off'}\n")


def on_bus(conn, name):
    conn.signal_subscribe(None, "org.plinius.HandsFree1", "VoiceRecognition", "/org/plinius/HandsFree1",
                          None, Gio.DBusSignalFlags.NONE, on_signal, None)


def on_name(conn, name):
    print("READY", flush=True)


Gio.bus_own_name(Gio.BusType.SESSION, "org.plinius.Assistant1", Gio.BusNameOwnerFlags.NONE, on_bus,
                 on_name, lambda *a: loop.quit())
loop.run()
