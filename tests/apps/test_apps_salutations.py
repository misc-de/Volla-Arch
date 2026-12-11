# salutations: the mail app of the image, the default for mailto links and saved messages. Its
# package installs /etc/xdg/phosh-mimeapps.list (muga owns /etc/xdg/mimeapps.list, emilia
# /etc/xdg/gnome-mimeapps.list); GLib's own lookup (gio mime) runs against a private XDG tree with
# all three lists, GNOME's /usr/share/applications/gnome-mimeapps.list as gnome-session ships it
# and launchers of Salutations, Thunderbird, GNOME Web, Emilia and Muga.

import configparser
import hashlib
import os
import re
import shutil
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


# The launcher as Salutations 0.6.0 ships it (crates/salutations/data/), the parts that matter
UPSTREAM_LAUNCHER = """[Desktop Entry]
Type=Application
Name=Salutations
Comment=Read mail from your online accounts
Exec=salutations %U
Icon=net.dunevent.Salutations
Keywords=mail;email;imap;
MimeType=x-scheme-handler/mailto;message/rfc822;
Actions=new-message;

[Desktop Action new-message]
Name=New message
Exec=salutations --compose
"""


def renamed(tmp_path, text):
    path = tmp_path / APP
    path.write_text(text)
    result = subprocess.run(["bash", "-c", 'set -e; source "$1"; _name_mail "$2"', "-", str(PKGBUILD), str(path)],
                            capture_output=True, text=True)
    return result.returncode, path.read_text()


def test_the_app_grid_shows_it_as_mail(tmp_path):
    code, text = renamed(tmp_path, UPSTREAM_LAUNCHER)
    assert code == 0
    entry = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    entry.optionxform = str
    entry.read_string(text)
    assert entry["Desktop Entry"]["Name"] == "Mail"
    # Searching for the app's own name still finds it, the action keeps its name
    assert entry["Desktop Entry"]["Keywords"].split(";")[:2] == ["Salutations", "mail"]
    assert entry["Desktop Action new-message"]["Name"] == "New message"


def test_a_launcher_that_changed_stops_the_build(tmp_path):
    # Upstream renamed or dropped the line: the package must not ship "Salutations" unnoticed
    code, text = renamed(tmp_path, UPSTREAM_LAUNCHER.replace("Name=Salutations", "Name=Salutations Mail"))
    assert code != 0
    assert "Name=Mail\n" not in text


def test_the_package_renames_the_installed_launcher():
    package = re.search(r"^package\(\) \{\n(.*?)^\}", PKGBUILD.read_text(), re.S | re.M).group(1)
    assert '_name_mail "$pkgdir/usr/share/applications/net.dunevent.Salutations.desktop"' in package


# The window's own TLS off bionic's slots (patch 0001): on aarch64 glibc puts an executable's
# static TLS at tp+16, where Mali's GL driver writes bionic's slots tp+16..tp+63 with inline
# code. The patch's module is compiled for aarch64 with a thread-local like the preferences'
# Unified Inbox rows (the one that crashed) and run under qemu-user, if the host has them.
TLS_PATCH = SALUTATIONS / "0001-window-Keep-the-thread-locals-off-bionic-s-TLS-slots.patch"
AARCH64_SYSROOT = "/usr/aarch64-linux-gnu"

TLS_PROBE = """
#[path = "bionic_tls.rs"]
mod bionic_tls;
use std::cell::RefCell;
thread_local! { static ROWS: RefCell<Vec<u64>> = const { RefCell::new(Vec::new()) }; }
fn main() {
    #[cfg(gap)]
    bionic_tls::reserve();
    let tp: usize;
    unsafe { std::arch::asm!("mrs {}, tpidr_el0", out(reg) tp) };
    ROWS.with(|r| println!("{}", r as *const _ as usize - tp));
}
"""


def patch_files():
    """{path: [lines added]} of the patch"""
    files, current = {}, None
    for line in TLS_PATCH.read_text().splitlines():
        if line.startswith("+++ b/"):
            current = files.setdefault(line[6:], [])
        elif line.startswith("diff --git"):
            current = None
        elif current is not None and line.startswith("+"):
            current.append(line[1:])
    return files


def test_the_window_reserves_the_gap_first():
    files = patch_files()
    assert set(files) == {"crates/salutations/src/bionic_tls.rs", "crates/salutations/src/main.rs"}
    # Only the window: the background process draws nothing
    assert files["crates/salutations/src/main.rs"] == ["mod bionic_tls;", "    bionic_tls::reserve();"]
    hunk = TLS_PATCH.read_text().split("b/crates/salutations/src/main.rs")[-1]
    assert "fn main() -> glib::ExitCode {\n+    bionic_tls::reserve();\n     debug::init();" in hunk


def test_prepare_applies_the_patch():
    prepare = re.search(r"^prepare\(\) \{\n(.*?)^\}", pkgbuild_text(), re.S | re.M).group(1)
    assert f'patch -d Salutations -Np1 -i "$srcdir/{TLS_PATCH.name}"' in prepare
    sources = re.search(r"source=\((.*?)\)", pkgbuild_text(), re.S).group(1).split()
    sums = re.search(r"sha256sums=\((.*?)\)", pkgbuild_text(), re.S).group(1).split()
    digest = hashlib.sha256(TLS_PATCH.read_bytes()).hexdigest()
    assert sums[sources.index(TLS_PATCH.name)].strip("'") == digest


@pytest.fixture(scope="module")
def tls_offsets(tmp_path_factory):
    rustc = shutil.which("rustc")
    linker = shutil.which("aarch64-linux-gnu-gcc")
    qemu = shutil.which("qemu-aarch64-static") or shutil.which("qemu-aarch64")
    if not rustc or not linker or not qemu or not os.path.isdir(AARCH64_SYSROOT):
        pytest.skip("no rustc, aarch64 cross linker, qemu-user or sysroot on the host")
    targets = subprocess.run([rustc, "--print", "target-list"], capture_output=True, text=True).stdout
    d = tmp_path_factory.mktemp("salutations-tls")
    (d / "bionic_tls.rs").write_text("\n".join(patch_files()["crates/salutations/src/bionic_tls.rs"]) + "\n")
    (d / "main.rs").write_text(TLS_PROBE)
    offsets = {}
    for name, cfg in (("gap", ["--cfg", "gap"]), ("plain", [])):
        r = subprocess.run([rustc, "--edition", "2021", "-O", "-A", "warnings", "--check-cfg", "cfg(gap)",
                            "--target", "aarch64-unknown-linux-gnu", "-C", f"linker={linker}", *cfg,
                            "-o", str(d / name), str(d / "main.rs")], capture_output=True, text=True)
        if r.returncode != 0 and "aarch64-unknown-linux-gnu" in targets and "can't find crate" in r.stderr:
            pytest.skip("Rust's standard library for aarch64 is not installed")
        assert r.returncode == 0, r.stderr
        run = subprocess.run([qemu, "-L", AARCH64_SYSROOT, str(d / name)],
                             capture_output=True, text=True, timeout=60)
        assert run.returncode == 0, run.stderr
        offsets[name] = int(run.stdout)
    return offsets


@pytest.mark.slow
def test_with_the_gap_the_thread_locals_start_past_bionic_s_slots(tls_offsets):
    assert tls_offsets["gap"] >= 64


@pytest.mark.slow
def test_without_it_they_lie_on_the_slots(tls_offsets):
    # What crashed: the first thread-local at tp+16, on TLS_SLOT_APP..TLS_SLOT_OPENGL
    assert tls_offsets["plain"] == 16
