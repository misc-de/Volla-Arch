# snapshot-plinius: the patches are Rust and only built in the package. These tests check that the
# PKGBUILD applies them in order with matching checksums, that the place Snapshot hands to
# camera-hal-bridge is what the bridge reads, and that every new string is translated.

import hashlib
import re
import subprocess

import pytest

from conftest import PKG

DIR = PKG / "snapshot-plinius"
BRIDGE = PKG / "camera-hal-bridge" / "camera-hal-bridge.c"
LOCATION = DIR / "0009-camera-Location-in-photos-and-a-hint-to-hold-still-t.patch"
LANGS = ("de", "es", "fr", "it", "nl", "pl", "pt", "ru")
RUST_TYPES = {"f64": "d", "i64": "x"}


def files(patch):
    """The lines a patch adds, by file"""
    diff = patch.read_text().split("\n-- \n")[0].split("\n---\n", 1)[1]
    added, name = {}, None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[6:]
        elif line.startswith("+") and name:
            added.setdefault(name, []).append(line[1:])
    return added


def test_pkgbuild_applies_every_patch_in_order_with_its_checksum():
    pkgbuild = (DIR / "PKGBUILD").read_text()
    patches = sorted(p.name for p in DIR.glob("*.patch"))
    # 0001 (gallery zoom) went upstream-only when the own gallery went
    assert patches == [f"{i:04d}-" + n[5:] for i, n in enumerate(patches, 2)]
    applied = re.findall(r'patch -d snapshot -Np1 -i "\$srcdir/([^"]+)"', pkgbuild)
    assert applied == patches
    source = re.search(r"source=\((.*?)\)", pkgbuild, re.S).group(1).split()
    sums = re.findall(r"'([0-9a-f]{64}|SKIP)'", pkgbuild)
    assert [s for s in source if s.endswith(".patch")] == patches
    assert len(sums) == len(source)
    for name, digest in zip(source[1:], sums[1:]):
        assert hashlib.sha256((DIR / name).read_bytes()).hexdigest() == digest, name


def bridge_options():
    """The options TakePictureWithOptions reads, with their D-Bus types"""
    code = BRIDGE.read_text()
    body = code[code.index("read_options("):]
    body = body[: body.index("\n}\n")]
    options = {key: "d" for key in re.findall(r'strcmp\(key, "([a-z-]+)"\) == 0\s*\?', body)}
    for key, kind in re.findall(r'strcmp\(key, "([a-z-]+)"\) == 0\)\s*res = sd_bus_message_read\(m, "v", "(\w)"', body):
        options[key] = kind
    return options


def snapshot_options():
    """The options Snapshot sends for a place, with their D-Bus types"""
    code = "\n".join(files(LOCATION)["src/location.rs"])
    fields = dict(re.findall(r"pub (\w+): (\w+),", code[code.index("pub struct Place"):]))
    inserts = re.findall(r'dict\.insert\("([a-z-]+)", self\.(\w+)\)', code)
    return {key: RUST_TYPES[fields[field]] for key, field in inserts}


def test_the_place_snapshot_sends_is_what_the_bridge_reads():
    assert bridge_options() == {"latitude": "d", "longitude": "d", "altitude": "d", "location-time": "x"}
    assert snapshot_options() == bridge_options()


def test_snapshot_calls_the_bridge_method_with_its_signature():
    bridge = BRIDGE.read_text()
    assert 'SD_BUS_METHOD_WITH_ARGS("TakePictureWithOptions", SD_BUS_ARGS("s", node, "s", path, "a{sv}", options),' in bridge
    code = "\n".join(files(LOCATION)["src/camera_bridge.rs"])
    # (node, path, options): two strings and the VariantDict of the place, a{sv}
    assert '"TakePictureWithOptions",\n' in code
    assert "&(node, path, place.to_options()).to_variant()" in code
    # An older bridge without the method still takes the photo, without the place
    assert "gio::DBusError::UnknownMethod" in code
    assert 'self.call_picture("TakePicture", &(node, path).to_variant())' in code


def test_save_location_is_off_by_default_and_offered_in_the_preferences():
    added = files(LOCATION)
    schema = "\n".join(added["data/org.gnome.Snapshot.gschema.xml.in"])
    assert re.search(r'<key name="save-location" type="b">\s*<default>false</default>', schema)
    prefs = "\n".join(added["src/widgets/preferences_window.rs"])
    assert 'settings.create_action("save-location")' in prefs
    ui = "\n".join(added["data/resources/ui/preferences_window.ui"])
    assert "preferences-window.save-location" in ui


def new_strings(added):
    strings = set()
    for name, lines in added.items():
        text = "\n".join(lines)
        if name.endswith(".ui"):
            strings |= set(re.findall(r'translatable="yes">([^<]+)<', text))
        elif name.endswith(".rs"):
            strings |= set(re.findall(r'gettext\("([^"]+)"\)', text))
    return strings


@pytest.mark.parametrize("lang", LANGS)
def test_every_new_string_is_translated(lang, tmp_path):
    added = files(LOCATION)
    strings = new_strings(added)
    assert strings == {"Save _Location", "Store where photos are taken in them", "Hold Still",
                       "Photos Are Saved Without Location"}
    po = "\n".join(added[f"po/{lang}.po"])
    entries = dict(re.findall(r'msgid "([^"]+)"\nmsgstr "([^"]*)"', po))
    assert set(entries) == strings
    for msgid, msgstr in entries.items():
        assert msgstr and msgstr != msgid or lang == "nl" and msgid == "Hold Still", msgid
        # A mnemonic stays a mnemonic, on a letter
        assert ("_" in msgid) == (msgstr.count("_") == 1), msgstr
        if "_" in msgstr:
            assert msgstr[msgstr.index("_") + 1].isalpha(), msgstr
    head = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    (tmp_path / "x.po").write_text(head + po + "\n")
    subprocess.run(["msgfmt", "-c", "-o", "/dev/null", tmp_path / "x.po"], check=True)


ROTATION = DIR / "0010-camera-The-preview-of-camera-hal-bridge-follows-the-.patch"


def test_the_preview_turns_for_the_screen_as_the_bridge_turns_for_the_phone():
    # The bridge tags a frame with the phone's rotation, the other way round from the front
    # camera; the preview puts the screen's rotation in its place by the same rule, so with the
    # screen turning along (rotation unlocked) the preview stays as it was
    bridge = BRIDGE.read_text()
    assert "int degrees = c->facing == FACING_FRONT ? (360 - device) % 360 : device;" in bridge
    assert re.search(r'map\[\] = \{\{"normal", 0\}, \{"left-up", 90\}, \{"bottom-up", 180\}, \{"right-up", 270\}\}',
                     bridge)
    viewfinder = "\n".join(files(ROTATION)["aperture/src/viewfinder.rs"])
    assert re.search(r"else if self\.is_front_camera\.get\(\) \{\s*\(360 - rotation\) % 360\s*\} else \{\s*rotation",
                     viewfinder)
    # Only the preview sink's pad is probed: the recording branch of the tee keeps the phone's tag
    assert 'paintablesink.static_pad("sink").unwrap().add_probe(' in viewfinder
    assert viewfinder.count("add_probe(") == 1
    assert "gst::tags::ImageOrientation" in viewfinder


def test_the_screen_rotation_comes_from_the_shell_and_follows_its_changes():
    added = files(ROTATION)
    rotation = "\n".join(added["src/screen_rotation.rs"])
    assert 'const DISPLAY_CONFIG: &str = "org.gnome.Mutter.DisplayConfig";' in rotation
    assert '"GetCurrentState"' in rotation and 'Some("MonitorsChanged")' in rotation
    # Phosh's transforms (rotation-manager.c: left-up 90, bottom-up 180, right-up 270) are
    # clockwise quarters as the bridge's map above
    assert "(transform % 4) as i32 * 90" in rotation
    camera = "\n".join(added["src/widgets/camera.rs"])
    # Only the bridge's cameras: others keep their own tags
    assert re.search(r"let degrees = if is_bridge_camera \{\s*imp\.screen_degrees\.get\(\)\s*\} else \{\s*-1",
                     camera)
    assert "mod screen_rotation;" in "\n".join(added["src/main.rs"])


FOCUS = DIR / "0011-camera-Tap-to-focus-on-cameras-of-camera-hal-bridge.patch"


def test_a_tap_calls_the_bridge_s_focus_at_with_its_signature():
    bridge = BRIDGE.read_text()
    assert 'SD_BUS_METHOD_WITH_ARGS("FocusAt", SD_BUS_ARGS("s", node, "d", x, "d", y), SD_BUS_NO_RESULT,' in bridge
    added = files(FOCUS)
    code = "\n".join(added["src/camera_bridge.rs"])
    # (node, x, y): a string and two doubles, the point in the stream's frame
    assert '"FocusAt",' in code and "Some(&(node.as_str(), x, y).to_variant())" in code
    assert "pub fn focus_at(&self, node: &str, x: f64, y: f64," in code
    # An older bridge without the method: no ring, only a debug line
    assert "gio::DBusError::UnknownMethod" in code and "done(res.is_ok());" in code
    camera = "\n".join(added["src/widgets/camera.rs"])
    # Only the bridge's cameras, only a single tap on the picture, the ring only once the bridge
    # takes the point
    assert "and_then(CameraBridge::node)" in camera
    assert "n_press == 1 && obj.focus_at(x, y)" in camera
    assert "imp.viewfinder.frame_point(x, y)" in camera
    assert re.search(r"if focused \{\s*obj\.imp\(\)\.guidelines\.show_focus\(", camera)


def test_the_tapped_point_goes_back_through_the_turn_the_preview_shows():
    viewfinder = "\n".join(files(FOCUS)["aperture/src/viewfinder.rs"])
    # The probe remembers the turn it shows: the screen's, or the stream's own tag
    assert re.search(r"shown\.store\(\s*if degrees >= 0 \{\s*degrees\s*\} else \{\s*tag_degrees\(&tags\)", viewfinder)
    # The shown picture is the frame turned clockwise; the point goes back the other way, as the
    # bridge turns it back from its frame onto the sensor
    assert re.search(r"90 => \(v, 1\.0 - u\),\s*180 => \(1\.0 - u, 1\.0 - v\),\s*270 => \(1\.0 - v, u\),", viewfinder)
    assert re.search(r"case 90: \*sx = y; \*sy = 1 - x; break;\s*case 180: \*sx = 1 - x; \*sy = 1 - y; break;\s*"
                     r"case 270: \*sx = 1 - y; \*sy = x; break;", BRIDGE.read_text())
    # The front camera's picture is mirrored on the screen, not in the stream
    assert "let x = if mirrored { width - x } else { x };" in viewfinder


def test_tap_to_focus_adds_no_strings():
    assert new_strings(files(FOCUS)) == set()
