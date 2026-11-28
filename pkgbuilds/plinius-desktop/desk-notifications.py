#!/usr/bin/python3
"""Notifications at the bar's message icon.

desk-notifications.py --daemon runs while the desktop is up (plinius-desktop-session starts it).
Phosh shows the phone's notifications and has no list of them for others, so the daemon watches
the session bus as a monitor: each Notify call to the notification server and its answer (the
id), and NotificationClosed when one is gone (tapped or swiped away on the phone, or by its
app). It keeps them, newest first, with whether they were read, writes the number of unread
ones for the bar's icon and offers them on the session bus (org.plinius.DesktopNotifications).

Without --daemon it is the card at the icon: the notifications, marking them read, deleting
them (on the phone too) and a click opening the app that sent one.
"""
import json
import os
import sys
import time

import desk_common as common  # noqa: E402

_ = common._

PIDFILE = "plinius-desk-notifications.pid"
NAME = "org.plinius.DesktopNotifications"
PATH = "/org/plinius/DesktopNotifications"
SERVER = "org.freedesktop.Notifications"
SERVER_PATH = "/org/freedesktop/Notifications"
COUNT_FILE = os.path.join(common.SCREEN_DIR, "notifications-unread")
KEEP = 100  # the oldest beyond this are forgotten
SCROLL_FROM = 5     # more notifications than this scroll in the card
SCROLL_HEIGHT = 460

INTERFACE = """
<node>
  <interface name="org.plinius.DesktopNotifications">
    <method name="List"><arg type="s" direction="out"/></method>
    <method name="MarkRead"><arg type="u" name="id" direction="in"/></method>
    <method name="MarkAllRead"/>
    <method name="Remove"><arg type="u" name="id" direction="in"/></method>
    <method name="Clear"/>
    <signal name="Changed"/>
  </interface>
</node>
"""


def write_count(count, path=None):
    path = path or COUNT_FILE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w") as f:
        f.write(f"{count}\n")
    os.replace(path + ".new", path)


class Store:
    """The notifications the daemon keeps, by the server's id."""

    def __init__(self, on_change):
        self.items = {}
        self.on_change = on_change

    def add(self, nid, app, icon, summary, body, hints, now=None):
        if hints.get("transient"):
            return  # Phosh does not keep those either
        entry = hints.get("desktop-entry") or ""
        old = self.items.pop(nid, None)
        self.items[nid] = {"id": nid, "app": app or entry, "icon": icon or "", "entry": entry,
                           "summary": summary, "body": body,
                           "time": now if now is not None else time.time(), "read": False}
        if old is None:
            while len(self.items) > KEEP:
                self.items.pop(next(iter(self.items)))
        self.on_change()

    def remove(self, nid):
        if self.items.pop(nid, None) is not None:
            self.on_change()

    def mark_read(self, nid):
        item = self.items.get(nid)
        if item and not item["read"]:
            item["read"] = True
            self.on_change()

    def mark_all_read(self):
        unread = [item for item in self.items.values() if not item["read"]]
        for item in unread:
            item["read"] = True
        if unread:
            self.on_change()

    def unread(self):
        return sum(not item["read"] for item in self.items.values())

    def newest_first(self):
        return list(reversed(self.items.values()))


class Watcher:
    """Turns what the monitor sees into the store's changes: a Notify call is kept until its
    answer brings the id."""

    def __init__(self, store):
        self.store = store
        self.pending = {}  # (caller, serial) -> the call's arguments

    def call(self, caller, serial, args):
        app, replaces, icon, summary, body, _actions, hints, _timeout = args
        self.pending[(caller, serial)] = (app, icon, summary, body, hints)
        if len(self.pending) > 50:  # answers that never came
            self.pending.pop(next(iter(self.pending)))

    def answer(self, caller, reply_serial, body):
        call = self.pending.pop((caller, reply_serial), None)
        if call is not None and body:
            self.store.add(body[0], *call)

    def closed(self, nid):
        self.store.remove(nid)


class Daemon:
    def __init__(self, gio, glib):
        self.Gio, self.GLib = gio, glib
        self.bus = gio.bus_get_sync(gio.BusType.SESSION, None)
        self.store = Store(self.changed)
        self.watcher = Watcher(self.store)
        self.monitor = None
        write_count(0)

    def changed(self):
        write_count(self.store.unread())
        common.refresh_bar("notifications")
        self.bus.emit_signal(None, PATH, NAME, "Changed", None)

    # -- the monitor ---------------------------------------------------------------------

    def watch(self, owner):
        """A monitor connection for the server's answers (its unique name: owner), Notify calls
        and NotificationClosed; a new one when the server starts again."""
        Gio, GLib = self.Gio, self.GLib
        if self.monitor is not None:
            self.monitor.close_sync(None)
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                 | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
        self.monitor = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        self.monitor.add_filter(self.on_message)
        rules = [f"type='method_call',interface='{SERVER}',member='Notify'",
                 f"type='method_return',sender='{owner}'",
                 f"type='signal',sender='{owner}',interface='{SERVER}',member='NotificationClosed'"]
        self.monitor.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                               "org.freedesktop.DBus.Monitoring", "BecomeMonitor",
                               GLib.Variant("(asu)", (rules, 0)), None,
                               Gio.DBusCallFlags.NONE, -1, None)

    def on_message(self, _connection, message, incoming):
        """In GDBus's worker thread: hand over to the main loop, deliver nothing further. What
        this connection sends (BecomeMonitor) and the bus's own messages (its answer) go on."""
        if not incoming or message.get_sender() == "org.freedesktop.DBus":
            return message
        kind = message.get_message_type()
        Gio = self.Gio
        body = message.get_body()
        args = body.unpack() if body is not None else ()
        if kind == Gio.DBusMessageType.METHOD_CALL and message.get_member() == "Notify":
            self.GLib.idle_add(self.watcher.call, message.get_sender(), message.get_serial(), args)
        elif kind == Gio.DBusMessageType.METHOD_RETURN:
            self.GLib.idle_add(self.watcher.answer, message.get_destination(),
                               message.get_reply_serial(), args)
        elif kind == Gio.DBusMessageType.SIGNAL and message.get_member() == "NotificationClosed":
            self.GLib.idle_add(self.watcher.closed, args[0])
        return None

    # -- the service ---------------------------------------------------------------------

    def on_method(self, _connection, _sender, _path, _interface, method, params, invocation):
        GLib = self.GLib
        if method == "List":
            invocation.return_value(GLib.Variant("(s)", (json.dumps(self.store.newest_first()),)))
            return
        if method == "MarkRead":
            self.store.mark_read(params.unpack()[0])
        elif method == "MarkAllRead":
            self.store.mark_all_read()
        elif method in ("Remove", "Clear"):
            ids = [params.unpack()[0]] if method == "Remove" else list(self.store.items)
            for nid in ids:
                # Gone on the phone too; its NotificationClosed removes it here as well
                self.bus.call(SERVER, SERVER_PATH, SERVER, "CloseNotification",
                              GLib.Variant("(u)", (nid,)), None, self.Gio.DBusCallFlags.NONE,
                              -1, None, None)
                self.store.remove(nid)
        invocation.return_value(None)

    def run(self):
        Gio, GLib = self.Gio, self.GLib
        info = Gio.DBusNodeInfo.new_for_xml(INTERFACE).interfaces[0]
        self.bus.register_object(PATH, info, self.on_method, None, None)
        Gio.bus_own_name_on_connection(self.bus, NAME, Gio.BusNameOwnerFlags.NONE, None, None)
        Gio.bus_watch_name_on_connection(self.bus, SERVER, Gio.BusNameWatcherFlags.NONE,
                                         lambda _bus, _name, owner: self.watch(owner), None)
        loop = GLib.MainLoop()
        import signal
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, loop.quit)
        loop.run()
        try:
            os.unlink(COUNT_FILE)
        except OSError:
            pass


# ----- the card ---------------------------------------------------------------------------

def when(stamp, now=None):
    """The time of a notification: the hour today, else with the day."""
    now = now if now is not None else time.time()
    same_day = time.localtime(stamp)[:3] == time.localtime(now)[:3]
    return time.strftime("%H:%M" if same_day else "%d %b %H:%M", time.localtime(stamp))


def desktop_app_info():
    """GioUnix.DesktopAppInfo, where GLib moved it (2.86); Gio's before."""
    try:
        import gi
        gi.require_version("GioUnix", "2.0")
        from gi.repository import GioUnix
        return GioUnix.DesktopAppInfo
    except (ImportError, ValueError):
        from gi.repository import Gio
        return Gio.DesktopAppInfo


class NotificationsCard:
    def __init__(self, gtk, gio, glib, bus, app_info=None):
        self.Gtk, self.Gio, self.GLib, self.bus = gtk, gio, glib, bus
        self.app_info = app_info or gio.DesktopAppInfo

    def call(self, method, *args):
        """A method of the daemon; its answer, None when it is not there."""
        GLib = self.GLib
        params = GLib.Variant("(u)", args) if args else None
        try:
            reply = self.bus.call_sync(NAME, PATH, NAME, method, params, None,
                                       self.Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error as error:
            print("notifications:", error.message, flush=True)
            return None
        return reply.unpack() if reply is not None else ()

    def items(self):
        reply = self.call("List")
        return None if reply is None else json.loads(reply[0])

    def build(self, card):
        Gtk = self.Gtk
        actions = Gtk.Box(spacing=8)
        self.read_all = Gtk.Button(label=_("Mark all as read"))
        self.read_all.connect("clicked", lambda _b: self.act("MarkAllRead"))
        self.clear = Gtk.Button(label=_("Clear all"))
        self.clear.connect("clicked", lambda _b: self.act("Clear"))
        actions.pack_start(self.read_all, True, True, 0)
        actions.pack_start(self.clear, True, True, 0)
        card.pack_start(actions, False, False, 0)
        self.scroller = Gtk.ScrolledWindow()
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.scroller.add(self.list)
        card.pack_start(self.scroller, False, False, 0)
        self.refresh()

    def act(self, method, *args):
        self.call(method, *args)
        self.refresh()

    def refresh(self):
        Gtk = self.Gtk
        for child in self.list.get_children():
            self.list.remove(child)
        items = self.items()
        has = bool(items)
        # A few take their full height; more scroll. GTK 3 measured wrapped text too short for
        # a scrolled window that only follows its content's height
        many = len(items or []) > SCROLL_FROM
        self.scroller.set_policy(Gtk.PolicyType.NEVER,
                                 Gtk.PolicyType.AUTOMATIC if many else Gtk.PolicyType.NEVER)
        self.scroller.set_min_content_height(SCROLL_HEIGHT if many else 0)
        self.read_all.set_sensitive(has and any(not i["read"] for i in items))
        self.clear.set_sensitive(has)
        if items is None:
            self.list.pack_start(self.dim(_("Notifications are not available")), False, False, 0)
        elif not items:
            self.list.pack_start(self.dim(_("No notifications")), False, False, 0)
        for item in items or []:
            self.list.pack_start(self.row(item), False, False, 0)
        self.list.show_all()

    def dim(self, text):
        label = self.Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class("desk-dim")
        return label

    def icon(self, item):
        Gtk = self.Gtk
        if item["entry"]:
            info = self.app_info.new(item["entry"] + ".desktop")
            if info is not None and info.get_icon() is not None:
                return Gtk.Image.new_from_gicon(info.get_icon(), Gtk.IconSize.DND)
        name = item["icon"] if item["icon"] and "/" not in item["icon"] else \
            "preferences-system-notifications-symbolic"
        return Gtk.Image.new_from_icon_name(name, Gtk.IconSize.DND)

    def row(self, item):
        Gtk = self.Gtk
        row = Gtk.Box(spacing=8)
        row.get_style_context().add_class("desk-item")
        row.pack_start(self.icon(item), False, False, 0)
        # The text is a button: a click opens the app that sent it
        open_app = Gtk.Button()
        open_app.set_relief(Gtk.ReliefStyle.NONE)
        open_app.connect("clicked", self.on_open, item)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.pack_start(self.dim(f"{item['app']} · {when(item['time'])}"), False, False, 0)
        summary = Gtk.Label(label=item["summary"], xalign=0)
        summary.set_line_wrap(True)
        summary.set_max_width_chars(34)
        if not item["read"]:
            summary.get_style_context().add_class("desk-unread")
        text.pack_start(summary, False, False, 0)
        if item["body"]:
            body = Gtk.Label(label=item["body"], xalign=0)
            body.set_line_wrap(True)
            body.set_max_width_chars(34)
            body.set_lines(3)
            body.set_ellipsize(3)  # Pango.EllipsizeMode.END
            body.get_style_context().add_class("desk-dim")
            text.pack_start(body, False, False, 0)
        open_app.add(text)
        row.pack_start(open_app, True, True, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        if not item["read"]:
            read = self.small_button("object-select-symbolic", _("Mark as read"))
            read.connect("clicked", lambda _b: self.act("MarkRead", item["id"]))
            buttons.pack_start(read, False, False, 0)
        remove = self.small_button("window-close-symbolic", _("Delete"))
        remove.connect("clicked", lambda _b: self.act("Remove", item["id"]))
        buttons.pack_start(remove, False, False, 0)
        row.pack_start(buttons, False, False, 0)
        return row

    def small_button(self, icon, tooltip):
        Gtk = self.Gtk
        button = Gtk.Button()
        button.get_style_context().add_class("flat")
        button.set_tooltip_text(tooltip)
        button.add(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
        return button

    def on_open(self, _button, item):
        self.call("MarkRead", item["id"])
        if item["entry"]:
            common.start_in_scope(item["entry"], ["gtk-launch", item["entry"]])
        self.Gtk.main_quit()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from gi.repository import Gio, GLib
    if argv == ["--daemon"]:
        Daemon(Gio, GLib).run()
        return 0
    opened = common.open_card(PIDFILE, _("Notifications"))
    if opened is None:
        return 0
    window, card, _header, pidfile = opened
    from gi.repository import Gtk
    NotificationsCard(Gtk, Gio, GLib, Gio.bus_get_sync(Gio.BusType.SESSION, None),
                      desktop_app_info()).build(card)
    common.settings_buttons(card, [(_("Notification Settings"),
                                    ["gnome-control-center", "notifications"])])
    common.run_card(window, pidfile)
    return 0


if __name__ == "__main__":
    sys.exit(main())
