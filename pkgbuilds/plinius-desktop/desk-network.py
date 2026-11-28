#!/usr/bin/python3
"""Connection details at the bar's network icon: the Wi-Fi connection and the mobile network of
each SIM in use, from oFono (a click opens, a click next to it closes)."""
import subprocess
import sys

import desk_common as common  # noqa: E402

_ = common._

OFONO = "org.ofono"
TECHNOLOGIES = {"gsm": "2G (GSM)", "edge": "2G (EDGE)", "umts": "3G (UMTS)", "hspa": "3G (HSPA)",
                "lte": "4G (LTE)", "nr": "5G (NR)"}
REGISTRATION = {"registered": _("Home network"), "roaming": _("Roaming"),
                "searching": _("Searching"), "unregistered": _("Not registered"),
                "denied": _("Registration denied")}


def nmcli(*args):
    out = subprocess.run(["nmcli", "-t", *args], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line]


def split(line):
    """nmcli -t escapes ':' inside a field as '\\:'."""
    parts, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur += ch
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def details():
    """[(label, value)] of the Wi-Fi connection, or None when there is none."""
    active = [split(l) for l in nmcli("-f", "IN-USE,SSID,SIGNAL,FREQ,SECURITY,RATE",
                                      "dev", "wifi", "list", "--rescan", "no") if l.startswith("*")]
    if not active:
        return None
    # Not "_" for the IN-USE field: that would make gettext's _ local to the whole function
    _in_use, ssid, signal_, freq, security, rate = (active[0] + [""] * 6)[:6]
    band = ""
    try:
        mhz = int(freq.split()[0])
        band = "2.4 GHz" if mhz < 3000 else "5 GHz" if mhz < 5925 else "6 GHz"
    except (ValueError, IndexError):
        pass
    rows = [(_("Network"), ssid), (_("Signal"), f"{signal_} %"), (_("Band"), f"{band} ({freq})" if band else freq),
            (_("Security"), security or _("Open")), (_("Rate"), rate)]
    device = next((split(l)[0] for l in nmcli("-f", "DEVICE,TYPE,STATE", "dev")
                   if split(l)[1:3] == ["wifi", "connected"]), None)
    if device:
        ip = {}
        for l in nmcli("-f", "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS", "dev", "show", device):
            key, _sep, value = l.partition(":")
            ip.setdefault(key.split("[")[0], []).append(value)
        rows += [(_("IP address"), ", ".join(ip.get("IP4.ADDRESS", []))),
                 (_("Gateway"), ", ".join(ip.get("IP4.GATEWAY", []))),
                 (_("DNS"), ", ".join(ip.get("IP4.DNS", [])))]
    return [(k, v) for k, v in rows if v]


def ofono(path, interface, method):
    """The answer of an oFono method as Python values, {} or [] when there is none."""
    from gi.repository import Gio, GLib
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        return bus.call_sync(OFONO, path, interface, method, None, None,
                             Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
    except GLib.Error:
        return {}


def rsrp(value):
    """LTE's reference signal power from its index in 3GPP TS 27.007 (0-97), None outside."""
    return f"{value - 140} dBm" if isinstance(value, int) and 0 <= value <= 97 else None


def rsrq(value):
    """LTE's reference signal quality from its index (0-34), None outside."""
    if not isinstance(value, int) or not 0 <= value <= 34:
        return None
    return f"{value / 2 - 20:g} dB"


def mobile():
    """[(label, value)] of each SIM's mobile network, each part headed by a row without value."""
    rows = []
    modems = [(path, props) for path, props in ofono("/", "org.ofono.Manager", "GetModems") or []
              if props.get("Online") and "org.ofono.NetworkRegistration" in props.get("Interfaces", [])]
    for number, (path, props) in enumerate(modems, 1):
        reg = ofono(path, "org.ofono.NetworkRegistration", "GetProperties")
        cell = {}
        if "org.ofono.NetworkMonitor" in props.get("Interfaces", []):
            cell = ofono(path, "org.ofono.NetworkMonitor", "GetServingCellInformation")
        data = ofono(path, "org.ofono.ConnectionManager", "GetProperties")
        title = _("Mobile network") if len(modems) == 1 else _("SIM %d") % number
        technology = reg.get("Technology", "")
        part = [(_("Operator"), reg.get("Name", "")),
                (_("Network"), TECHNOLOGIES.get(technology, technology.upper())),
                (_("Signal"), f"{reg['Strength']} %" if "Strength" in reg else "")]
        if technology == "lte":
            part += [(_("RSRP"), rsrp(cell.get("ReferenceSignalReceivedPower"))),
                     (_("RSRQ"), rsrq(cell.get("ReferenceSignalReceivedQuality")))]
        part += [(_("Registration"), REGISTRATION.get(reg.get("Status", ""), reg.get("Status", ""))),
                 (_("Mobile data"), (_("Connected") if data.get("Attached") else _("Not connected"))
                  if data.get("Powered") else _("Off"))]
        # The heading, then what oFono knows (a value outside its range is left out)
        rows += [(title, None)] + [(k, v) for k, v in part if v]
    return rows


def content():
    """The Wi-Fi part and the mobile network; a text when there is neither."""
    wifi = details()
    rows = ([(_("Wi-Fi"), None)] + wifi) if wifi else []
    rows += mobile()
    if not rows:
        return _("Not connected")
    if wifi and len(rows) == len(wifi) + 1:
        return wifi  # only Wi-Fi: its rows need no heading
    return rows


def main():
    common.info_popup("plinius-desk-network.pid", _("Network"), content, _("Wi-Fi Settings"),
                      ["gnome-control-center", "wifi"],
                      [(_("Mobile Network"), ["gnome-control-center", "wwan"])])


if __name__ == "__main__":
    sys.exit(main())
