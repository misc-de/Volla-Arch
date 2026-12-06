# salutations: the mail app of the image, the default for mailto links and saved messages. Its
# package installs /etc/xdg/phosh-mimeapps.list (muga owns /etc/xdg/mimeapps.list, emilia
# /etc/xdg/gnome-mimeapps.list); GLib's own lookup (gio mime) runs against a private XDG tree with
# all three lists, GNOME's /usr/share/applications/gnome-mimeapps.list as gnome-session ships it
# and launchers of Salutations, Thunderbird, GNOME Web, Emilia and Muga.

import configparser
import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import REPO

PKGBUILDS = Path(REPO) / "pkgbuilds"
SALUTATIONS = PKGBUILDS / "salutations"
OUR_LIST = SALUTATIONS / "phosh-mimeapps.list"
PKGBUILD = SALUTATIONS / "PKGBUILD"
RECOMMENDED = PKGBUILDS / "plinius-apps" / "recommended.list"
APP = "net.dunevent.Salutations.desktop"
# The types the launcher of Salutations 0.6.0 names (crates/salutations/data/*.desktop)
LAUNCHER_TYPES = ["x-scheme-handler/mailto", "message/rfc822"]


def defaults(path):
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read(path)
    return dict(parser["Default Applications"])


def launcher(directory, desktop_id, types):
    (directory / desktop_id).write_text(
        "[Desktop Entry]\nType=Application\nName=" + desktop_id + "\nExec=true %U\n"
        "MimeType=" + "".join(t + ";" for t in types) + "\n")


@pytest.fixture
def xdg(tmp_path):
    config_dirs = tmp_path / "etc-xdg"
    config_dirs.mkdir()
    (config_dirs / "phosh-mimeapps.list").write_text(OUR_LIST.read_text())
    (config_dirs / "gnome-mimeapps.list").write_text((PKGBUILDS / "emilia" / "gnome-mimeapps.list").read_text())
    (config_dirs / "mimeapps.list").write_text((PKGBUILDS / "muga" / "mimeapps.list").read_text())
    apps = tmp_path / "share" / "applications"
    apps.mkdir(parents=True)
    # As gnome-session 51 ships it: saved messages to GNOME Web, mailto to no app
    (apps / "gnome-mimeapps.list").write_text(
        "[Default Applications]\nmessage/rfc822=org.gnome.Epiphany.desktop\n"
        "audio/mpeg=org.gnome.Decibels.desktop\n")
    launcher(apps, APP, LAUNCHER_TYPES)
    # Installed later by the user, both name the same types
    launcher(apps, "org.mozilla.Thunderbird.desktop", LAUNCHER_TYPES)
    launcher(apps, "org.gnome.Epiphany.desktop", ["message/rfc822", "text/html"])
    launcher(apps, "org.gnome.Decibels.desktop", ["audio/mpeg"])
    launcher(apps, "de.cais.Emilia.desktop", ["audio/mpeg"])
    launcher(apps, "de.cais.Muga.desktop", ["image/png"])
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "share").mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C.UTF-8",
           "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "share"),
           "XDG_CONFIG_DIRS": str(config_dirs), "XDG_DATA_DIRS": str(tmp_path / "share"),
           "XDG_CACHE_HOME": str(home / "cache"), "GIO_USE_VFS": "local",
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp_path}/no-bus"}
    return env, home / "config"


def default_for(env, mime, desktop="Phosh:GNOME"):
    out = subprocess.run(["gio", "mime", mime], env={**env, "XDG_CURRENT_DESKTOP": desktop},
                         capture_output=True, text=True, check=True).stdout
    found = re.search(r"Default application for .(.+?).: (\S+)", out)
    return found.group(2) if found else None


def test_mail_opens_in_salutations_in_phosh(xdg):
    env, _ = xdg
    for mime in LAUNCHER_TYPES:
        assert default_for(env, mime) == APP, mime


def test_without_the_list_others_would_win(xdg):
    env, _ = xdg
    Path(env["XDG_CONFIG_DIRS"], "phosh-mimeapps.list").unlink()
    assert default_for(env, "message/rfc822") == "org.gnome.Epiphany.desktop"


def test_a_default_the_user_chose_wins(xdg):
    env, config_home = xdg
    (config_home / "mimeapps.list").write_text(
        "[Default Applications]\nx-scheme-handler/mailto=org.mozilla.Thunderbird.desktop\n")
    assert default_for(env, "x-scheme-handler/mailto") == "org.mozilla.Thunderbird.desktop"
    assert default_for(env, "message/rfc822") == APP


def test_audio_and_images_keep_their_defaults(xdg):
    env, _ = xdg
    assert default_for(env, "audio/mpeg") == "de.cais.Emilia.desktop"
    assert default_for(env, "image/png") == "de.cais.Muga.desktop"


def test_the_list_is_exactly_what_the_launcher_opens():
    ours = defaults(OUR_LIST)
    assert sorted(ours) == sorted(LAUNCHER_TYPES)
    assert set(ours.values()) == {APP}


def pkgbuild_text():
    return PKGBUILD.read_text()


def test_the_package_installs_the_list_as_phosh_s_and_keeps_changes():
    text = pkgbuild_text()
    assert re.search(r'install -Dm644 "\$srcdir/phosh-mimeapps\.list" -t "\$pkgdir/etc/xdg"', text)
    assert "backup=(etc/xdg/phosh-mimeapps.list)" in text
    # Two packages cannot own the same file
    others = [p.parent.name for p in PKGBUILDS.glob("*/PKGBUILD")
              if p.parent != SALUTATIONS and "phosh-mimeapps.list" in p.read_text()]
    assert others == []


def test_the_checksum_of_the_list_is_current():
    text = pkgbuild_text()
    digest = hashlib.sha256(OUR_LIST.read_bytes()).hexdigest()
    sources = re.search(r"source=\((.*?)\)", text, re.S).group(1).split()
    sums = re.search(r"sha256sums=\((.*?)\)", text, re.S).group(1).split()
    assert len(sources) == len(sums)
    assert sums[sources.index("phosh-mimeapps.list")].strip("'") == digest


def test_the_release_is_pinned_to_a_commit():
    text = pkgbuild_text()
    assert re.search(r"^_commit=[0-9a-f]{40}\b", text, re.M)
    assert '"git+$url.git#commit=$_commit"' in text
    assert "--frozen" in text and "--locked" in text


def test_both_programs_in_one_directory():
    # The background process starts salutations-window next to its own file
    text = pkgbuild_text()
    assert re.search(r"install -Dm755 target/release/salutations target/release/salutations-window "
                     r'-t "\$pkgdir/usr/bin"', text)


def test_salutations_is_preinstalled():
    preinstalled = []
    for line in RECOMMENDED.read_text().splitlines():
        if line.startswith("# Not preinstalled"):
            break
        if line and not line.startswith("#"):
            preinstalled.append(line)
    assert "salutations" in preinstalled
