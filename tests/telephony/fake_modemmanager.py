# A stand-in for ModemManager on the test's session bus (DBUS_SESSION_BUS_ADDRESS), as ofono2mm
# shows it to PipeWire's hands-free gateway: one modem per SIM slot under ObjectManager.
#
# Usage: python3 -I fake_modemmanager.py SPEC.json
# SPEC: {"log": FILE, "modems": [{"path", "state", "device", "quality"}, ...] in the order
# GetManagedObjects lists them, "fail_later": PATH or null, "delay_ms": N}. With fail_later, that
# modem's State turns to FAILED (PropertiesChanged) delay_ms after the first GetManagedObjects.
# Every GetManagedObjects is appended to FILE as a line. Prints READY once the name is owned.

import json
import sys

from gi.repository import Gio, GLib

NAME = "org.freedesktop.ModemManager1"
ROOT = "/org/freedesktop/ModemManager1"
MODEM = "org.freedesktop.ModemManager1.Modem"
MODEM3GPP = "org.freedesktop.ModemManager1.Modem.Modem3gpp"
FAILED = -1
XML = """<node><interface name="org.freedesktop.DBus.ObjectManager">
 <method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method>
</interface></node>"""

spec = json.load(open(sys.argv[1]))
loop = GLib.MainLoop()
calls = []


def objects():
    out = {}
    for m in spec["modems"]:
        out[m["path"]] = {
            MODEM: {"State": GLib.Variant("i", m["state"]),
                    "Device": GLib.Variant("s", m["device"]),
                    "SignalQuality": GLib.Variant("(ub)", (m["quality"], True))},
            MODEM3GPP: {"RegistrationState": GLib.Variant("u", 1 if m["state"] >= 8 else 4)},
        }
    return out


def fail(conn, path):
    conn.emit_signal(None, path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                     GLib.Variant("(sa{sv}as)", (MODEM, {"State": GLib.Variant("i", FAILED)}, [])))
    for m in spec["modems"]:
        if m["path"] == path:
            m["state"] = FAILED
    return False


def on_call(conn, sender, path, iface, method, params, invocation):
    calls.append(method)
    with open(spec["log"], "a") as fh:
        fh.write(method + "\n")
    invocation.return_value(GLib.Variant("(a{oa{sa{sv}}})", (objects(),)))
    if len(calls) == 1 and spec.get("fail_later"):
        GLib.timeout_add(spec.get("delay_ms", 300), fail, conn, spec["fail_later"])


def on_bus(conn, name):
    node = Gio.DBusNodeInfo.new_for_xml(XML)
    conn.register_object(ROOT, node.interfaces[0], on_call, None, None)


def on_name(conn, name):
    print("READY", flush=True)


Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, on_bus, on_name,
                 lambda *a: loop.quit())
loop.run()
