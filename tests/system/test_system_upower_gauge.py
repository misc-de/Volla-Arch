# plinius-upower-gauge.service (device-volla-ansuz): the vendor's battery gauge mtk-gauge is a
# power_supply of type Unknown with online=1, which UPower took for an always connected power
# adapter (OnBattery false while discharging). The unit takes the permission bits of its online
# attribute before upowerd starts; upowerd runs as root without capabilities and then cannot
# read it. The unit's command runs on a copy of the attribute in tmp_path; package() runs for
# real into tmp_path.

import os
import shlex
import shutil
import subprocess

import pytest

from conftest import PKG

DEVICE = PKG / "device-volla-ansuz"
UNIT = DEVICE / "plinius-upower-gauge.service"
ONLINE = "/sys/class/power_supply/mtk-gauge/online"


def settings(path):
    """{section: {key: [values]}} of a systemd unit"""
    out, section = {}, None
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = out.setdefault(line.strip("[]"), {})
        else:
            key, _, value = line.partition("=")
            section.setdefault(key, []).append(value)
    return out


def test_unit_runs_before_upowerd_whenever_it_starts():
    unit = settings(UNIT)
    assert unit["Unit"]["Before"] == ["upower.service"]
    assert unit["Install"]["WantedBy"] == ["upower.service"]
    assert unit["Service"]["Type"] == ["oneshot"]
    # Without the gauge (another kernel, driver not loaded) the unit is skipped, not failed
    assert unit["Unit"]["ConditionPathExists"] == [ONLINE]


def test_online_is_unreadable_without_capabilities(tmp_path):
    online = tmp_path / "online"
    online.write_text("1\n")
    cmd = shlex.split(settings(UNIT)["Service"]["ExecStart"][0])
    assert cmd == ["/usr/bin/chmod", "0000", ONLINE]
    r = subprocess.run([shutil.which("chmod"), *cmd[1:-1], str(online)], capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr
    assert online.stat().st_mode & 0o7777 == 0
    if os.geteuid() == 0:
        pytest.skip("root reads past the permission bits; upowerd has no CAP_DAC_OVERRIDE")
    # The owner itself is refused, as upowerd (root, owner of sysfs, no capabilities) is
    with pytest.raises(PermissionError):
        online.read_text()


def test_package_installs_the_unit_wanted_by_upower(tmp_path):
    src = tmp_path / "src"
    shutil.copytree(DEVICE, src)
    pkgdir = tmp_path / "pkg"
    r = subprocess.run(["bash", "-c", 'set -e; source PKGBUILD; srcdir=$PWD; pkgdir=$1; package',
                        "bash", str(pkgdir)], cwd=src, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    system = pkgdir / "usr/lib/systemd/system"
    assert (system / UNIT.name).read_bytes() == UNIT.read_bytes()
    link = system / "upower.service.wants" / UNIT.name
    assert link.is_symlink() and str(link.readlink()) == f"../{UNIT.name}"
