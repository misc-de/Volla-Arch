# tools/build-all.sh: builds every package of a tree of its own (FORK.md), each after the packages
# of ours it needs. It runs as a copy in a small tree of PKGBUILDs; tools/build.sh is a stand-in
# that logs the package and adds it to the local repo database as repo-add would (its desc). gpg
# is a stand-in that names the signing key.
#
# Covered: the order from depends, makedepends, checkdepends and the depends of split packages
# (with version constraints); packages already built at their version are skipped and a run goes
# on after a failure; the first failure stops the run; arch=() filters; only directories git
# knows; a circle of dependencies; the checks before the first build: build chroots (x86_64 for a
# cross build), local source files, and the key in plinius-keyring against the signing key.

import shutil
import subprocess
import tarfile

import pytest

from conftest import TOOLS

FPR = "0123456789ABCDEF0123456789ABCDEF01234567"

# Adds the package(s) of pkgbuilds/$1 to plinius-local.db.tar.gz; FAIL_ON names one that fails,
# SKIP_DB one that builds but does not reach the database
BUILD = r"""
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
[ "$1" != "${FAIL_ON:-}" ] || exit 1
[ "$1" != "${SKIP_DB:-}" ] || exit 0
eval "$(cd "$root/pkgbuilds/$1" && bash -c 'source ./PKGBUILD; echo "names=\"${pkgname[*]}\" v=${epoch:+$epoch:}$pkgver-$pkgrel"')"
db=$root/build/repo/local
mkdir -p "$db/entries"
for n in $names; do
	rm -rf "$db/entries/$n-"*
	mkdir -p "$db/entries/$n-$v"
	printf '%%FILENAME%%\n%s\n\n%%NAME%%\n%s\n\n%%VERSION%%\n%s\n\n' "$n-$v-aarch64.pkg.tar.zst" "$n" "$v" \
		> "$db/entries/$n-$v/desc"
done
tar -czf "$db/plinius-local.db.tar.gz" -C "$db/entries" .
"""

GPG = f"""
case " $* " in
	*" --list-secret-keys "*) printf 'sec:u:255:22:X:1::::::scESC:\\nfpr:::::::::{FPR}:\\n' ;;
esac
"""


class Tree:
    def __init__(self, tmp_path, fake_bin):
        self.root = tmp_path / "volla"
        (self.root / "tools").mkdir(parents=True)
        shutil.copy2(TOOLS / "build-all.sh", self.root / "tools" / "build-all.sh")
        shutil.copy2(TOOLS / "lib.sh", self.root / "tools" / "lib.sh")
        (self.root / "tools" / "build.sh").write_text("#!/bin/bash\n" + BUILD)
        (self.root / "tools" / "build.sh").chmod(0o755)
        (self.root / "build" / "chroot" / "root" / "usr").mkdir(parents=True)
        self.gnupg = tmp_path / "gnupg"
        self.gnupg.mkdir()
        self.fake_bin = fake_bin
        fake_bin.stub("gpg", GPG)
        self.log = tmp_path / "built.log"

    def pkg(self, name, version="1-1", *, names=None, depends=(), makedepends=(), checkdepends=(),
            arch="any", sources=(), files=(), extra=""):
        d = self.root / "pkgbuilds" / name
        d.mkdir(parents=True)
        q = lambda xs: " ".join(f"'{x}'" for x in xs)
        ver, rel = version.split("-")
        epoch = ""
        if ":" in ver:
            epoch, ver = ver.split(":")
        (d / "PKGBUILD").write_text(
            f"pkgname=({' '.join(names or [name])})\n{'epoch=' + epoch if epoch else ''}\n"
            f"pkgver={ver}\npkgrel={rel}\narch=({arch})\n"
            f"depends=({q(depends)})\nmakedepends=({q(makedepends)})\n"
            f"checkdepends=({q(checkdepends)})\nsource=({q(sources)})\n" + extra)
        for f in files:
            (d / f).write_text("x")
        return d

    def keyring(self, fpr=FPR):
        d = self.pkg("plinius-keyring", files=["plinius.gpg"])
        (d / "plinius-trusted").write_text(f"{fpr}:4:\n")

    def run(self, *args, **env):
        return subprocess.run(["bash", str(self.root / "tools" / "build-all.sh"), *args],
                              capture_output=True, text=True,
                              env=self.fake_bin.env(SIGN_GNUPG=self.gnupg, **env))

    def built_list(self):
        db = self.root / "build" / "repo" / "local" / "plinius-local.db.tar.gz"
        if not db.exists():
            return {}
        out = {}
        with tarfile.open(db) as t:
            for m in t.getmembers():
                if m.name.endswith("/desc"):
                    lines = t.extractfile(m).read().decode().split("\n")
                    out[lines[lines.index("%NAME%") + 1]] = lines[lines.index("%VERSION%") + 1]
        return out


@pytest.fixture
def tree(tmp_path, fake_bin):
    return Tree(tmp_path, fake_bin)


def order(r):
    return [line.split()[0] for line in r.stdout.splitlines()]


def built_order(r):
    return [line.split()[2] for line in r.stderr.splitlines() if line.startswith("==> [")]


def test_the_order_puts_every_dependency_first(tree):
    tree.pkg("app", depends=["libfoo>=2", "glib2"], makedepends=["tool"])
    tree.pkg("libfoo", "2-1", checkdepends=["testkit"])
    tree.pkg("tool")
    tree.pkg("testkit")
    # a split package: only one part needs base-ext
    tree.pkg("split", names=["split-a", "split-b"],
             extra="package_split-a() { depends=(glib2 'base-ext'); :; }\n"
                   "package_split-b() { optdepends=('x: y'); :; }\n")
    tree.pkg("base-ext")
    tree.pkg("user", depends=["split-b"])
    r = tree.run("--list")
    assert r.returncode == 0, r.stderr
    o = order(r)
    assert sorted(o) == ["app", "base-ext", "libfoo", "split", "testkit", "tool", "user"]
    for before, after in [("libfoo", "app"), ("tool", "app"), ("testkit", "libfoo"),
                          ("base-ext", "split"), ("split", "user")]:
        assert o.index(before) < o.index(after)
    assert "1-1" in r.stdout and "built" not in r.stdout


def test_a_run_builds_everything_in_order_and_the_next_skips_it(tree):
    tree.pkg("app", depends=["lib"])
    tree.pkg("lib", "1:2.0-3")
    r = tree.run()
    assert r.returncode == 0, r.stderr
    assert built_order(r) == ["lib", "app"]
    assert tree.built_list() == {"lib": "1:2.0-3", "app": "1-1"}
    assert "2 built, 0 already there, all 2" in r.stderr
    r = tree.run()
    assert r.returncode == 0 and built_order(r) == []
    assert "0 built, 2 already there" in r.stderr
    assert all(line.endswith(" built") for line in tree.run("--list").stdout.splitlines())


def test_a_new_pkgrel_is_built_again(tree):
    tree.pkg("app")
    assert tree.run().returncode == 0
    p = tree.root / "pkgbuilds" / "app" / "PKGBUILD"
    p.write_text(p.read_text().replace("pkgrel=1", "pkgrel=2"))
    r = tree.run()
    assert built_order(r) == ["app"] and tree.built_list() == {"app": "1-2"}


def test_the_first_failure_stops_the_run_and_the_next_run_goes_on(tree):
    tree.pkg("a")
    tree.pkg("b", depends=["a"])
    tree.pkg("c", depends=["b"])
    r = tree.run(FAIL_ON="b")
    assert r.returncode != 0 and "b failed to build" in r.stderr
    assert tree.built_list() == {"a": "1-1"}
    r = tree.run()
    assert r.returncode == 0 and built_order(r) == ["b", "c"]


def test_a_build_that_leaves_nothing_in_the_repo_stops_the_run(tree):
    tree.pkg("a")
    r = tree.run(SKIP_DB="a")
    assert r.returncode != 0 and "a 1-1 is not in" in r.stderr


def test_only_packages_for_the_architecture(tree):
    tree.pkg("phone", arch="aarch64")
    tree.pkg("both", arch="aarch64 x86_64")
    tree.pkg("pc", arch="x86_64")
    assert sorted(order(tree.run("--list"))) == ["both", "phone"]
    tree.root.joinpath("build", "chroot-x86_64", "root", "usr").mkdir(parents=True)
    assert sorted(order(tree.run("--list", ARCH="x86_64"))) == ["both", "pc"]


def test_only_what_git_knows(tree):
    tree.pkg("kept")
    tree.pkg("scratch")
    git = ["git", "-C", str(tree.root), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "pkgbuilds/kept/PKGBUILD"], check=True)
    assert order(tree.run("--list")) == ["kept"]


def test_a_circle_stops_the_run(tree):
    tree.pkg("a", depends=["b"])
    tree.pkg("b", depends=["a"])
    r = tree.run("--list")
    assert r.returncode != 0 and "circle" in r.stderr


def test_a_pkgbuild_that_does_not_load_stops_the_run(tree):
    tree.pkg("broken", extra="exit 3\n")
    r = tree.run("--list")
    assert r.returncode != 0 and "pkgbuilds/broken/PKGBUILD does not load" in r.stderr


def test_the_build_chroot_comes_first(tree):
    tree.pkg("a")
    shutil.rmtree(tree.root / "build" / "chroot")
    r = tree.run()
    assert r.returncode != 0 and "tools/chroot-init.sh" in r.stderr and not tree.built_list()


def test_a_cross_build_needs_the_x86_64_chroot(tree):
    tree.pkg("plain")
    tree.pkg("kernel", arch="aarch64", extra="# plinius-build: cross\n")
    r = tree.run()
    assert r.returncode != 0 and "ARCH=x86_64 tools/chroot-init.sh" in r.stderr
    assert not tree.built_list()
    tree.root.joinpath("build", "chroot-x86_64", "root", "usr").mkdir(parents=True)
    assert tree.run().returncode == 0


def test_missing_local_sources_are_named_before_any_build(tree):
    tree.pkg("ok", sources=["here.c", "https://example.org/x.tar.gz",
                            "y.tar.gz::https://example.org/y"], files=["here.c"])
    tree.pkg("face", sources=["model.tflite", "renamed::other.bin"])
    r = tree.run()
    assert r.returncode != 0 and not tree.built_list()
    assert "pkgbuilds/face/model.tflite" in r.stderr and "pkgbuilds/face/other.bin" in r.stderr
    assert "pkgbuilds/ok" not in r.stderr and "tools/face-models.sh" in r.stderr


def test_the_keyring_must_carry_the_own_signing_key(tree):
    tree.keyring(fpr="FEDCBA9876543210FEDCBA9876543210FEDCBA98")
    r = tree.run()
    assert r.returncode != 0 and "carries another key than yours" in r.stderr
    assert "tools/keygen.sh" in r.stderr and not tree.built_list()


def test_the_keyring_with_the_own_key_is_built(tree):
    tree.keyring(fpr=FPR.lower())
    r = tree.run()
    assert r.returncode == 0, r.stderr
    assert tree.built_list() == {"plinius-keyring": "1-1"}


def test_without_a_signing_key_keygen_comes_first(tree):
    tree.keyring()
    shutil.rmtree(tree.gnupg)
    r = tree.run()
    assert r.returncode != 0 and "no signing key" in r.stderr and "tools/keygen.sh" in r.stderr


def test_list_needs_no_chroot_and_no_key(tree):
    tree.keyring(fpr="FEDCBA9876543210FEDCBA9876543210FEDCBA98")
    shutil.rmtree(tree.root / "build" / "chroot")
    r = tree.run("--list")
    assert r.returncode == 0 and order(r) == ["plinius-keyring"]


def test_unknown_arguments_are_refused(tree):
    tree.pkg("a")
    r = tree.run("--all")
    assert r.returncode != 0 and "usage" in r.stderr
