#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""plinius-auracast-daemon: Share Audio, the phone as an Auracast (Bluetooth LE Audio) broadcast.

Anyone nearby with an Auracast receiver (LE Audio earbuds, hearing aids, speakers) can listen to
what the phone plays, without pairing. The sound goes out as LC3 over BlueZ's broadcast source
(BAP), which PipeWire's Bluetooth monitor offers with the role bap_bcast_source and a
bluez5.bcast_source.config. Both are read only when WirePlumber starts: Start() writes them as a
WirePlumber fragment and restarts WirePlumber, Stop() removes the fragment and restarts it again.
The broadcast's output (bluez_output.00_00_00_00_00_00.*) becomes the default output, so what
plays goes there; it broadcasts only while something plays.

A broadcast has a password (Broadcast Code) by default: 8 characters, new at every start, never
stored. Without it ("public" in org.plinius.auracast) anyone in range hears along. The fragment
holds the password while the broadcast runs (0600); it is removed at Stop(), when this daemon
starts, and before WirePlumber starts at login (plinius-auracast-clean.service), so a broadcast
never comes back by itself.

The broadcast ends with Stop(), after five minutes in which nothing played, and when Bluetooth is
switched off (airplane mode). After it, the output chosen before is the default again.

On the session bus as org.plinius.Auracast: Start(), Stop(), NewCode() (a new password, which
restarts a running broadcast), the properties Available (Bluetooth on and BlueZ with the ISO
socket), Active, Code and Quality, and PropertiesChanged.
"""

import json
import os
import secrets
import signal
import subprocess
import sys

from gi.repository import Gio, GLib

NAME, PATH, IFACE = "org.plinius.Auracast", "/org/plinius/Auracast", "org.plinius.Auracast"
SCHEMA = "org.plinius.auracast"
ERROR = "org.plinius.Auracast.Error"
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
STATE_HOME = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
FRAGMENT = os.path.join(CONFIG_HOME, "wireplumber", "wireplumber.conf.d", "90-plinius-auracast.conf")
DEFAULT_NODES = os.path.join(STATE_HOME, "wireplumber", "default-nodes")
# BlueZ' experimental ISO socket (bluetoothd --kernel, device-volla-ansuz)
ISO_SOCKET = "6fbaf188-05e0-496a-9885-d6ddfdb4e03e"
ADAPTER = "/org/bluez/hci0"
NODE_PREFIX = "bluez_output.00_00_00_00_00_00."
# The roles of device-volla-ansuz' 50-plinius-audio.conf and the broadcast source: an array of
# a fragment replaces the one before
ROLES = ["a2dp_source", "hfp_ag", "hsp_ag", "bap_bcast_source"]
# Public Broadcast Profile: standard quality (24 kHz) every receiver plays, mono so that both
# earbuds of a pair play it; high quality is 48 kHz stereo, in one BIS (6.1 makes one BIS per BIG)
QUALITIES = {
    "standard": {"qos_preset": "24_2_1", "audio_channel_allocation": 0},
    "high": {"qos_preset": "48_4_1", "audio_channel_allocation": 3},
}
# Without ambiguous characters (0/O, 1/I/L), to type on a receiver's app
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
SILENCE = 300  # seconds without playing before the broadcast ends
CHECK = 30  # seconds between the checks of the output
NODE_WAIT = 10  # seconds for WirePlumber to bring the output

XML = """
<node>
  <interface name='org.plinius.Auracast'>
    <method name='Start'/>
    <method name='Stop'/>
    <method name='NewCode'/>
    <property name='Available' type='b' access='read'/>
    <property name='Active' type='b' access='read'/>
    <property name='Code' type='s' access='read'/>
    <property name='Quality' type='s' access='read'/>
  </interface>
</node>
"""


class Failure(Exception):
    """A method call that fails, with the D-Bus error name's last part."""

    def __init__(self, name, text):
        super().__init__(text)
        self.name = name


def new_code():
    return "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LENGTH))


def fragment_text(code, quality):
    """The WirePlumber fragment of a broadcast (SPA-JSON, which takes JSON)."""
    big = {"encryption": bool(code), "broadcast_code": code, "sync_factor": 2,
           "bis": [dict(QUALITIES.get(quality, QUALITIES["standard"]))]}
    props = {"bluez5.roles": ROLES, "bluez5.bcast_source.config": [big]}
    return ("# Written by plinius-auracast while audio is shared; removed when it stops\n"
            "monitor.bluez.properties = " + json.dumps(props, indent=2) + "\n")


def write_private(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def remove(path):
    """True when there was a file to remove."""
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def configured_sink(path=None):
    """The output chosen as default before (WirePlumber's state), or None."""
    try:
        with open(path or DEFAULT_NODES) as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key == "default.configured.audio.sink" and value:
                    return value
    except OSError:
        pass
    return None


def broadcast_node(dump):
    """(id, state, serial) of the broadcast's output in pw-dump's objects, or None. The serial
    tells a new output from the one of the WirePlumber before (ids are taken again)."""
    for obj in dump:
        info = obj.get("info") or {}
        props = info.get("props") or {}
        name = props.get("node.name") or ""
        if obj.get("type") == "PipeWire:Interface:Node" and name.startswith(NODE_PREFIX):
            return obj.get("id"), info.get("state"), props.get("object.serial")
    return None


def has_default_metadata(dump):
    """WirePlumber is up: its metadata "default" is there."""
    return any(obj.get("type") == "PipeWire:Interface:Metadata"
               and ((obj.get("props") or {}).get("metadata.name") == "default") for obj in dump)


def wait_until(test, timeout):
    """The first true result of test() within timeout seconds, else None."""
    for _ in range(int(timeout * 4)):
        result = test()
        if result:
            return result
        GLib.usleep(250000)
    return None


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=15)


def pw_dump():
    try:
        r = run("pw-dump")
        return json.loads(r.stdout) if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


class Auracast:
    def __init__(self, session, system, settings, loop=None):
        self.session, self.system, self.settings, self.loop = session, system, settings, loop
        self.active = False
        self.code = ""
        self.previous_sink = None
        self.silent = 0
        self.check_id = 0
        self.available = self.read_available()
        self.registration = 0
        system.signal_subscribe("org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                ADAPTER, None, Gio.DBusSignalFlags.NONE, self.on_adapter)
        settings.connect("changed::quality", self.on_quality)
        settings.connect("changed::public", self.on_public)
        # A fragment left behind (a crash): no broadcast without a Start()
        if remove(FRAGMENT):
            self.restart_wireplumber()

    # --- state -------------------------------------------------------------------------------

    def read_available(self):
        try:
            reply = self.system.call_sync(
                "org.bluez", ADAPTER, "org.freedesktop.DBus.Properties", "GetAll",
                GLib.Variant("(s)", ("org.bluez.Adapter1",)), GLib.VariantType("(a{sv})"),
                Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error:
            return False
        props = reply.unpack()[0]
        return bool(props.get("Powered")) and ISO_SOCKET in (props.get("ExperimentalFeatures") or [])

    def on_adapter(self, _conn, _sender, _path, _iface, _signal, params):
        iface, changed, _ = params.unpack()
        if iface != "org.bluez.Adapter1":
            return
        if "Powered" in changed or "ExperimentalFeatures" in changed:
            self.set_available(self.read_available())

    def set_available(self, available):
        if available != self.available:
            self.available = available
            self.emit({"Available": GLib.Variant("b", available)})
        if not available and self.active:
            self.stop()

    def quality(self):
        value = self.settings.get_string("quality")
        return value if value in QUALITIES else "standard"

    def on_quality(self, _settings, _key):
        self.emit({"Quality": GLib.Variant("s", self.quality())})
        # A running broadcast takes the new quality at once
        if self.active:
            self.start(self.code)

    def on_public(self, _settings, _key):
        # A running broadcast gets a password or loses it at once
        if self.active:
            self.start()

    # --- WirePlumber -------------------------------------------------------------------------

    def restart_wireplumber(self):
        try:
            self.session.call_sync(
                "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
                "RestartUnit", GLib.Variant("(ss)", ("wireplumber.service", "replace")),
                GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 10000, None)
            return True
        except GLib.Error as e:
            print(f"Restarting WirePlumber failed: {e.message}", file=sys.stderr)
            return False

    def wait_for_node(self, old=None):
        """The broadcast's output of the new WirePlumber, unmuted (it comes muted); None after
        NODE_WAIT seconds. old: the output before the restart."""
        def new():
            node = broadcast_node(pw_dump())
            return node if node and (old is None or node[2] != old[2]) else None
        node = wait_until(new, NODE_WAIT)
        if node:
            run("wpctl", "set-mute", str(node[0]), "0")
        return node

    def restore_sink(self):
        """The output chosen before the broadcast, once the WirePlumber without it is up (the
        broadcast's output took its place in WirePlumber's state)."""
        name = self.previous_sink
        self.previous_sink = None
        if not name or name.startswith(NODE_PREFIX):
            return
        def ready():
            dump = pw_dump()
            return broadcast_node(dump) is None and has_default_metadata(dump)
        if wait_until(ready, NODE_WAIT):
            run("pw-metadata", "-n", "default", "0", "default.configured.audio.sink",
                json.dumps({"name": name}), "Spa:String:JSON")

    # --- the broadcast -----------------------------------------------------------------------

    def start(self, code=None):
        """code: keep this password (a restart); None: a new one, or none when public."""
        if not self.available:
            raise Failure("Unavailable", "Bluetooth is off")
        if code is None:
            code = "" if self.settings.get_boolean("public") else new_code()
        old = None
        if self.active:
            old = broadcast_node(pw_dump())
        else:
            self.previous_sink = configured_sink()
        write_private(FRAGMENT, fragment_text(code, self.quality()))
        if not self.restart_wireplumber() or self.wait_for_node(old) is None:
            remove(FRAGMENT)
            self.restart_wireplumber()
            self.restore_sink()
            self.set_active(False, "")
            raise Failure("Failed", "The broadcast did not start")
        self.silent = 0
        if not self.check_id:
            self.check_id = GLib.timeout_add_seconds(CHECK, self.check)
        self.set_active(True, code)

    def stop(self):
        if self.check_id:
            GLib.source_remove(self.check_id)
            self.check_id = 0
        removed = remove(FRAGMENT)
        if removed or self.active:
            self.restart_wireplumber()
            self.restore_sink()
        self.set_active(False, "")

    def check(self):
        """Every CHECK seconds while active: the end after SILENCE seconds without playing."""
        node = broadcast_node(pw_dump())
        if node is None:
            # WirePlumber lost it (a crash): nothing broadcasts any more
            self.check_id = 0
            self.stop()
            return GLib.SOURCE_REMOVE
        self.silent = 0 if node[1] == "running" else self.silent + CHECK
        if self.silent >= SILENCE:
            self.check_id = 0
            self.stop()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def set_active(self, active, code):
        changed = {}
        if active != self.active:
            self.active = active
            changed["Active"] = GLib.Variant("b", active)
        if code != self.code:
            self.code = code
            changed["Code"] = GLib.Variant("s", code)
        if changed:
            self.emit(changed)

    # --- D-Bus -------------------------------------------------------------------------------

    def register(self, conn):
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        self.registration = conn.register_object(PATH, node.interfaces[0], self.on_call, self.on_get, None)

    def emit(self, changed):
        self.session.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                 GLib.Variant("(sa{sv}as)", (IFACE, changed, [])))

    def on_get(self, _conn, _sender, _path, _iface, prop):
        return {
            "Available": GLib.Variant("b", self.available),
            "Active": GLib.Variant("b", self.active),
            "Code": GLib.Variant("s", self.code),
            "Quality": GLib.Variant("s", self.quality()),
        }.get(prop)

    def on_call(self, _conn, _sender, _path, _iface, method, _params, invocation):
        try:
            if method == "Start":
                if not self.active:
                    self.start()
            elif method == "Stop":
                self.stop()
            elif method == "NewCode":
                # Only a broadcast with a password gets a new one
                if self.active and self.code:
                    self.start()
            invocation.return_value(None)
        except Failure as e:
            invocation.return_dbus_error(f"{ERROR}.{e.name}", str(e))


def main():
    loop = GLib.MainLoop()
    session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    daemon = Auracast(session, system, Gio.Settings.new(SCHEMA), loop)
    daemon.register(session)

    def quit_():
        daemon.stop()
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_)
    Gio.bus_own_name_on_connection(session, NAME, Gio.BusNameOwnerFlags.NONE, None, lambda *_: loop.quit())
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
