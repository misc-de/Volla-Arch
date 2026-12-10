# The move from cups-plinius (our own build of CUPS, up to 2:2.4.21-1) back to Arch's cups,
# played through with the real pacman in a root of its own (user namespace, no network): the
# installed cups-plinius is a stand-in with the old package's relations and backup files, Arch's
# cups a stand-in with the same files, and the new cups-plinius is built from pkgbuilds/cups-plinius
# itself, install script included. A phone updates with -Syu, so the test does the same.

import re
import shutil
import subprocess
import textwrap

import pytest

from conftest import PKG

pytestmark = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("pacman", "makepkg", "repo-add", "unshare", "fakeroot",
                                      "ldd")),
    reason="needs pacman, makepkg, repo-add, unshare, fakeroot and ldd")

# pacman runs an install script with /usr/bin/bash inside the root (chroot) and skips it when
# there is none: the root gets bash and the programs the script calls, with their libraries
SCRIPT_TOOLS = ("bash", "find", "cmp", "rm")

BACKUP = "backup=(etc/cups/printers.conf etc/cups/cupsd.conf)"
# Both builds of cupsd ship the same defaults: an empty printers.conf and the stock cupsd.conf
FILES = ('install -d "$pkgdir"/etc/cups "$pkgdir"/usr/bin; : > "$pkgdir"/etc/cups/printers.conf; '
         'echo stock > "$pkgdir"/etc/cups/cupsd.conf; '
         'echo stock > "$pkgdir"/etc/cups/cupsd.conf.default; echo {who} > "$pkgdir"/usr/bin/cupsd')

OLD_PLINIUS = f"""
pkgname=cups-plinius; pkgver=2.4.21; pkgrel=1; epoch=2; arch=(any)
provides=("cups=2:2.4.21"); conflicts=(cups); replaces=(cups)
{BACKUP}
package() {{ {FILES.format(who="plinius")}; }}
"""
ARCH_CUPS = f"""
pkgname=cups; pkgver=2.4.21; pkgrel=1; epoch=2; arch=(any)
{BACKUP}
package() {{ {FILES.format(who="arch")}; }}
"""
# A package that needs cups, as plinius-pdf-printer does
PDF = "pkgname=pdf; pkgver=1; pkgrel=1; arch=(any); depends=(cups)\npackage() { :; }\n"


def makepkg(src, dest):
    r = subprocess.run(["makepkg", "-fd", "--nosign", "--noconfirm"], cwd=src,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(src), "PKGDEST": str(dest),
                            "SRCDEST": str(src), "BUILDDIR": str(src / "build"),
                            "PKGEXT": ".pkg.tar.zst", "LANG": "C"},
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return next(dest.glob(f"{src.name.rsplit('-', 1)[0]}-*.pkg.tar.zst"))


def build(tmp_path, name, ver, pkgbuild):
    src = tmp_path / "src" / f"{name}-{ver}"
    src.mkdir(parents=True)
    (src / "PKGBUILD").write_text(textwrap.dedent(pkgbuild))
    dest = tmp_path / "out" / f"{name}-{ver}"
    dest.mkdir(parents=True)
    return makepkg(src, dest)


def add_shell(root):
    (root / "usr/bin").mkdir(parents=True)
    (root / "usr/lib").mkdir(parents=True)
    for link, target in (("bin", "usr/bin"), ("lib", "usr/lib"), ("lib64", "usr/lib"),
                         ("usr/lib64", "lib")):
        (root / link).symlink_to(target)
    for d in ("tmp", "dev"):  # the script's 2>/dev/null lands in a file of the root
        (root / d).mkdir()
    for tool in SCRIPT_TOOLS:
        path = shutil.which(tool)
        shutil.copy(path, root / "usr/bin" / tool)
        ldd = subprocess.run(["ldd", path], capture_output=True, text=True, check=True).stdout
        for lib in re.findall(r"(/\S+) \(0x", ldd):
            shutil.copy(lib, root / "usr/lib" / lib.rsplit("/", 1)[1])


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "root"
    (root / "var/lib/pacman").mkdir(parents=True)
    add_shell(root)
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "cache").mkdir()
    conf = tmp_path / "pacman.conf"
    conf.write_text("[options]\nArchitecture = auto\nSigLevel = Never\nDisableSandbox\n"
                    f"[sim]\nServer = file://{repo}\n")

    def pacman(*args):
        r = subprocess.run(["unshare", "-r", "pacman", "--config", str(conf), "--root", str(root),
                            "--dbpath", str(root / "var/lib/pacman"),
                            "--cachedir", str(tmp_path / "cache"), "--noconfirm", *args],
                           env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    # The phone before: the old cups-plinius and a package that needs cups
    pacman("-U", build(tmp_path, "cups-plinius", "old", OLD_PLINIUS),
           build(tmp_path, "pdf", "1", PDF))
    (root / "etc/cups/printers.conf").write_text("<Printer Laser>\n")
    # The repositories after: Arch's cups and our transitional cups-plinius
    new = tmp_path / "src" / "cups-plinius-new"
    shutil.copytree(PKG / "cups-plinius", new)
    for p in (build(tmp_path, "cups", "arch", ARCH_CUPS), makepkg(new, tmp_path / "out")):
        shutil.copy(p, repo)
    subprocess.run(["repo-add", "-q", str(repo / "sim.db.tar.gz"), *map(str, repo.glob("*.zst"))],
                   check=True, capture_output=True, timeout=60)
    return root, pacman


def test_update_hands_cups_over_and_keeps_the_printers(world):
    root, pacman = world
    pacman("-Syu")
    installed = dict(line.split() for line in pacman("-Q").splitlines())
    assert installed == {"cups": "2:2.4.21-1", "cups-plinius": "2:2.4.21-2", "pdf": "1-1"}
    # Every file now belongs to Arch's cups, the transitional package holds only its license
    assert (root / "usr/bin/cupsd").read_text() == "arch\n"
    owned = pacman("-Qlq", "cups-plinius").split()
    assert [p for p in owned if not p.endswith("/")] == [
        f"{root}/usr/share/licenses/cups-plinius/LICENSE"]
    # The printers set up stay; the empty default cups put next to them is gone again
    assert (root / "etc/cups/printers.conf").read_text() == "<Printer Laser>\n"
    assert sorted(p.name for p in (root / "etc/cups").iterdir()) == [
        "cupsd.conf", "cupsd.conf.default", "printers.conf"]


def test_new_install_takes_arch_cups(world):
    root, pacman = world
    pacman("-Sy")
    pacman("-Rdd", "cups-plinius")
    pacman("-S", "cups-plinius")
    assert set(dict(line.split() for line in pacman("-Q").splitlines())) == {
        "cups", "cups-plinius", "pdf"}
    assert (root / "usr/bin/cupsd").read_text() == "arch\n"
