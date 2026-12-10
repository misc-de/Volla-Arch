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
