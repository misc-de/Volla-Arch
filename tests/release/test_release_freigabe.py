# tools/freigabe.py, the release gate: which packages get coupled (linked libraries, kern.list),
# at which version, and when --check or the approval refuses.
#
# The mirror is a directory of synthetic databases (urlopen is replaced), the local repo and
# PKGBUILD lie in tmp_path, readelf is a stub that reads "NEEDED" lines from the fake ELF files.
# The password prompt's archive in plinius-crypt-ramdisk is a tar inside the package (bsdtar
# reads it as it reads the zstd cpio of the real one).

import os
import shutil
import time

import pytest

from conftest import TOOLS, load_script
from release_sim import write_db, write_tar

PKGBUILD = """# Maintainer: misc-de
pkgname=plinius-freigabe
pkgver=20260101.0000
pkgrel=1
conflicts_aarch64=(
{aarch64})
conflicts_x86_64=(
\t"glibc>2.40-1"  # core list
)
"""


def elf(*libs):
    return "\x7fELF\n" + "".join(f"NEEDED {l}\n" for l in libs)


def buildinfo(*installed):
    return "format = 2\npkgname = x\n" + "".join(f"installed = {i}\n" for i in installed)


class World:
    def __init__(self, tmp_path, monkeypatch, fake_bin):
        monkeypatch.delenv("ARCH", raising=False)
        self.fg = load_script(TOOLS / "freigabe.py")
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.mirror = tmp_path / "mirror"
        self.mirror.mkdir()
        self.pkgbuild = tmp_path / "PKGBUILD"
        self.kern = tmp_path / "kern.list"
        self.downloads = []
        for name, value in (("REPO", str(self.repo)), ("PKGBUILD", str(self.pkgbuild)),
                            ("KERN", str(self.kern)), ("CACHE", str(tmp_path / "cache"))):
            monkeypatch.setattr(self.fg, name, value)

        def urlopen(req, timeout):
            assert req.get_header("User-agent") == "Plinius Arch Linux" and timeout == 120
            self.downloads.append(req.full_url)
            return open(self.mirror / req.full_url.rsplit("/", 1)[1], "rb")
        monkeypatch.setattr(self.fg.urllib.request, "urlopen", urlopen)
        fake_bin.stub("readelf", '''[[ $1 == -d ]] || exit 1
grep -a '^NEEDED ' "$2" | while read -r _ lib; do
	echo " 0x0000000000000001 (NEEDED)             Shared library: [$lib]"
done''')
        monkeypatch.setenv("PATH", f"{fake_bin.path}:{os.environ['PATH']}")
        if not shutil.which("bsdtar"):
            pytest.skip("bsdtar missing on the host")
        self.ours = {}
        self.our_files = {}
        self.kern.write_text("# core packages\nglibc\n\nsystemd  # init\n")

    def package(self, name, version, arch="aarch64", files=None, built=(), base=None):
        filename = f"{name}-{version}-{arch}.pkg.tar.zst"
        members = {".PKGINFO": f"pkgname = {name}\n", ".BUILDINFO": buildinfo(*built)}
        members.update(files or {})
        write_tar(self.repo / filename, members)
        fields = {"FILENAME": filename, "NAME": name, "VERSION": version, "ARCH": arch}
        if base:
            fields["BASE"] = base
        self.ours[f"{name}-{version}"] = fields
        self.our_files[f"{name}-{version}"] = [f for f in members if not f.startswith(".")]

    def mirror_state(self, versions, files):
        """versions: {name: version} over core/extra/alarm; files: {repo: {entry: [paths]}}."""
        names = list(versions)
        for i, repo in enumerate(("core", "extra", "alarm")):
            part = {f"{n}-{versions[n]}": {"NAME": n, "VERSION": versions[n]}
                    for n in names[i::3]}
            if repo == "extra":
                part["findnewest-0-0"] = {}  # ALARM's broken entry without fields
            write_db(self.mirror / f"{repo}.db", part)
            write_db(self.mirror / f"{repo}.files.tar.gz",
                     {e: {"FILES": f} for e, f in files.get(repo, {}).items()}, member="files")

    def approval(self, lines):
        self.pkgbuild.write_text(PKGBUILD.format(aarch64="".join(f"\t{l}\n" for l in lines)))

    def run(self, monkeypatch, *args):
        write_db(self.repo / "plinius-local.db", self.ours)
        write_db(self.repo / "plinius-local.files",
                 {e: {"FILES": f} for e, f in self.our_files.items()}, member="files")
        monkeypatch.setattr(self.fg.sys, "argv", ["freigabe.py", *args])
        return self.fg.main()


@pytest.fixture
def world(tmp_path, monkeypatch, fake_bin):
    w = World(tmp_path, monkeypatch, fake_bin)
    w.mirror_state(
        {"glibc": "2.42-1", "alsa-lib": "1.2.16.1-1", "systemd": "259.1-1", "avahi": "1:0.9rc5-2",
         "libfoo-utils": "3.0-1", "cef": "140-1"},
        {"core": {"glibc-2.42-1": ["usr/lib/", "usr/lib/libc.so.6", "usr/lib/libm.so.6"],
                  "systemd-259.1-1": ["usr/lib/libsystemd.so.0"]},
         "extra": {"alsa-lib-1.2.16.1-1": ["usr/lib/libasound.so.2", "usr/lib/libasound.so.2.0.0"],
                   "avahi-1:0.9rc5-2": ["usr/lib/libavahi-client.so.3"],
                   "cef-140-1": ["usr/lib/cef/libcef.so"]},
         "alarm": {"libfoo-utils-3.0-1": ["usr/lib/libfoo.so.1"]}})
    return w


GOOD = ['"alsa-lib>1.2.16.1-1"  # linked by audio-hal-bridge',
        '"avahi>1:0.9rc5-2"  # linked by cups-plinius',
        '"glibc>2.42-1"  # linked by audio-hal-bridge',
        '"systemd>259.1-1"  # core list']


def standard_packages(w, alsa_built="1.2.16.1-1"):
    w.package("audio-hal-bridge", "0.5-1",
              files={"usr/bin/audio-hal-bridge": elf("libasound.so.2", "libc.so.6"),
                     "usr/share/doc/README": "NEEDED libnot.so.1\n"},
              built=(f"alsa-lib-{alsa_built}-aarch64", "glibc-2.42-1-aarch64"))
    w.package("cups-plinius", "2.5-2",
              files={"usr/lib/cups/backend/x": elf("libavahi-client.so.3", "libplinius.so.1")},
              built=("avahi-1:0.9rc5-2-aarch64", "lib32-foo-bar-baz-1.0-1-any"))
    # Our own library: what links it is not coupled to ALARM through it
    w.package("libplinius", "1.0-1", files={"usr/lib/libplinius.so.1": elf("libc.so.6")},
              built=("glibc-2.42-1-aarch64",))
    # Not ELF-linked through the mirror: arch any and debug packages are skipped
    w.package("plinius-theme", "1-1", arch="any", files={"usr/bin/x": elf("libfoo.so.1")},
              built=("libfoo-utils-3.0-1-aarch64",))
    w.package("audio-hal-bridge-debug", "0.5-1", files={"usr/lib/debug/x": elf("libfoo.so.1")},
              built=("libfoo-utils-3.0-1-aarch64",))
    # Linked against a library that was not installed at build time (built in the tree): skipped;
    # and a library in a subdirectory of /usr/lib, which the linker does not search
    w.package("webview", "1-1", files={"usr/bin/webview": elf("libfoo.so.1", "libcef.so")},
              built=("cef-140-1-aarch64",))


# --- the pieces -------------------------------------------------------------------------------

def test_built_against_splits_names_with_hyphens_and_epochs(world, tmp_path):
    p = write_tar(tmp_path / "p.pkg.tar.zst", {".BUILDINFO": buildinfo(
        "lib32-foo-bar-1.2-3-x86_64", "avahi-1:0.9rc5-2-aarch64", "glibc-2.42-1-aarch64")})
    assert world.fg.built_against(str(p)) == {
        "lib32-foo-bar": "1.2-3", "avahi": "1:0.9rc5-2", "glibc": "2.42-1"}


def test_needed_reads_only_elf_files(world, tmp_path):
    p = write_tar(tmp_path / "p.pkg.tar.zst", {
        "usr/bin/a": elf("liba.so.1"), "usr/lib/b.so": elf("libb.so.2", "liba.so.1"),
        "usr/share/text": "NEEDED libnot.so.1\n"})
    assert world.fg.needed(str(p)) == {"liba.so.1", "libb.so.2"}


def test_library_owners_only_directly_in_usr_lib(world):
    owners = world.fg.library_owners()
    assert owners["libc.so.6"] == "glibc"
    assert owners["libasound.so.2"] == "alsa-lib"
    assert owners["libavahi-client.so.3"] == "avahi"  # entry name with an epoch
    assert "libcef.so" not in owners


def test_versions_skip_broken_entries(world):
    v = world.fg.versions()
    assert v["avahi"] == "1:0.9rc5-2" and v["libfoo-utils"] == "3.0-1"
    assert "findnewest" not in v and "" not in v


def test_files_databases_are_cached_for_a_day_and_package_databases_never(world):
    world.fg.library_owners()
    world.fg.versions()
    first = list(world.downloads)
    world.fg.library_owners()
    world.fg.versions()
    again = world.downloads[len(first):]
    assert sorted(again) == sorted(u for u in first if u.endswith(".db"))
    # An old cache is fetched again
    old = time.time() - 2 * 86400
    for f in (world.tmp / "cache").iterdir():
        os.utime(f, (old, old))
    n = len(world.downloads)
    world.fg.library_owners()
    assert len(world.downloads) == n + 3
    assert all(u.startswith("https://de3.mirror.archlinuxarm.org/aarch64/") for u in world.downloads)


# --- main: --check and writing the approval -----------------------------------------------------

def test_check_passes_when_the_approval_matches(world, monkeypatch):
    standard_packages(world)
    world.approval(GOOD)
    assert world.run(monkeypatch, "--check") is None


def test_check_compares_limits_not_comments(world, monkeypatch):
    standard_packages(world)
    world.approval([l.split("#")[0].rstrip() + "  # old comment" for l in reversed(GOOD)])
    assert world.run(monkeypatch, "--check") is None


def test_check_names_missing_and_outdated_limits(world, monkeypatch, capsys):
    standard_packages(world)
    world.approval([GOOD[0], '"glibc>2.41-1"  # linked by audio-hal-bridge', GOOD[3],
                    '"dropped>1-1"  # core list'])
    with pytest.raises(SystemExit) as e:
        world.run(monkeypatch, "--check")
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert 'approval aarch64: missing "avahi>1:0.9rc5-2"' in err
    assert 'approval aarch64: missing "glibc>2.42-1"' in err
    assert 'approval aarch64: outdated "glibc>2.41-1"' in err
    assert 'approval aarch64: outdated "dropped>1-1"' in err


def test_check_fails_when_a_package_was_built_against_another_state(world, monkeypatch, capsys):
    # The approval matches the mirror, but audio-hal-bridge was built against an older alsa-lib
    standard_packages(world, alsa_built="1.2.15-1")
    world.approval(GOOD)
    with pytest.raises(SystemExit) as e:
        world.run(monkeypatch, "--check")
    assert e.value.code == 1
    assert ("audio-hal-bridge was built against a different state (alsa-lib 1.2.15-1 → 1.2.16.1-1)"
            in capsys.readouterr().err)


def test_writing_the_approval(world, monkeypatch, capsys):
    standard_packages(world)
    world.approval(['"old>1-1"  # core list'])
    world.run(monkeypatch)
    text = world.pkgbuild.read_text()
    block = text.split("conflicts_aarch64=(\n", 1)[1].split("\n)\n", 1)[0]
    assert block.splitlines() == ["\t" + l for l in GOOD]
    # The other architecture's block and everything else stays
    assert 'conflicts_x86_64=(\n\t"glibc>2.40-1"  # core list\n)\n' in text
    assert "pkgname=plinius-freigabe\n" in text
    pkgver = [l for l in text.splitlines() if l.startswith("pkgver=")]
    assert len(pkgver) == 1 and pkgver[0] != "pkgver=20260101.0000"
    assert pkgver[0][len("pkgver="):].replace(".", "").isdigit()
    out = capsys.readouterr()
    assert "4 coupled packages approved for aarch64" in out.out
    assert "skipped, not in aarch64" not in out.err
    # What was written passes the check
    assert world.run(monkeypatch, "--check") is None


def test_stale_build_writes_no_approval_without_force(world, monkeypatch, capsys):
    standard_packages(world, alsa_built="1.2.15-1")
    world.approval(['"old>1-1"  # core list'])
    before = world.pkgbuild.read_text()
    with pytest.raises(SystemExit) as e:
        world.run(monkeypatch)
    assert "No approval written" in str(e.value.code)
    assert world.pkgbuild.read_text() == before
    assert "tools/build.sh audio-hal-bridge" in capsys.readouterr().err
    world.run(monkeypatch, "--force")
    assert '"alsa-lib>1.2.16.1-1"' in world.pkgbuild.read_text()


def test_stale_build_names_the_pkgbase(world, monkeypatch, capsys):
    world.package("pipewire-audio-plinius", "1.4-1", base="pipewire-plinius",
                  files={"usr/lib/x.so": elf("libasound.so.2")},
                  built=("alsa-lib-1.2.15-1-aarch64",))
    world.approval([])
    with pytest.raises(SystemExit):
        world.run(monkeypatch)
    assert "tools/build.sh pipewire-plinius" in capsys.readouterr().err


def test_core_list_package_missing_on_the_mirror_is_skipped(world, monkeypatch, capsys):
    standard_packages(world)
    world.kern.write_text("glibc\nsystemd\nnot-in-alarm\n")
    world.approval(GOOD)
    assert world.run(monkeypatch, "--check") is None
    assert "skipped, not in aarch64: not-in-alarm" in capsys.readouterr().err


def test_unsupported_arch_stops(monkeypatch):
    monkeypatch.setenv("ARCH", "riscv64")
    with pytest.raises(SystemExit) as e:
        load_script(TOOLS / "freigabe.py", name="freigabe_riscv")
    assert "not supported" in str(e.value.code)


def test_x86_64_uses_its_own_repo_and_mirror(monkeypatch):
    monkeypatch.setenv("ARCH", "x86_64")
    fg = load_script(TOOLS / "freigabe.py", name="freigabe_x86")
    assert fg.REPO.endswith("/build/repo/local-x86_64")
    assert fg.REPOS == ("core", "extra")
    assert fg.MIRROR.format(repo="core") == "https://geo.mirror.pkgbuild.com/core/os/x86_64/core"


# --- copies packed into an archive: plinius-crypt-ramdisk -----------------------------------------

PROGRAMS = "usr/lib/plinius-crypt/ramdisk/programs.zst"
UNL0KR, PWRATE = b"unl0kr of buffybox\n", b"plinius-pwrate\n"
CORE_ONLY = ['"glibc>2.42-1"  # core list', '"systemd>259.1-1"  # core list']


def ramdisk_world(w, cryptsetup="2.8.9-1", xkb="2.49-1"):
    """The mirror with the Arch packages the prompt copies from; ALARM has a buffybox of its own,
    ours (in the local repo) comes first."""
    w.mirror_state(
        {"glibc": "2.42-1", "systemd": "259.1-1", "cryptsetup": cryptsetup,
         "xkeyboard-config": xkb, "buffybox": "3.6.0-1"},
        {"core": {"glibc-2.42-1": ["usr/lib/", "usr/lib/libc.so.6"],
                  f"cryptsetup-{cryptsetup}": ["usr/bin/cryptsetup", "usr/lib/libcryptsetup.so.12"]},
         "extra": {f"xkeyboard-config-{xkb}": ["usr/share/X11/", "usr/share/X11/xkb",
                                               "usr/share/xkeyboard-config-2/symbols/us"],
                   "buffybox-3.6.0-1": ["usr/bin/unl0kr", "etc/unl0kr.conf"]}})
    w.approval(CORE_ONLY)


def ramdisk(w, tmp_path, copies=None, built=()):
    """plinius-crypt-ramdisk 0.1-10 with the archive of make-parts' layout."""
    copies = copies if copies is not None else {
        "plinius/bin/unl0kr": "#!/bin/sh\nexec ...\n",  # wrapper, made by the build
        "plinius/libexec/unl0kr": UNL0KR,
        "plinius/libexec/plinius-pwrate": PWRATE,
        "plinius/libexec/cryptsetup": "cryptsetup\n",
        "plinius/lib/libc.so.6": "libc\n",
        "plinius/lib/libcryptsetup.so.12": "libcryptsetup\n",
        "etc/unl0kr.conf": "[general]\n",
        "etc/unl0kr.conf.d/10-plinius-drm.conf": "[general]\nbackend=drm\n",
        "usr/share/X11/xkb/symbols/us": "xkb_symbols\n",
        "usr/share/plinius-crypt/glass-background.bin": "made small by the build\n"}
    files = {PROGRAMS: write_tar(tmp_path / "programs", copies).read_bytes()}
    w.package("plinius-crypt-ramdisk", "0.1-10", files=files, built=(
        "buffybox-3.6.0-19-aarch64", "plinius-security-0.1-24-aarch64", "cryptsetup-2.8.9-1-aarch64",
        "glibc-2.42-1-aarch64", "xkeyboard-config-2.49-1-any", "python-pillow-13.0.0-1-aarch64",
        *built))


def our_parts(w, unl0kr=UNL0KR, buffybox="3.6.0-19", conf=True):
    files = {"usr/bin/unl0kr": unl0kr}
    if conf:
        files["etc/unl0kr.conf"] = "[general]\n"
    w.package("buffybox", buffybox, files=files)
    # Rebuilt for its CVE notes since, plinius-pwrate the same: no new build of the ramdisk
    w.package("plinius-security", "0.1-29", files={"usr/lib/plinius-security/plinius-pwrate": PWRATE})
    # Not installed when the ramdisk was built: its background there came from the PKGBUILD
    w.package("plinius-crypt", "0.13-24",
              files={"usr/share/plinius-crypt/glass-background.bin": "full size\n"})


def test_sources_follow_the_layout_of_make_parts(world):
    s = world.fg.sources
    assert s("plinius/libexec/plinius-pwrate") == ["usr/bin/plinius-pwrate", "usr/lib/*/plinius-pwrate"]
    assert s("plinius/lib/libc.so.6") == ["usr/lib/libc.so.6"]
    assert s("usr/share/X11/xkb/symbols/us") == [
        "usr/share/X11/xkb/symbols/us", "usr/share/X11/xkb/symbols", "usr/share/X11/xkb",
        "usr/share/X11", "usr/share", "usr"]
    assert world.fg.file_key("usr/lib/plinius-security/plinius-pwrate") == [
        "usr/lib/plinius-security/plinius-pwrate", "usr/lib/*/plinius-pwrate"]
    assert world.fg.file_key("usr/lib/a/b/c") == ["usr/lib/a/b/c"]


def test_path_owners_without_a_local_files_database(world):
    ramdisk_world(world)
    assert not (world.repo / "plinius-local.files").exists()
    owners = world.fg.path_owners({"usr/bin/cryptsetup", "usr/share/X11/xkb", "usr/share/X11"})
    # Directories ("usr/share/X11/") are no owners, a link ("usr/share/X11/xkb") is
    assert owners == {"usr/bin/cryptsetup": ("cryptsetup", "usr/bin/cryptsetup"),
                      "usr/share/X11/xkb": ("xkeyboard-config", "usr/share/X11/xkb")}


def test_ramdisk_with_current_copies_passes_and_couples_nothing(world, monkeypatch, tmp_path):
    ramdisk_world(world)
    ramdisk(world, tmp_path)
    our_parts(world)
    assert world.run(monkeypatch, "--check") is None
    world.approval([])
    world.run(monkeypatch)
    block = world.pkgbuild.read_text().split("conflicts_aarch64=(\n", 1)[1].split("\n)\n", 1)[0]
    assert block.splitlines() == ["\t" + l for l in CORE_ONLY]


def test_ramdisk_behind_the_mirror_needs_a_new_build(world, monkeypatch, tmp_path, capsys):
    ramdisk_world(world, cryptsetup="2.8.10-1", xkb="2.50-1")
    ramdisk(world, tmp_path)
    our_parts(world)
    with pytest.raises(SystemExit) as e:
        world.run(monkeypatch, "--check")
    assert e.value.code == 1
    err = capsys.readouterr().err
    # xkeyboard-config through the link usr/share/X11/xkb; no limit for either in the approval
    assert ("approval aarch64: plinius-crypt-ramdisk was built against a different state "
            "(cryptsetup 2.8.9-1 → 2.8.10-1, xkeyboard-config 2.49-1 → 2.50-1)") in err
    assert "missing" not in err and "outdated" not in err


def test_ramdisk_with_a_changed_file_of_ours(world, monkeypatch, tmp_path, capsys):
    ramdisk_world(world)
    ramdisk(world, tmp_path)
    # A new unl0kr, and etc/unl0kr.conf gone from the package
    our_parts(world, unl0kr=b"unl0kr with a fix\n", buffybox="3.6.0-20", conf=False)
    with pytest.raises(SystemExit):
        world.run(monkeypatch, "--check")
    assert ("plinius-crypt-ramdisk was built against a different state "
            "(buffybox 3.6.0-19 → 3.6.0-20: etc/unl0kr.conf, usr/bin/unl0kr)") in capsys.readouterr().err
    # Writing the approval names the build to do
    with pytest.raises(SystemExit) as e:
        world.run(monkeypatch)
    assert "No approval written" in str(e.value.code)
    assert "tools/build.sh plinius-crypt-ramdisk   # buffybox" in capsys.readouterr().err


def test_ramdisk_copy_through_a_link_of_ours_goes_by_version(world, monkeypatch, tmp_path, capsys):
    ramdisk_world(world)
    copies = {"usr/share/libinput/50-system.quirks": "[quirk]\n"}
    ramdisk(world, tmp_path, copies=copies, built=("quirks-plinius-1.0-1-any",))
    world.package("quirks-plinius", "1.0-1", files={"usr/share/libinput": "link\n"})
    assert world.run(monkeypatch, "--check") is None
    world.ours.clear()
    world.our_files.clear()
    ramdisk(world, tmp_path, copies=copies, built=("quirks-plinius-1.0-1-any",))
    world.package("quirks-plinius", "1.0-2", files={"usr/share/libinput": "link\n"})
    with pytest.raises(SystemExit):
        world.run(monkeypatch, "--check")
    assert "(quirks-plinius 1.0-1 → 1.0-2)" in capsys.readouterr().err


def test_ramdisk_without_its_archive_stops(world, monkeypatch, tmp_path):
    ramdisk_world(world)
    world.package("plinius-crypt-ramdisk", "0.1-10", files={"usr/share/doc/x": "x\n"})
    with pytest.raises(SystemExit) as e:
        world.run(monkeypatch, "--check")
    assert str(e.value.code) == f"plinius-crypt-ramdisk-0.1-10-aarch64.pkg.tar.zst holds no {PROGRAMS}"
