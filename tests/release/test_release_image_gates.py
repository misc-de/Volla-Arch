# Parts of the interface that appear only when a file or a settings schema is there: a tile, a
# key, a page. When the package that brings the file moves it, or leaves the image, the part
# disappears without an error (the microphone key of the keyboard went that way). Each gate below
# names the path our code looks for and the package meant to bring it; the test reads the file
# list (.MTREE) of that package as built in build/repo/local and checks that the image installs
# the package, directly or through plinius-apps.

import gzip
import re
import subprocess

import pytest

from conftest import PKG, REPO
from test_release_image_settings import LOCAL, image_packages, newest

# (what appears, where our code looks for it, path the package must bring, package)
GATES = [
    ("Desktop over VNC tile (phosh-plinius 0054)", "phosh-plinius/0054-*.patch",
     "usr/lib/plinius-desktop/plinius-desktop-set", "plinius-desktop"),
    ("file sharing tile (phosh-plinius 0131)", "phosh-plinius/0131-*.patch",
     "usr/lib/gnome-user-share-webdav", "gnome-user-share-plinius"),
    # 0004 joins the directory and the file names
    ("boot logo instead of the spinner (phoc-plinius 0004)", "phoc-plinius/0004-*.patch",
     "usr/share/plinius/boot-logo/mark.png", "device-volla-ansuz"),
    ("boot logo's word mark (phoc-plinius 0004)", "phoc-plinius/0004-*.patch",
     "usr/share/plinius/boot-logo/wordmark.png", "device-volla-ansuz"),
    ("speech to text switch on (GNOME Settings)", "gnome-control-center-plinius/cc-plinius-dictate.c",
     "usr/share/plinius-dictate/parakeet-tdt-0.6b-v3-int8/encoder.int8.onnx", "plinius-dictate-models"),
    ("microphone key (stevia-plinius 0002)", "stevia-plinius/0002-*.patch",
     "usr/share/glib-2.0/schemas/org.plinius.dictate.gschema.xml", "plinius-dictate"),
    ("microphone key on by default", None,
     "usr/share/glib-2.0/schemas/60_plinius-dictate-models.gschema.override", "plinius-dictate-models"),
    ("glass keyboard look as a setting (stevia-plinius 0003)", "stevia-plinius/0003-*.patch",
     "usr/share/glib-2.0/schemas/org.plinius.keyboard.gschema.xml", "stevia-plinius"),
    ("torch brightness (phosh-plinius 0029)", "phosh-plinius/0029-*.patch",
     "usr/share/glib-2.0/schemas/org.plinius.torch.gschema.xml", "plinius-torch"),
    ("SIM names in the top bar (phosh-plinius 0089)", "phosh-plinius/0089-*.patch",
     "usr/share/glib-2.0/schemas/org.plinius.sim.gschema.xml", "gnome-control-center-plinius"),
    ("MMS per SIM (gnome-control-center-plinius 0078)", "gnome-control-center-plinius/0078-*.patch",
     "usr/share/glib-2.0/schemas/org.plinius.mms.gschema.xml", "mmsd4ofono"),
    ("notch search, app grid (phosh-plinius)", "phosh-plinius/0018-*.patch",
     "usr/share/glib-2.0/schemas/org.plinius.display.gschema.xml", "phosh-plinius"),
    ("accent color", None,
     "usr/share/glib-2.0/schemas/org.plinius.appearance.gschema.xml", "phosh-plinius"),
]


def gate_id(g):
    return g[0]


def looks_for(text, path):
    """Whether code names the path: a schema by its id; a file whole, or as its directory and
    its file name apart (C joins "/dir" "/name")."""
    m = re.fullmatch(r"usr/share/glib-2\.0/schemas/(.+)\.gschema\.xml", path)
    if m:
        return f'"{m.group(1)}"' in text
    d, _, name = path.rpartition("/")
    return f'"/{path}"' in text or (d != "" and f'"/{d}"' in text and
                                    (f'"{name}"' in text or f'"/{name}"' in text))


def plinius_apps_depends():
    # comments first: they hold brackets of their own
    text = re.sub(r"#[^\n]*", "", (PKG / "plinius-apps" / "PKGBUILD").read_text())
    return re.search(r"^depends=\((.*?)\)", text, re.S | re.M).group(1).split()


def tree_version(pkg):
    """pkgver-pkgrel (with epoch) of the PKGBUILD in the tree."""
    text = (PKG / pkg / "PKGBUILD").read_text()
    v = {k: re.search(rf"^{k}=(\S+)", text, re.M) for k in ("epoch", "pkgver", "pkgrel")}
    epoch = f"{v['epoch'].group(1)}:" if v["epoch"] else ""
    return f"{epoch}{v['pkgver'].group(1)}-{v['pkgrel'].group(1)}"


def package_files(pkg):
    """The paths in a package file's .MTREE (read from its start, fast also for large ones)."""
    raw = subprocess.run(["bsdtar", "-qxOf", str(pkg), ".MTREE"], capture_output=True, check=True).stdout
    names = set()
    for line in gzip.decompress(raw).decode().splitlines():
        if line.startswith("./") and " " in line:
            names.add(line.split(" ", 1)[0][2:].replace("\\040", " "))
    return names


@pytest.mark.parametrize("gate", GATES, ids=gate_id)
def test_our_code_looks_where_the_gate_says(gate):
    what, where, path, pkg = gate
    if where is None:
        return
    files = sorted(PKG.glob(where))
    assert files, f"{where} not found"
    assert looks_for(files[0].read_text(), path), f"{files[0].name} does not look for /{path}"


@pytest.mark.parametrize("gate", GATES, ids=gate_id)
def test_the_image_installs_the_package(gate):
    what, where, path, pkg = gate
    assert pkg in set(image_packages()) | set(plinius_apps_depends()), \
        f"{what}: {pkg} is not in the image, the part never appears"


@pytest.mark.parametrize("gate", GATES, ids=gate_id)
def test_the_package_brings_the_path(gate):
    what, where, path, pkg = gate
    # The package as its PKGBUILD in the tree is: an older build may lack what the tree adds
    built = [p for p in LOCAL.glob(f"{pkg}-{tree_version(pkg)}-*.pkg.tar.*")
             if not p.name.endswith(".sig") and newest(pkg, p.parent) is not None]
    if not built:
        pytest.skip(f"{pkg} {tree_version(pkg)} not built in build/repo/local")
    built = built[0]
    assert path in package_files(built), f"{what}: {built.name} has no /{path}"


def test_package_files_reads_the_mtree(tmp_path):
    mtree = (b"#mtree\n/set type=file uid=0 gid=0 mode=644\n./.BUILDINFO time=1 size=1\n"
             b"./usr/lib/a\\040b time=1 mode=755 size=3\n./usr/share type=dir\n")
    (tmp_path / "root").mkdir()
    (tmp_path / "root/.MTREE").write_bytes(gzip.compress(mtree))
    pkg = tmp_path / "x-1-1-any.pkg.tar.zst"
    subprocess.run(["bsdtar", "-caf", str(pkg), "-C", str(tmp_path / "root"), ".MTREE"], check=True)
    assert package_files(pkg) == {".BUILDINFO", "usr/lib/a b", "usr/share"}


def test_looks_for():
    schema = "usr/share/glib-2.0/schemas/org.plinius.sim.gschema.xml"
    assert looks_for('#define SIM_SCHEMA "org.plinius.sim"', schema)
    assert not looks_for('"org.plinius.simple"', schema)
    assert looks_for('x = "/usr/lib/a/b";', "usr/lib/a/b")
    assert looks_for('dir = "/usr/lib/a"; n = "b";', "usr/lib/a/b")
    assert looks_for('#define D "/usr/lib/a"\n#define F D "/b"', "usr/lib/a/b")
    assert not looks_for('dir = "/usr/lib/a";', "usr/lib/a/b")


def test_tree_version():
    assert re.fullmatch(r"(\d+:)?[^-]+-[0-9.]+", tree_version("plinius-dictate-models"))
    assert REPO.is_dir()
