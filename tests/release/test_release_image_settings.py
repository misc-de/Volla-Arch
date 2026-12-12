# What a freshly installed image starts with: the defaults of GSettings as the image's packages
# leave them. Our schemas and overrides from pkgbuilds/ are compiled together with the upstream
# schemas they override (taken from the package caches) by glib-compile-schemas --strict, and the
# defaults are read back with gsettings, the memory backend and no user database: exactly what
# someone sees after the first start.
#
# A feature that the image ships but whose setting is off by default is invisible: the
# keyboard's microphone key (stevia-plinius) disappeared after a fresh install that way while
# every test of dictation set "enabled" itself. EXPECTED names what the image must start with.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, REPO

MKIMAGE = REPO / "image" / "mkimage.sh"
LOCAL = REPO / "build" / "repo" / "local"
CACHE = REPO / "build" / "cache" / "pacman"
# Packages whose schemas our overrides change; our own builds come from the local repo
SCHEMA_PACKAGES = {
    "phosh-plinius": LOCAL, "phoc-plinius": LOCAL, "stevia-plinius": LOCAL,
    "gsettings-desktop-schemas": CACHE, "gsettings-system-schemas": CACHE,
    "gnome-settings-daemon": CACHE, "gnome-user-share-plinius": LOCAL,
}

# Settings the image must start with: (schema, key) -> value as gsettings prints it. Each one
# shows or hides something the image brings; tests/release/test_release_image_boot.py checks that
# image/test-image.expected asks the booted image for the same.
EXPECTED = {
    # README: "Hold the microphone key on the on-screen keyboard and speak"; the image brings the
    # model, so the key is there from the start
    ("org.plinius.dictate", "enabled"): "true",
    # Word suggestions from plinius-words' lists (stevia-plinius 0015)
    ("mobi.phosh.osk.Completers", "default"): "'words'",
    # Without it Phosh shows no on-screen keyboard at all
    ("org.gnome.desktop.a11y.applications", "screen-keyboard-enabled"): "true",
    # Location from GPS for the apps that are allowed it (the faster fix, plinius-epo, stays off)
    ("org.gnome.system.location", "enabled"): "true",
    # Emergency button on the lock screen and in the power menu
    ("mobi.phosh.shell.emergency-calls", "enabled"): "true",
    # Our tiles (phosh-plinius' override comes after device-volla-ansuz' and wins)
    ("mobi.phosh.shell.plugins", "quick-settings"): (
        "['wifi-hotspot-quick-setting', 'mobile-data-quick-setting', 'location-quick-setting', "
        "'nfc-quick-setting', 'cardshare-quick-setting', 'cast-quick-setting', 'usb-quick-setting', "
        "'desktop-vnc-quick-setting', 'file-sharing-quick-setting', 'auracast-quick-setting']"),
    ("mobi.phosh.shell.plugins", "status-icons"): "['camera-status-icon', 'nfc-status-icon']",
    ("mobi.phosh.shell.lockscreen", "shuffle-keypad"): "true",
    ("mobi.phosh.shell", "favorites"): (
        "['org.gnome.Calls.desktop', 'sm.puri.Chatty.desktop', 'org.gnome.Contacts.desktop', "
        "'org.gnome.Calendar.desktop', 'org.gnome.Snapshot.desktop']"),
    ("mobi.phosh.shell", "app-filter-mode"): "@as []",
    # The keyboard remembers the layout per app (stevia-plinius 0011)
    ("org.gnome.desktop.input-sources", "per-window"): "true",
    # Shared files only with a password
    ("org.gnome.desktop.file-sharing", "require-password"): "'always'",
    ("org.gnome.desktop.interface", "show-battery-percentage"): "true",
    # Suspend comes from plinius-suspend, never from gnome-settings-daemon's timer
    ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-battery-type"): "'nothing'",
    ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-ac-type"): "'nothing'",
    ("org.plinius.ambient", "effect"): "'dust'",
    ("org.plinius.appearance", "accent-color"): "'#1793d1'",
    # Search from the notch instead of a field in the app overview
    ("org.plinius.display", "app-grid-search"): "false",
    # Time, date, battery and notifications on the dark screen (README); Settings switches it off
    ("org.plinius.display", "always-on-display"): "true",
    ("sm.puri.phoc", "scale-to-fit"): "true",
}


def image_packages():
    """The package names image/mkimage.sh installs (its packages=(…) and packages+=(…))."""
    text = MKIMAGE.read_text()
    names = []
    for m in re.finditer(r"^packages\+?=\((.*?)\)", text, re.S | re.M):
        body = re.sub(r"#[^\n]*", "", m.group(1))
        names += body.split()
    return names


def own_schema_files(packages=None):
    """Our *.gschema.xml and *.gschema.override, of every package or only of those named."""
    files = sorted(PKG.glob("*/*.gschema.xml")) + sorted(PKG.glob("*/*.gschema.override"))
    return [f for f in files if packages is None or f.parent.name in packages]


def newest(name, where):
    pat = re.compile(re.escape(name) + r"-(?:\d+:)?[0-9][^-]*-[0-9.]+-(?:any|aarch64|x86_64)\.pkg\.tar\.(?:xz|zst)$")
    found = [p for p in where.glob(f"{name}-*.pkg.tar.*") if pat.match(p.name)]
    if not found:
        return None
    key = lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p.name)]
    return max(found, key=key)


@pytest.fixture(scope="module")
def upstream_schemas(tmp_path_factory):
    """The schema files of SCHEMA_PACKAGES, unpacked once."""
    if shutil.which("bsdtar") is None or shutil.which("glib-compile-schemas") is None:
        pytest.skip("bsdtar or glib-compile-schemas missing on the host")
    out = tmp_path_factory.mktemp("upstream-schemas")
    missing = []
    for name, where in SCHEMA_PACKAGES.items():
        pkg = newest(name, where)
        if pkg is None:
            missing.append(name)
            continue
        subprocess.run(["bsdtar", "-xf", str(pkg), "-C", str(out), "--include",
                        "usr/share/glib-2.0/schemas/*.xml"], check=True)
    if missing:
        pytest.skip(f"no package of {', '.join(missing)} in build/repo/local or build/cache/pacman")
    return out / "usr" / "share" / "glib-2.0" / "schemas"


def compile_schemas(tmp_path, upstream, files):
    """Upstream schemas plus FILES (ours replace packaged copies); returns the compiled dir."""
    d = tmp_path / "schemas"
    shutil.copytree(upstream, d)
    # A packaged override of ours would otherwise stay when the tree no longer has it
    for f in own_schema_files():
        (d / f.name).unlink(missing_ok=True)
    for f in files:
        shutil.copy(f, d / f.name)
    r = subprocess.run(["glib-compile-schemas", "--strict", str(d)], capture_output=True, text=True,
                       env={"LANG": "C", "PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    return d


def defaults(d, *pairs):
    # The session's desktop names: overrides in [schema:Phosh] count only there
    env = {"LANG": "C", "PATH": "/usr/bin:/bin", "GSETTINGS_SCHEMA_DIR": str(d), "GSETTINGS_BACKEND": "memory",
           "XDG_CONFIG_HOME": str(d / "no-config"), "XDG_CURRENT_DESKTOP": "Phosh:GNOME"}
    out = {}
    for schema, key in pairs:
        r = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True, env=env)
        assert r.returncode == 0, f"{schema} {key}: {r.stderr}"
        out[(schema, key)] = r.stdout.strip()
    return out


def test_mkimage_package_list_is_read():
    names = image_packages()
    assert "base" in names and "less" in names and "plinius-apps" in names
    assert not any(n.startswith("#") or "(" in n or ")" in n for n in names)


def override_schemas(f):
    """The schemas an override file sets keys of ([schema] or [schema:Desktop])."""
    return {m.group(1) for m in re.finditer(r"^\[([^]:]+)(?::[^]]*)?\]", f.read_text(), re.M)}


def test_every_override_and_schema_compiles_strictly(tmp_path, upstream_schemas):
    # An override naming a key that does not exist is only a warning on the phone and the setting
    # silently stays as upstream has it; --strict stops at it
    d = compile_schemas(tmp_path, upstream_schemas, own_schema_files())
    # A schema that does not exist is skipped even with --strict: look each one up
    r = subprocess.run(["gsettings", "list-schemas"], capture_output=True, text=True, check=True,
                       env={"LANG": "C", "PATH": "/usr/bin:/bin", "GSETTINGS_SCHEMA_DIR": str(d)})
    known = set(r.stdout.split())
    for f in own_schema_files():
        if f.name.endswith(".override"):
            assert override_schemas(f) <= known, f"{f.parent.name}/{f.name}: no such schema " \
                f"{sorted(override_schemas(f) - known)}"


def test_override_schemas_reads_desktop_sections(tmp_path):
    f = tmp_path / "x.gschema.override"
    f.write_text("# [not.this]\n[org.a]\nk=1\n[org.b:Phosh]\nk=2\n  [org.c]\n")
    assert override_schemas(f) == {"org.a", "org.b"}


@pytest.mark.parametrize("f", own_schema_files(), ids=lambda f: f"{f.parent.name}/{f.name}")
def test_every_schema_file_is_installed_by_its_package(f):
    pkgbuild = (f.parent / "PKGBUILD").read_text()
    assert f.name in re.sub(r"#[^\n]*", "", pkgbuild.split("package()", 1)[-1]) or \
        re.search(r"install\b[^\n]*\*\.gschema", pkgbuild), f"{f.parent.name} never installs {f.name}"
    assert f.name in pkgbuild.split("sha256sums", 1)[0], f"{f.name} is not among the sources of {f.parent.name}"


def test_image_starts_with_the_expected_settings(tmp_path, upstream_schemas):
    d = compile_schemas(tmp_path, upstream_schemas, own_schema_files(set(image_packages())))
    assert defaults(d, *EXPECTED) == EXPECTED


def test_image_brings_dictation_with_its_model():
    names = image_packages()
    for pkg in ("stevia-plinius", "plinius-dictate", "plinius-dictate-models"):
        assert pkg in names
    models = (PKG / "plinius-dictate-models" / "PKGBUILD").read_text()
    assert re.search(r"^depends=\([^)]*\bplinius-dictate\b", models, re.M)


def test_without_the_model_dictation_stays_off(tmp_path, upstream_schemas):
    # GNOME Settings offers the download only while the switch is off; a key without a model
    # would do nothing
    files = [f for f in own_schema_files(set(image_packages())) if f.parent.name != "plinius-dictate-models"]
    d = compile_schemas(tmp_path, upstream_schemas, files)
    assert defaults(d, ("org.plinius.dictate", "enabled")) == {("org.plinius.dictate", "enabled"): "false"}


def test_newest_package_by_version(tmp_path):
    for name in ("a-1.9-1-any.pkg.tar.zst", "a-1.10-1-any.pkg.tar.zst", "a-1.10-1-any.pkg.tar.zst.sig",
                 "a-debug-2.0-1-any.pkg.tar.zst", "a-1.10-2-aarch64.pkg.tar.xz.part"):
        (tmp_path / name).touch()
    # 1.10 after 1.9, no signature, no other package that starts with the name
    assert newest("a", tmp_path).name == "a-1.10-1-any.pkg.tar.zst"
    assert newest("b", tmp_path) is None
