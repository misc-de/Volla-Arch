#!/usr/bin/python3 -I
"""Runs on the phone as root (plinius-busaudit.service, installed by tools/bus-audit.sh): writes
down which programs use oFono and ModemManager on the system bus and which Wayland clients bind
phoc's privileged globals, the inventory docs/PLAN-SANDBOX.md needs (B2 before the narrower oFono
rule, the phoc log week before enforce). It only watches: it sends nothing to oFono or
ModemManager and changes nothing.

Lines of $DIR/busaudit-<start>.txt:

  # start <ISO time> names=<watched bus names>
  N <ISO time> bus <name> <interface>.<member> uid=… label=… exe=… unit=…
                      a caller and method seen for the first time since this run started
  N <ISO time> wayland phoc <global> exe=… label=…
                      a client not on phoc's list binding a privileged global, first time
  C <ISO time> <count> <same key as N>
                      how often since the last C line (once an hour and at the end)
  # end <ISO time> <why>

Only who and what: no arguments (numbers, texts), no process ids. A path below /home is written
with "~" for the home directory. A caller gone before the bus told who it was is "gone".

The run ends by itself once the time in $DIR/until (epoch) has passed, also after a restart.
Lost bus or journal → exit status 1, systemd starts it again (Restart=on-failure).

--report FILE…  (on the PC) sums up the C lines of fetched logs per caller.

BUSAUDIT_DIR, BUSAUDIT_BUS, BUSAUDIT_NAMES, BUSAUDIT_JOURNAL, BUSAUDIT_FLUSH, BUSAUDIT_PROC and
BUSAUDIT_CHECK are for the tests.
"""

import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict

DIR = os.environ.get("BUSAUDIT_DIR", "/var/lib/plinius-busaudit")
NAMES = os.environ.get("BUSAUDIT_NAMES", "org.ofono org.freedesktop.ModemManager1").split()
JOURNAL = os.environ.get("BUSAUDIT_JOURNAL", "journalctl -f -n 0 -o cat _COMM=phoc")
FLUSH = float(os.environ.get("BUSAUDIT_FLUSH", "3600"))
CHECK = float(os.environ.get("BUSAUDIT_CHECK", "60"))
PROC = os.environ.get("BUSAUDIT_PROC", "/proc")

# phoc-plinius 0052 in mode log: "Client not on the list binds <global>: pid N, exe E, label L"
PHOC = re.compile(r"Client not on the list binds (\S+): pid -?\d+, exe (.*), label (.*?)\s*$")


def iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))


def word(text):
    """One field of a line: no whitespace inside, never empty."""
    return re.sub(r"\s+", "_", text.strip()) or "-"


def home_tilde(path):
    """A path in a home directory with "~" for it, so no user name lands in the log."""
    return re.sub(r"^/home/[^/]+(?=/|$)", "~", path)


def label_word(label):
    """"plinius.ai (enforce)" → "plinius.ai(enforce)"; the label as the bus or /proc has it."""
    if isinstance(label, (list, tuple)):  # "ay" as GLib.Variant.unpack() gives it
        label = bytes(label)
    if isinstance(label, (bytes, bytearray)):
        label = bytes(label).split(b"\0", 1)[0].decode("utf-8", "replace")
    return word(re.sub(r" \((\w+)\)$", r"(\1)", label.strip())) if label else "-"


def unit_of(cgroup_text):
    """The systemd unit of a process from /proc/PID/cgroup, a scope's running number taken off
    ("app-gnome-org.gnome.Calls-4711.scope" → "app-gnome-org.gnome.Calls.scope")."""
    for line in cgroup_text.splitlines():
        if line.startswith("0::"):
            last = line[3:].rstrip("/").rsplit("/", 1)[-1]
            return word(re.sub(r"-\d+\.scope$", ".scope", last)) if last else "-"
    return "-"


def process_identity(pid, uid, label, proc=PROC):
    """uid=… label=… exe=… unit=… of a bus peer; the label from the bus, else from /proc."""
    try:
        exe = home_tilde(os.readlink(f"{proc}/{pid}/exe"))
    except OSError:
        exe = "gone"
    try:
        with open(f"{proc}/{pid}/cgroup") as f:
            unit = unit_of(f.read())
    except OSError:
        unit = "-"
    if label is None:
        try:
            with open(f"{proc}/{pid}/attr/current", "rb") as f:
                label = f.read()
        except OSError:
            label = None
    return f"uid={uid} label={label_word(label)} exe={word(exe)} unit={unit}"


class Log:
    """The counts and the file they go to."""

    def __init__(self, path):
        self.path = path
        self.seen = set()
        self.counts = Counter()
        self.lock = threading.Lock()

    def write(self, line):
        with open(self.path, "a") as f:
            f.write(line + "\n")

    def count(self, key):
        with self.lock:
            if key not in self.seen:
                self.seen.add(key)
                self.write(f"N {iso()} {key}")
            self.counts[key] += 1

    def flush(self):
        with self.lock:
            now = iso()
            for key, n in sorted(self.counts.items()):
                self.write(f"C {now} {n} {key}")
            self.counts.clear()


def wayland_key(line):
    m = PHOC.search(line)
    if not m:
        return None
    return (f"wayland phoc {word(m.group(1))} exe={word(home_tilde(m.group(2)))} "
            f"label={label_word(m.group(3))}")


def expired():
    try:
        with open(os.path.join(DIR, "until")) as f:
            return time.time() >= int(f.read().strip() or 0)
    except (OSError, ValueError):
        return True


class Audit:
    def __init__(self, log):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.log = log
        self.loop = GLib.MainLoop()
        self.status = 0
        self.owners = {}            # unique name → watched name it owns
        self.who = {}               # unique name → identity
        self.pending = defaultdict(list)
        address = os.environ.get("BUSAUDIT_BUS") or Gio.dbus_address_get_for_bus_sync(
            Gio.BusType.SYSTEM, None)
        flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                 Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
        # One connection asks who a caller is, the other only watches: a monitor may not send
        self.bus = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        self.monitor = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        for c in (self.bus, self.monitor):
            c.set_exit_on_close(False)
            c.connect("closed", self.lost, "bus")
        self.bus.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                                  "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE,
                                  self.owner_changed)
        for name in NAMES:
            try:
                owner = self.call("GetNameOwner", "(s)", (name,))[0]
                self.owners[owner] = name
            except GLib.Error:
                pass
        self.monitor.add_filter(self.filter)
        # Every method call: a client may address the unique name of oFono or ModemManager
        self.monitor.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                               "org.freedesktop.DBus.Monitoring", "BecomeMonitor",
                               GLib.Variant("(asu)", (["type='method_call'"], 0)), None,
                               Gio.DBusCallFlags.NONE, -1, None)

    def call(self, member, sig, args):
        return self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                  "org.freedesktop.DBus", member, self.GLib.Variant(sig, args),
                                  None, self.Gio.DBusCallFlags.NONE, 5000, None).unpack()

    def filter(self, connection, message, incoming):
        # GDBus's worker thread: hand over to the main loop, and drop it, so that GDBus never
        # answers a call meant for someone else (the bus would end the monitor for it)
        # (its own BecomeMonitor goes out through here too)
        if not incoming or message.get_message_type() != self.Gio.DBusMessageType.METHOD_CALL:
            return message
        self.GLib.idle_add(self.method_call, message.get_sender(), message.get_destination(),
                           message.get_interface(), message.get_member())
        return None

    def method_call(self, sender, destination, interface, member):
        name = destination if destination in NAMES else self.owners.get(destination)
        if name and sender:
            method = f"{word(interface or '-')}.{word(member or '-')}"
            if sender in self.who:
                self.log.count(f"bus {name} {method} {self.who[sender]}")
            else:
                first = not self.pending[sender]
                self.pending[sender].append((name, method))
                if first:
                    self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                  "org.freedesktop.DBus", "GetConnectionCredentials",
                                  self.GLib.Variant("(s)", (sender,)), None,
                                  self.Gio.DBusCallFlags.NONE, 5000, None, self.credentials, sender)
        return False

    def credentials(self, bus, result, sender):
        try:
            creds = bus.call_finish(result).unpack()[0]
        except self.GLib.Error:
            who = "uid=? label=- exe=gone unit=-"
        else:
            who = process_identity(creds.get("ProcessID", 0), creds.get("UnixUserID", "?"),
                                   creds.get("LinuxSecurityLabel"))
        self.who[sender] = who
        for name, method in self.pending.pop(sender, []):
            self.log.count(f"bus {name} {method} {who}")

    def owner_changed(self, bus, sender, path, interface, signal_name, params):
        name, old, new = params.unpack()
        if name in NAMES:
            self.owners.pop(old, None)
            if new:
                self.owners[new] = name
        elif name.startswith(":") and not new and name not in self.pending:
            self.who.pop(name, None)

    def journal(self, cmd):
        """Follows phoc's lines; started again if journalctl ends."""
        while True:
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, errors="replace")
            except OSError:
                self.GLib.idle_add(self.lost, None, False, None, "journal")
                return
            for line in p.stdout:
                key = wayland_key(line)
                if key:
                    self.log.count(key)
            p.wait()
            time.sleep(10)

    def lost(self, connection, remote, error, what):
        if self.loop.is_running():
            self.status = 1
            self.end(f"lost {what}")
        return False

    def tick(self):
        if expired():
            self.end("until reached")
            return False
        return True

    def flush(self):
        self.log.flush()
        return True

    def end(self, why):
        self.log.flush()
        self.log.write(f"# end {iso()} {why}")
        self.loop.quit()
        return False

    def run(self):
        GLib = self.GLib
        try:
            from gi.repository import GLibUnix
            unix_signal_add = GLibUnix.signal_add
        except ImportError:  # PyGObject before 3.52
            unix_signal_add = GLib.unix_signal_add
        threading.Thread(target=self.journal, args=(shlex.split(JOURNAL),), daemon=True).start()
        GLib.timeout_add(int(FLUSH * 1000), self.flush)
        GLib.timeout_add(int(CHECK * 1000), self.tick)
        for sig in (signal.SIGTERM, signal.SIGINT):
            unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self.end, "stopped")
        self.loop.run()
        return self.status


def main():
    if expired():
        print("busaudit: no time left in", os.path.join(DIR, "until"), "- nothing to do")
        return 0
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    log = Log(os.path.join(DIR, time.strftime("busaudit-%Y%m%d-%H%M%S.txt")))
    log.write(f"# start {iso()} names={','.join(NAMES)}")
    try:
        audit = Audit(log)
    except Exception as e:  # no bus, monitoring refused: systemd tries again
        log.write(f"# end {iso()} cannot watch the bus: {type(e).__name__}")
        print("busaudit:", e, file=sys.stderr)
        return 1
    return audit.run()


def report(paths, out=sys.stdout):
    """Per kind and caller: how often each method or global, first seen when."""
    counts, first, runs = Counter(), {}, 0
    for path in paths:
        with open(path) as f:
            for line in f:
                line = line.rstrip("\n")
                parts = line.split(" ", 3)
                if parts[0] == "#" and parts[1:2] == ["start"]:
                    runs += 1
                elif parts[0] == "N" and len(parts) == 4:
                    first.setdefault(line.split(" ", 2)[2], parts[1])
                elif parts[0] == "C" and len(parts) == 4 and parts[2].isdigit():
                    counts[parts[3]] += int(parts[2])
    for key in first:
        counts.setdefault(key, 0)
    print(f"{len(paths)} files, {runs} runs, {len(counts)} callers and methods", file=out)
    groups = defaultdict(list)
    for key, n in counts.items():
        kind, target, what, who = (key.split(" ", 3) + ["", "", ""])[:4]
        groups[(kind, target, who)].append((n, what, first.get(key, "-")))
    for (kind, target, who), rows in sorted(groups.items(), key=lambda g: -sum(r[0] for r in g[1])):
        print(f"\n{kind} {target}  {who}", file=out)
        for n, what, seen in sorted(rows, key=lambda r: (-r[0], r[1])):
            print(f"  {n:>8}  {what}  (first {seen})", file=out)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--report"]:
        sys.exit(report(sys.argv[2:]))
    sys.exit(main())
