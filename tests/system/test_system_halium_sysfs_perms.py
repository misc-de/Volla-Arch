# device-volla-ansuz: halium-sysfs-perms.rc, bound over the powershare HAL's rc file. The vendor's
# init.mt6878.rc makes sysfs files writable for everyone (Android keeps apps away with SELinux);
# the file gives them back to root and the group system once the container's init has run its
# boot actions. Checked here: every file found writable for everyone on the phone is covered,
# none stays so, the files our services write as root without capabilities belong to root.

import re
import stat

import pytest

from conftest import PKG

RC = PKG / "device-volla-ansuz" / "halium-sysfs-perms.rc"
PKGBUILD = PKG / "device-volla-ansuz" / "PKGBUILD"

# find /sys/devices /sys/kernel /sys/module /sys/class /sys/power /sys/fs -type f -perm -0002 on
# the phone, 2026-12-11 (container running, after boot). /sys/class links resolved to the path
# the vendor's rc names.
WORLD_WRITABLE = [
    "/sys/class/battery_info/" + f for f in (
        "battery_capacity", "cycle_count", "device_name", "manufacturer_date", "max_voltage",
        "serial_number", "soh")
] + [
    "/sys/class/factory_charger/cmd_bypass_charge",
    "/sys/class/factory_charger/cmd_charge_disable",
    "/sys/class/factory_charger/cmd_charge_power_limit",
    "/sys/devices/platform/charger/cmd_charge_disable",
    "/sys/devices/platform/common_node/finger",
    "/sys/devices/platform/common_node/gesture",
    "/sys/devices/platform/common_node/gesturesub",
    "/sys/devices/platform/common_node/hbmstate",
    "/sys/devices/platform/soc/11013000.spi3/spi_master/spi3/spi3.0/state",
    "/sys/devices/platform/soc/11e00000.i2c/i2c-3/3-002b/enabletx",
] + [
    "/sys/class/leds/vibrator/" + f for f in (
        "activate", "activate_aw", "brightness", "cali", "duration", "duration_aw", "f0", "f0_save",
        "gain", "index", "lra_resistance", "loop", "ram_cali", "reg", "rtp", "seq", "state",
        "state_aw", "vmax")
]

# Written by our services as root without capabilities: they must own the file
ROOT_WRITERS = {
    "/sys/devices/platform/charger/cmd_charge_disable": "plinius-charge",
    "/sys/devices/platform/soc/11e00000.i2c/i2c-3/3-002b/enabletx": "plinius-charge",
    "/sys/class/leds/vibrator/activate": "vibrator-ff-bridge",
    "/sys/class/leds/vibrator/duration": "vibrator-ff-bridge",
}


def parse():
    """{path: (owner, group, mode)} and the triggers, from the rc file"""
    triggers, chown, chmod = [], {}, {}
    for line in RC.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        words = line.split()
        if words[0] == "on":
            triggers.append(" ".join(words[1:]))
        elif words[0] == "chown":
            chown[words[3]] = (words[1], words[2])
        elif words[0] == "chmod":
            chmod[words[2]] = int(words[1], 8)
        else:
            pytest.fail(f"unexpected command in {RC.name}: {line}")
    assert chown.keys() == chmod.keys(), "every file needs owner and mode"
    return triggers, {p: (*chown[p], chmod[p]) for p in chmod}


def test_runs_after_the_vendors_boot_actions():
    triggers, _ = parse()
    # One trigger, queued after "on post-fs-data" and "on boot", where the vendor sets 0666
    assert triggers == ["property:sys.boot_completed=1"]


def test_no_file_stays_writable_for_everyone():
    _, files = parse()
    assert sorted(files) == sorted(WORLD_WRITABLE)
    for path, (owner, group, mode) in files.items():
        assert not mode & stat.S_IWOTH, path
        # Still readable (UPower, the battery page, the HALs)
        assert mode & stat.S_IROTH, path
        assert owner == "root", path
        assert group in ("system", "root"), path


def test_the_hals_keep_writing_through_their_group():
    _, files = parse()
    # The container's HALs run as system: group write except where only root may write
    root_only = {p for p, (_, g, _) in files.items() if g == "root"}
    assert root_only == {
        "/sys/devices/platform/soc/11e00000.i2c/i2c-3/3-002b/enabletx",
        *("/sys/class/leds/vibrator/" + f for f in ("cali", "f0", "f0_save", "lra_resistance",
                                                     "ram_cali", "reg")),
    }
    for path, (_, group, mode) in files.items():
        if group == "system":
            assert mode & stat.S_IWGRP, path
        else:
            assert not mode & stat.S_IWGRP, path


@pytest.mark.parametrize("path,service", sorted(ROOT_WRITERS.items()))
def test_our_services_own_what_they_write(path, service):
    _, files = parse()
    owner, _, mode = files[path]
    assert owner == "root" and mode & stat.S_IWUSR
    # The service writes that path, as root, with no capability to pass file permissions
    sources = list((PKG / service).glob("*.c"))
    unit = (PKG / service / f"{service}.service").read_text()
    assert "CapabilityBoundingSet=\n" in unit
    assert "User=" not in unit
    folder, name = path.rsplit("/", 1)
    # Whole, or as folder and name ("…/charger" "/cmd_charge_disable", "duration")
    assert any(path in t or (folder in t and f"/{name}\"" in t) or f'"{name}"' in t
               for t in (s.read_text() for s in sources))


def test_powershare_hal_stays_off():
    # Bound over the HAL's rc file: no service line left, so the HAL does not start
    text = RC.read_text()
    assert not re.search(r"^\s*service\s", text, re.M)
    pkgbuild = PKGBUILD.read_text()
    assert ('install -Dm644 halium-sysfs-perms.rc '
            '"$o/vendor/etc/init/vendor.lineage.powershare-service.default.rc"') in pkgbuild
