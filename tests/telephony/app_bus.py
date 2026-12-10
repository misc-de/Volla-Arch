# A session bus of the test's own and a C harness on it as a GApplication: for the tests of what
# Chatty and GNOME Calls do when another program asks them over D-Bus (test_chatty_send_sms.py,
# test_calls_dial_from_outside.py). The test talks to the harness through its own connection,
# the harness prints what it was made to do.

import shutil
import signal
import subprocess
import time

import pytest
from gi.repository import Gio, GLib


class Bus:
    """A dbus-daemon of the test's own: its socket in tmp, nothing activatable."""

    def __init__(self, d):
        if shutil.which("dbus-daemon") is None:
            pytest.skip("no dbus-daemon")
        conf = d / "bus.conf"
        conf.write_text(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={d / "bus"}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
""")
        self.proc = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork", "--print-address"],
                                     stdout=subprocess.PIPE, text=True,
                                     env={"PATH": "/usr/bin:/bin", "HOME": str(d)})
        self.address = self.proc.stdout.readline().strip()
        assert self.address.startswith("unix:"), "dbus-daemon gave no address"
        self.conn = Gio.DBusConnection.new_for_address_sync(
            self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
            Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)

    def call(self, name, path, iface, method, args=None, timeout=10000):
        r = self.conn.call_sync(name, path, iface, method, args, None, Gio.DBusCallFlags.NO_AUTO_START,
                                timeout, None)
        return r.unpack() if r is not None else None

    def owned(self, name):
        return self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                         "NameHasOwner", GLib.Variant("(s)", (name,)))[0]

    def stop(self):
        self.conn.close_sync(None)
        self.proc.send_signal(signal.SIGTERM)
        self.proc.wait(timeout=10)


def remote_error(e):
    """The D-Bus error name of a failed call."""
    return Gio.DBusError.get_remote_error(e)


class App:
    """The harness running as application app_id on the bus, until events() ends it. started: the
    lines it prints on its own start, before anything is asked of it."""

    def __init__(self, bus, program, app_id, tmp_path, started=(), **env):
        self.bus, self.app_id, self.started = bus, app_id, list(started)
        self.path = "/" + app_id.replace(".", "/")
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address,
                    "HARNESS_APP_ID": app_id, "HARNESS_SERVE": "1", **env}
        self.program = program
        self.proc = subprocess.Popen([str(program)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=self.env)
        deadline = time.monotonic() + 10
        while not bus.owned(app_id):
            assert self.proc.poll() is None, self.proc.stderr.read()
            assert time.monotonic() < deadline, "the harness did not come onto the bus"
            time.sleep(0.02)

    def call(self, iface, method, args=None):
        return self.bus.call(self.app_id, self.path, iface, method, args)

    def second(self, *args):
        """Another start of the program with these arguments: it hands them to the running one."""
        env = {k: v for k, v in self.env.items() if k != "HARNESS_SERVE"}
        r = subprocess.run([str(self.program), *args], capture_output=True, text=True, env=env, timeout=30)
        assert r.returncode == 0, r.stderr
        assert r.stdout == "", "the second start did the work itself"

    def events(self):
        self.proc.send_signal(signal.SIGTERM)
        out, err = self.proc.communicate(timeout=10)
        assert self.proc.returncode == 0, err
        lines = out.splitlines()
        assert lines[:len(self.started)] == self.started
        return lines[len(self.started):]


def run_local(program, bus, app_id, tmp_path, *args, **env):
    """The program as the first and only instance with these arguments; what it printed."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address,
           "HARNESS_APP_ID": app_id, **env}
    r = subprocess.run([str(program), *args], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()
