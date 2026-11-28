#!/usr/bin/python3
"""Bluetooth at the bar's Bluetooth icon: on or off, the known (paired) devices, which of them
are connected, and connecting or disconnecting each one; several can be connected at once, as
the devices allow. Pairing a new device is in GNOME Settings, the button at the foot. A click on
the icon again or next to the card closes it."""
import sys

import desk_common as common  # noqa: E402

_ = common._

PIDFILE = "plinius-desk-bluetooth.pid"
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
BATTERY = "org.bluez.Battery1"
PROPERTIES = "org.freedesktop.DBus.Properties"
# Connecting takes a while (BlueZ tries each profile); it answers when done or failed
CONNECT_TIMEOUT_MS = 30000
NOISE = {"RSSI", "TxPower", "ManufacturerData", "ServiceData"}


def adapter(objects):
    """(path, properties) of the first adapter, (None, {}) without one."""
    for path, interfaces in sorted(objects.items()):
        if ADAPTER in interfaces:
            return path, interfaces[ADAPTER]
    return None, {}


def known_devices(objects):
    """The paired devices: [(path, name, icon, connected, battery or None)], connected first."""
    devices = []
    for path, interfaces in objects.items():
        props = interfaces.get(DEVICE)
        if not props or not (props.get("Paired") or props.get("Bonded")):
            continue
        name = props.get("Alias") or props.get("Name") or props.get("Address", "")
        icon = (props.get("Icon") or "bluetooth-active") + "-symbolic"
        battery = interfaces.get(BATTERY, {}).get("Percentage")
        devices.append((path, name, icon, bool(props.get("Connected")), battery))
    return sorted(devices, key=lambda d: (not d[3], d[1].lower()))


def status(connected, battery, busy=None, failed=False):
    if busy:
        return busy
    if failed:
        return _("Could not connect")
    if not connected:
        return _("Not connected")
    if battery is None:
        return _("Connected")
    return _("Connected · battery %d %%") % battery


class BluetoothCard:
    """The card's content; bus calls go through self.bus (Gio.DBusConnection)."""

    def __init__(self, gtk, gio, glib, bus):
        self.Gtk, self.Gio, self.GLib, self.bus = gtk, gio, glib, bus
        self.busy = {}       # path -> what it is doing now ("Connecting…")
        self.failed = set()  # paths whose last connection failed
        self.updating = False
        self.objects = {}

    def load(self):
        try:
            reply = self.bus.call_sync(BLUEZ, "/", "org.freedesktop.DBus.ObjectManager",
                                       "GetManagedObjects", None, None,
                                       self.Gio.DBusCallFlags.NONE, 3000, None)
            self.objects = reply.unpack()[0]
        except self.GLib.Error:
            self.objects = {}

    def build(self, card, header):
        Gtk = self.Gtk
        self.switch = Gtk.Switch()
        self.switch.set_valign(Gtk.Align.CENTER)
        self.switch.connect("notify::active", self.on_switch)
        header.pack_start(self.switch, False, False, 0)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.pack_start(self.list, False, False, 0)
        # Connections, batteries and the switch as they change
        self.bus.signal_subscribe(BLUEZ, PROPERTIES, "PropertiesChanged", None, None,
                                  self.Gio.DBusSignalFlags.NONE, self.on_changed)
        self.bus.signal_subscribe(BLUEZ, "org.freedesktop.DBus.ObjectManager", None, "/", None,
                                  self.Gio.DBusSignalFlags.NONE, self.on_changed)
        self.refresh()

    def on_changed(self, _bus, _sender, _path, _interface, signal, params):
        if signal == "PropertiesChanged":
            interface, changed, _invalidated = params.unpack()
            # Signal strengths change all the time while Settings searches: nothing shown here
            if interface not in (ADAPTER, DEVICE, BATTERY) or set(changed) <= NOISE:
                return
        self.refresh()

    def refresh(self):
        Gtk = self.Gtk
        self.load()
        path, props = adapter(self.objects)
        powered = bool(props.get("Powered"))
        self.updating = True
        self.switch.set_active(powered)
        self.switch.set_sensitive(path is not None)
        self.updating = False
        for child in self.list.get_children():
            self.list.remove(child)
        if path is None:
            self.list.pack_start(self.dim(_("No Bluetooth adapter")), False, False, 0)
        elif not powered:
            self.list.pack_start(self.dim(_("Bluetooth is off")), False, False, 0)
        else:
            devices = known_devices(self.objects)
            if not devices:
                self.list.pack_start(self.dim(_("No known devices")), False, False, 0)
            for device in devices:
                self.list.pack_start(self.row(*device), False, False, 0)
        self.list.show_all()

    def dim(self, text):
        label = self.Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class("desk-dim")
        return label

    def row(self, path, name, icon, connected, battery):
        Gtk = self.Gtk
        row = Gtk.Box(spacing=10)
        row.get_style_context().add_class("desk-item")
        row.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DND), False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title = Gtk.Label(label=name, xalign=0)
        title.set_ellipsize(3)  # Pango.EllipsizeMode.END
        if connected:
            title.get_style_context().add_class("desk-unread")
        text.pack_start(title, False, False, 0)
        text.pack_start(self.dim(status(connected, battery, self.busy.get(path),
                                        path in self.failed)), False, False, 0)
        row.pack_start(text, True, True, 0)
        button = Gtk.Button(label=_("Disconnect") if connected else _("Connect"))
        button.set_valign(Gtk.Align.CENTER)
        button.set_sensitive(path not in self.busy)
        button.connect("clicked", self.on_connect, path, not connected)
        row.pack_start(button, False, False, 0)
        return row

    def on_connect(self, _button, path, connect):
        """Connects or disconnects one device; the others stay as they are."""
        self.busy[path] = _("Connecting…") if connect else _("Disconnecting…")
        self.failed.discard(path)
        self.refresh()

        def done(bus, result):
            self.busy.pop(path, None)
            try:
                bus.call_finish(result)
            except self.GLib.Error as error:
                print("bluetooth:", error.message, flush=True)
                if connect:
                    self.failed.add(path)
            self.refresh()
            common.refresh_bar("bluetooth")

        self.bus.call(BLUEZ, path, DEVICE, "Connect" if connect else "Disconnect", None, None,
                      self.Gio.DBusCallFlags.NONE, CONNECT_TIMEOUT_MS, None, done)

    def on_switch(self, switch, _pspec):
        if self.updating:
            return
        path, _props = adapter(self.objects)
        if path is None:
            return
        try:
            self.bus.call_sync(BLUEZ, path, PROPERTIES, "Set",
                               self.GLib.Variant("(ssv)", (ADAPTER, "Powered",
                                                           self.GLib.Variant("b", switch.get_active()))),
                               None, self.Gio.DBusCallFlags.NONE, 5000, None)
        except self.GLib.Error as error:
            # Blocked by rfkill (airplane mode), for instance
            print("bluetooth power:", error.message, flush=True)
        self.refresh()
        common.refresh_bar("bluetooth")


def main():
    opened = common.open_card(PIDFILE, _("Bluetooth"))
    if opened is None:
        return
    window, card, header, pidfile = opened
    from gi.repository import Gio, GLib, Gtk
    BluetoothCard(Gtk, Gio, GLib, Gio.bus_get_sync(Gio.BusType.SYSTEM, None)).build(card, header)
    common.settings_buttons(card, [(_("Bluetooth Settings"), ["gnome-control-center", "bluetooth"])])
    common.run_card(window, pidfile)


if __name__ == "__main__":
    sys.exit(main())
