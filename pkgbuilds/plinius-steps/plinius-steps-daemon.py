#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""plinius-steps-daemon: counts the steps of each day, for the Steps app.

The step counter is the sensor hub's (sensor-proxy-bridge: ClaimSteps on
/net/hadess/SensorProxy/Steps of net.hadess.SensorProxy, on the system bus). The hub counts while
the phone sleeps; its count is the steps since the phone started, and the bridge sends it only to
those who claimed it. This daemon keeps the counter claimed for the whole session and adds what it
grew by to the day the count arrives on.

The days are stored on the phone only, in ~/.local/share/plinius-steps/steps.json (0600), at most
a minute after a change and when the daemon stops, together with the count and the boot they were
taken at: after a restart in the same boot it goes on from that count, after a new boot the
counter starts from nothing again, as it does when it falls (the hub was reset). A year of days is
kept.

On the session bus as org.plinius.Steps1: GetDays() gives the days ({"YYYY-MM-DD": steps}),
Clear() deletes them, the signal Changed(day, steps) tells each new count of a day, the property
HasSensor whether a step counter is there. Counting is switched with the key count of
org.plinius.steps (the Steps app); while it is off the counter is released, and steps taken
meanwhile are not counted when it is switched on again.
"""

import datetime
import json
import os
import signal
import sys

from gi.repository import Gio, GLib

BRIDGE = "net.hadess.SensorProxy"
BRIDGE_PATH = "/net/hadess/SensorProxy/Steps"
BRIDGE_IFACE = "org.plinius.SensorProxyBridge.Steps"
NAME, PATH, IFACE = "org.plinius.Steps1", "/org/plinius/Steps1", "org.plinius.Steps1"
SCHEMA = "org.plinius.steps"
DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "plinius-steps")
FILE = os.path.join(DATA, "steps.json")
BOOT_ID = "/proc/sys/kernel/random/boot_id"
KEEP_DAYS = 366
SAVE_DELAY = 60  # seconds after a change

XML = """
<node>
  <interface name='org.plinius.Steps1'>
    <method name='GetDays'><arg name='days' type='a{su}' direction='out'/></method>
    <method name='Clear'/>
    <property name='HasSensor' type='b' access='read'/>
    <signal name='Changed'><arg name='day' type='s'/><arg name='steps' type='u'/></signal>
  </interface>
</node>
"""


def boot_id(path=BOOT_ID):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def today():
    return datetime.date.today().isoformat()


def valid_day(key):
    try:
        return datetime.date.fromisoformat(key).isoformat() == key
    except (TypeError, ValueError):
        return False


def valid_steps(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class Store:
    """The days and the counter's last count, as stored."""

    def __init__(self, path, boot):
        self.path, self.boot = path, boot
        self.days, self.count = {}, None
        self.load()

    def load(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            return
        days = data.get("days")
        if isinstance(days, dict):
            self.days = {k: v for k, v in days.items() if valid_day(k) and valid_steps(v)}
        # The count goes on only within the boot it was taken in
        if data.get("boot") == self.boot and valid_steps(data.get("count")):
            self.count = data["count"]

    def add(self, count, day):
        """The counter showed count on day: the steps it grew by (0 for the first count of a sync)."""
        if count < 0:
            return 0
        steps = count if self.count is None or count < self.count else count - self.count
        self.count = count
        if steps:
            self.days[day] = self.days.get(day, 0) + steps
            self.trim()
        return steps

    def sync(self, count):
        """Takes count as the start, without adding: after counting was off."""
        if count >= 0:
            self.count = count

    def trim(self):
        for day in sorted(self.days)[:-KEEP_DAYS]:
            del self.days[day]

    def clear(self):
        self.days = {}

    def save(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"boot": self.boot, "count": self.count, "days": self.days}, f, sort_keys=True)
        os.replace(tmp, self.path)


class Daemon:
    def __init__(self, store, settings, system, loop):
        self.store, self.settings, self.system, self.loop = store, settings, system, loop
        self.session = None
        self.has_sensor = False
        self.claimed = False
        self.resync = False   # the next count only sets the start
        self.save_id = 0
        self.dirty = False
        settings.connect("changed::count", self.on_count_changed)
        self.sub = system.signal_subscribe(BRIDGE, BRIDGE_IFACE, "Steps", BRIDGE_PATH, None,
                                           Gio.DBusSignalFlags.NONE, self.on_steps)
        self.watch = Gio.bus_watch_name_on_connection(system, BRIDGE, Gio.BusNameWatcherFlags.NONE,
                                                      self.on_bridge, self.on_bridge_gone)

    # --- the bridge ---
    def on_bridge(self, conn, name, owner):
        try:
            reply = conn.call_sync(BRIDGE, BRIDGE_PATH, "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (BRIDGE_IFACE, "HasSteps")), GLib.VariantType("(v)"),
                                   Gio.DBusCallFlags.NONE, 5000, None)
            has = bool(reply.unpack()[0])
        except GLib.Error as e:
            print(f"plinius-steps: no step counter: {e.message}", file=sys.stderr)
            has = False
        self.set_has_sensor(has)
        self.claimed = False
        self.apply()

    def on_bridge_gone(self, conn, name):
        self.claimed = False
        self.set_has_sensor(False)

    def call_bridge(self, method):
        try:
            self.system.call_sync(BRIDGE, BRIDGE_PATH, BRIDGE_IFACE, method, None, None,
                                  Gio.DBusCallFlags.NONE, 5000, None)
            return True
        except GLib.Error as e:
            print(f"plinius-steps: {method}: {e.message}", file=sys.stderr)
            return False

    def apply(self):
        """Claims or releases the counter as the switch says."""
        want = self.settings.get_boolean("count") and self.has_sensor
        if want and not self.claimed:
            self.claimed = self.call_bridge("ClaimSteps")
        elif not want and self.claimed:
            self.call_bridge("ReleaseSteps")
            self.claimed = False

    def on_count_changed(self, settings, key):
        if settings.get_boolean("count"):
            # Steps the counter took while off (for others) are not ours
            self.resync = True
        self.apply()

    def on_steps(self, conn, sender, path, iface, signal_name, params):
        if not self.claimed:
            return
        count = params.unpack()[0]
        if self.resync:
            self.resync = False
            self.store.sync(count)
            self.changed()
            return
        day = today()
        if self.store.add(count, day):
            self.changed()
            self.emit_changed(day)

    # --- storing ---
    def changed(self):
        self.dirty = True
        if not self.save_id:
            self.save_id = GLib.timeout_add_seconds(SAVE_DELAY, self.on_save)

    def on_save(self):
        self.save_id = 0
        self.save()
        return GLib.SOURCE_REMOVE

    def save(self):
        if not self.dirty:
            return
        try:
            self.store.save()
            self.dirty = False
        except OSError as e:
            print(f"plinius-steps: cannot save: {e}", file=sys.stderr)

    # --- the session bus ---
    def on_session(self, conn, name):
        self.session = conn
        info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
        conn.register_object(PATH, info, self.on_call, self.on_get, None)

    def on_name_lost(self, conn, name):
        print(f"plinius-steps: lost {name}", file=sys.stderr)
        self.loop.quit()

    def on_call(self, conn, sender, path, iface, method, params, invocation):
        if method == "GetDays":
            invocation.return_value(GLib.Variant("(a{su})", (self.store.days,)))
        elif method == "Clear":
            self.store.clear()
            self.dirty = True
            self.save()
            invocation.return_value(None)
            self.emit_changed(today())
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def on_get(self, conn, sender, path, iface, prop):
        return GLib.Variant("b", self.has_sensor) if prop == "HasSensor" else None

    def set_has_sensor(self, has):
        if has == self.has_sensor:
            return
        self.has_sensor = has
        if self.session:
            self.session.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                     GLib.Variant("(sa{sv}as)", (IFACE, {"HasSensor": GLib.Variant("b", has)}, [])))

    def emit_changed(self, day):
        if self.session:
            self.session.emit_signal(None, PATH, IFACE, "Changed",
                                     GLib.Variant("(su)", (day, self.store.days.get(day, 0))))

    def stop(self):
        if self.save_id:
            GLib.source_remove(self.save_id)
            self.save_id = 0
        self.save()
        if self.claimed:
            self.call_bridge("ReleaseSteps")
            self.claimed = False


def main():
    loop = GLib.MainLoop()
    try:
        system = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    except GLib.Error as e:
        print(f"plinius-steps: no system bus: {e.message}", file=sys.stderr)
        return 1
    daemon = Daemon(Store(FILE, boot_id()), Gio.Settings.new(SCHEMA), system, loop)
    owner = Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, daemon.on_session,
                             None, daemon.on_name_lost)
    for signum in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, lambda: loop.quit() or GLib.SOURCE_REMOVE)
    loop.run()
    daemon.stop()
    Gio.bus_unown_name(owner)
    return 0


if __name__ == "__main__":
    sys.exit(main())
