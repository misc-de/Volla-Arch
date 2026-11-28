#!/usr/bin/python3
"""Sound at the bar's speaker icon: the volume of the output in use (one for everything), mute,
and where the sound plays, on the phone or on the desktop (the viewer's PC or the TV). A click
on the icon again or next to the card closes it."""
import re
import sys

import desk_common as common  # noqa: E402

_ = common._

PIDFILE = "plinius-desk-sound.pid"
STEP = 5


def volume():
    """The output's volume in percent (its first channel) and whether it is muted."""
    out = common.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"]).stdout
    match = re.search(r"^Volume:[^/]*/\s*(\d+)%", out, re.M)
    muted = common.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"]).stdout.strip() == "Mute: yes"
    return (int(match.group(1)) if match else 0), muted


def set_volume(percent):
    common.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{int(percent)}%"])
    common.refresh_bar("sound")


def set_mute(muted):
    common.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"])
    common.refresh_bar("sound")


def icon_name(percent, muted):
    if muted or percent == 0:
        return "audio-volume-muted-symbolic"
    if percent < 34:
        return "audio-volume-low-symbolic"
    if percent < 67:
        return "audio-volume-medium-symbolic"
    return "audio-volume-high-symbolic"


class SoundCard:
    """What the card shows and does; the widgets come from build()."""

    def __init__(self, gtk):
        self.Gtk = gtk
        self.settings = common.load()
        self.updating = False
        self.repressing = False

    def build(self, card):
        Gtk = self.Gtk
        percent, muted = volume()
        row = Gtk.Box(spacing=8)
        self.mute = Gtk.ToggleButton()
        self.mute.get_style_context().add_class("flat")
        self.mute.set_tooltip_text(_("Mute"))
        self.mute_icon = Gtk.Image.new_from_icon_name(icon_name(percent, muted),
                                                      Gtk.IconSize.MENU)
        self.mute.add(self.mute_icon)
        self.mute.set_active(muted)
        self.mute.connect("toggled", self.on_mute)
        row.pack_start(self.mute, False, False, 0)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, STEP)
        self.scale.set_draw_value(True)
        self.scale.set_value(percent)
        self.scale.connect("value-changed", self.on_volume)
        row.pack_start(self.scale, True, True, 0)
        card.pack_start(row, False, False, 0)

        label = Gtk.Label(label=_("Output"), xalign=0)
        label.get_style_context().add_class("desk-key")
        card.pack_start(label, False, False, 4)
        outputs = Gtk.Box(spacing=0)
        outputs.get_style_context().add_class("linked")
        self.phone = Gtk.ToggleButton(label=_("Phone"))
        self.desktop = Gtk.ToggleButton(label=_("Desktop"))
        for button in (self.phone, self.desktop):
            button.get_style_context().add_class("toggle")
            outputs.pack_start(button, True, True, 0)
        self.phone.set_active(self.settings["sound"] != "desktop")
        self.desktop.set_active(self.settings["sound"] == "desktop")
        self.phone.connect("toggled", self.on_output, "phone")
        self.desktop.connect("toggled", self.on_output, "desktop")
        card.pack_start(outputs, False, False, 0)

    def show_volume(self):
        """The output's own volume, after a change of output; changes nothing itself."""
        percent, muted = volume()
        self.updating = True
        self.scale.set_value(percent)
        self.mute.set_active(muted)
        self.updating = False
        self.mute_icon.set_from_icon_name(icon_name(percent, muted), self.Gtk.IconSize.MENU)

    def on_volume(self, scale):
        if self.updating:
            return
        percent = round(scale.get_value())
        set_volume(percent)
        if percent and self.mute.get_active():
            # Turning it up means wanting to hear it
            self.mute.set_active(False)
        self.mute_icon.set_from_icon_name(icon_name(percent, self.mute.get_active()),
                                          self.Gtk.IconSize.MENU)

    def on_mute(self, button):
        if self.updating:
            return
        set_mute(button.get_active())
        self.mute_icon.set_from_icon_name(icon_name(round(self.scale.get_value()),
                                                    button.get_active()), self.Gtk.IconSize.MENU)

    def on_output(self, button, target):
        other = self.desktop if target == "phone" else self.phone
        if not button.get_active():
            # One of the two stays pressed, and stays as it is
            if not other.get_active():
                self.repressing = True
                button.set_active(True)
                self.repressing = False
            return
        if self.repressing:
            return
        other.set_active(False)
        if common.set_sound(target):
            self.settings["sound"] = target
            common.save(self.settings)
            self.show_volume()
            common.refresh_bar("sound")


def main():
    opened = common.open_card(PIDFILE, _("Sound"))
    if opened is None:
        return
    window, card, _header, pidfile = opened
    from gi.repository import Gtk
    SoundCard(Gtk).build(card)
    common.settings_buttons(card, [(_("Sound Settings"), ["gnome-control-center", "sound"])])
    common.run_card(window, pidfile)


if __name__ == "__main__":
    sys.exit(main())
