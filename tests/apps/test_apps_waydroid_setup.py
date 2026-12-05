# waydroid-plinius-setup: the binder protocols for the system image, the VINTF entries of the
# bridges that run, display_settings.xml, the permission file without LineageOS's Trust,
# Android's display size and no USB notices in waydroid.cfg and graphics on the GPU through the vendor's HALs.
# Every path is in tmp; mount, umount, systemctl and waydroid
# are stubs (the mount stub writes a build.prop with the API level of FAKE_SDK into the mount
# point and the libraries of FAKE_SYSTEM_LIBS and FAKE_VENDOR_LIBS into the images).

import configparser
import os
import stat
import shutil
import struct
import sys
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, load_script

SCRIPT = PKG / "waydroid-plinius" / "waydroid-plinius-setup"

MOUNT = r'''
mnt="${@: -1}"
image="${@: -2:1}"
[ -n "$FAKE_MOUNT_FAILS" ] && exit 32
case "$image" in
*vendor.img)
	mkdir -p "$mnt/lib64/hw"
	for l in $FAKE_VENDOR_LIBS; do : > "$mnt/lib64/$l"; done
	[ -n "$FAKE_VENDOR_TREE" ] && cp -r "$FAKE_VENDOR_TREE"/. "$mnt"/ ;;
*)
	mkdir -p "$mnt/system/lib64" "$mnt/system/etc" "$mnt/system/apex"
	for l in $FAKE_SYSTEM_LIBS; do : > "$mnt/system/lib64/$l"; done
	[ -n "$FAKE_LLNDK" ] && printf '%s\n' $FAKE_LLNDK > "$mnt/system/etc/llndk.libraries.txt"
	[ -n "$FAKE_VNDK_APEX" ] && : > "$mnt/system/apex/com.android.vndk.current.apex"
	[ -n "$FAKE_HOST_AIDL" ] && : > "$mnt/system/etc/hostaidls.conf"
	[ -n "$FAKE_SDK" ] && printf 'ro.build.id=TQ3A\nro.build.version.sdk=%s\n' "$FAKE_SDK" > "$mnt/system/build.prop" ;;
esac
exit 0
'''
# is-active: active if the unit is in FAKE_ACTIVE (space-separated)
SYSTEMCTL = r'''
if [ "$1" = is-active ]; then
	for u in $FAKE_ACTIVE; do [ "$u" = "$3" ] && exit 0; done
	exit 3
fi
exit 0
'''


@pytest.fixture
def setup(tmp_path, fake_bin, monkeypatch):
    mod = load_script(SCRIPT)
    lib = tmp_path / "waydroid"
    images = tmp_path / "images"
    images.mkdir()
    (images / "system.img").write_text("image")
    monkeypatch.setattr(mod, "WAYDROID_CFG", str(lib / "waydroid.cfg"))
    monkeypatch.setattr(mod, "OVERLAY", str(lib / "overlay"))
    monkeypatch.setattr(mod, "GBINDER_CONF", str(tmp_path / "gbinder.d" / "60-waydroid-anbox.conf"))
    monkeypatch.setattr(mod, "DATA", str(tmp_path / "share"))
    monkeypatch.setattr(mod, "VENDOR_ETC", str(tmp_path / "vendor-etc"))
    # The phone's vendor partition (no graphics HALs unless a test adds them) and Halium's VNDK
    monkeypatch.setattr(mod, "VENDOR", str(tmp_path / "vendor"))
    monkeypatch.setattr(mod, "VNDK_GLOB", str(tmp_path / "proc" / "*" / "apex" / "vndk.v%s" / "lib64"))
    monkeypatch.setattr(mod, "GRAPHICS_STATE", str(tmp_path / "waydroid" / "plinius-graphics.list"))
    monkeypatch.setattr(mod, "HIDDEN_STATE", str(tmp_path / "waydroid" / "plinius-hidden.list"))
    # A whiteout (a 0:0 character device) needs root: a FIFO stands in, no regular file either
    monkeypatch.setattr(mod.os, "mknod", lambda path, mode, dev: os.mkfifo(path))
    monkeypatch.setattr(mod, "HALIUM_SYSTEM", str(tmp_path / "halium-system"))
    # Device nodes as files in tmp, with udev's modes on the phone
    dev = tmp_path / "dev"
    (dev / "dma_heap").mkdir(parents=True)
    for name, mode in (("ashmem", 0o660), ("dma_heap/system", 0o600), ("card0", 0o660)):
        (dev / name).write_text("")
        os.chmod(dev / name, mode)
    monkeypatch.setattr(mod, "DEVICE_MODES", {str(dev / "ashmem"): 0o666,
                                              str(dev / "dma_heap" / "system"): 0o444,
                                              str(dev / "dma_heap" / "system-uncached"): 0o444})
    mod.dev = dev
    (tmp_path / "vendor-etc").mkdir()
    (tmp_path / "vendor-etc" / "libnfc-nci.conf").write_text("NFC_DEBUG_ENABLED=0\n")
    share = tmp_path / "share"
    (share / "vintf").mkdir(parents=True)
    for name in mod.BRIDGES.values():
        (share / "vintf" / name).write_text(f"<manifest>{name}</manifest>\n")
    (share / "display_settings.xml").write_text("<display-settings/>\n")
    shutil.copyfile(PKG / "waydroid-plinius" / mod.NO_TRUST, share / mod.NO_TRUST)
    fake_bin.stub("mount", MOUNT)
    fake_bin.stub("umount")
    fake_bin.stub("systemctl", SYSTEMCTL)
    fake_bin.stub("waydroid")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setenv("FAKE_SDK", "33")
    monkeypatch.setenv("FAKE_ACTIVE", " ".join(mod.BRIDGES))
    mod.tmp = tmp_path
    mod.images = images
    return mod


def write_cfg(mod, properties=None, images=None, drm=None):
    lines = ["[waydroid]", f"images_path = {images or mod.images}", "vendor_type = HALIUM_14"]
    if drm:
        lines.append(f"drm_device = {drm}")
    if properties is not None:
        lines.append("[properties]")
        lines += [f"{k} = {v}" for k, v in properties.items()]
    os.makedirs(os.path.dirname(mod.WAYDROID_CFG), exist_ok=True)
    with open(mod.WAYDROID_CFG, "w") as f:
        f.write("\n".join(lines) + "\n")


def manifests(mod):
    d = os.path.join(mod.OVERLAY, "vendor", "etc", "vintf", "manifest")
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


@pytest.mark.parametrize("api,expected", [
    (27, ("aidl", "aidl")), (28, ("aidl2", "aidl2")), (30, ("aidl3", "aidl3")), (31, ("aidl4", "aidl3")),
    (33, ("aidl3", "aidl3")), (34, ("aidl3", "aidl3")), (35, ("aidl3", "aidl5")), (36, ("aidl3", "aidl6")),
])
def test_protocols_as_waydroid_picks_them(setup, api, expected):
    assert setup.protocols(api) == expected


def test_not_initialised_does_nothing(setup, fake_bin, capsys):
    assert setup.main() == 0
    assert "not initialised" in capsys.readouterr().out
    assert fake_bin.calls("mount") == [] and fake_bin.calls("systemctl") == []


def test_first_start_sets_everything_up(setup, fake_bin, capsys):
    write_cfg(setup, {"persist.waydroid.multi_windows": "true"})
    assert setup.main() == 0
    out = capsys.readouterr().out
    # Android 13 (API 33): aidl3 on both, as Waydroid uses itself
    assert open(setup.GBINDER_CONF).read() == (
        "# Written by waydroid-plinius-setup for the system image (Android API 33)\n"
        "[Protocol]\n/dev/anbox-binder = aidl3\n[ServiceManager]\n/dev/anbox-binder = aidl3\n")
    assert oct(os.stat(setup.GBINDER_CONF).st_mode & 0o777) == "0o644"
    # The image mounted read-only and released again; the bridges started anew for the new file
    mount = fake_bin.calls("mount")[0]
    assert mount[:3] == ["-o", "ro,loop", str(setup.images / "system.img")]
    assert fake_bin.calls("umount") == [[mount[3]]]
    assert not os.path.exists(mount[3])
    assert ["try-restart", *setup.BRIDGES] in fake_bin.calls("systemctl")
    # Every bridge runs: all four VINTF entries, and the display settings
    assert manifests(setup) == sorted(setup.BRIDGES.values())
    ds = os.path.join(setup.OVERLAY, "vendor", "etc", "display_settings.xml")
    assert open(ds).read() == "<display-settings/>\n"
    # LineageOS's Trust taken away by its feature, in Android's permission files of the vendor
    trust = os.path.join(setup.OVERLAY, "vendor", "etc", "permissions", "plinius-no-trust.xml")
    root = ET.parse(trust).getroot()
    assert root.tag == "permissions"
    assert [(e.tag, e.get("name")) for e in root] == [("unavailable-feature", "org.lineageos.trust")]
    assert oct(os.stat(trust).st_mode & 0o777) == "0o644"
    # The display size, kept with the other properties, then Waydroid makes its properties again
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    assert dict(cfg["properties"]) == {"persist.waydroid.multi_windows": "true",
                                       "persist.waydroid.width": "476", "persist.waydroid.height": "1012",
                                       "persist.charging.notify": "0", "persist.adb.notify": "0"}
    assert cfg["waydroid"]["vendor_type"] == "HALIUM_14"
    assert fake_bin.calls("waydroid") == [["upgrade", "--offline"]]
    assert "Android API 33: aidl3, aidl3" in out and "476 x 1012" in out


def test_second_start_changes_nothing(setup, fake_bin):
    write_cfg(setup)
    setup.main()
    before = os.stat(setup.GBINDER_CONF).st_mtime_ns
    for name in ("systemctl", "waydroid"):
        (fake_bin.path / f"{name}.log").unlink()
    setup.main()
    assert os.stat(setup.GBINDER_CONF).st_mtime_ns == before
    # Neither the bridges started anew nor the properties made again
    assert not any(c[0] == "try-restart" for c in fake_bin.calls("systemctl"))
    assert fake_bin.calls("waydroid") == []


def test_another_android_changes_the_protocols(setup, fake_bin, monkeypatch):
    write_cfg(setup)
    setup.main()
    monkeypatch.setenv("FAKE_SDK", "36")
    setup.main()
    assert "/dev/anbox-binder = aidl6" in open(setup.GBINDER_CONF).read()
    assert [c for c in fake_bin.calls("systemctl") if c[0] == "try-restart"] == [["try-restart", *setup.BRIDGES]] * 2


@pytest.mark.parametrize("env,images", [
    ({"FAKE_MOUNT_FAILS": "1"}, None),     # the image cannot be mounted
    ({"FAKE_SDK": ""}, None),              # no build.prop in it
    ({"FAKE_SDK": "thirteen"}, None),      # no number
    ({}, "missing"),                       # no system.img
], ids=["mount-fails", "no-build-prop", "bad-sdk", "no-image"])
def test_unreadable_image_leaves_the_protocols(setup, fake_bin, monkeypatch, capsys, env, images):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    write_cfg(setup, images=setup.tmp / images if images else None)
    os.makedirs(os.path.dirname(setup.GBINDER_CONF))
    with open(setup.GBINDER_CONF, "w") as f:
        f.write("before\n")
    setup.main()
    assert open(setup.GBINDER_CONF).read() == "before\n"
    assert "No readable system image" in capsys.readouterr().out
    # The rest is set up all the same
    assert len(manifests(setup)) == 5


def test_unreadable_build_prop(setup, tmp_path):
    assert setup.read_prop(str(tmp_path / "none"), "ro.build.version.sdk") is None


def test_only_bridges_that_run_get_an_entry(setup, monkeypatch, capsys):
    write_cfg(setup)
    setup.main()
    monkeypatch.setenv("FAKE_ACTIVE", "sensor-proxy-bridge.service health-hal-bridge.service")
    setup.main()
    assert manifests(setup) == ["plinius-health.xml", "plinius-sensors.xml"]
    out = capsys.readouterr().out
    assert "gnss-nmea-bridge.service does not run: plinius-gnss.xml left out" in out
    # One that never had an entry is not mentioned
    monkeypatch.setenv("FAKE_ACTIVE", "")
    setup.main()
    assert manifests(setup) == []
    assert "gnss-nmea-bridge" not in capsys.readouterr().out


@pytest.mark.parametrize("props", [{"persist.waydroid.width": "500"}, {"persist.waydroid.height": "900"}])
def test_a_size_set_by_hand_stays(setup, fake_bin, props):
    props = dict(props, **{"persist.waydroid.multi_windows": "true", "persist.charging.notify": "0",
                           "persist.adb.notify": "0"})
    write_cfg(setup, props)
    setup.main()
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    assert dict(cfg["properties"]) == props
    assert fake_bin.calls("waydroid") == []


def test_each_app_in_a_window_of_its_own(setup, fake_bin):
    # Waydroid's own default is one window for all of Android
    write_cfg(setup, {"persist.waydroid.width": "500", "persist.charging.notify": "0", "persist.adb.notify": "0"})
    setup.main()
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    assert dict(cfg["properties"]) == {"persist.waydroid.width": "500", "persist.charging.notify": "0",
                                       "persist.adb.notify": "0", "persist.waydroid.multi_windows": "true"}
    assert fake_bin.calls("waydroid") == [["upgrade", "--offline"]]


def test_no_usb_notices_in_android(setup, fake_bin):
    # Android's USB service posts "Charging this device via USB" and "USB debugging connected"
    # unless persist.charging.notify and persist.adb.notify are 0
    write_cfg(setup, {"persist.waydroid.multi_windows": "true", "persist.waydroid.width": "500"})
    setup.main()
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    assert cfg["properties"]["persist.charging.notify"] == "0"
    assert cfg["properties"]["persist.adb.notify"] == "0"
    assert fake_bin.calls("waydroid") == [["upgrade", "--offline"]]


def test_a_usb_notice_set_by_hand_stays(setup, fake_bin):
    props = {"persist.waydroid.multi_windows": "true", "persist.waydroid.width": "500",
             "persist.charging.notify": "1", "persist.adb.notify": "1"}
    write_cfg(setup, props)
    setup.main()
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    assert dict(cfg["properties"]) == props
    assert fake_bin.calls("waydroid") == []


def test_cfg_without_properties_section(setup):
    write_cfg(setup)
    setup.main()
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    assert cfg["properties"]["persist.waydroid.height"] == "1012"


def test_display_size_is_the_space_between_the_bars(setup):
    assert (setup.DISPLAY_WIDTH, setup.DISPLAY_HEIGHT) == (476, 1012)


def test_build_prop_without_the_key(setup, tmp_path):
    prop = tmp_path / "build.prop"
    prop.write_text("# comment\nro.build.id=TQ3A\nro.build.version.sdk\n")
    assert setup.read_prop(str(prop), "ro.build.version.sdk") is None
    assert setup.read_prop(str(prop), "ro.build.id") == "TQ3A"


def test_vendor_nfc_settings_go_to_android(setup):
    write_cfg(setup)
    setup.main()
    conf = os.path.join(setup.OVERLAY, "vendor", "etc", "libnfc-nci.conf")
    assert open(conf).read() == "NFC_DEBUG_ENABLED=0\n"
    assert oct(os.stat(conf).st_mode & 0o777) == "0o644"


def test_no_vendor_nfc_settings(setup):
    os.unlink(os.path.join(setup.VENDOR_ETC, "libnfc-nci.conf"))
    write_cfg(setup)
    setup.main()
    assert not os.path.exists(os.path.join(setup.OVERLAY, "vendor", "etc", "libnfc-nci.conf"))


def mode(path):
    return os.stat(path).st_mode & 0o7777


def test_devices_get_android_s_modes(setup, capsys):
    write_cfg(setup, {"persist.waydroid.width": "476"}, drm=setup.dev / "card0")
    assert setup.main() == 0
    assert mode(setup.dev / "ashmem") == 0o666
    # Bits are only added: root keeps writing the heap
    assert mode(setup.dev / "dma_heap" / "system") == 0o644
    assert mode(setup.dev / "card0") == 0o666
    out = capsys.readouterr().out
    assert f"{setup.dev / 'ashmem'}: 660 -> 666" in out
    # A heap the kernel does not have is left out; a second start changes nothing
    assert not (setup.dev / "dma_heap" / "system-uncached").exists()
    assert setup.main() == 0
    assert "->" not in capsys.readouterr().out


def test_devices_without_drm_device_in_the_cfg(setup):
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert mode(setup.dev / "card0") == 0o660 and mode(setup.dev / "ashmem") == 0o666


def test_device_that_cannot_be_changed(setup, monkeypatch, capsys):
    def refuse(path, mode):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(setup.os, "chmod", refuse)
    assert setup.add_mode(str(setup.dev / "ashmem"), 0o666) is False
    assert "Operation not permitted" in capsys.readouterr().err


# ---- graphics on the GPU ----

def elf(path, needed=()):
    """A minimal 64-bit ELF file whose dynamic section names the libraries in needed."""
    dynstr = b"\0"
    offsets = []
    for name in needed:
        offsets.append(len(dynstr))
        dynstr += name.encode() + b"\0"
    dynamic = b"".join(struct.pack("<qQ", 1, o) for o in offsets) + struct.pack("<qQ", 0, 0)
    shstr = b"\0.dynstr\0.dynamic\0"
    dynstr_off = 64
    dynamic_off = dynstr_off + len(dynstr)
    shstr_off = dynamic_off + len(dynamic)
    shoff = shstr_off + len(shstr)
    header = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9)
    header += struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 4, 3)
    sections = [struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
                struct.pack("<IIQQQQIIQQ", 1, 3, 0, 0, dynstr_off, len(dynstr), 0, 0, 1, 0),
                struct.pack("<IIQQQQIIQQ", 9, 6, 0, 0, dynamic_off, len(dynamic), 1, 0, 8, 16),
                struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, shstr_off, len(shstr), 0, 0, 1, 0)]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(header + dynstr + dynamic + shstr + b"".join(sections))


def vendor_gpu(setup, egl32=False):
    """A vendor with an AIDL allocator, a stable-C mapper and a Mali driver behind MediaTek's EGL
    wrapper, as on the Plinius; Halium's VNDK APEX with the newer AIDL libraries."""
    v = setup.tmp / "vendor"
    (v / "bin" / "hw").mkdir(parents=True)
    (v / "bin" / "hw" / "android.hardware.graphics.allocator-V2-service-mediatek").write_text("")
    (v / "etc").mkdir()
    (v / "build.prop").write_text("ro.hardware.egl=meow\nro.vndk.version=34\n#ro.hardware.egl?=mali\n"
                                  "ro.vendor.arm.egl.configs.nv12.hal_format=0x200\nro.board.platform=mt6878\n")
    (v / "etc" / "extra.prop").write_text("ro.vendor.arm.egl.configs.nv12.recordable=true\n")
    (v / "etc" / "mali_platform.config").write_text("x")
    elf(v / "lib64" / "hw" / "mapper.mediatek.so", ["libged.so", "android.hardware.graphics.common-V4-ndk.so"])
    elf(v / "lib64" / "egl" / "libGLES_meow.so", ["libc.so"])
    elf(v / "lib64" / "egl" / "mt6878" / "libGLES_mali.so",
        ["libged.so", "android.hardware.graphics.allocator-V2-ndk.so", "libnowhere.so", "libc.so"])
    elf(v / "lib64" / "libged.so", ["libc.so", "liblog.so"])
    if egl32:
        (v / "lib" / "egl").mkdir(parents=True)
        (v / "lib" / "egl" / "libGLES_meow.so").write_text("")
    vndk = setup.tmp / "proc" / "251" / "apex" / "vndk.v34" / "lib64"
    elf(vndk / "android.hardware.graphics.allocator-V2-ndk.so",
        ["libbinder_ndk.so", "android.hardware.graphics.common-V4-ndk.so"])
    elf(vndk / "android.hardware.graphics.common-V4-ndk.so", ["libbinder_ndk.so"])
    return v


def read_cfg(setup):
    cfg = configparser.ConfigParser()
    cfg.optionxform = str
    cfg.read(setup.WAYDROID_CFG)
    return cfg


def overlay_libs(setup):
    lib64 = os.path.join(setup.OVERLAY, "vendor", "lib64")
    return sorted(f for f in os.listdir(lib64) if f.endswith(".so")) if os.path.isdir(lib64) else []


def test_graphics_on_the_gpu(setup, fake_bin, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so")
    vendor_gpu(setup)
    write_cfg(setup, {"persist.waydroid.width": "476", "ro.hardware.gralloc": "gbm", "ro.hardware.egl": "mesa",
                      "gralloc.gbm.device": "/dev/dri/card0"}, drm="/dev/dri/card0")
    assert setup.main() == 0
    cfg = read_cfg(setup)
    assert cfg["waydroid"]["bind_host_egl"] == "True" and "drm_device" not in cfg["waydroid"]
    props = cfg["properties"]
    assert props["ro.hardware.gralloc"] == "android" and props["ro.hardware.egl"] == "meow"
    assert "gralloc.gbm.device" not in props
    # Mali's EGL configs from the vendor's properties, from every file
    assert props["ro.vendor.arm.egl.configs.nv12.hal_format"] == "0x200"
    assert props["ro.vendor.arm.egl.configs.nv12.recordable"] == "true"
    # No 32-bit driver: the zygotes preload no graphics
    assert props["ro.zygote.disable_gl_preload"] == "true"
    assert fake_bin.calls("waydroid") == [["upgrade", "--offline"]]
    # The AIDL libraries of the newer Android, copied from Halium's VNDK, with what they need
    assert overlay_libs(setup) == ["android.hardware.graphics.allocator-V2-ndk.so",
                                   "android.hardware.graphics.common-V4-ndk.so"]
    lib64 = os.path.join(setup.OVERLAY, "vendor", "lib64")
    assert oct(os.stat(os.path.join(lib64, "android.hardware.graphics.common-V4-ndk.so")).st_mode & 0o777) == "0o644"
    # The mapper and the platform file where the vendor's libraries look for them
    assert os.readlink(os.path.join(lib64, "hw", "mapper.mediatek.so")) == "/vendor_extra/lib64/hw/mapper.mediatek.so"
    assert os.readlink(os.path.join(setup.OVERLAY, "vendor", "etc", "mali_platform.config")) == \
        "/vendor_extra/etc/mali_platform.config"
    assert open(os.path.join(setup.OVERLAY, "system", "etc", "hosthals.xml")).read() == setup.HOSTHALS_MAPPER
    out = capsys.readouterr().out
    assert "Graphics on the GPU: meow EGL" in out
    assert "found nowhere: libnowhere.so" in out
    # card0 is not opened for everybody any more
    assert mode(setup.dev / "card0") == 0o660


def test_graphics_a_second_time_changes_nothing(setup, fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so")
    vendor_gpu(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    (fake_bin.path / "waydroid.log").unlink()
    setup.main()
    assert fake_bin.calls("waydroid") == []
    assert len(overlay_libs(setup)) == 2


def test_libraries_in_the_images_are_not_copied(setup, monkeypatch):
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so")
    monkeypatch.setenv("FAKE_VENDOR_LIBS", "android.hardware.graphics.allocator-V2-ndk.so "
                                           "android.hardware.graphics.common-V4-ndk.so")
    (setup.images / "vendor.img").write_text("image")
    vendor_gpu(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert overlay_libs(setup) == []


@pytest.mark.parametrize("vndk_apex,copied", [
    ("", ["android.hardware.graphics.allocator-V2-ndk.so", "android.hardware.graphics.common-V4-ndk.so",
          "libutilscallstack.so"]),
    ("1", ["android.hardware.graphics.allocator-V2-ndk.so", "android.hardware.graphics.common-V4-ndk.so"])],
    ids=["no-vndk", "vndk-apex"])
def test_only_llndk_of_a_system_without_vndk(setup, monkeypatch, vndk_apex, copied):
    """Android 15 and later have no VNDK: of the system, the vendor's libraries reach only its
    LLNDK libraries; a library in system/lib64 beyond those comes from Halium's VNDK as well."""
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so libutilscallstack.so")
    monkeypatch.setenv("FAKE_LLNDK", "libc.so liblog.so libbinder_ndk.so")
    monkeypatch.setenv("FAKE_VNDK_APEX", vndk_apex)
    v = vendor_gpu(setup)
    elf(v / "lib64" / "egl" / "mt6878" / "libGLES_mali.so",
        ["libged.so", "android.hardware.graphics.allocator-V2-ndk.so", "libutilscallstack.so", "libc.so"])
    elf(setup.tmp / "proc" / "251" / "apex" / "vndk.v34" / "lib64" / "libutilscallstack.so", ["libc.so"])
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert overlay_libs(setup) == copied


def test_32_bit_driver_keeps_preloading(setup):
    vendor_gpu(setup, egl32=True)
    write_cfg(setup, {"persist.waydroid.width": "476", "ro.zygote.disable_gl_preload": "true"})
    setup.main()
    assert "ro.zygote.disable_gl_preload" not in read_cfg(setup)["properties"]


def test_without_halium_s_vndk(setup, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so")
    vendor_gpu(setup)
    shutil.rmtree(setup.tmp / "proc")
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert overlay_libs(setup) == []
    assert "android.hardware.graphics.allocator-V2-ndk.so" in capsys.readouterr().out


def test_vendor_without_graphics_hals_takes_the_overlay_back(setup, monkeypatch):
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so")
    v = vendor_gpu(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    before = read_cfg(setup)
    os.unlink(v / "bin" / "hw" / "android.hardware.graphics.allocator-V2-service-mediatek")
    setup.main()
    lib64 = os.path.join(setup.OVERLAY, "vendor", "lib64")
    assert overlay_libs(setup) == []
    assert not os.path.lexists(os.path.join(lib64, "hw", "mapper.mediatek.so"))
    assert not os.path.lexists(os.path.join(setup.OVERLAY, "vendor", "etc", "mali_platform.config"))
    assert open(os.path.join(setup.OVERLAY, "system", "etc", "hosthals.xml")).read() == setup.HOSTHALS_NONE
    # waydroid.cfg stays as it is
    after = read_cfg(setup)
    assert {s: dict(after[s]) for s in after.sections()} == {s: dict(before[s]) for s in before.sections()}


def test_without_graphics_hals_from_the_start(setup):
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert open(os.path.join(setup.OVERLAY, "system", "etc", "hosthals.xml")).read() == setup.HOSTHALS_NONE
    assert open(setup.GRAPHICS_STATE).read() == ""


def test_a_link_that_was_there_already(setup):
    vendor_gpu(setup)
    link = os.path.join(setup.OVERLAY, "vendor", "lib64", "hw", "mapper.mediatek.so")
    os.makedirs(os.path.dirname(link))
    os.symlink("/somewhere/else", link)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert os.readlink(link) == "/vendor_extra/lib64/hw/mapper.mediatek.so"


def test_elf_needed_of_files_that_are_no_elf(setup, tmp_path):
    (tmp_path / "text").write_text("not an elf")
    assert setup.elf_needed(str(tmp_path / "text")) == []
    assert setup.elf_needed(str(tmp_path / "missing")) == []
    elf(tmp_path / "plain.so")
    assert setup.elf_needed(str(tmp_path / "plain.so")) == []


def test_unreadable_vendor_props(setup):
    os.makedirs(setup.tmp / "vendor" / "build.prop")
    assert setup.vendor_props() == {}


# ---- the vendor's cameras ----

VENDOR_MANIFEST = """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.camera.provider</name>
        <version>2</version>
        <interface>
            <name>ICameraProvider</name>
            <instance>internal/0</instance>
        </interface>
    </hal>
    <hal format="aidl">
        <name>android.hardware.nfc</name>
        <fqname>INfc/default</fqname>
    </hal>
    <hal format="hidl">
        <name>android.hardware.camera.provider</name>
        <fqname>@2.4::ICameraProvider/legacy/0</fqname>
    </hal>
</manifest>
"""


def vendor_cameras(setup, halium_sdk="34"):
    vintf = setup.tmp / "vendor" / "etc" / "vintf"
    (vintf / "manifest").mkdir(parents=True, exist_ok=True)
    (vintf / "manifest.xml").write_text(VENDOR_MANIFEST)
    (vintf / "manifest" / "broken.xml").write_text("<manifest")
    (vintf / "manifest" / "extra.xml").write_text(
        '<manifest version="2.0" type="device"><hal format="aidl">'
        "<name>android.hardware.camera.provider</name><fqname>ICameraProvider/external/1</fqname>"
        "</hal></manifest>")
    halium = setup.tmp / "halium-system"
    (halium / "lib64").mkdir(parents=True, exist_ok=True)
    (halium / "lib64" / "libcamera_metadata.so").write_text("android 14")
    if halium_sdk is not None:
        (halium / "build.prop").write_text(f"ro.build.version.sdk={halium_sdk}\n")


def camera_files(setup):
    return (os.path.join(setup.OVERLAY, "vendor", "etc", "vintf", "manifest", "plinius-camera.xml"),
            os.path.join(setup.OVERLAY, "system", "lib64", "libcamera_metadata.so"))


def test_cameras_of_the_vendor(setup):
    vendor_cameras(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    manifest, metadata = camera_files(setup)
    # Each AIDL provider instance, declared at the version Android 13 knows
    assert open(manifest).read() == (
        '<manifest version="1.0" type="device">\n    <hal format="aidl">\n'
        "        <name>android.hardware.camera.provider</name>\n        <version>1</version>\n"
        "        <fqname>ICameraProvider/internal/0</fqname>\n"
        "        <fqname>ICameraProvider/external/1</fqname>\n    </hal>\n</manifest>\n")
    # Halium's Android (14) is newer than the image's (13): its camera metadata library
    assert open(metadata).read() == "android 14"


@pytest.mark.parametrize("sdk", ["33", None, "x"], ids=["same-android", "no-build-prop", "bad-sdk"])
def test_camera_metadata_only_from_a_newer_android(setup, sdk):
    vendor_cameras(setup, halium_sdk=sdk)
    _manifest, metadata = camera_files(setup)
    os.makedirs(os.path.dirname(metadata))
    with open(metadata, "w") as f:
        f.write("old")
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert not os.path.exists(metadata)


def test_vendor_without_cameras_takes_them_back(setup):
    vendor_cameras(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    shutil.rmtree(setup.tmp / "vendor" / "etc" / "vintf")
    setup.main()
    manifest, metadata = camera_files(setup)
    assert not os.path.exists(manifest) and not os.path.exists(metadata)


def test_unreadable_image_keeps_halium_s_camera_library_out(setup, monkeypatch):
    monkeypatch.setenv("FAKE_MOUNT_FAILS", "1")
    vendor_cameras(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    manifest, metadata = camera_files(setup)
    assert os.path.exists(manifest) and not os.path.exists(metadata)


# ---- what the vendor image declares for a HAL a bridge serves ----

HEALTH_EXAMPLE = """<manifest version="9.0" type="device">
    <hal format="aidl">
        <name>android.hardware.health</name>
        <version>4</version>
        <fqname>IHealth/default</fqname>
    </hal>
</manifest>
"""


def vendor_image_tree(setup):
    """Waydroid's vendor image as Android 16's: an example IHealth (a manifest of its own and its
    service), a manifest with health and power together, a power service, an unreadable manifest."""
    tree = setup.tmp / "vendor-image"
    (tree / "etc" / "vintf" / "manifest").mkdir(parents=True)
    (tree / "etc" / "init").mkdir(parents=True)
    vintf = tree / "etc" / "vintf" / "manifest"
    (vintf / "android.hardware.health-service.example.xml").write_text(HEALTH_EXAMPLE)
    (vintf / "both.xml").write_text(
        '<manifest version="9.0" type="device"><hal format="aidl"><name>android.hardware.health</name>'
        "<interface><name>IHealth</name><instance>default</instance></interface></hal>"
        '<hal format="aidl"><name>android.hardware.power</name><fqname>IPower/default</fqname></hal>'
        '<hal format="hidl"><name>android.hardware.light</name><fqname>@2.0::ILight/default</fqname></hal>'
        "</manifest>")
    (vintf / "broken.xml").write_text("<manifest")
    # The bridge's real manifest
    shutil.copyfile(PKG / "waydroid-plinius" / "plinius-health.xml", setup.tmp / "share" / "vintf" / "plinius-health.xml")
    init = tree / "etc" / "init"
    # As Android 16's: named as its manifest, without an interface line
    (init / "android.hardware.health-service.example.rc").write_text(
        "service vendor.health-default /vendor/bin/hw/android.hardware.health-service.example\n"
        "    class hal\n    user system\n")
    (init / "health-lazy.rc").write_text("service h /h\n    interface aidl android.hardware.health.IHealth/default\n")
    (init / "power.rc").write_text("service p /p\n    interface aidl android.hardware.power.IPower/default\n")
    (init / "plain.rc").write_text("on boot\n    setprop a b\n")
    return tree


def hidden_paths(setup):
    root = os.path.join(setup.OVERLAY, "vendor", "etc")
    return sorted(os.path.relpath(os.path.join(d, f), setup.OVERLAY)
                  for d, _dirs, files in os.walk(root) for f in files
                  if stat.S_ISFIFO(os.lstat(os.path.join(d, f)).st_mode))


def test_vendor_s_own_hal_gives_way_to_a_bridge(setup, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_VENDOR_TREE", str(vendor_image_tree(setup)))
    (setup.images / "vendor.img").write_text("image")
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    hidden = ["vendor/etc/init/android.hardware.health-service.example.rc",
              "vendor/etc/init/health-lazy.rc",
              "vendor/etc/vintf/manifest/android.hardware.health-service.example.xml"]
    assert hidden_paths(setup) == hidden
    assert open(setup.HIDDEN_STATE).read() == "".join(h + "\n" for h in hidden)
    out = capsys.readouterr().out
    assert "Hidden for a bridge: vendor/etc/vintf/manifest/android.hardware.health-service.example.xml" in out
    # A manifest that declares more than the bridge serves stays (with a word in the journal)
    assert "both.xml declares more than a bridge serves: kept" in out
    # A second start changes nothing
    setup.main()
    assert "Hidden for a bridge" not in capsys.readouterr().out
    assert hidden_paths(setup) == hidden


def test_hidden_files_come_back_without_the_bridge(setup, monkeypatch):
    monkeypatch.setenv("FAKE_VENDOR_TREE", str(vendor_image_tree(setup)))
    (setup.images / "vendor.img").write_text("image")
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    # A regular file where a whiteout was is somebody else's: it stays
    rc = os.path.join(setup.OVERLAY, "vendor", "etc", "init", "android.hardware.health-service.example.rc")
    os.unlink(rc)
    open(rc, "w").write("mine")
    monkeypatch.setenv("FAKE_ACTIVE", " ".join(u for u in setup.BRIDGES if u != "health-hal-bridge.service"))
    setup.main()
    assert hidden_paths(setup) == [] and open(rc).read() == "mine"
    assert open(setup.HIDDEN_STATE).read() == ""


def test_nothing_hidden_without_the_vendor_image(setup, monkeypatch):
    monkeypatch.setenv("FAKE_VENDOR_TREE", str(vendor_image_tree(setup)))
    monkeypatch.setenv("FAKE_MOUNT_FAILS", "1")
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    assert hidden_paths(setup) == []


def test_hide_replaces_what_is_there(setup):
    path = os.path.join(setup.OVERLAY, "vendor", "etc", "init", "x.rc")
    os.makedirs(os.path.dirname(path))
    open(path, "w").write("old")
    setup.hide(path)
    assert stat.S_ISFIFO(os.lstat(path).st_mode)


def test_rc_hals_of_a_missing_file(setup):
    assert setup.rc_hals(str(setup.tmp / "missing.rc")) == set()


# ---- the vendor's allocator in the container (an image without host-AIDL passthrough) ----

MAPPER_MANIFEST = """<manifest version="1.0" type="device">
    <hal format="native">
        <name>mapper</name>
        <version>5.0</version>
        <interface><instance>mediatek</instance></interface>
    </hal>
</manifest>
"""
ALLOCATOR_MANIFEST = """<manifest version="1.0" type="device">
    <hal format="aidl">
        <name>android.hardware.graphics.allocator</name>
        <version>2</version>
        <fqname>IAllocator/default</fqname>
    </hal>
</manifest>
"""


def vendor_gpu_full(setup):
    """vendor_gpu() and what Android 16 needs of the vendor besides: an allocator of each version
    (the newest under a platform directory, as on the Plinius), the manifests of the allocator and
    the stable-C mapper, the GPU's capabilities."""
    v = vendor_gpu(setup)
    hw = v / "bin" / "hw"
    os.unlink(hw / "android.hardware.graphics.allocator-V2-service-mediatek")
    (hw / "mt6878").mkdir()
    elf(hw / "mt6878" / "android.hardware.graphics.allocator-V2-service-mediatek.mt6878", ["libgralloc_extra.so"])
    os.symlink("mt6878/android.hardware.graphics.allocator-V2-service-mediatek.mt6878",
               hw / "android.hardware.graphics.allocator-V2-service-mediatek")
    os.symlink("mt6878/android.hardware.graphics.allocator-V2-service-mediatek.mt6878",
               hw / "android.hardware.graphics.allocator-V2-service-mediatek.mt6878")
    (hw / "android.hardware.graphics.allocator-V1-service-mediatek").write_text("")
    elf(v / "lib64" / "libgralloc_extra.so", ["libc.so"])
    manifests = v / "etc" / "vintf" / "manifest"
    manifests.mkdir(parents=True)
    (manifests / "mapper.mediatek.xml").write_text(MAPPER_MANIFEST)
    (manifests / "manifest_allocator.xml").write_text(ALLOCATOR_MANIFEST)
    (manifests / "unreadable.xml").mkdir()
    (v / "etc" / "gralloc").mkdir()
    (v / "etc" / "gralloc" / "gpu.xml").write_text("<capabilities/>")
    return v


def test_allocator_in_the_container_without_host_aidl(setup, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SYSTEM_LIBS", "libc.so liblog.so libbinder_ndk.so")
    monkeypatch.setenv("FAKE_SDK", "36")
    vendor_gpu_full(setup)
    write_cfg(setup, {"persist.waydroid.width": "476"})
    setup.main()
    vendor = os.path.join(setup.OVERLAY, "vendor")
    name = "android.hardware.graphics.allocator-V2-service-mediatek"
    binary = os.path.join(vendor, "bin", "hw", name)
    # The newest allocator, copied from behind its links, executable
    assert not os.path.islink(binary) and open(binary, "rb").read(4) == b"\x7fELF"
    assert oct(os.stat(binary).st_mode & 0o777) == "0o755"
    assert open(os.path.join(vendor, "etc", "init", "plinius-allocator.rc")).read() == setup.ALLOCATOR_RC % name
    manifests = os.path.join(vendor, "etc", "vintf", "manifest")
    assert open(os.path.join(manifests, "plinius-manifest_allocator.xml")).read() == ALLOCATOR_MANIFEST
    assert open(os.path.join(manifests, "plinius-mapper.mediatek.xml")).read() == MAPPER_MANIFEST
    assert os.readlink(os.path.join(vendor, "etc", "gralloc")) == "/vendor_extra/etc/gralloc"
    # Shared memory as memfd for Android 16
    assert read_cfg(setup)["properties"]["sys.use_memfd"] == "true"
    # The vendor's allocator goes without its own platform directory: nothing found nowhere
    assert "libgralloc_extra" not in capsys.readouterr().out
    # Without its graphics HALs, the vendor's allocator leaves again
    shutil.rmtree(setup.tmp / "vendor" / "bin")
    setup.main()
    assert not os.path.lexists(binary)
    assert not os.path.lexists(os.path.join(vendor, "etc", "init", "plinius-allocator.rc"))
    assert not os.path.lexists(os.path.join(vendor, "etc", "gralloc"))


def test_no_allocator_in_the_container_with_host_aidl(setup, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_AIDL", "1")
    vendor_gpu_full(setup)
    write_cfg(setup, {"persist.waydroid.width": "476", "sys.use_memfd": "true"})
    setup.main()
    vendor = os.path.join(setup.OVERLAY, "vendor")
    assert not os.path.lexists(os.path.join(vendor, "bin", "hw"))
    assert not os.path.lexists(os.path.join(vendor, "etc", "init", "plinius-allocator.rc"))
    assert not os.path.lexists(os.path.join(vendor, "etc", "vintf", "manifest", "plinius-manifest_allocator.xml"))
    # The mapper's declaration is harmless before Android 14 and stays; memfd only from Android 14
    assert os.path.isfile(os.path.join(vendor, "etc", "vintf", "manifest", "plinius-mapper.mediatek.xml"))
    assert "sys.use_memfd" not in read_cfg(setup)["properties"]


def test_vendor_allocator_without_one(setup):
    os.makedirs(setup.tmp / "vendor" / "bin" / "hw")
    (setup.tmp / "vendor" / "bin" / "hw" / "android.hardware.graphics.allocator-Vx-service").write_text("")
    assert setup.vendor_allocator() is None


def test_native_mapper_of_a_missing_file(setup):
    assert setup.native_mapper(str(setup.tmp / "missing.xml")) is False


def test_host_aidl_of_an_unreadable_image(setup, monkeypatch):
    monkeypatch.setenv("FAKE_MOUNT_FAILS", "1")
    write_cfg(setup, {})
    assert setup.host_aidl(setup.load_cfg()) is False


def test_place_a_copy_where_a_link_was(setup, tmp_path):
    path = os.path.join(setup.OVERLAY, "vendor", "x.xml")
    os.makedirs(os.path.dirname(path))
    (tmp_path / "elsewhere").write_text("keep")
    os.symlink(str(tmp_path / "elsewhere"), path)
    (tmp_path / "source").write_text("new")
    setup.place(path, source=str(tmp_path / "source"))
    assert not os.path.islink(path) and open(path).read() == "new"
    assert (tmp_path / "elsewhere").read_text() == "keep"


# --- containment: device filter, AppArmor profile, mounts and capabilities (before every start) ---

PATCHES = PKG / "waydroid-plinius"
WAYDROID_CONFIG = """# Waydroid LXC Config
lxc.rootfs.path = /var/lib/waydroid/rootfs
lxc.cap.keep = audit_control sys_nice sys_admin sys_time net_admin syslog mknod chown
lxc.include = /var/lib/waydroid/lxc/waydroid/config_nodes
lxc.apparmor.profile = unconfined
lxc.no_new_privs = 1
"""


@pytest.fixture
def contained(setup, tmp_path, monkeypatch):
    """The container's configuration in tmp, as Waydroid writes it; devices that need root to make
    (a GPU, a block device, the device-mapper) are stat results of names under /fake."""
    lxc = tmp_path / "lxc"
    lxc.mkdir()
    monkeypatch.setattr(setup, "LXC_DIR", str(lxc))
    monkeypatch.setattr(setup, "APPARMOR_PROFILES", str(tmp_path / "apparmor-profiles"))
    monkeypatch.setattr(setup, "OVERLAY_RW", str(tmp_path / "overlay_rw"))
    # The phone's loop devices: none, and no loop-control, unless a test makes them
    monkeypatch.setattr(setup, "SYS_BLOCK", str(tmp_path / "sys-block"))
    monkeypatch.setattr(setup, "DEV", str(tmp_path / "dev-nodes"))
    monkeypatch.setattr(setup, "LOOP_CONTROL_NODE", str(tmp_path / "dev-nodes" / "loop-control"))
    fake = {"/fake/mali0": (stat.S_IFCHR, 10, 103), "/fake/sda": (stat.S_IFBLK, 8, 0),
            "/fake/device-mapper": (stat.S_IFCHR, 10, 236)}
    real_stat = os.stat

    class Stat:
        def __init__(self, path):
            kind, major, minor = fake[path]
            self.st_mode = kind | 0o666
            self.st_rdev = os.makedev(major, minor)

    monkeypatch.setattr(setup.os, "stat", lambda p, *a, **kw: Stat(p) if p in fake else real_stat(p, *a, **kw))
    # The journal: what would go there, never into the journal of the machine the tests run on
    setup.journal = []
    monkeypatch.setattr(setup.syslog, "openlog", lambda ident, option, facility: setup.journal.append(("open", ident)))
    monkeypatch.setattr(setup.syslog, "syslog", lambda priority, text: setup.journal.append((priority, text)))
    monkeypatch.setattr(setup.syslog, "closelog", lambda: setup.journal.append(("close",)))
    (lxc / "config").write_text(WAYDROID_CONFIG)
    (lxc / "config_nodes").write_text("\n".join([
        "lxc.mount.entry = tmpfs dev tmpfs nosuid 0 0",
        "lxc.mount.entry = /dev/null dev/null none bind,create=file,optional 0 0",
        "lxc.mount.entry = /fake/mali0 dev/mali0 none bind,create=file,optional 0 0",
        "lxc.mount.entry = /fake/mali0 dev/mali-again none bind,create=file,optional 0 0",
        "lxc.mount.entry = /fake/sda dev/sda none bind,create=file,optional 0 0",
        "lxc.mount.entry = /fake/device-mapper dev/device-mapper none bind,create=file,optional 0 0",
        "lxc.mount.entry = /dev dev/char none bind,create=dir,optional 0 0",
        "lxc.mount.entry = /missing dev/missing none bind,create=file,optional 0 0",
        "lxc.mount.entry = /sys/kernel/debug sys/kernel/debug none rbind,create=dir,optional 0 0",
        "lxc.mount.entry = /sys/class/leds/vibrator sys/class/leds/vibrator none bind,create=dir,optional 0 0",
        "# a comment Waydroid does not write, kept as it is",
        "lxc.mount.entry",
    ]) + "\n")
    setup.lxc = lxc
    return setup


def loaded(mod, *names):
    with open(mod.APPARMOR_PROFILES, "w") as f:
        f.write("".join("%s (enforce)\n" % n for n in names))


def test_containment_filters_devices_and_drops_mounts(contained, capsys):
    loaded(contained, "plinius.waydroid", "plinius.dnsfilter")
    assert contained.setup_containment() == 0
    out = capsys.readouterr().out
    assert "Not given to Android: /sys/kernel/debug" in out
    assert "Not given to Android: /sys/class/leds/vibrator" in out
    nodes = (contained.lxc / "config_nodes").read_text()
    assert "kernel/debug" not in nodes and "leds/vibrator" not in nodes
    assert "/fake/sda dev/sda" in nodes and "# a comment" in nodes
    rules = (contained.lxc / "config_plinius").read_text().splitlines()
    assert rules[1] == "lxc.cgroup2.devices.deny = a"
    allowed = [r.split(" = ")[1] for r in rules[2:]]
    # The fixed ones, then the GPU once; /dev/null is among the fixed ones already. No block
    # device, no device-mapper, no directory, nothing that is not there
    assert allowed == list(contained.FIXED_DEVICES) + ["c 10:103 rwm"]
    assert "c 1:11 wm" in allowed


def test_containment_sets_profile_capabilities_and_include(contained, capsys):
    loaded(contained, "plinius.waydroid")
    assert contained.setup_containment() == 0
    config = (contained.lxc / "config").read_text().splitlines()
    caps = [l for l in config if l.startswith("lxc.cap.keep")]
    # syslog stays: without it vold failed and Android rebooted
    assert caps == ["lxc.cap.keep = audit_control sys_nice sys_admin net_admin syslog mknod chown"]
    assert [l for l in config if l.startswith("lxc.apparmor.profile")] == ["lxc.apparmor.profile = plinius.waydroid"]
    include = "lxc.include = %s" % (contained.lxc / "config_plinius")
    assert config.count(include) == 1
    assert "lxc.no_new_privs = 1" in config
    # Again before the next start: nothing changes, the include stays once
    before = {p: p.read_text() for p in contained.lxc.iterdir()}
    assert contained.setup_containment() == 0
    assert {p: p.read_text() for p in contained.lxc.iterdir()} == before


@pytest.mark.parametrize("profiles", [None, (), ("plinius.cupsd", "plinius.waydroid-old")])
def test_containment_without_the_profile_stops_the_start(contained, capsys, profiles):
    # No profile file (AppArmor off) or the profile not loaded: unconfined, Android's root would
    # be the phone's root, so the container does not start (0005 runs this with check=True),
    # and the journal says why; nothing of the configuration is touched
    if profiles is not None:
        loaded(contained, *profiles)
    before = {p.name: p.read_text() for p in contained.lxc.iterdir()}
    assert contained.setup_containment() == 1
    text = ("The AppArmor profile plinius.waydroid is not loaded: Android does not start without it "
            "(plinius-apparmor loads it at boot)")
    assert text in capsys.readouterr().err
    assert contained.journal == [("open", "waydroid-plinius-setup"), (contained.syslog.LOG_ERR, text), ("close",)]
    assert {p.name: p.read_text() for p in contained.lxc.iterdir()} == before


def test_containment_once_the_profile_is_loaded_again(contained, capsys):
    assert contained.setup_containment() == 1
    loaded(contained, "plinius.waydroid")
    assert contained.setup_containment() == 0
    assert "lxc.apparmor.profile = plinius.waydroid\n" in (contained.lxc / "config").read_text()


def test_containment_without_configuration_fails(contained, capsys):
    (contained.lxc / "config_nodes").unlink()
    assert contained.setup_containment() == 1
    assert "configuration is missing" in capsys.readouterr().err


def test_containment_is_all_the_flag_does(contained, monkeypatch, fake_bin):
    # Before lxc-start (0005) only the containment runs, even without waydroid.cfg
    loaded(contained, "plinius.waydroid")
    monkeypatch.setattr(contained.sys, "argv", ["waydroid-plinius-setup", "--containment"])
    assert contained.main() == 0
    assert (contained.lxc / "config_plinius").exists()
    assert fake_bin.calls("mount") == [] and fake_bin.calls("waydroid") == []


def test_device_rule_of_what_is_no_device(contained):
    assert contained.device_rule("/missing") is None
    assert contained.device_rule(str(contained.tmp)) is None
    assert contained.device_rule("/dev/null") == "c 1:3 rwm"


def test_waydroid_runs_the_containment_before_every_start():
    patch = (PATCHES / "0005-lxc-Contain-the-container-before-every-start.patch").read_text()
    assert '+PLINIUS_CONTAINMENT = ["/usr/lib/waydroid-plinius/waydroid-plinius-setup", "--containment"]' in patch
    # In start(), before lxc-start, and failing stops the start
    assert "+    tools.helpers.run.user(args, PLINIUS_CONTAINMENT, check=True)\n" \
           '     command = ["lxc-start"' in patch
    assert "--containment" in SCRIPT.read_text()


def test_every_firewall_rule_of_the_start_goes_at_the_stop():
    patch = (PATCHES / "0006-net-Only-answers-into-the-container-only-DNS-and-DHC.patch").read_text()
    added = [l[1:].strip() for l in patch.splitlines() if l.startswith("+") and "_BIN" in l]
    inserted = {l.replace(" -I ", " ") for l in added if " -I " in l}
    deleted = {l.replace(" -D ", " ") for l in added if " -D " in l}
    assert inserted == deleted
    # Into the container only answers, then nothing; out of it only DNS and DHCP to the host;
    # no adb from the host
    assert "$IPTABLES_BIN $use_iptables_lock -I FORWARD -o ${LXC_BRIDGE} -j DROP" in added
    assert "$IPTABLES_BIN $use_iptables_lock -I INPUT -i ${LXC_BRIDGE} -j DROP" in added
    assert "$IP6TABLES_BIN $use_iptables_lock -I INPUT -i ${LXC_BRIDGE} -j DROP" in added
    assert "$IPTABLES_BIN $use_iptables_lock -I OUTPUT -o ${LXC_BRIDGE} -p tcp --dport 5555 -j REJECT" in added
    assert "-I FORWARD -o ${LXC_BRIDGE} -j ACCEPT" not in "\n".join(added)
    # The same with nftables
    nft = [l[1:].strip() for l in patch.splitlines() if l.startswith("+add ")]
    assert "add rule inet lxc forward oifname ${LXC_BRIDGE} ct state established,related accept;" in nft
    assert "add rule inet lxc forward oifname ${LXC_BRIDGE} drop;" in nft
    assert "add rule inet lxc input iifname ${LXC_BRIDGE} drop;" in nft
    assert "add rule inet lxc output oifname ${LXC_BRIDGE} tcp dport 5555 reject;" in nft


def test_containment_drops_what_android_wrote_over_its_images(contained, capsys, tmp_path):
    # Shared by every user of the phone: a change of one session never reaches the next one
    rw = tmp_path / "overlay_rw"
    (rw / "system" / "xbin").mkdir(parents=True)
    (rw / "system" / "xbin" / "su").write_text("planted")
    (rw / "system" / "build.prop").write_text("changed")
    (rw / "vendor").mkdir()
    os.symlink(tmp_path / "elsewhere", rw / "vendor" / "link")
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "file").write_text("not Android's")
    os.symlink(tmp_path / "keep", rw / "odd-layer")
    (rw / "a-file").write_text("no layer")
    loaded(contained, "plinius.waydroid")
    assert contained.setup_containment() == 0
    out = capsys.readouterr().out
    assert "Dropped what Android wrote over its images: system/build.prop, system/xbin, vendor/link" in out
    # The layers stay (Waydroid mounts them), what a link points to is never followed
    assert sorted(os.listdir(rw)) == ["a-file", "odd-layer", "system", "vendor"]
    assert os.listdir(rw / "system") == [] and os.listdir(rw / "vendor") == []
    assert (tmp_path / "keep" / "file").read_text() == "not Android's"
    # Nothing there next time: nothing to say
    assert contained.setup_containment() == 0
    assert "Dropped" not in capsys.readouterr().out


def make_loop(mod, number, minor, backing=None, node=True):
    d = os.path.join(mod.SYS_BLOCK, "loop%d" % number)
    os.makedirs(os.path.join(d, "loop"), exist_ok=True)
    with open(os.path.join(d, "dev"), "w") as f:
        f.write("7:%d\n" % minor)
    if backing:
        with open(os.path.join(d, "loop", "backing_file"), "w") as f:
            f.write(backing + "\n")
    if node:
        os.makedirs(mod.DEV, exist_ok=True)
        open(os.path.join(mod.DEV, "loop%d" % number), "w").close()


def test_android_gets_free_loop_devices_never_the_phones(contained, monkeypatch):
    # The phone's own (its root file system, the modem's data) are set up; the minors go in eights
    make_loop(contained, 0, 0, "/userdata/rootfs.img")
    make_loop(contained, 1, 8, "/userdata/nvdata.img")
    make_loop(contained, 2, 16)
    make_loop(contained, 3, 24, node=False)
    os.makedirs(os.path.join(contained.SYS_BLOCK, "loopback"))
    os.makedirs(contained.DEV, exist_ok=True)
    open(contained.LOOP_CONTROL_NODE, "w").close()
    monkeypatch.setattr(contained, "ANDROID_LOOPS", 3)
    added = []

    def add(numbers):
        # The kernel makes loop4 at the minor of its choice, udev its node
        added.append(list(numbers))
        make_loop(contained, 4, 32)

    monkeypatch.setattr(contained, "add_loops", add)
    with open(os.path.join(contained.LXC_DIR, "config_nodes"), "a") as f:
        f.write("lxc.mount.entry = /dev/loop9 dev/block/loop9 none bind,create=file,optional 0 0\n"
                "lxc.mount.entry = /dev/loop-control dev/loop-control none bind,create=file,optional 0 0\n")
    loaded(contained, "plinius.waydroid")
    assert contained.setup_containment() == 0
    # Two free ones were too few: one more made, after the highest there is
    assert added == [[4]]
    nodes = (contained.lxc / "config_nodes").read_text().splitlines()
    loops = [l for l in nodes if "loop" in l]
    assert loops == [
        "lxc.mount.entry = %s dev/loop-control none bind,create=file,optional 0 0" % contained.LOOP_CONTROL_NODE,
        "lxc.mount.entry = %s/loop2 dev/block/loop2 none bind,create=file,optional 0 0" % contained.DEV,
        "lxc.mount.entry = %s/loop4 dev/block/loop4 none bind,create=file,optional 0 0" % contained.DEV,
    ]
    rules = (contained.lxc / "config_plinius").read_text()
    assert "allow = c 10:237 rwm\n" in rules
    assert "allow = b 7:16 rwm\n" in rules and "allow = b 7:32 rwm\n" in rules
    # Never the phone's own, never a loop device without a node
    assert "b 7:0 " not in rules and "b 7:8 " not in rules and "b 7:24 " not in rules
    assert rules.count("c 10:237") == 1


def test_enough_free_loop_devices_make_no_new_ones(contained, monkeypatch):
    for n in range(3):
        make_loop(contained, n, n * 8)
    open(contained.LOOP_CONTROL_NODE, "w").close()
    monkeypatch.setattr(contained, "ANDROID_LOOPS", 2)
    monkeypatch.setattr(contained, "add_loops", lambda numbers: pytest.fail("made loop devices"))
    assert [l[0] for l in contained.android_loops()] == [0, 1]


def test_loop_dev_of_odd_sysfs(contained):
    make_loop(contained, 5, 40)
    assert contained.loop_dev(5) == (7, 40)
    assert contained.loop_dev(6) is None
    with open(os.path.join(contained.SYS_BLOCK, "loop5", "dev"), "w") as f:
        f.write("259:1\n")
    assert contained.loop_dev(5) is None
    with open(os.path.join(contained.SYS_BLOCK, "loop5", "dev"), "w") as f:
        f.write("garbage\n")
    assert contained.loop_dev(5) is None


def test_add_loops_asks_the_kernel_and_waits_for_udev(contained, monkeypatch, fake_bin):
    import fcntl
    os.makedirs(contained.DEV, exist_ok=True)
    open(contained.LOOP_CONTROL_NODE, "w").close()
    asked = []

    def ioctl(fd, request, arg):
        asked.append((request, arg))
        if arg == 7:
            raise OSError(17, "exists")

    monkeypatch.setattr(fcntl, "ioctl", ioctl)
    fake_bin.stub("udevadm")
    contained.add_loops(range(6, 9))
    assert asked == [(0x4C80, 6), (0x4C80, 7), (0x4C80, 8)]
    assert fake_bin.calls("udevadm") == [["settle", "--timeout=10"]]


# --- Android's /metadata (0007): its feature flags, next to the user's data ---

METADATA_PATCH = PATCHES / "0007-lxc-Give-Android-a-metadata-of-the-user-s-own.patch"
SESSION_PATCH = PATCHES / "0011-lxc-Bind-the-session-s-paths-only-as-root-s-own-moun.patch"
ROOT_BIND = "/run/waydroid-plinius/session/"


def hunk_code(patch, path, index, context=False):
    """One hunk of a patch to one file as code: the lines it adds, with context=True the hunk as
    it is after the patch (the lines it adds and those around them)."""
    import textwrap
    hunks, inside = [], False
    for line in patch.read_text().splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(" b/" + path)
        elif not inside or line.startswith(("+++", "---", "-- ")):
            continue
        elif line.startswith("@@"):
            hunks.append([])
        elif hunks and line.startswith("+") or (context and hunks and line.startswith(" ")):
            hunks[-1].append(line[1:])
        elif hunks and line == "" and context:
            hunks[-1].append("")
    return textwrap.dedent("\n".join(hunks[index]))


def added_code(patch, path):
    """The lines a patch adds to one file, as code (a single hunk each)."""
    return hunk_code(patch, path, 0)


def session_config(code, session, bind):
    """Runs a part of generate_session_lxc_config with plinius_bind as bind(kind, path); the
    entries it would put into the config and the binds it asked for."""
    import logging
    import types
    entries, asked = [], []

    def make_entry(src, dist=None, mnt_type="none", options="rbind,create=file 0 0"):
        entries.append((src, dist, options))
        return True

    def plinius_bind(session_, kind, path):
        assert session_ is session
        asked.append((kind, path))
        return bind(kind, path)
    tools = types.SimpleNamespace(config=types.SimpleNamespace(defaults={
        "container_xdg_runtime_dir": "/run/xdg", "container_wayland_display": "wayland-0",
        "container_pulse_runtime_path": "/run/xdg/pulse"}))
    exec(code, {"os": os, "stat": stat, "logging": logging, "session": session, "make_entry": make_entry,
                "plinius_bind": plinius_bind, "tools": tools})
    return entries, asked


def root_bind(kind, path):
    """plinius_bind as for a path of the user's: root's mount of it"""
    return ROOT_BIND + kind


def bind_metadata(session, bind=root_bind):
    """Runs what 0007 adds to the session's lxc config; the entries it would bind."""
    return session_config(added_code(METADATA_PATCH, "tools/helpers/lxc.py"), session, bind)


def test_android_gets_root_s_mount_of_the_users_metadata(tmp_path):
    # lxc-start binds root's mount of it, never the user's path, which a link could have
    # replaced by the time lxc-start resolves it
    state = tmp_path / "waydroid"
    session = {"waydroid_data": str(state / "data"), "user_id": "32011"}
    entries, asked = bind_metadata(session)
    assert asked == [("metadata", str(state / "metadata"))]
    assert entries == [(ROOT_BIND + "metadata", "metadata", "rbind,optional 0 0")]


def test_android_gets_no_metadata_that_is_not_the_users_own(tmp_path, caplog):
    session = {"waydroid_data": str(tmp_path / "waydroid" / "data"), "user_id": "32011"}
    assert bind_metadata(session, bind=lambda kind, path: "")[0] == []
    assert "No metadata directory of the user's own: " + str(tmp_path / "waydroid" / "metadata") in caplog.text


def test_the_session_makes_metadata_readable_for_androids_services(tmp_path):
    # aconfigd runs as Android's system user: with 0700 it wrote no flags and Android 16
    # stopped at boot
    code = added_code(METADATA_PATCH, "tools/actions/session_manager.py")
    data = tmp_path / "waydroid" / "data"
    data.mkdir(parents=True)
    old = os.umask(0o077)
    try:
        exec(code, {"os": os, "waydroid_data": str(data)})
    finally:
        os.umask(old)
    metadata = tmp_path / "waydroid" / "metadata"
    assert stat.S_IMODE(metadata.stat().st_mode) == 0o755
    # Once made, its mode is Android's business
    metadata.chmod(0o750)
    exec(code, {"os": os, "waydroid_data": str(data)})
    assert stat.S_IMODE(metadata.stat().st_mode) == 0o750


def test_the_package_applies_the_metadata_patch():
    pkgbuild = (PATCHES / "PKGBUILD").read_text()
    assert METADATA_PATCH.name in pkgbuild.split("prepare()")[0]
    assert '-i "$srcdir/%s"' % METADATA_PATCH.name in pkgbuild.split("prepare()")[1]


# --- plinius_bind (0007): the session's paths as root's own mounts ---

def plinius_bind_function(command):
    """plinius_bind of 0007, running command instead of waydroid-plinius-setup --bind."""
    import logging
    import subprocess
    namespace = {"subprocess": subprocess, "logging": logging}
    exec(hunk_code(METADATA_PATCH, "tools/helpers/lxc.py", 1), namespace)
    assert namespace["PLINIUS_BIND"] == ["/usr/lib/waydroid-plinius/waydroid-plinius-setup", "--bind"]
    namespace["PLINIUS_BIND"] = command
    return namespace["plinius_bind"]


def test_plinius_bind_asks_the_helper_and_takes_what_it_prints(fake_bin, caplog):
    stub = fake_bin.stub("bind", 'echo "said why" >&2; echo "  /run/waydroid-plinius/session/$3  "')
    bind = plinius_bind_function([str(stub), "--bind"])
    assert bind({"user_id": "32011"}, "metadata", "/home/u/.local/share/waydroid/metadata") == \
        "/run/waydroid-plinius/session/metadata"
    assert fake_bin.calls("bind") == [["--bind", "32011", "metadata", "/home/u/.local/share/waydroid/metadata"]]
    assert "said why" in caplog.text


def test_plinius_bind_without_the_helper(fake_bin, tmp_path, caplog):
    assert plinius_bind_function([str(tmp_path / "missing")])({"user_id": "32011"}, "data", "/x") == ""
    assert "Not bound into Android: /x" in caplog.text
    stub = fake_bin.stub("quiet", "exit 0")
    assert plinius_bind_function([str(stub)])({"user_id": "32011"}, "data", "/x") == ""


# --- the session's sockets and data (0011): only as root's mounts ---

def session_paths(session, bind=root_bind):
    return session_config(hunk_code(SESSION_PATCH, "tools/helpers/lxc.py", 0, context=True), session, bind)


SESSION = {"user_id": "32011", "xdg_runtime_dir": "/run/user/32011", "wayland_display": "wayland-0",
           "pulse_runtime_path": "/run/user/32011/pulse", "waydroid_data": "/home/u/.local/share/waydroid/data"}


def test_the_session_s_paths_are_bound_as_root_s_mounts():
    # The user's paths reach lxc-start only as root's mounts of what was checked: a name swapped
    # for a link after the check (or a path of someone else's to begin with) never reaches it
    entries, asked = session_paths(dict(SESSION))
    assert asked == [("wayland", "/run/user/32011/wayland-0"), ("pulse", "/run/user/32011/pulse/native"),
                     ("data", "/home/u/.local/share/waydroid/data")]
    assert entries == [("tmpfs", "/run/xdg", "create=dir 0 0"),
                       (ROOT_BIND + "wayland", "run/xdg/wayland-0", "rbind,create=file 0 0"),
                       (ROOT_BIND + "pulse", "run/xdg/pulse/native", "rbind,create=file 0 0"),
                       (ROOT_BIND + "data", "data", "rbind 0 0")]
    assert not any(src.startswith(("/home", "/run/user")) for src, _, _ in entries)


@pytest.mark.parametrize("kind, error", [("wayland", "Failed to bind Wayland socket"),
                                         ("data", "Failed to bind userdata")])
def test_no_start_without_the_users_own_socket_or_data(kind, error):
    with pytest.raises(OSError, match=error):
        session_paths(dict(SESSION), bind=lambda k, path: "" if k == kind else root_bind(k, path))


def test_android_s_own_pulseaudio_address_where_there_is_one(tmp_path):
    # pipewire-pulse.conf.d/50-waydroid-plinius.conf gives the session's pipewire-pulse an address
    # of Android's own ("android"), whose clients it marks as Android's; until pipewire-pulse has
    # read it the common one, as before
    pulse = tmp_path / "pulse"
    pulse.mkdir()
    session = dict(SESSION, pulse_runtime_path=str(pulse))
    _, asked = session_paths(dict(session))
    assert ("pulse", str(pulse / "native")) in asked
    (pulse / "android").touch()
    entries, asked = session_paths(dict(session))
    assert ("pulse", str(pulse / "android")) in asked and ("pulse", str(pulse / "native")) not in asked
    # In the container it stays Android's PulseAudio socket
    assert (ROOT_BIND + "pulse", "run/xdg/pulse/native", "rbind,create=file 0 0") in entries


def test_the_pulseaudio_address_of_android_comes_with_the_package():
    conf = (PATCHES / "pipewire-pulse-android.conf").read_text()
    body = conf[conf.index("pulse.properties"):]
    # The list replaces pipewire-pulse.conf's: the common address stays in it
    assert '"unix:native"' in body
    assert '{ address = "unix:android" client.access = "plinius-android" }' in body
    pkgbuild = (PATCHES / "PKGBUILD").read_text()
    assert "\tpipewire-pulse-android.conf\n" in pkgbuild
    assert ('install -Dm644 pipewire-pulse-android.conf \\\n'
            '\t\t"$pkgdir/usr/share/pipewire/pipewire-pulse.conf.d/50-waydroid-plinius.conf"') in pkgbuild


def test_no_pulseaudio_socket_of_the_users_leaves_it_out():
    entries, _ = session_paths(dict(SESSION), bind=lambda k, path: "" if k == "pulse" else root_bind(k, path))
    assert [e[1] for e in entries] == ["/run/xdg", "run/xdg/wayland-0", "data"]


def test_root_s_mounts_go_as_the_container_stops():
    patch = SESSION_PATCH.read_text()
    assert '+PLINIUS_UNBIND = ["/usr/lib/waydroid-plinius/waydroid-plinius-setup", "--unbind"]' in patch
    stop = patch.split("diff --git a/tools/actions/container_manager.py")[1].split("diff --git")[0]
    assert "@@ -270,6 +270,9 @@ def stop(args, quit_session=True):" in stop
    assert "         helpers.images.umount_rootfs(args)\n \n+" in stop
    assert "+        tools.helpers.run.user(args, helpers.lxc.PLINIUS_UNBIND, check=False)" in stop


def test_the_package_applies_the_session_patch_after_those_it_builds_on():
    pkgbuild = (PATCHES / "PKGBUILD").read_text()
    head, body = pkgbuild.split("prepare()")
    assert SESSION_PATCH.name in head
    applied = [line.split('$srcdir/')[1].rstrip('"') for line in body.splitlines() if "patch -d" in line]
    assert applied == sorted(p.name for p in PATCHES.glob("00*.patch"))
    # Only the delayed freeze (0012: container and hardware manager, not lxc) and the launcher's
    # translations (0013: data/ alone) come after it
    later = applied[applied.index(SESSION_PATCH.name) + 1:]
    assert [p[:4] for p in later] == ["0012", "0013"]


# --- --bind, --unbind: root's own mounts of the session's paths ---

class FakeMounts:
    """The kernel's mounts as the helper asks for them (libc_call): a mount of /proc/self/fd/N
    holds what is open at N (its inode, and where it is by then), umount2 takes the newest one
    away. before_mount() runs once right before the next mount: the user's race."""

    def __init__(self):
        self.table, self.calls = {}, []
        self.before_mount, self.mount_fails, self.umount_fails = None, 0, 0

    def __call__(self, name, *args):
        import errno
        if name == "mount":
            source, target = os.fsdecode(args[0]), os.fsdecode(args[1])
            self.calls.append(("mount", source, target, args[2], args[3].value, args[4]))
            if self.before_mount:
                self.before_mount()
                self.before_mount = None
            if self.mount_fails:
                return self.mount_fails
            assert source.startswith("/proc/self/fd/") and os.path.exists(target)
            self.table.setdefault(target, []).append((os.stat(source).st_ino, os.readlink(source)))
            return 0
        assert name == "umount2"
        target = os.fsdecode(args[0])
        self.calls.append(("umount2", target, args[1]))
        if self.umount_fails:
            return self.umount_fails
        if self.table.get(target):
            self.table[target].pop()
            if not self.table[target]:
                del self.table[target]
            return 0
        return errno.EINVAL if os.path.lexists(target) else errno.ENOENT

    def holds(self, target):
        """(inode, path) of what is mounted on target"""
        return self.table[str(target)][-1]


@pytest.fixture
def binds(setup, monkeypatch, tmp_path):
    (tmp_path / "run").mkdir()
    monkeypatch.setattr(setup, "SESSION_BINDS", str(tmp_path / "run" / "waydroid-plinius" / "session"))
    mounts = FakeMounts()
    monkeypatch.setattr(setup, "libc_call", mounts)
    setup.mounts = mounts
    setup.session = tmp_path / "run" / "waydroid-plinius" / "session"
    return setup


def user_paths(tmp_path, monkeypatch):
    """A user's Waydroid state and runtime directory in tmp (the sockets bound from a short
    relative path: a socket's path has at most 107 bytes)."""
    import socket
    state = tmp_path / "home" / ".local" / "share" / "waydroid"
    (state / "data").mkdir(parents=True)
    (state / "metadata").mkdir()
    run = tmp_path / "r"
    (run / "pulse").mkdir(parents=True)
    monkeypatch.chdir(run)
    sockets = []
    for name in ("wayland-0", "pulse/native"):
        s = socket.socket(socket.AF_UNIX)
        s.bind(name)
        sockets.append(s)
    monkeypatch.chdir(tmp_path)
    return {"data": state / "data", "metadata": state / "metadata", "wayland": run / "wayland-0",
            "pulse": run / "pulse" / "native"}, sockets


def test_bind_each_kind_as_root_s_mount(binds, tmp_path, monkeypatch):
    paths, sockets = user_paths(tmp_path, monkeypatch)
    uid = os.getuid()
    for kind, path in paths.items():
        target = binds.session / kind
        assert binds.session_bind(uid, kind, str(path)) == str(target)
        assert binds.mounts.holds(target) == (path.stat().st_ino, str(path))
        # A directory on a directory, a socket on an empty file, closed to everyone but root
        if kind in ("data", "metadata"):
            assert target.is_dir() and stat.S_IMODE(target.stat().st_mode) == 0o700
        else:
            assert target.is_file() and stat.S_IMODE(target.stat().st_mode) == 0o600
    mounts = [c for c in binds.mounts.calls if c[0] == "mount"]
    assert all(c[3] is None and c[4] == binds.MS_BIND | binds.MS_REC and c[5] is None for c in mounts)
    for d in (binds.session, binds.session.parent):
        st = os.lstat(d)
        assert stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700
    assert sorted(os.listdir(binds.session)) == ["data", "metadata", "pulse", "wayland"]


def test_bind_holds_what_was_checked_after_a_link_is_swapped_in(binds, tmp_path, monkeypatch, capsys):
    # Between the check and the mount the user swaps the directory for a link to /etc: root's
    # mount holds the directory checked, wherever the user has put it, never /etc
    paths, sockets = user_paths(tmp_path, monkeypatch)
    victim = victim_dir(tmp_path)
    metadata = paths["metadata"]
    checked = metadata.stat().st_ino

    def swap():
        metadata.rename(metadata.parent / "metadata.away")
        metadata.symlink_to(victim)
    binds.mounts.before_mount = swap
    assert binds.session_bind(os.getuid(), "metadata", str(metadata)) == str(binds.session / "metadata")
    assert binds.mounts.holds(binds.session / "metadata") == (checked, str(metadata.parent / "metadata.away"))
    assert metadata.is_symlink() and victim.stat().st_ino != checked


def test_bind_the_data_in_a_directory_of_the_users(binds, tmp_path, monkeypatch):
    # Android's /data belongs to Android's system user: the directory it is in is the user's
    paths, sockets = user_paths(tmp_path, monkeypatch)
    real_fstat, data, android_system = os.fstat, paths["data"].stat().st_ino, os.getuid() + 7

    def fstat(fd):
        st = real_fstat(fd)
        return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, android_system) + tuple(st)[5:]) \
            if st.st_ino == data else st
    monkeypatch.setattr(binds.os, "fstat", fstat)
    assert binds.session_bind(os.getuid(), "data", str(paths["data"])) == str(binds.session / "data")
    # Not so for /metadata, which is the user's own
    assert binds.session_bind(os.getuid(), "metadata", str(paths["data"])) is None


@pytest.mark.parametrize("case", ["missing", "relative", "root", "link", "link-on-the-way", "file-for-dir",
                                  "dir-for-socket", "not-the-users", "parent-not-the-users"])
def test_bind_nothing_that_is_not_the_users(binds, tmp_path, monkeypatch, capsys, case):
    paths, sockets = user_paths(tmp_path, monkeypatch)
    victim = victim_dir(tmp_path)
    uid, kind = os.getuid(), "metadata"
    path = str(paths["metadata"])
    if case == "missing":
        path += "-gone"
    elif case == "relative":
        path = os.path.relpath(path)
    elif case == "root":
        path = "/"
    elif case == "link":
        shutil.rmtree(paths["metadata"])
        paths["metadata"].symlink_to(victim)
    elif case == "link-on-the-way":
        share = tmp_path / "home" / ".local" / "share"
        share.rename(tmp_path / "share.away")
        share.symlink_to(tmp_path / "share.away")
    elif case == "file-for-dir":
        shutil.rmtree(paths["metadata"])
        paths["metadata"].write_text("")
    elif case == "dir-for-socket":
        kind = "wayland"
    elif case == "not-the-users":
        uid += 1
    else:
        kind, path, uid = "data", str(paths["data"]), uid + 1
    assert binds.session_bind(uid, kind, path) is None
    assert "Not bound into Android: " in capsys.readouterr().err
    assert binds.mounts.table == {} and not [c for c in binds.mounts.calls if c[0] == "mount"]
    assert sorted(p.name for p in victim.iterdir()) == ["shadow"]


def test_bind_closes_every_descriptor(binds, tmp_path, monkeypatch):
    paths, sockets = user_paths(tmp_path, monkeypatch)
    before = open_fds()
    for kind, path in paths.items():
        binds.session_bind(os.getuid(), kind, str(path))
        binds.session_bind(os.getuid() + 1, kind, str(path))
    binds.session_bind(os.getuid(), "data", str(tmp_path / "nothing" / "data"))
    assert open_fds() == before


def test_bind_again_replaces_the_mount_of_the_last_session(binds, tmp_path, monkeypatch):
    paths, sockets = user_paths(tmp_path, monkeypatch)
    binds.session_bind(os.getuid(), "metadata", str(paths["metadata"]))
    other = paths["metadata"].parent / "other"
    other.mkdir()
    binds.session_bind(os.getuid(), "metadata", str(other))
    assert binds.mounts.table == {str(binds.session / "metadata"): [(other.stat().st_ino, str(other))]}
    # A mount point of the wrong kind from before is made anew
    (binds.session / "wayland").mkdir()
    binds.session_bind(os.getuid(), "wayland", str(paths["wayland"]))
    assert (binds.session / "wayland").is_file()


def test_bind_that_fails_leaves_no_mount_point(binds, tmp_path, monkeypatch, capsys):
    import errno
    paths, sockets = user_paths(tmp_path, monkeypatch)
    binds.mounts.mount_fails = errno.EPERM
    with pytest.raises(OSError) as failed:
        binds.session_bind(os.getuid(), "metadata", str(paths["metadata"]))
    assert failed.value.errno == errno.EPERM
    assert os.listdir(binds.session) == []
    # As a program: nothing printed, the reason said
    monkeypatch.setattr(binds.sys, "argv", ["waydroid-plinius-setup", "--bind", str(os.getuid()), "metadata",
                                            str(paths["metadata"])])
    assert binds.main() == 0
    out = capsys.readouterr()
    assert out.out == "" and "Not bound into Android: " + str(paths["metadata"]) in out.err


def test_bind_only_into_a_directory_of_root_s_own(binds, tmp_path, monkeypatch):
    paths, sockets = user_paths(tmp_path, monkeypatch)
    binds.session.parent.mkdir(0o755)
    with pytest.raises(OSError, match="not a directory of root's own"):
        binds.session_bind(os.getuid(), "metadata", str(paths["metadata"]))
    binds.session.parent.rmdir()
    (tmp_path / "elsewhere").mkdir(0o700)
    binds.session.parent.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError, match="not a directory of root's own"):
        binds.session_bind(os.getuid(), "metadata", str(paths["metadata"]))
    assert os.listdir(tmp_path / "elsewhere") == []
    binds.session.parent.unlink()
    binds.session.parent.mkdir(0o700)
    monkeypatch.setattr(binds.os, "geteuid", lambda: os.getuid() + 1)
    with pytest.raises(OSError, match="not a directory of root's own"):
        binds.session_bind(os.getuid(), "metadata", str(paths["metadata"]))


def test_unbind_takes_every_mount_away(binds, tmp_path, monkeypatch, capsys):
    import errno
    paths, sockets = user_paths(tmp_path, monkeypatch)
    # Before any session: nothing to do
    monkeypatch.setattr(binds.sys, "argv", ["waydroid-plinius-setup", "--unbind"])
    assert binds.main() == 0
    for kind, path in paths.items():
        binds.session_bind(os.getuid(), kind, str(path))
    # Mounted twice (a bind left over): both go
    binds.mounts.table[str(binds.session / "data")].append((1, "/older"))
    assert binds.main() == 0
    assert binds.mounts.table == {} and os.listdir(binds.session) == []
    assert all(c[2] == binds.MNT_DETACH | binds.UMOUNT_NOFOLLOW for c in binds.mounts.calls if c[0] == "umount2")
    # One that cannot be taken away is said, the others go all the same
    binds.session_bind(os.getuid(), "metadata", str(paths["metadata"]))
    binds.mounts.umount_fails = errno.EBUSY
    assert binds.main() == 1
    assert "Still mounted for Android: " in capsys.readouterr().err


def test_bind_flag_prints_root_s_mount(binds, tmp_path, monkeypatch, capsys, fake_bin):
    paths, sockets = user_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(binds.sys, "argv", ["waydroid-plinius-setup", "--bind", str(os.getuid()), "wayland",
                                            str(paths["wayland"])])
    assert binds.main() == 0
    assert capsys.readouterr().out == str(binds.session / "wayland") + "\n"
    assert fake_bin.calls("mount") == [] and fake_bin.calls("waydroid") == []
    monkeypatch.setattr(binds.sys, "argv", ["waydroid-plinius-setup", "--bind", str(os.getuid() + 1), "wayland",
                                            str(paths["wayland"])])
    assert binds.main() == 0 and capsys.readouterr().out == ""


@pytest.mark.parametrize("argv", [["--bind", "32011", "home", "/home"], ["--bind", "x", "data", "/d"],
                                  ["--bind", "32011", "data"], ["--android-dir", "32011"], ["--unbind", "now"],
                                  ["--containment", "again"]])
def test_flags_used_wrongly_do_nothing(binds, monkeypatch, capsys, fake_bin, argv):
    monkeypatch.setattr(binds.sys, "argv", ["waydroid-plinius-setup", *argv])
    assert binds.main() == 2
    assert "usage: waydroid-plinius-setup" in capsys.readouterr().err
    assert binds.mounts.calls == [] and fake_bin.calls("waydroid") == [] and fake_bin.calls("systemctl") == []


def test_libc_call_reports_errno(setup):
    import errno
    assert setup.libc_call("setenv", b"PLINIUS_TEST_LIBC", b"1", 1) == 0
    if os.geteuid() == 0:
        pytest.skip("running as root")
    # Not root: the kernel refuses mounts
    assert setup.libc_call("umount2", b"/nonexistent-plinius", 0) in (errno.EPERM, errno.ENOENT, errno.EINVAL)
    fd = os.open("/", os.O_PATH)
    try:
        with pytest.raises(OSError) as e:
            setup.mount_fd(fd, "/nonexistent-plinius")
        assert e.value.errno in (errno.EPERM, errno.ENOENT)
    finally:
        os.close(fd)


USERNS_BIND = r"""
import importlib.machinery, importlib.util, json, os, sys
loader = importlib.machinery.SourceFileLoader("waydroid_plinius_setup", sys.argv[1])
mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(mod)
tmp = sys.argv[2]
mod.SESSION_BINDS = os.path.join(tmp, "run", "waydroid-plinius", "session")
metadata = os.path.join(tmp, "home", "metadata")
real_mount = mod.mount_fd

def swapped_then_mounted(fd, target):
    os.rename(metadata, metadata + ".away")
    os.symlink(os.path.join(tmp, "etc"), metadata)
    real_mount(fd, target)

mod.mount_fd = swapped_then_mounted
target = mod.session_bind(0, "metadata", metadata)
seen = sorted(os.listdir(target))
gone = mod.unbind_session()
print(json.dumps({"target": target, "seen": seen, "unbound": gone, "left": os.listdir(mod.SESSION_BINDS)}))
"""


def test_bind_for_real_in_a_namespace_of_its_own(tmp_path):
    # The kernel itself: a user namespace with a mount namespace of its own, in which the tests
    # are root; the user swaps the directory for a link right before the mount
    import json
    import subprocess
    if subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode != 0:
        pytest.skip("no user namespaces here")
    (tmp_path / "run").mkdir()
    (tmp_path / "home" / "metadata").mkdir(parents=True)
    (tmp_path / "home" / "metadata" / "flags.pb").write_text("aconfig")
    victim_dir(tmp_path)
    r = subprocess.run(["unshare", "-rm", sys.executable, "-I", "-c", USERNS_BIND, str(SCRIPT), str(tmp_path)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    result = json.loads(r.stdout)
    assert result == {"target": str(tmp_path / "run" / "waydroid-plinius" / "session" / "metadata"),
                      "seen": ["flags.pb"], "unbound": 0, "left": []}


# --- ~/Android: Android's internal storage for the user (--android-dir, 0008) ---

# setfacl -m SPEC -- FILE...: what each FILE is when setfacl runs goes to setfacl.targets ("inode
# path", path as the kernel names the open file); with FAKE_SWAP="NAME TARGET" the user swaps NAME
# for a link to TARGET first (once), as a race between the checks and setfacl would
SETFACL = r"""
if [ -n "$FAKE_SWAP" ] && [ ! -e "$0.swapped" ]; then
	read -r name target <<< "$FAKE_SWAP"
	mv "$name" "$name.orig" && ln -s "$target" "$name" && : > "$0.swapped"
fi
for f in "${@:4}"; do
	printf '%s %s\n' "$(stat -L -c %i -- "$f")" "$(readlink -f -- "$f")" >> "$0.targets"
done
[ -n "$FAKE_SETFACL_FAILS" ] && exit 1
exit 0
"""


@pytest.fixture
def storage(binds, fake_bin, monkeypatch, tmp_path):
    """A user (uid 32011) with home in tmp; Android's media_rw is the uid of the tests, chown is
    recorded, setfacl a stub, the mounts those of FakeMounts."""
    setup = binds
    home = tmp_path / "home"
    data = home / ".local" / "share" / "waydroid" / "data"
    data.mkdir(parents=True)

    class Pw:
        pw_dir = str(home)

    def getpwuid(uid):
        if uid != 32011:
            raise KeyError(uid)
        return Pw
    monkeypatch.setattr(setup.pwd, "getpwuid", getpwuid)
    monkeypatch.setattr(setup, "AID_MEDIA_RW", os.getuid())
    chowned = []
    monkeypatch.setattr(setup.os, "chown", lambda path, uid, gid: chowned.append((fd_path(path), uid, gid)))
    fake_bin.stub("setfacl", SETFACL)
    setup.home, setup.data, setup.chowned = home, data, chowned
    return setup


def android_storage(data):
    """Android's storage as Android makes it: media (0550) with 0 (2770) and its folders."""
    media0 = data / "media" / "0"
    (media0 / "DCIM" / "Camera").mkdir(parents=True)
    (media0 / "DCIM" / "Camera" / "a.jpg").write_text("jpg")
    (media0 / "Android" / "data" / "app").mkdir(parents=True)
    (media0 / "Android" / "data" / "app" / "secret").write_text("x")
    (media0 / "Download").mkdir()
    (media0 / "Download" / "link").symlink_to("/etc")
    (media0 / "Download" / "file-link").symlink_to("/etc/hostname")
    media0.chmod(0o2770)
    return media0


def bound_storage(storage, checked):
    """root's mount of Android's storage (SESSION_BINDS/android), which must hold the directory
    checked (by inode, wherever it is by now); its path."""
    target = storage.session / "android"
    assert storage.mounts.holds(target)[0] == os.lstat(checked).st_ino
    return str(target)


def fd_path(path):
    """The path of what is open at path when it is a descriptor."""
    return os.readlink("/proc/self/fd/%d" % path) if isinstance(path, int) else str(path)


def setfacl_targets(fake_bin):
    """(inode, path) of each file setfacl was given, as it was when setfacl ran."""
    log = fake_bin.path / "setfacl.targets"
    lines = log.read_text().splitlines() if log.exists() else []
    return [(int(ino), path) for ino, path in (line.split(" ", 1) for line in lines)]


def setfacl_calls(fake_bin):
    """(spec, paths) of each setfacl call; setfacl gets only open files (/proc/self/fd)."""
    targets = iter(setfacl_targets(fake_bin))
    calls = fake_bin.calls("setfacl")
    assert all(c[:1] == ["-m"] and c[2] == "--" and all(f.startswith("/proc/self/fd/") for f in c[3:])
               for c in calls)
    return [(c[1], [next(targets)[1] for _ in c[3:]]) for c in calls]


def test_storage_moves_to_android_once(storage, fake_bin, capsys):
    media0 = android_storage(storage.data)
    target = storage.home / "Android"
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, target)
    assert (target / "DCIM" / "Camera" / "a.jpg").read_text() == "jpg"
    assert (target / ".hidden").read_text() == "Android\n"
    # The mount point stays where Android looks, as Android made it
    assert media0.is_dir() and list(media0.iterdir()) == []
    assert stat.S_IMODE(media0.stat().st_mode) == 0o2770
    assert (str(media0), os.getuid(), target.stat().st_gid) in storage.chowned
    calls = setfacl_calls(fake_bin)
    dirs = [p for spec, paths in calls if spec.startswith("u:32011:rwx,d:") for p in paths]
    files = [p for spec, paths in calls if spec == "u:32011:rw" for p in paths]
    assert str(target) in dirs and str(target / "DCIM" / "Camera") in dirs
    assert str(target / "DCIM" / "Camera" / "a.jpg") in files and str(target / ".hidden") in files
    # Android's app data and symbolic links stay as they are
    assert not any("/Android/Android" in p or p.endswith("link") for p in dirs + files)
    assert "Android's storage moved to " + str(target) in capsys.readouterr().err


def test_storage_access_in_batches(storage, fake_bin, monkeypatch):
    monkeypatch.setattr(storage, "SETFACL_BATCH", 2)
    android_storage(storage.data)
    storage.android_dir(32011, str(storage.data))
    assert all(len(paths) <= 2 for _, paths in setfacl_calls(fake_bin))


def test_storage_moved_without_access_is_bound_still(storage, monkeypatch, capsys):
    android_storage(storage.data)
    monkeypatch.setenv("FAKE_SETFACL_FAILS", "1")
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android")
    assert "No access for user 32011" in capsys.readouterr().err


def test_storage_kept_hidden_list_of_the_user(storage):
    media0 = android_storage(storage.data)
    (media0 / ".hidden").write_text("mine\n")
    storage.android_dir(32011, str(storage.data))
    assert (storage.home / "Android" / ".hidden").read_text() == "mine\n"


def test_android_not_started_yet(storage, fake_bin):
    # Android makes its storage at its first start; nothing to move or bind before
    assert storage.android_dir(32011, str(storage.data)) is None
    assert not (storage.home / "Android").exists() and fake_bin.calls("setfacl") == []


def test_storage_moved_before_is_bound(storage, fake_bin):
    media0 = android_storage(storage.data)
    storage.android_dir(32011, str(storage.data))
    fake_bin.stub("setfacl", SETFACL)
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android")
    # Only the directory itself again (vold sets it anew)
    assert setfacl_calls(fake_bin)[-1] == ("u:32011:rwx,d:u:32011:rwx", [str(storage.home / "Android")])
    assert media0.is_dir()


def test_storage_of_reset_android_data(storage):
    android_storage(storage.data)
    storage.android_dir(32011, str(storage.data))
    shutil.rmtree(storage.data / "media" / "0")
    # Android's data made anew: the mount point again, as Android makes it
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android")
    media0 = storage.data / "media" / "0"
    assert stat.S_IMODE(media0.stat().st_mode) == 0o2770
    # Without Android's media directory, Android makes it at its start: nothing bound
    shutil.rmtree(storage.data / "media")
    assert storage.android_dir(32011, str(storage.data)) is None


@pytest.mark.parametrize("case", ["user-folder", "symlink", "media-symlink"])
def test_storage_only_android_own(storage, monkeypatch, capsys, case):
    media0 = android_storage(storage.data)
    target = storage.home / "Android"
    if case == "user-folder":
        # A folder of the user's own named Android: Android keeps its storage
        target.mkdir()
        monkeypatch.setattr(storage, "AID_MEDIA_RW", 1023)
        assert storage.android_dir(32011, str(storage.data)) is None
        assert "is not Android's storage" in capsys.readouterr().err
    elif case == "symlink":
        target.symlink_to(media0)
        assert storage.android_dir(32011, str(storage.data)) is None
    else:
        storage.android_dir(32011, str(storage.data))
        shutil.rmtree(media0)
        media0.symlink_to("/etc")
        assert storage.android_dir(32011, str(storage.data)) is None
    assert (media0 / "DCIM").exists() or case == "media-symlink"


def open_fds():
    return set(os.listdir("/proc/self/fd"))


def victim_dir(tmp_path):
    """A directory of root's in the real system, here in tmp: where a link of the user points."""
    victim = tmp_path / "etc"
    victim.mkdir()
    (victim / "shadow").write_text("root:x\n")
    return victim


def granted_inodes(fake_bin):
    return {ino for ino, _ in setfacl_targets(fake_bin)}


def tree_inodes(top):
    return {os.lstat(os.path.join(root, name)).st_ino
            for root, dnames, fnames in os.walk(top) for name in dnames + fnames} | {os.lstat(top).st_ino}


def test_storage_moved_before_never_granted_through_a_link_swapped_in(storage, fake_bin, monkeypatch, tmp_path):
    # Between the check of ~/Android and setfacl the user swaps it for a link to /etc: the ACL
    # lands on the directory checked (moved away by the user), never on /etc
    android_storage(storage.data)
    storage.android_dir(32011, str(storage.data))
    android, victim = storage.home / "Android", victim_dir(tmp_path)
    checked = android.stat().st_ino
    monkeypatch.setenv("FAKE_SWAP", "%s %s" % (android, victim))
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android.orig")
    assert android.is_symlink()
    assert setfacl_targets(fake_bin)[-1] == (checked, str(storage.home / "Android.orig"))
    assert not granted_inodes(fake_bin) & tree_inodes(victim)


def test_storage_moved_never_walked_through_a_link_swapped_in(storage, fake_bin, monkeypatch, tmp_path):
    # Right after the move the user swaps ~/Android for a link to /etc: .hidden and every ACL go
    # into the storage moved, wherever the user has put it, never into /etc
    android_storage(storage.data)
    android, victim = storage.home / "Android", victim_dir(tmp_path)
    real_rename = os.rename

    def rename_then_swap(src, dst, **dir_fds):
        real_rename(src, dst, **dir_fds)
        real_rename(android, storage.home / "Android.orig")
        android.symlink_to(victim)
    monkeypatch.setattr(storage.os, "rename", rename_then_swap)
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android.orig")
    moved = storage.home / "Android.orig"
    assert (moved / ".hidden").read_text() == "Android\n" and not (victim / ".hidden").exists()
    assert sorted(p.name for p in victim.iterdir()) == ["shadow"]
    assert not granted_inodes(fake_bin) & tree_inodes(victim)
    paths = [p for _, paths in setfacl_calls(fake_bin) for p in paths]
    assert str(moved) in paths and str(moved / "DCIM" / "Camera" / "a.jpg") in paths
    assert all(p == str(moved) or p.startswith(str(moved) + "/") for p in paths)


def test_storage_walk_never_enters_a_folder_swapped_for_a_link(storage, fake_bin, monkeypatch, tmp_path):
    # The user swaps a folder for a link to /etc while the walk is in the storage's top: the walk
    # does not follow it
    android_storage(storage.data)
    victim = victim_dir(tmp_path)
    real_fwalk = os.fwalk

    def racing_fwalk(*args, **kwargs):
        walk = real_fwalk(*args, **kwargs)
        yield next(walk)
        dcim = storage.home / "Android" / "DCIM"
        os.rename(dcim, storage.home / "DCIM.away")
        dcim.symlink_to(victim)
        yield from walk
    monkeypatch.setattr(storage.os, "fwalk", racing_fwalk)
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android")
    assert not granted_inodes(fake_bin) & tree_inodes(victim)


def test_storage_never_moved_from_data_swapped_for_a_link(storage, monkeypatch, tmp_path):
    # The user swaps the Waydroid data for a link to someone else's after the checks: the storage
    # checked is moved, the other one stays where it is
    media0 = android_storage(storage.data)
    foreign = tmp_path / "foreign"
    foreign_media0 = foreign / "data" / "media" / "0"
    foreign_media0.mkdir(parents=True)
    (foreign_media0 / "theirs").write_text("x")
    waydroid = storage.data.parent
    real_media_dir = storage.media_dir

    def media_dir_then_swap(fd):
        st = real_media_dir(fd)
        if not waydroid.is_symlink():
            waydroid.rename(waydroid.parent / "waydroid.orig")
            waydroid.symlink_to(foreign)
        return st
    monkeypatch.setattr(storage, "media_dir", media_dir_then_swap)
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android")
    assert (storage.home / "Android" / "DCIM" / "Camera" / "a.jpg").read_text() == "jpg"
    assert (foreign_media0 / "theirs").read_text() == "x"
    # The mount point made anew in the data checked
    assert list((waydroid.parent / "waydroid.orig" / "data" / "media" / "0").iterdir()) == []
    assert waydroid.is_symlink()


def test_storage_closes_every_descriptor(storage, fake_bin, monkeypatch):
    media0 = android_storage(storage.data)
    # A pipe in the storage is neither opened for real (it would hang) nor given an ACL
    os.mkfifo(media0 / "Download" / "pipe")
    monkeypatch.setattr(storage, "SETFACL_BATCH", 2)
    before = open_fds()
    storage.android_dir(32011, str(storage.data))
    assert open_fds() == before
    assert not any(p.endswith("pipe") for _, paths in setfacl_calls(fake_bin) for p in paths)
    storage.android_dir(32011, str(storage.data))
    assert open_fds() == before
    # Also when setfacl fails
    shutil.rmtree(storage.home / "Android")
    shutil.rmtree(media0)
    android_storage(storage.data)
    monkeypatch.setenv("FAKE_SETFACL_FAILS", "1")
    storage.android_dir(32011, str(storage.data))
    assert open_fds() == before


def test_storage_moved_before_without_access_is_bound_still(storage, monkeypatch, capsys):
    android_storage(storage.data)
    storage.android_dir(32011, str(storage.data))
    monkeypatch.setenv("FAKE_SETFACL_FAILS", "1")
    assert storage.android_dir(32011, str(storage.data)) == bound_storage(storage, storage.home / "Android")
    assert "No access for user 32011 to " + str(storage.home / "Android") in capsys.readouterr().err


def test_storage_not_bound_into_a_mount_point_of_someone_else(storage, fake_bin, monkeypatch):
    # Android's mount point belongs to another user than media_rw: nothing bound, no access given
    media0 = android_storage(storage.data)
    storage.android_dir(32011, str(storage.data))
    calls = len(fake_bin.calls("setfacl"))
    real_fstat, other = os.fstat, media0.stat().st_ino

    def fstat(fd):
        st = real_fstat(fd)
        if st.st_ino != other:
            return st
        return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 4242) + tuple(st)[5:])
    monkeypatch.setattr(storage.os, "fstat", fstat)
    assert storage.android_dir(32011, str(storage.data)) is None
    assert len(fake_bin.calls("setfacl")) == calls


def test_storage_of_a_user_without_home(storage, monkeypatch):
    class Pw:
        pw_dir = str(storage.home) + "-gone"
    monkeypatch.setattr(storage.pwd, "getpwuid", lambda uid: Pw)
    assert storage.android_dir(32011, Pw.pw_dir + "/.local/share/waydroid/data") is None


def test_storage_only_from_the_users_own_data(storage, tmp_path, capsys):
    other = tmp_path / "other" / "data"
    android_storage(other)
    assert storage.android_dir(32011, str(other)) is None
    assert "Not the Waydroid data of user 32011" in capsys.readouterr().err
    # Nor through a symbolic link on the way
    shutil.rmtree(storage.data)
    storage.data.symlink_to(other)
    assert storage.android_dir(32011, str(storage.data)) is None
    assert storage.android_dir(4242, str(storage.data)) is None
    assert (other / "media" / "0" / "DCIM").is_dir()


def test_android_dir_flag(storage, monkeypatch, capsys, fake_bin):
    android_storage(storage.data)
    monkeypatch.setattr(storage.sys, "argv", ["waydroid-plinius-setup", "--android-dir", "32011", str(storage.data)])
    assert storage.main() == 0
    assert capsys.readouterr().out == str(storage.session / "android") + "\n"
    assert fake_bin.calls("mount") == [] and fake_bin.calls("waydroid") == []
    # A move that fails leaves Android its storage: nothing printed, the start goes on
    (storage.home / "Android").rename(storage.home / "Moved")
    shutil.rmtree(storage.data / "media" / "0")
    android_storage(storage.data)

    def fails(src, dst, **dir_fds):
        raise OSError(18, "Invalid cross-device link")
    monkeypatch.setattr(storage.os, "rename", fails)
    assert storage.main() == 0
    out = capsys.readouterr()
    assert out.out == "" and "Android keeps its storage" in out.err
    # Not Android's storage: nothing printed either
    monkeypatch.setattr(storage.sys, "argv", ["waydroid-plinius-setup", "--android-dir", "4242", str(storage.data)])
    assert storage.main() == 0 and capsys.readouterr().out == ""


def test_waydroid_binds_the_storage_of_the_user():
    patch = (PATCHES / "0008-lxc-Android-s-internal-storage-as-Android-of-the-use.patch").read_text()
    assert '+PLINIUS_ANDROID_DIR = ["/usr/lib/waydroid-plinius/waydroid-plinius-setup", "--android-dir"]' in patch
    assert '+        make_entry(storage, "data/media/0", options="rbind,optional 0 0")' in patch
    # After the bind of the data, which it sits in
    assert patch.index("PLINIUS_ANDROID_DIR + [session") > patch.index("No metadata directory")
