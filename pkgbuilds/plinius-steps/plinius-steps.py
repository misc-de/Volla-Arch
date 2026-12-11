#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Steps: the steps of today against a daily goal, and of the last seven days.

The counting is plinius-steps-daemon's (org.plinius.Steps1 on the session bus, started by D-Bus
when it is not running yet): GetDays gives the days, the signal Changed each new count, the
property HasSensor whether there is a step counter. The switch and the goal are the keys count and
goal of org.plinius.steps. The steps stay on the phone; the history can be cleared here.
"""

import datetime
import gettext
import locale
import math
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

APP_ID = "org.plinius.Steps"
STEPS = ("org.plinius.Steps1", "/org/plinius/Steps1", "org.plinius.Steps1")
SCHEMA = "org.plinius.steps"
WEEK = 7
_ = gettext.translation("plinius-steps", fallback=True).gettext


def number(n):
    """n with the locale's digit grouping."""
    return locale.format_string("%d", n, grouping=True)


def week(days, end):
    """The last WEEK days up to end (a date), oldest first: [(date, steps)]."""
    return [(d, days.get(d.isoformat(), 0)) for d in (end - datetime.timedelta(i) for i in range(WEEK - 1, -1, -1))]


def weekday(d):
    """The short name of d's weekday in the user's language."""
    return GLib.DateTime.new_local(d.year, d.month, d.day, 0, 0, 0).format("%a")


def remaining_text(steps, goal):
    if steps >= goal:
        return _("Goal reached")
    return _("{steps} to go").format(steps=number(goal - steps))


# --- drawing (cairo) ---------------------------------------------------------------------------------------
def draw_ring(cr, width, height, fraction, track, accent):
    """The goal as a ring: the part reached in accent, the rest as a faint track."""
    line = max(8.0, min(width, height) * 0.08)
    r = min(width, height) / 2 - line / 2
    cx, cy = width / 2, height / 2
    cr.set_line_width(line)
    cr.set_line_cap(1)  # round
    cr.set_source_rgba(track.red, track.green, track.blue, 0.12)
    cr.arc(cx, cy, r, 0, 2 * math.pi)
    cr.stroke()
    fraction = max(0.0, min(1.0, fraction))
    if fraction > 0:
        cr.set_source_rgba(accent.red, accent.green, accent.blue, 1.0)
        start = -math.pi / 2
        cr.arc(cx, cy, r, start, start + 2 * math.pi * fraction)
        cr.stroke()


def draw_bars(cr, width, height, values, goal, track, accent):
    """One bar per day, scaled to the highest of the days and the goal, the goal as a line; days that
    reached it in accent, the others faint."""
    if not values:
        return
    top = max(max(values), goal, 1)
    slot = width / len(values)
    bar = min(slot * 0.55, 28.0)
    for i, v in enumerate(values):
        h = height * v / top
        x = i * slot + (slot - bar) / 2
        if v >= goal:
            cr.set_source_rgba(accent.red, accent.green, accent.blue, 1.0)
        else:
            cr.set_source_rgba(track.red, track.green, track.blue, 0.35)
        radius = min(bar / 2, h)
        if h > 0:
            cr.new_sub_path()
            cr.arc(x + radius, height - h + radius, radius, math.pi, 1.5 * math.pi)
            cr.arc(x + bar - radius, height - h + radius, radius, 1.5 * math.pi, 2 * math.pi)
            cr.line_to(x + bar, height)
            cr.line_to(x, height)
            cr.close_path()
            cr.fill()
    y = height - height * goal / top
    cr.set_source_rgba(track.red, track.green, track.blue, 0.4)
    cr.set_line_width(1.0)
    cr.set_dash([4.0, 4.0])
    cr.move_to(0, y)
    cr.line_to(width, y)
    cr.stroke()


# --- the window ----------------------------------------------------------------------------------------------
class Window(Adw.ApplicationWindow):
    def __init__(self, app, settings, bus):
        super().__init__(application=app, title=_("Steps"), default_width=380, default_height=720)
        self.settings, self.bus = settings, bus
        self.days, self.goal, self.today = {}, settings.get_uint("goal"), datetime.date.today()

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append(_("_Preferences"), "app.preferences")
        menu.append(_("_Clear History…"), "app.clear")
        menu.append(_("_About Steps"), "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text=_("Main Menu")))
        view.add_top_bar(header)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self.build_steps(), "steps")
        off = Adw.StatusPage(icon_name="org.plinius.Steps-symbolic", title=_("Step Counting Is Off"),
                             description=_("Turn it on to count your steps. They stay on this phone."))
        button = Gtk.Button(label=_("_Turn On"), use_underline=True, halign=Gtk.Align.CENTER)
        button.add_css_class("pill")
        button.add_css_class("suggested-action")
        button.connect("clicked", lambda _b: self.settings.set_boolean("count", True))
        off.set_child(button)
        self.stack.add_named(off, "off")
        self.stack.add_named(Adw.StatusPage(icon_name="org.plinius.Steps-symbolic", title=_("No Step Counter"),
                                            description=_("Steps cannot be counted on this phone right now.")),
                             "none")
        view.set_content(self.stack)
        self.set_content(view)

        settings.connect("changed", self.on_setting)
        bus.signal_subscribe(STEPS[0], STEPS[2], "Changed", STEPS[1], None, Gio.DBusSignalFlags.NONE,
                             self.on_changed)
        bus.signal_subscribe(STEPS[0], "org.freedesktop.DBus.Properties", "PropertiesChanged", STEPS[1], None,
                             Gio.DBusSignalFlags.NONE, lambda *_a: self.refresh())
        # Past midnight a new day begins
        GLib.timeout_add_seconds(60, self.on_minute)
        self.refresh()

    def build_steps(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        overlay = Gtk.Overlay(halign=Gtk.Align.CENTER)
        self.ring = Gtk.DrawingArea(content_width=240, content_height=240)
        self.ring.set_draw_func(self.on_draw_ring)
        overlay.set_child(self.ring)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.count_label = Gtk.Label()
        self.count_label.add_css_class("title-1")
        self.count_label.add_css_class("numeric")
        self.goal_label = Gtk.Label()
        self.goal_label.add_css_class("dim-label")
        inner.append(self.count_label)
        inner.append(self.goal_label)
        overlay.add_overlay(inner)
        box.append(overlay)
        self.remaining_label = Gtk.Label()
        self.remaining_label.add_css_class("title-4")
        box.append(self.remaining_label)

        chart = Adw.PreferencesGroup(title=_("Last 7 Days"))
        bars = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.bars = Gtk.DrawingArea(content_height=140)
        self.bars.set_draw_func(self.on_draw_bars)
        bars.append(self.bars)
        self.day_labels = Gtk.Box(homogeneous=True)
        bars.append(self.day_labels)
        chart.add(bars)
        box.append(chart)

        summary = Adw.PreferencesGroup()
        self.total_row = Adw.ActionRow(title=_("Total"))
        self.total_label = Gtk.Label()
        self.total_row.add_suffix(self.total_label)
        self.average_row = Adw.ActionRow(title=_("Daily Average"))
        self.average_label = Gtk.Label()
        self.average_row.add_suffix(self.average_label)
        summary.add(self.total_row)
        summary.add(self.average_row)
        box.append(summary)

        clamp = Adw.Clamp(maximum_size=480, child=box)
        return Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp)

    # --- the daemon ---
    def call(self, method, args=None, reply=None):
        return self.bus.call_sync(STEPS[0], STEPS[1], STEPS[2], method, args, reply, Gio.DBusCallFlags.NONE,
                                  5000, None)

    def fetch(self):
        """The days and whether there is a step counter; ({}, False) when the daemon cannot be asked."""
        try:
            days = self.call("GetDays", None, GLib.VariantType("(a{su})")).unpack()[0]
            has = self.bus.call_sync(STEPS[0], STEPS[1], "org.freedesktop.DBus.Properties", "Get",
                                     GLib.Variant("(ss)", (STEPS[2], "HasSensor")), GLib.VariantType("(v)"),
                                     Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
        except GLib.Error as e:
            print(f"plinius-steps: {e.message}", file=sys.stderr)
            return {}, False
        return dict(days), bool(has)

    def refresh(self):
        self.today = datetime.date.today()
        self.goal = self.settings.get_uint("goal")
        if not self.settings.get_boolean("count"):
            self.stack.set_visible_child_name("off")
            return
        self.days, has = self.fetch()
        if not has:
            self.stack.set_visible_child_name("none")
            return
        self.stack.set_visible_child_name("steps")
        self.show_days()

    def show_days(self):
        steps = self.days.get(self.today.isoformat(), 0)
        self.count_label.set_label(number(steps))
        self.goal_label.set_label(_("of {goal}").format(goal=number(self.goal)))
        self.remaining_label.set_label(remaining_text(steps, self.goal))
        last = week(self.days, self.today)
        total = sum(v for _d, v in last)
        self.total_label.set_label(number(total))
        self.average_label.set_label(number(round(total / WEEK)))
        child = self.day_labels.get_first_child()
        while child:
            self.day_labels.remove(child)
            child = self.day_labels.get_first_child()
        for d, _v in last:
            label = Gtk.Label(label=weekday(d))
            label.add_css_class("caption")
            if d == self.today:
                label.add_css_class("heading")
            self.day_labels.append(label)
        self.ring.queue_draw()
        self.bars.queue_draw()

    def on_changed(self, conn, sender, path, iface, signal_name, params):
        day, steps = params.unpack()
        self.days[day] = steps
        if self.stack.get_visible_child_name() == "steps":
            self.show_days()

    def on_setting(self, settings, key):
        self.refresh()

    def on_minute(self):
        if datetime.date.today() != self.today:
            self.refresh()
        return GLib.SOURCE_CONTINUE

    # --- drawing ---
    def colors(self, widget):
        return widget.get_color(), Adw.StyleManager.get_default().get_accent_color_rgba()

    def on_draw_ring(self, area, cr, width, height):
        steps = self.days.get(self.today.isoformat(), 0)
        draw_ring(cr, width, height, steps / self.goal if self.goal else 0, *self.colors(area))

    def on_draw_bars(self, area, cr, width, height):
        draw_bars(cr, width, height, [v for _d, v in week(self.days, self.today)], self.goal, *self.colors(area))


# --- the app ---------------------------------------------------------------------------------------------------
class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.settings = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.settings = Gio.Settings.new(SCHEMA)
        for name, handler in (("preferences", self.on_preferences), ("clear", self.on_clear),
                              ("about", self.on_about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        self.set_accels_for_action("window.close", ["<Control>w"])

    def do_activate(self):
        window = self.get_active_window()
        if not window:
            bus = self.get_dbus_connection() or Gio.bus_get_sync(Gio.BusType.SESSION)
            window = Window(self, self.settings, bus)
        window.present()

    def on_preferences(self, action, param):
        dialog = Adw.PreferencesDialog()
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup()
        count = Adw.SwitchRow(title=_("Count Steps"),
                              subtitle=_("Counted by the motion sensor, also while the phone sleeps. "
                                         "The steps stay on this phone."))
        self.settings.bind("count", count, "active", Gio.SettingsBindFlags.DEFAULT)
        goal = Adw.SpinRow.new_with_range(1000, 50000, 500)
        goal.set_title(_("Daily Goal"))
        goal.set_value(self.settings.get_uint("goal"))
        goal.connect("notify::value", lambda row, _p: self.settings.set_uint("goal", int(row.get_value())))
        group.add(count)
        group.add(goal)
        page.add(group)
        dialog.add(page)
        dialog.present(self.get_active_window())

    def on_clear(self, action, param):
        dialog = Adw.AlertDialog(heading=_("Clear History?"),
                                 body=_("All counted steps are deleted from this phone."))
        dialog.add_response("cancel", _("_Cancel"))
        dialog.add_response("clear", _("C_lear"))
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.on_clear_response)
        dialog.present(self.get_active_window())

    def on_clear_response(self, dialog, response):
        if response != "clear":
            return
        window = self.get_active_window()
        try:
            window.call("Clear")
        except GLib.Error as e:
            print(f"plinius-steps: {e.message}", file=sys.stderr)
        window.refresh()

    def on_about(self, action, param):
        about = Adw.AboutDialog(application_name=_("Steps"), application_icon=APP_ID, version="0.1",
                                license_type=Gtk.License.MIT_X11,
                                comments=_("Counts your steps with the phone's motion sensor."))
        about.present(self.get_active_window())


def main(argv=None):
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    return App().run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    sys.exit(main())
