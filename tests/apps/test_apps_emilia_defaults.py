# emilia: audio files open in Emilia. Its package installs /etc/xdg/gnome-mimeapps.list (muga owns
# /etc/xdg/mimeapps.list); GLib's own lookup (gio mime) runs against a private XDG tree that holds
# both lists, GNOME's /usr/share/applications/gnome-mimeapps.list as gnome-session ships it and the
# launchers of Emilia, Decibels, Amberol and Muga.

import configparser
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import REPO

EMILIA = Path(REPO) / "pkgbuilds" / "emilia"
OUR_LIST = EMILIA / "gnome-mimeapps.list"
DESKTOP = EMILIA / "de.cais.Emilia.desktop"
MUGA_LIST = Path(REPO) / "pkgbuilds" / "muga" / "mimeapps.list"
RECOMMENDED = Path(REPO) / "pkgbuilds" / "plinius-apps" / "recommended.list"

# The audio types gnome-session 49's gnome-mimeapps.list gives to Decibels
GNOME_AUDIO = """audio/mpeg audio/wav audio/x-aac audio/x-aiff audio/x-ape audio/x-flac audio/x-m4a
audio/x-m4b audio/x-mp1 audio/x-mp2 audio/x-mp3 audio/x-mpeg audio/x-mpegurl audio/x-mpg
audio/x-opus+ogg audio/x-pn-aiff audio/x-pn-au audio/x-pn-wav audio/x-speex audio/x-vorbis
audio/x-vorbis+ogg audio/x-wavpack""".split()
# Playlists: Emilia's launcher does not name them, so they are not Emilia's
NOT_EMILIA = {"audio/x-mpegurl"}


def defaults(path):
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read(path)
    return dict(parser["Default Applications"])


def launcher(directory, app_id, types):
    (directory / f"{app_id}.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=" + app_id + "\nExec=true %U\n"
        "MimeType=" + "".join(t + ";" for t in types) + "\n")


@pytest.fixture
def xdg(tmp_path):
    config_dirs = tmp_path / "etc-xdg"
    config_dirs.mkdir()
    (config_dirs / "gnome-mimeapps.list").write_text(OUR_LIST.read_text())
    (config_dirs / "mimeapps.list").write_text(MUGA_LIST.read_text())
    apps = tmp_path / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / "gnome-mimeapps.list").write_text(
        "[Default Applications]\n" + "".join(f"{t}=org.gnome.Decibels.desktop\n" for t in GNOME_AUDIO)
        + "image/png=org.gnome.Loupe.desktop\n")
    # The package's own launcher, with a program the test host has
    (apps / "de.cais.Emilia.desktop").write_text(
        DESKTOP.read_text().replace("Exec=emilia", "Exec=true").replace("TryExec=emilia", "TryExec=true"))
    launcher(apps, "org.gnome.Decibels", GNOME_AUDIO)
    launcher(apps, "io.bassi.Amberol", GNOME_AUDIO)
    launcher(apps, "de.cais.Muga", ["image/png"])
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "share").mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C.UTF-8",
           "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "share"),
           "XDG_CONFIG_DIRS": str(config_dirs), "XDG_DATA_DIRS": str(tmp_path / "share"),
           "XDG_CACHE_HOME": str(home / "cache"), "GIO_USE_VFS": "local",
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp_path}/no-bus"}
    return env, home / "config"


def default_for(env, mime, desktop):
    out = subprocess.run(["gio", "mime", mime], env={**env, "XDG_CURRENT_DESKTOP": desktop},
                         capture_output=True, text=True, check=True).stdout
    found = re.search(r"Default application for .(.+?).: (\S+)", out)
    return found.group(2) if found else None


@pytest.mark.parametrize("desktop", ["Phosh:GNOME", "GNOME"])
def test_every_audio_type_opens_in_emilia(xdg, desktop):
    env, _ = xdg
    for mime in defaults(OUR_LIST):
        assert default_for(env, mime, desktop) == "de.cais.Emilia.desktop", mime


def test_without_the_list_gnome_s_choice_would_win(xdg):
    env, _ = xdg
    Path(env["XDG_CONFIG_DIRS"], "gnome-mimeapps.list").unlink()
    assert default_for(env, "audio/mpeg", "Phosh:GNOME") == "org.gnome.Decibels.desktop"


def test_images_stay_with_muga(xdg):
    env, _ = xdg
    assert default_for(env, "image/png", "Phosh:GNOME") == "de.cais.Muga.desktop"


def test_a_default_the_user_chose_wins(xdg):
    env, config_home = xdg
    (config_home / "mimeapps.list").write_text(
        "[Default Applications]\naudio/mpeg=io.bassi.Amberol.desktop\n")
    assert default_for(env, "audio/mpeg", "Phosh:GNOME") == "io.bassi.Amberol.desktop"
    assert default_for(env, "audio/flac", "Phosh:GNOME") == "de.cais.Emilia.desktop"


def desktop_entry():
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read(DESKTOP, encoding="utf-8")
    return parser["Desktop Entry"]


def test_the_list_is_exactly_what_the_launcher_opens():
    types = [t for t in desktop_entry()["MimeType"].split(";") if t]
    assert sorted(types) == sorted(defaults(OUR_LIST))


def test_named_media_player_in_every_language_emilia_stays_findable():
    entry = desktop_entry()
    assert entry["Name"] == "Media Player"
    assert entry["Name[de]"] == "Mediaplayer"
    for lang in ("de", "es", "fr", "it", "nl", "pl", "pt", "ru"):
        assert entry[f"Name[{lang}]"].strip(), lang
    assert "Emilia" in entry["Keywords"].split(";")
    assert "Emilia" in entry["Keywords[de]"].split(";")
    pkgbuild = (EMILIA / "PKGBUILD").read_text()
    assert 'install -Dm644 "$srcdir/de.cais.Emilia.desktop"' in pkgbuild
    assert "data/de.cais.Emilia.desktop" not in pkgbuild


def test_the_list_covers_what_gnome_gives_decibels():
    ours = defaults(OUR_LIST)
    assert set(ours.values()) == {"de.cais.Emilia.desktop"}
    assert all(t.startswith("audio/") for t in ours)
    assert set(GNOME_AUDIO) - NOT_EMILIA <= set(ours)


def test_the_package_installs_the_list_as_gnome_s_and_keeps_changes():
    pkgbuild = (EMILIA / "PKGBUILD").read_text()
    assert re.search(r'install -Dm644 "\$srcdir/gnome-mimeapps\.list" -t "\$pkgdir/etc/xdg"', pkgbuild)
    assert "backup=(etc/xdg/gnome-mimeapps.list)" in pkgbuild
    # Two packages cannot own the same file: muga keeps /etc/xdg/mimeapps.list
    assert "etc/xdg/mimeapps.list" in (Path(REPO) / "pkgbuilds" / "muga" / "PKGBUILD").read_text()


def test_emilia_is_preinstalled_instead_of_decibels_amberol_and_sound_recorder():
    preinstalled = []
    for line in RECOMMENDED.read_text().splitlines():
        if line.startswith("# Not preinstalled"):
            break
        if line and not line.startswith("#"):
            preinstalled.append(line)
    assert "emilia" in preinstalled
    assert "decibels" not in RECOMMENDED.read_text().split()
    assert "amberol" not in RECOMMENDED.read_text().split()
    assert "gnome-sound-recorder" not in RECOMMENDED.read_text().split()
