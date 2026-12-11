# muga: Muga is the gallery, the image viewer and the video player. Its package installs
# /etc/xdg/mimeapps.list with every image type GNOME gives to Loupe and every video type Showtime
# opens, and replaces Showtime on devices that have it. GLib's own lookup (gio mime) runs against a
# private XDG tree with that list and GNOME's /usr/share/applications/gnome-mimeapps.list, which
# gives videos to Showtime.

import configparser
import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import REPO

MUGA = Path(REPO) / "pkgbuilds" / "muga"
LIST = MUGA / "mimeapps.list"
DESKTOP = MUGA / "de.cais.Muga.desktop"
RECOMMENDED = Path(REPO) / "pkgbuilds" / "plinius-apps" / "recommended.list"

# What Showtime 50's launcher opens (org.gnome.Showtime.desktop, MimeType)
SHOWTIME_VIDEO = """video/3gp video/3gpp video/3gpp2 video/dv video/divx video/fli video/flv video/mp2t
video/mp4 video/mp4v-es video/mpeg video/mpeg-system video/msvideo video/ogg video/quicktime
video/vivo video/vnd.divx video/vnd.mpegurl video/vnd.rn-realvideo video/vnd.vivo video/webm
video/x-anim video/x-avi video/x-flc video/x-fli video/x-flic video/x-flv video/x-m4v
video/x-matroska video/x-mjpeg video/x-mpeg video/x-mpeg2 video/x-ms-asf video/x-ms-asf-plugin
video/x-ms-asx video/x-msvideo video/x-ms-wm video/x-ms-wmv video/x-ms-wvx video/x-nsv
video/x-ogm+ogg video/x-theora video/x-theora+ogg""".split()


def defaults(path):
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read(path)
    return dict(parser["Default Applications"])


def desktop_entry():
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read(DESKTOP, encoding="utf-8")
    return parser["Desktop Entry"]


def pkgbuild_array(name):
    out = subprocess.run(["bash", "-c", f'source PKGBUILD; printf "%s\\n" "${{{name}[@]}}"'],
                         cwd=MUGA, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


@pytest.fixture
def xdg(tmp_path):
    config_dirs = tmp_path / "etc-xdg"
    config_dirs.mkdir()
    (config_dirs / "mimeapps.list").write_text(LIST.read_text())
    apps = tmp_path / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / "gnome-mimeapps.list").write_text(
        "[Default Applications]\n" + "".join(f"{t}=org.gnome.Showtime.desktop\n" for t in SHOWTIME_VIDEO)
        + "image/png=org.gnome.Loupe.desktop\n")
    (apps / "de.cais.Muga.desktop").write_text(
        DESKTOP.read_text().replace("Exec=muga", "Exec=true").replace("TryExec=muga", "TryExec=true"))
    (apps / "org.gnome.Showtime.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Video Player\nExec=true %U\n"
        "MimeType=" + "".join(t + ";" for t in SHOWTIME_VIDEO) + "\n")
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


@pytest.mark.parametrize("desktop", ["Phosh:GNOME", "GNOME"])
def test_every_video_type_showtime_opened_opens_in_muga(xdg, desktop):
    env, _ = xdg
    for mime in SHOWTIME_VIDEO:
        assert default_for(env, mime, desktop) == "de.cais.Muga.desktop", mime


def test_without_the_list_gnome_s_choice_would_win(xdg):
    env, _ = xdg
    Path(env["XDG_CONFIG_DIRS"], "mimeapps.list").unlink()
    assert default_for(env, "video/mp4") == "org.gnome.Showtime.desktop"


def test_images_stay_with_muga(xdg):
    env, _ = xdg
    assert default_for(env, "image/png") == "de.cais.Muga.desktop"


def test_a_default_the_user_chose_wins(xdg):
    env, config_home = xdg
    (config_home / "mimeapps.list").write_text(
        "[Default Applications]\nvideo/mp4=org.gnome.Showtime.desktop\n")
    assert default_for(env, "video/mp4") == "org.gnome.Showtime.desktop"
    assert default_for(env, "video/webm") == "de.cais.Muga.desktop"


def test_the_list_gives_only_muga_and_the_launcher_opens_every_video_in_it():
    ours = defaults(LIST)
    assert set(ours.values()) == {"de.cais.Muga.desktop"}
    assert all(t.startswith(("image/", "video/")) for t in ours)
    launcher = {t for t in desktop_entry()["MimeType"].split(";") if t}
    videos = {t for t in ours if t.startswith("video/")}
    assert videos == set(SHOWTIME_VIDEO)
    assert videos <= launcher


def test_the_launcher_is_findable_as_a_video_player():
    entry = desktop_entry()
    assert entry["Exec"] == "muga %U"
    for word in ("video", "movie", "player"):
        assert word in entry["Keywords"].split(";")
    for word in ("Video", "Film", "Videoplayer"):
        assert word in entry["Keywords[de]"].split(";")


def test_the_grid_calls_it_the_multimedia_gallery_in_every_language():
    # Photos and videos in one app: not "Image Viewer" (and not "Media Player", that is Emilia)
    entry = desktop_entry()
    assert entry["Name"] == "Multimedia Gallery"
    assert entry["Name[de]"] == "Multimedia-Galerie"
    for lang in ("de", "es", "fr", "it", "nl", "pl", "pt", "ru"):
        assert entry[f"Name[{lang}]"].strip()
    # Who searches for the old name still finds it
    assert "image viewer" in entry["Keywords"].split(";")
    assert "Bildbetrachter" in entry["Keywords[de]"].split(";")


def test_muga_replaces_showtime_and_brings_the_playback_plugins():
    assert pkgbuild_array("replaces") == ["showtime"]
    depends = pkgbuild_array("depends")
    # What Showtime brought along for playback and nothing else on the phone needs
    for plugin in ("gst-plugins-base", "gst-plugins-good", "gst-plugin-gtk4"):
        assert plugin in depends
    # A replaced package must not also be a conflict only: --noconfirm answers that with N
    assert "showtime" not in pkgbuild_array("conflicts")


def test_the_package_checksums_match_its_files():
    sums = dict(zip(pkgbuild_array("source"), pkgbuild_array("sha256sums")))
    for name in ("de.cais.Muga.desktop", "mimeapps.list"):
        assert sums[name] == hashlib.sha256((MUGA / name).read_bytes()).hexdigest(), name


def test_showtime_is_neither_preinstalled_nor_recommended():
    words = [l for l in RECOMMENDED.read_text().splitlines() if l and not l.startswith("#")]
    assert "showtime" not in words
    assert "muga" in words
    mkimage = (Path(REPO) / "image" / "mkimage.sh").read_text()
    assert not re.search(r"\bshowtime\b", mkimage, re.I)
