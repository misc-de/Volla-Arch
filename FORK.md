# A project of your own from this repository

This guide takes you from a clone of this repository to a project you run yourself: your own
signing key, your own package server, every package built from this tree on your own machine,
images for your phones. Nothing prebuilt is taken from plinius.cais.de, and your phones trust
only your key. If you only want an image for your own phone with the published packages,
[AGENTS.md](AGENTS.md#make-an-image-for-your-own-phone) is the shorter way.

The phone is the Volla Phone Plinius (`ansuz`) with an unlocked bootloader. Images are written to
it with Plinius Boot, a separate PC app with a repository of its own.

## What you need

- An x86_64 Linux host. Nothing runs as root: builds use user namespaces and qemu-user. Your user
  needs a range in `/etc/subuid` and `/etc/subgid`.
- Host packages: `qemu-user-static-binfmt` (the qemu-aarch64 binfmt entry needs the `F` flag),
  `android-tools`, `e2fsprogs`, `erofs-utils`, `pacman` (for `repo-add` and `makepkg`),
  `pacman-contrib` (`updpkgsums`), `gnupg`, `curl`, `libarchive`, `rsync`, `git`, `python`,
  `python-pytest`, `python-gobject`, `python-cairo`, `gcc`, and `uv` for the face models. Tests
  that need a C library the host lacks are skipped.
- About 50 GB in `build/`: package sources and caches about 8 GB, the built packages about 3 GB,
  the two build chroots about 3 GB, the UT files and an image about 30 GB, plus room for the
  largest build (the kernel).
- Time: building all of the roughly 130 packages takes about a day on a desktop machine.
  Most of them build under qemu-user. A second host, given to `tools/remote-build.sh`, shares
  the work; an aarch64 one compiles natively, about six times as fast as qemu-user (it needs
  `uidmap`, `bsdtar`, a range in `/etc/subuid` and, with a kernel older than 5.11,
  `fuse-overlayfs`).
- A web server with HTTPS that you can reach over SSH with rsync, for your package repository.

## 1. Clone and make the server yours

```
git clone https://github.com/misc-de/Volla-Arch.git my-plinius
cd my-plinius
```

Three packages fetch signed data from plinius.cais.de on the phone: the web app catalog
(`plinius-webapps`), the security assessments (`plinius-security`) and the DOS game presets
(`plinius-dos-installer`). They check the signature against the repository key, which will be
yours. With your key, data signed by plinius.cais.de is refused and these three features stay
empty. Point them at your server:

```
grep -rl plinius.cais.de pkgbuilds tools tests
```

In each package you change, bump `pkgrel` and run `updpkgsums` in its directory. The tests that
name the address need the same change. The tools `tools/publish-webapps.sh`,
`tools/publish-assessments.sh`, `tools/publish-dos-presets.sh` and
`tools/publish-kernel-cves.sh` put that data, signed with your key, on your server.

The `# Maintainer:` lines of the PKGBUILDs and the strings shown on the phone can stay as they
are. Change them when your project gets a name of its own.

## 2. Build chroots and the UT files

```
tools/chroot-init.sh                # aarch64 build chroot from the ALARM tarball → build/chroot
ARCH=x86_64 tools/chroot-init.sh    # x86_64 chroot: plinius-kernel is cross built there
tools/ut-fetch.sh                   # UT build 04112026 from Volla's server → build/ut/04112026 (5 GB)
```

The UT build provides the Android vendor side (Halium) and the boot images.
`tools/ut-build.sha256` pins every one of its files, and `ut-fetch.sh` stops on any file that
differs.

## 3. Your signing key

```
tools/keygen.sh
```

This creates the key in `~/.local/share/plinius/gnupg` (`SIGN_GNUPG` sets another place) and
writes `pkgbuilds/plinius-keyring` with your key. gpg asks for a passphrase, which
`tools/publish.sh` asks for again when it signs. `--no-passphrase` is meant for a dedicated
build machine only. Commit `pkgbuilds/plinius-keyring`.

Back up the key directory. Store the revocation certificate in `openpgp-revocs.d/` separately.
Phones trust only the key in `plinius-keyring`. If you lose the key, no phone accepts another
update from you until a new keyring reaches it by other means (a new image, or by hand).

## 4. Face models

```
tools/face-models.sh
```

This converts the face models of `plinius-face`, reproducibly and pinned by the PKGBUILD's
checksums. They are too large for git.

## 5. Build every package

```
tools/build-all.sh --list    # the build order, and what is built already
tools/build-all.sh
```

`build-all.sh` builds every package directory git knows into `build/repo/local`. Each package
comes after the packages of ours it needs. Before the first build it checks the build chroots,
the local source files of every PKGBUILD, and that `plinius-keyring` carries your signing key.
It stops at the first failure. Run it again after a fix, and it goes on where it stopped: packages
already built at their PKGBUILD's version are skipped. To build one package on its own, use
`tools/build.sh NAME`.

## 6. Approve the ALARM versions

The phone takes every package that is not ours from Arch Linux ARM (ALARM). `plinius-freigabe`
holds back ALARM updates that could break our packages until you have approved them:

```
tools/candidate.sh       # does everything install together and link against the mirrors? (green = 0)
tools/freigabe.py        # writes the approval into pkgbuilds/plinius-freigabe/PKGBUILD
tools/build-all.sh       # builds the new plinius-freigabe
```

If the mirrors moved on while you were building, `freigabe.py` names the packages that were built
against an older state. Bump their `pkgrel`, run `tools/build-all.sh`, then run `freigabe.py`
again.

## 7. Tests

```
tools/run-tests.sh       # all host tests, about 10 minutes
```

`tools/publish.sh` accepts a package only from a directory that is unchanged since the last full
green run (`tools/test-gate.py`). So after the last change: build, run all tests, then publish.

## 8. Your package repository

```
tools/publish.sh --stable --no-android                  # sign everything → build/repo/plinius
REPO_TARGET=you@your.host:/srv/http/repo tools/upload-repo.sh
```

`--no-android` is needed while your channels have no Android image: `waydroid-plinius` sets
Android up only from the image of the phone's channel, so `publish.sh` and `release.sh` stop
without one. With your own LineageOS build for Waydroid (`system.img`, `vendor.img`),
`tools/publish-android.sh IMAGES` puts it into beta and `tools/release.sh` takes it to stable;
from then on publish without `--no-android`.

The server serves that directory as `https://your.host/repo/`:

- stable is at `https://your.host/repo/aarch64`
- beta is at `https://your.host/repo/beta/aarch64`

A phone switches to beta with the "Beta Updates" switch in its settings for software updates.
Check what the server hands out with the same checks a phone makes (signature, stamp, every
package):

```
REPO_URL=https://your.host/repo REPO_FETCH_DEST=build/check tools/repo-fetch.sh
```

Every published state carries a signed stamp (`plinius.stamp`). Phones warn once the stamp of
their channel is older than 30 days. When you publish nothing for a while, run
`tools/stamp.sh` and then `tools/upload-repo.sh`.

## 9. The image

```
image/mkimage.sh -a build/ut/04112026/android/android-rootfs.img -P -k ~/.ssh/id_ed25519.pub \
    -r https://your.host/repo/aarch64 -o build/my-plinius.img
image/test-image.sh build/my-plinius.img    # boots it in QEMU and checks what came up
```

- `-r` makes the phone take its updates from your server and trust your key.
- `-P` asks for the PIN of the user `plinius`.
- `-k` lets your SSH key log in as root.
- An image to pass on to others is built without `-k` and `-P`, and with `-V` (see
  [TECHNICAL.md](TECHNICAL.md#image-and-plinius-boot-for-download)).

Write the image to the phone with Plinius Boot.

## 10. From then on

- **A change to a package:** bump `pkgrel`, then `tools/build.sh NAME` and
  `tools/run-tests.sh`. `tools/publish.sh` puts it into beta, which you test on a phone.
  `tools/release.sh` then takes beta over to stable, and `tools/upload-repo.sh` sends it to the
  server.
- **Upstream releases and ALARM updates:** `tools/status.py` shows what is waiting: new upstream
  releases, ALARM moving past an approval. Approve ALARM updates as in step 6. Follow the
  current ALARM version of every package we patch, and never pin an old one.
- **Conventions:** [AGENTS.md](AGENTS.md) lists the conventions of the repository.
  [TECHNICAL.md](TECHNICAL.md) describes the architecture and the licenses of every package.
