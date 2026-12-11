# snapshot-plinius: the patches are Rust and only built in the package. These tests check that the
# PKGBUILD applies them in order with matching checksums, that the place Snapshot hands to
# camera-hal-bridge is what the bridge reads, that the locked mode is the one Phosh starts from its
# lock screen, and that every new string is translated.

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


LOCKED = DIR / "0012-window-A-locked-mode-for-the-camera-over-the-lock-sc.patch"
PHOSH_CAMERA = next((PKG / "phosh-plinius").glob("0144-lockscreen-*.patch"))


def phosh_lock_camera():
    """lock-camera.c of phosh-plinius 0144, the side that starts and ends the locked mode"""
    return "\n".join(files(PHOSH_CAMERA)["src/lock-camera.c"])


def test_the_locked_mode_is_the_one_phosh_starts():
    utils = "\n".join(files(LOCKED)["src/utils.rs"])
    phosh = phosh_lock_camera()
    # The same variable and value on both sides
    env = re.search(r'#define LOCKED_ENV\s+"(\w+)"', phosh).group(1)
    assert f'envp = g_environ_setenv (envp, LOCKED_ENV, "1", TRUE);' in phosh
    assert f'std::env::var_os("{env}").is_some_and(|value| value == "1")' in utils
    # The app id Phosh moves into a scope and asks the permission store about is Snapshot's own:
    # the locked instance keeps it, as one of its own (NON_UNIQUE), never the running one
    assert '#define CAMERA_APP_ID    "org.gnome.Snapshot"' in phosh
    app = "\n".join(files(LOCKED)["src/application.rs"])
    assert "gio::ApplicationFlags::NON_UNIQUE" in app
    assert '.property("flags", flags)' in app


def test_phoshs_sigterm_stops_a_recording_before_quitting():
    phosh = phosh_lock_camera()
    assert "kill (self->pid, SIGTERM);" in phosh
    app = "\n".join(files(LOCKED)["src/application.rs"])
    assert "const SIGTERM: std::ffi::c_int = 15;" in app
    assert "super::g_unix_signal_add(SIGTERM, super::on_sigterm, std::ptr::null_mut());" in app
    # Only in the locked mode, and every window's recording, not only the first one's
    assert re.search(r"if crate::utils::is_locked\(\) \{\s*const SIGTERM", app)
    assert "recording |= window.stop_recording();" in app
    # Time to save the recording, within the time Phosh gives before SIGKILL
    delay = int(re.search(r"let delay = if recording \{ (\d+) \} else \{ 0 \};", app).group(1))
    kill_ms = int(re.search(r"#define LOCK_CAMERA_KILL_MS (\d+)", phosh).group(1))
    assert 0 < delay < kill_ms
    window = "\n".join(files(LOCKED)["src/widgets/window.rs"])
    assert re.search(r"if !camera\.is_recording_active\(\) \{\s*return false;\s*\}\s*"
                     r"camera\.stop_recording\(\);\s*true", window)


def test_the_locked_mode_leads_nowhere_else():
    added = files(LOCKED)
    window = "\n".join(added["src/widgets/window.rs"])
    gallery = "\n".join(added["src/widgets/gallery.rs"])
    qr = "\n".join(added["src/widgets/qr_bottom_sheet.rs"])
    camera = "\n".join(added["src/widgets/camera.rs"])
    # The thumbnail opens Snapshot's own gallery, not the default app
    assert re.search(r"if utils::is_locked\(\) \{\s*window\.toggle_own_gallery\(\);\s*return;", window)
    # The about dialog and the preferences are off
    assert 'obj.action_set_enabled("win.about", false);' in window
    assert 'obj.action_set_enabled("win.preferences", false);' in window
    # The gallery shows only what is taken since and opens nothing with another app
    assert re.search(r"only what is taken from now on\s*if crate::utils::is_locked\(\) \{\s*return Ok\(\(\)\);", gallery)
    assert gallery.count('anyhow::bail!("No other app over the lock screen");') == 2
    assert 'obj.action_set_enabled("gallery.open", false);' in gallery
    assert "self.open_external.set_visible(false);" in gallery
    # A QR code's link can be copied, not opened
    assert ".set_visible(is_url && !crate::utils::is_locked());" in qr
    # A close button in place of the main menu
    assert 'self.multi_layout_view.set_child("primary-menu", &close);' in camera
    assert '.action_name("window.close")' in camera
    assert "pub multi_layout_view: TemplateChild<adw::MultiLayoutView>," in camera


def test_the_locked_mode_starts_the_camera_without_an_active_window():
    window = "\n".join(files(LOCKED)["src/widgets/window.rs"])
    # Over the lock screen the window is never activated: the camera starts at once, before the
    # handler that waits for it
    assert re.search(r"if utils::is_locked\(\) \{\s*glib::spawn_future_local\(glib::clone!\(\s*#\[weak\]\s*obj,"
                     r"\s*async move \{\s*obj\.imp\(\)\.camera\.start\(\)\.await;\s*\}\s*\)\);\s*return;", window)
    # The size over the lock screen is not the app's
    assert re.search(r"if !utils::is_locked\(\)\s*&& let Err\(err\) = window\.save_window_size\(\)", window)


@pytest.mark.parametrize("lang", LANGS)
def test_the_locked_mode_s_close_button_is_translated(lang, tmp_path):
    added = files(LOCKED)
    assert new_strings(added) == {"Close"}
    po = "\n".join(added[f"po/{lang}.po"])
    entries = dict(re.findall(r'msgid "([^"]+)"\nmsgstr "([^"]*)"', po))
    assert set(entries) == {"Close"}
    assert entries["Close"] and entries["Close"] != "Close"
    head = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    (tmp_path / "x.po").write_text(head + po + "\n")
    subprocess.run(["msgfmt", "-c", "-o", "/dev/null", tmp_path / "x.po"], check=True)


H265 = DIR / "0013-camera-Smaller-videos-in-H.265-with-a-hardware-encod.patch"
VENC = PKG / "plinius-vdec" / "gstpliniusvenc.c"


def test_smaller_videos_are_off_by_default_and_offered_only_with_a_hardware_encoder():
    added = files(H265)
    schema = "\n".join(added["data/org.gnome.Snapshot.gschema.xml.in"])
    assert re.search(r'<key name="efficient-video" type="b">\s*<default>false</default>', schema)
    prefs = "\n".join(added["src/widgets/preferences_window.rs"])
    assert 'settings.create_action("efficient-video")' in prefs
    assert "efficient_video_row\n                .set_visible(aperture::is_hardware_encoding_supported(" in prefs
    ui = "\n".join(added["data/resources/ui/preferences_window.ui"])
    # Hidden until the preferences find an encoder
    assert re.search(r'id="efficient_video_row">\s*<property name="visible">False</property>', ui)
    assert "preferences-window.efficient-video" in ui
    camera = "\n".join(added["src/widgets/camera.rs"])
    assert 'imp.settings().boolean("efficient-video")\n            && aperture::is_hardware_encoding_supported(' \
        "aperture::VideoFormat::H265Mp4)" in camera
    assert 'Some("efficient-video")' in camera


def test_the_h265_encoder_snapshot_looks_for_is_the_one_plinius_vdec_registers():
    utils = "\n".join(files(H265)["aperture/src/utils.rs"])
    assert 'lookup_feature("pliniush265enc")' in utils
    venc = VENC.read_text()
    assert '"pliniush265enc", "GstPliniusH265Enc"' in venc
    # Snapshot's profile asks for video/x-h265 in MP4, the encoder gives it
    viewfinder = "\n".join(files(H265)["aperture/src/viewfinder.rs"])
    assert 'gst::Caps::builder("video/x-h265")' in viewfinder
    assert 'gst::Caps::builder("video/quicktime")' in viewfinder
    assert '"video/x-h265, stream-format=(string)byte-stream' in venc
    enums = "\n".join(files(H265)["aperture/src/enums.rs"])
    assert "Self::H264Mp4 | Self::H265Mp4 => \"mp4\"" in enums


@pytest.mark.parametrize("lang", LANGS)
def test_the_smaller_videos_switch_is_translated(lang, tmp_path):
    added = files(H265)
    strings = new_strings(added)
    assert strings == {"_Smaller Videos",
                       "H.265 instead of H.264. Some older devices and programs cannot play these videos."}
    po = "\n".join(added[f"po/{lang}.po"])
    entries = dict(re.findall(r'msgid "([^"]+)"\nmsgstr "([^"]*)"', po))
    assert set(entries) == strings
    for msgid, msgstr in entries.items():
        assert msgstr and msgstr != msgid, msgid
        assert ("_" in msgid) == (msgstr.count("_") == 1), msgstr
        if "_" in msgstr:
            assert msgstr[msgstr.index("_") + 1].isalpha(), msgstr
        assert "H.265" in msgstr or "_" in msgstr
    head = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
    (tmp_path / "x.po").write_text(head + po + "\n")
    subprocess.run(["msgfmt", "-c", "-o", "/dev/null", tmp_path / "x.po"], check=True)
