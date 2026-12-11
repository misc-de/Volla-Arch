"""bluetoothd with LE Audio (device-volla-ansuz, bluetooth-le-audio.conf, docs/PLAN-AURACAST.md).

BlueZ offers BAP, BASS and its other LE Audio profiles only with its experimental interfaces, and
a broadcast source only with the kernel's ISO socket, an experimental kernel feature bluetoothd
switches on at start (--kernel=UUID). The drop-in replaces the start line of Arch's unit.
"""
import pathlib
import re

DEVICE = pathlib.Path(__file__).resolve().parents[2] / "pkgbuilds" / "device-volla-ansuz"
APPARMOR = DEVICE.parent / "plinius-apparmor"
DROPIN = DEVICE / "bluetooth-le-audio.conf"

# The kernel's ISO socket feature (net/bluetooth/mgmt.c iso_socket_uuid, BlueZ's
# ISO_SOCKET_UUID; the one `btmgmt exp-iso` switches)
ISO_SOCKET = "6fbaf188-05e0-496a-9885-d6ddfdb4e03e"


def lines(path):
    return [l for l in path.read_text().splitlines() if l and not l.startswith("#")]


def test_dropin_replaces_the_start_line():
    assert lines(DROPIN) == [
        "[Service]",
        "ExecStart=",
        f"ExecStart=/usr/lib/bluetooth/bluetoothd -E --kernel={ISO_SOCKET}",
    ]


def test_dropin_installed_for_bluetooth_service():
    pkgbuild = (DEVICE / "PKGBUILD").read_text()
    assert re.search(r"^\tbluetooth-le-audio\.conf$", pkgbuild, re.M)
    assert ('install -Dm644 bluetooth-le-audio.conf '
            '"$pkgdir/usr/lib/systemd/system/bluetooth.service.d/50-plinius-le-audio.conf"') in pkgbuild


def test_no_other_dropin_sets_the_start_line():
    # The other drop-ins for bluetooth.service: no binder (device) and the AppArmor profile; a
    # second ExecStart there would run after ours and drop -E
    others = [DEVICE / "90-plinius-no-binder.conf"]
    assert all("ExecStart" not in p.read_text() for p in others)
    apparmor = (APPARMOR / "PKGBUILD").read_text()
    block = apparmor[apparmor.index("80-plinius-apparmor.conf") - 400:apparmor.index("80-plinius-apparmor.conf")]
    assert "ExecStart" not in block
