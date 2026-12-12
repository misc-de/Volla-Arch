# Volla Plinius – Arch Linux ARM + Phosh via Halium

Goal: run a native **Arch Linux ARM** with **Phosh** as the user interface on the
**Volla Phone Plinius** (codename `ansuz`). The hardware is reached through **Halium 14**
(Android vendor drivers in an LXC container, accessed via libhybris/libgbinder).

## Key facts

| | |
|---|---|
| Device | Volla Phone Plinius / Plinius Plus (`ansuz`, `ansuz-plus`) |
| SoC | MediaTek MT6878 (Dimensity 7300), GPU Mali-G615, NPU MediaTek APU |
| Halium | 14 (Android 15 vendor according to the UT device page) |
| Kernel | own `plinius-kernel` 6.1.194: UT's Halium kernel (`android14-6.1-halium`, 6.1.145) merged with Google's ACK `android14-6.1` and linux-6.1.y, with the interface of the prebuilt MediaTek modules kept (2560 symbol CRCs checked at each build); boot header v4, separate `init_boot` partition |
| Kernel support | Google ACK `android14-6.1` until **2029-07-01**, kernel.org 6.1 LTS until Dec 2027 (planned) |
| Reference port | Ubuntu Touch 24.04, official reference port, largely usable day to day |
| Build host | Arch x86_64 with `qemu-user-static-binfmt` (aarch64 chroot without Docker); aarch64 natively on a phone with a Dimensity 900 |

## Basic decisions

1. **Arch instead of Droidian, always the latest versions.** The base system and the desktop come
   unchanged and current from ALARM. Own packages only where the phone requires them: the
   hardware layer (libhybris, Android container, modem via binder, audio and camera bridges to
   PipeWire, GBM on gralloc for wlroots 0.20 …) and patched builds of a few apps (phoc, Phosh,
   GNOME Settings, Snapshot, Stevia). Those follow the version in ALARM and rebase on each new
   upstream release.
2. **Own rootfs and own kernel.** Firmware and the vendor modules come unchanged from the
   Ubuntu Touch port; `vendor_boot` loses `systempart=` from its command line. The Halium ramdisk is
   UT's with our LUKS step added (`plinius-crypt`). The kernel is our own (`plinius-kernel`): UT's
   Halium kernel on the current 6.1 stable release, delivered as a normal package update that
   becomes the default at once and keeps the previous kernel as a fallback in the boot menu. What
   the kernel lacks (backlight device, userspace LEDs) comes as out-of-tree modules (`plinius-kmod`).
3. **SD card by default, internal storage as an option.** The installer Plinius Boot, a separate
   project, puts Arch on a microSD card next to the existing system, which the boot menu then
   offers. Optionally Arch replaces Volla OS on the internal storage: the system lives in
   `rootfs.img` (40 GiB) on an ext4 `userdata`, and `boot`, `vendor_boot` and `init_boot` of the
   active slot come from the image. In both cases the bootloader, the partition table, `super` and
   `vbmeta` stay as they are.
4. **Ubuntu Touch is the reference.** Whatever runs there is studied (services, configs,
   packages) and carried over to Arch. Going back to Volla OS takes the backups made with Plinius
   Boot or Volla's public OS package. Restoring to internal storage is untested.

## State

Arch runs from the internal storage of one Plinius Plus, in place of Volla OS, as its owner's daily
phone. An image for download installs with Plinius Boot on a microSD card or the internal storage;
at the first start the phone asks for its PIN, language, keyboard and time zone. **It is an early
project and not yet a finished system for everyone:** the data partition with the system on it is
encrypted (LUKS2, password at boot), but the bootloader stays unlocked, so nothing verifies what
starts, and an emergency call has never gone over a real network.

### Works

- **Display and graphics:** Phosh and apps on the GPU with OpenGL ES 3.2 and EGL 1.5, Vulkan 1.3 for apps and games, desktop OpenGL 2.1 for programs that need it (`gl4es <program>`), WebGL in Firefox, display at 60/90/120 Hz, night light, brightness, always-on display
- **Calls and messages:** outgoing and incoming calls over VoLTE through the earpiece, the speaker,
  a Bluetooth headset or a car kit (a headset hears the phone's ringtone and who is calling), with echo cancellation; SMS;
  cell broadcast warnings
- **Mobile network:** mobile data, from the first start: a new SIM gets the access point oFono
  provisioned for it (by network and the SIM's provider name), with roaming off; mobile data that
  stays connected without internet after a cell change reconnects by itself
- **Connections:** Wi-Fi; hotspot, also sharing mobile data; NFC tags and cards; USB file sharing
  and network; printing; casting to TVs and speakers
- **Audio:** speaker, headphones (also on USB-C) and microphone; the media keys of car kits and
  headsets; Bluetooth headphones with their codec (SBC, AAC, aptX,
  aptX HD, LDAC, Opus, LC3) chosen on their device page, an equalizer per device on the phone and, for
  Soundcore headphones, their own settings (noise canceling, equalizer, LDAC, buttons) on the same page; Bluetooth earbuds dialled back when the display comes on
- **Camera:** all four cameras in Snapshot with noise reduction: 64 MP main camera, 8 MP, 2 MP macro and 32 MP front camera; flash and flashlight
- **Unlocking:** fingerprint under the display; PIN or pattern; biometrics only after the first PIN;
  the PIN keypad's digits in a new random order each time
- **Password Store:** the keyring of the apps' passwords opens with the first PIN on the lock
  screen and follows a new PIN, or asks for a password of its own; chosen at the first start,
  changed in Settings; no keyring prompt above the lock screen
- **Security and privacy:** encryption of the data partition with a password at boot; a DNS filter
  against ads, trackers and malware with rules per app, also for clients of the hotspot and of USB; no forwarding between the phone's networks
  unless switched on in Settings (hotspot, USB network and Android have rules of their own); SSH
  over the USB network with a key, more networks and login with the PIN switched on in Settings;
  SSH host and login keys only Ed25519 and ML-DSA-44, neither RSA nor ECDSA, key exchange only
  post-quantum (ML-KEM, NTRU Prime); every user gets an Ed25519 key of their own; TLS of the
  GNOME programs (GnuTLS) and of OpenSSL offers X25519 with ML-KEM-768 first
- **Location and sensors:** GPS outdoors; rotation, light, proximity, compass, wake on pick up;
  a step counter (the Steps app: the steps of each day against a daily goal, counted by the sensor
  hub also while the phone sleeps, stored on the phone only); vibration
- **Battery:** charging limit; wireless charging with Qi
- **System and updates:** apps and updates from our own signed repository; a self-test after each
  boot with a way back from the last update; kernel updates as a package with the previous kernel
  as a fallback; restarting the UI from the power menu; compressed memory (zram) and a swap file
  as a reserve when memory runs short
- **Everyday use:** search from the notch across apps; offline speech to text in the on-screen
  keyboard; offline speech output in the system language with Piper's voices or, as an optional
  download of all voices of the language at once, Phonon's natural ones; online accounts with
  Nextcloud contacts, calendars and files; web apps from Settings; a desktop with the phone as its computer, on a PC
  over VNC (USB or Wi-Fi) or streamed to a TV, where running apps switch seamlessly between the
  phone and the desktop view
- **Voice assistant:** in German, English, French and Spanish on the assistant button (the press set for it in Settings > Assistant Button,
  a short press at first), off by default and not in the image: speech in
  (plinius-dictate; with a language set, what Parakeet took for another language is recognized
  again in that one by NeMo Canary; Parakeet prefers the words the assistant expects: command words
  in German, English, French and Spanish and the names of contacts, stations, podcasts, artists and apps), a local language model (llama.cpp; Gemma 4 E2B by default,
  Gemma 4 E4B, Qwen3.5 2B or 4B to choose, downloaded from Hugging Face in GNOME Settings, not packaged), spoken answers (plinius-speech); time, timers, quick settings, contacts (also by a name
  heard differently, by sound; a name heard only roughly alike is asked about, and what is confirmed
  is learned), calls (asked which number when there are several), mail (sent from
  the online account, a copy in its Sent folder), SMS (through Chatty) and calendar entries (new,
  moved, deleted) after a spoken yes; an emergency call after a yes, also when locked; an incoming
  call answered, declined or silenced by voice; new mail and SMS read aloud, new SMS also as they
  come with a headset; apps opened by name, routes and places in the maps, a photo with the camera,
  mobile data, screen time and battery use per app; alarms set, listed, snoozed and stopped (GNOME
  Clocks, ringing from suspend too); the weather from Open-Meteo once switched on as an online
  source; a word or sentence translated by the local model and spoken with that language's voice;
  files and photos found in the own folders and opened;
  in Emilia music by name or genre, stations (one not saved from the station directory), the newest or
  an earlier podcast episode, a song from YouTube, what is new in the subscriptions and voice memos,
  ended with the assistant button; thanks or a goodbye end the conversation;
  which data it may use (contacts, calls, messages, email, calendar, notifications, music, files) is
  switched per area in Settings > Assistant, an area switched off is neither read nor used;
  with a Bluetooth headset it listens through the headset's microphone, a long press on the headset
  starts it, the conversation stays in hands-free, and music started in it plays on when the headset
  goes back to music (on the headset, not for a moment on the loudspeaker); when the headset hears no word
  after the phone's button (an earbud left in its case), the phone's microphone listens once more and the
  answer comes from the loudspeaker; a request that heard nothing ends with two short pulses and a falling tone

### Partly working

| Function | What works | What is missing |
|---|---|---|
| Standby, display off | 82 to 91 % of the time asleep, about 2 % battery per hour | what the sleeping phone draws is not broken down |
| eSIM | profiles on the chip in Settings | moving an eSIM contract to the phone with guidance not tested as a whole |
| Face unlock | unlocking on the phone's own NPU, entirely local | no liveness check, a photo may unlock |
| App security | Access Control in Settings limits what each app may reach | not finished, not every way to a device or service is covered yet |
| Camera | photos with noise reduction | motion and daylight still to be judged |
| Android apps | Waydroid with a test image (Android 16, WayDroid-ATV's LineageOS 23.2): apps full screen in their own windows, drawn on the GPU (Mali, OpenGL ES 3.2, through the vendor's graphics HALs); sensors, GPS, vibration, battery and NFC of the phone through the HAL bridges; NFC passes between Linux and Android; sound through PipeWire; Android sleeps while the phone is locked and takes the phone's time zone, Phosh's keyboard layout, clock format, style and language, a display size like the phone's apps on its first start, no Trust of LineageOS (it judged the container, not the phone; no "Discover Trust" notice), Android's internal storage as ~/Android of the user (Android's owners kept, access for the user by ACL, Android's app data hidden), and a status bar without what Phosh's top bar shows; Android's image comes with the system updates (published next to the packages, its description named in the signed stamp of the channel, each file and image checked before Waydroid gets it; Android's own update page only shows which Android runs); a page of its own in Settings (Apps > Android, only with waydroid-plinius) sets Android up from the update channel, shows whether it runs (with Stop), its versions, updates and storage, and resets or removes it (an administrator's PIN, ~/Android only on request); Android's root stays in its container (AppArmor profile, a device filter without the phone's storage, no debugfs or configfs, no kernel settings, into the container only answers, out of it only DNS and DHCP to the phone, no adb) | no app store, an image of our own, the cameras in Android 16 (they came through the vendor's camera HAL with the Android 13 image), Bluetooth devices in Android apps, 32-bit apps with graphics, the vendor's whole binder still reaches Android |

### Built, test on the device pending

- calls and SMS while the phone sleeps
- VPN connections
- pogo pin accessories
- emergency calls
- Advanced Mobile Location (AML): the position of an emergency call by SMS, nothing is sent until
  a country's destination is known (Germany's is not public)
- the kernel log in the journal without the vendor drivers' status lines: a sixth of the lines remain
  (plinius-kmsg; all of them stay in dmesg)
- mobile data per SIM card and billing period, per app and service (Android apps and the hotspot each
  as a whole), with a data warning and a data limit that pauses mobile data until the next period or
  "Turn On Again" (plinius-datausage, Settings > Mobile Network > Data Usage)
- background downloads on a metered connection (mobile data): the update check once a week, the
  vulnerability lists and the GPS orbit predictions once a day, Widevine only on another network
  unless it was just switched on

### Open

- Wi-Fi calling
- assisted GPS

## Compared to other systems

How this project relates to the other systems a Plinius owner might consider. The other columns
describe those projects as far as we know them in November 2026, not from tests on this phone;
corrections are welcome.

| | This project | Ubuntu Touch | Droidian | Nura (formerly postmarketOS) | Volla OS |
|---|---|---|---|---|---|
| Base | Arch Linux ARM, rolling | Ubuntu 24.04 | Debian | Alpine | Android (AOSP) |
| Hardware access | Halium 14: vendor drivers via libhybris/libgbinder | Halium | Halium | mainline kernel | native Android |
| On the Plinius | daily phone of its owner, one device | official port, stable channel 24.04-1.x | no port (other Volla phones have one) | no port; mainline for the MT6878 is at an early stage (no GPU, Wi-Fi, modem, audio) | factory system |
| User interface | Phosh (GTK4/libadwaita apps) | Lomiri | Phosh | Phosh, Plasma Mobile, Sxmo, … | Volla Launcher (Springboard) |
| Software updates | ALARM unchanged plus own packages, follows each upstream release | image-based OTA | apt | apk | OTA |
| System | writable, pacman, self-test after boot, way back from the last update | read-only image | writable | writable | read-only image |
| Apps | Arch packages, own signed repository, Flatpak | OpenStore (Click), Libertine for desktop apps | Debian packages, Flatpak | Alpine packages, Flatpak | Android apps |
| Encryption | LUKS2 for the data partition with the system, password at boot; bootloader unlocked | user data with fscrypt since 24.04-1.0, enabled per device | optional, LUKS | optional, LUKS (pmbootstrap, not in prebuilt images) | yes |
| Ready for other users | **no** (see State) | yes | not on the Plinius | not on the Plinius | yes |

**What this project adds:** current upstream software on a current MediaTek phone that mainline
Linux does not reach yet; GPU, all four cameras, fingerprint, face unlock on the phone's own NPU, VoLTE and cell broadcast
through the vendor drivers; settings pages of its own (software and updates, device security, USB,
hardware, DNS filter, web apps); offline speech to text in the keyboard; an always-on display; a
desktop on a PC or a TV; a kernel on the current 6.1 stable release instead of the vendor's; and figures
that are measured rather than claimed (standby, start times, currents).

**Where the others are ahead:** Ubuntu Touch and Volla OS are finished systems for everyone, with
backups, a verified boot chain and many users. This project is one person's phone, carries a large
set of its own patches that have not been submitted upstream yet, and depends on the Ubuntu Touch
port for the kernel's base, the Halium ramdisk and firmware.

## Architecture

### Boot flow

On an internal installation, kernel (`plinius-kernel`) and Halium ramdisk (UT's, with the
`plinius-crypt` step added) lie in the active slot of the internal storage, the whole ramdisk as one
zstd archive in `vendor_boot`, filled up with zeros to 20 MB (some 16.4 MB of it are the ramdisk;
the bootloader gives a trial start from the memory card only as much room as these partitions hold),
and only an empty one in `init_boot`. The ramdisk asks for the password, opens `userdata` (LUKS2) as
`plinius-data` and, without `systempart=` on the command line, finds the system in `rootfs.img`
there; it mounts it, the data partition and the Android image, then hands over to systemd. Before
the password it compares the boot chain with the copy of plinius-bootcheck's reference in the LUKS2
header and warns full screen, with the prompt in red, if something changed. It never shows an
all-clear, since a swapped ramdisk could show one too; the system compares that copy with its
encrypted reference after the start. With an
SD card in the phone, the bootloader shows its boot menu first; it also carries the previous kernel
as a fallback, trial starts of a new ramdisk and a rescue system. An installation on the SD card
starts from this menu: kernel and ramdisk come from the card. The system lies as `rootfs.img` on the card's data partition,
as on the internal storage, so that the encryption covers it too; the entry names only that partition
(`datapart=`), and plinius-bootcheck judges the entry. Installations from older images keep their
system on a plain partition of its own (`systempart=`).

![Boot flow from the bootloader to Phosh](assets/boot-flow.svg)

### Layers

Each row shows which layers a function passes through, from the app to the hardware. There are
three ways down: telephony, Bluetooth, GPS, NFC, fingerprint and sensors talk to a HAL in the
Android container over binder (libgbinder). Display, audio, camera and face unlock load vendor
libraries into their own process via libhybris: phoc renders with the Mali driver into gralloc
buffers and shows them through KMS (Android's composer stays off), the NPU is reached through
the vendor's NNAPI support library. Wi-Fi, vibration, flashlight, brightness and battery need no
Android in the path and use kernel devices directly. Wi-Fi and the modem still depend on the
container at startup: its NVRAM services hand MAC address, IMEI and calibration data to the
drivers.

![Layers from the app down to the hardware](assets/layers.svg)

## Repository

| Directory | Content |
|---|---|
| [`pkgbuilds/`](pkgbuilds) | one PKGBUILD per package, with its patches and own sources |
| [`image/`](image) | the Arch image for the internal storage or the SD card (`mkimage.sh`), QEMU preview and tests |
| [`tools/`](tools) | build chroot, package builds, boot files, signing, publishing and approval of the repository, probes |
| [`assets/`](assets) | the diagrams of this page |

## Building

Everything runs on an x86_64 Linux host without root, through user namespaces and qemu-user.
The host needs `qemu-user-static-binfmt`, `android-tools`, `e2fsprogs`, `erofs-utils`, `pacman`
(for `repo-add`), `gnupg`, `curl` and an entry for your user in `/etc/subuid`. A second build
host for `tools/remote-build.sh` may also be aarch64: there the chroot runs natively, without
qemu, about six times as fast at compiling; a kernel older than 5.11, such as a phone's vendor
kernel, allows no overlay in a user namespace and needs `fuse-overlayfs`. That host receives the
working tree and of the local repo only the packages its database names. AI coding agents find a
short guide to the repository in [AGENTS.md](AGENTS.md).
[FORK.md](FORK.md) describes how to make a project of your own from this repository: your own
signing key and package server, every package built yourself (`tools/build-all.sh`).

### Your own image

```
tools/chroot-init.sh       # aarch64 build chroot from Arch Linux ARM (build/chroot)
tools/ut-fetch.sh          # vendor images and boot images of the matching UT build → build/ut/04112026
CHANNEL=beta tools/repo-fetch.sh   # our signed packages from the published repository → build/repo/local
image/mkimage.sh -a build/ut/04112026/android/android-rootfs.img -P -k ~/.ssh/id_ed25519.pub \
    -r https://plinius.cais.de/repo/beta/aarch64 -o build/my-plinius.img
```

The tree on `main` matches the beta channel: new packages and dependencies reach beta with their
commit and stable only with the next release. `mkimage.sh` takes its package list from the tree
and stops before setting anything up when a package of ours is missing from `build/repo/local`,
naming it; fetch beta then, or build it with `tools/build.sh`. `-r` names the same channel.

`-P` asks for the PIN of the user `plinius` (4 to 12 digits, as the greeter takes it), `-k` puts
your SSH key in for root, and `-r` keeps the phone receiving updates from the repository. The PIN
goes into the image only as a yescrypt hash, as every password set on the phone, and never on a
command line; the image is readable only by its builder. Plinius Boot writes the image to a microSD
card or to the internal storage. The image carries what a start needs: Android images, kernel,
ramdisk and the boot images. A new system starts with the kernel of `plinius-kernel`, not UT's
6.1.145: `mkimage.sh` puts its `boot.img` into UT's boot partition content with the AVB data
moved behind it (`plinius-kernel-avb`) and its `Image.gz` into the boot entry. The older
`plinius-kernel` pinned in `image/fallback-kernel.sha256` (6.1.192) is kept in the image as the
fallback; at the first start `plinius-kernel-install` gives it its boot image and boot menu
entry. `tools/ut-build.sha256` pins every file of the UT build; `ut-fetch.sh`,
`tools/boot-files.sh` and `mkimage.sh` refuse a file that differs, a download or one already
there. `tools/boot-files.sh` also checks kernel and ramdisks against `tools/boot-files.sha256`,
because `plinius-kmod` is built for exactly that kernel. `tools/repo-fetch.sh` takes a channel only
with its signed, current stamp naming exactly the database it hands out, and each package only
with the SHA-256, name and version of its entry in that database. An image with your key and PIN
is meant for your own phone, not for passing on.

### Image and Plinius Boot for download

An image for download is built without `-k` and `-P`, but with `-r` and `-V`: the phone asks for
its PIN at the first start, then how the Password Store opens (with that PIN or a password of its
own), then for its language, keyboard and time zone, and `vendor.img` and
`vendor_dlkm.img` stay out. Plinius Boot copies
them from Volla OS on the phone (the active slot in `super`) and notes, without stopping, if they
differ from the pins in `/usr/share/plinius-boot/vendor.sha256`. `tools/image-check.sh` reads the
image with `debugfs` and refuses anything of the builder (SSH keys, host keys, machine-id, pacman
keyring, package cache, shell history, a password), the two vendor images, and anything missing
(`[plinius]` signed over https, `plinius-keyring`, the pinned Android and boot files, the kernel
of `plinius-kernel` in `zImage` and in `boot.img` with valid AVB data, the kept fallback kernel,
the pins of the vendor images and room for them, the first-start PIN, every path a service's
sandbox needs that neither systemd nor tmpfiles.d makes, from `tools/unit-paths.py`). Then
`image/test-image.sh` boots the image itself in QEMU (snapshot, the image stays unchanged) with ALARM's generic kernel and its
modules, up to `graphical.target`: every unit that fails or keeps restarting and is not named in
`image/test-image.expected` as one that needs the phone (Android container, GPU, charger,
sensors), a unit that must run and does not, broken package dependencies (`pacman -Dk`) or a
dead system bus stop the download. Plinius Boot finds the image through `images/latest.json` on
the web server.

```
tools/downloads.sh image build/plinius-arch-<date>.img   # check, boot test, pack, latest.json → build/downloads/images
image/test-image.sh build/plinius-arch-<date>.img        # the boot test alone (about 6 to 10 minutes) → build/image-test/
tools/downloads.sh app org.plinius.Boot-x86_64.flatpak plinius-boot.tar.gz   # Plinius Boot → build/downloads/downloads
DOWNLOAD_TARGET=user@host:/path tools/downloads.sh upload [images|app] # never an older image over a newer one
```

### Building packages

```
tools/build.sh libhybris      # build a package from pkgbuilds/ → build/repo/local
tools/devtree.sh <pkg> setup  # persistent build tree for quick incremental tests on the device
REMOTE=user@host tools/remote-build.sh <pkg>   # build on a second host, packages come back
tools/candidate.sh            # check all packages against the current mirrors before an approval
tools/freigabe.py             # approve the tested state of the repo
tools/publish.sh              # sign the local repo into the channel beta → build/repo/plinius/beta;
                              # only packages whose sources passed a full green tools/run-tests.sh;
                              # waydroid-plinius only where the channel has an Android image
tools/release.sh              # after testing: the signed beta state 1:1 to stable, nothing re-signed
tools/publish-android.sh IMAGES  # the Android image for Waydroid (system.img, vendor.img) to beta, named in its stamp
REPO_TARGET=user@host:/path tools/upload-repo.sh   # beta, then stable: packages, database, old packages last
tools/kernel-trial.sh build/ut/<build>   # try a new UT kernel through a second boot entry
tools/kernel-kmi.py -C build/kernel-trial types --genksyms <old> <new> --symtypes <obj> --needs pkgbuilds/plinius-kernel/vendor-needs.txt
                              # after a linux-6.1.y merge: what the vendor modules' interface sees changed
tools/kernel-checkbuild.sh [--package] <rev>   # check build of a kernel commit, pkgrel 0 (older than every real build), never into the repo
tools/run-tests.sh            # the test suite; a full green run is the test gate of publish.sh
tools/phone-check.py          # everyday functions of the phone live over SSH (reads and scans only)
tools/lpm-night.sh start|status|fetch|stop   # passive night log of the SoC's low-power states and what blocks them
tools/bus-audit.sh start|status|fetch|stop   # passive log for days: which programs call oFono and ModemManager,
                              # which Wayland clients bind phoc's privileged globals; survives updates and restarts
```

A merge of a new linux-6.1.y release into `plinius-kernel` is measured with `tools/kernel-kmi.py`
before it is built: `conflicts` classifies the conflict regions, `types` lists the definitions
that change among the types the prebuilt modules reach (with `--genksyms` as genksyms sees them
after the KMI repair: none may be left), `inlines` the macros and inline functions of the headers
(compiled into the modules, so no CRC shows them), `dupes` fixes a merge applies a second time,
`vendor-const` finds an inlined constant in the modules' code and `layout` compares the member
offsets of two builds. `tools/kernel-checkbuild.sh` then builds the commit with the PKGBUILD's own
`prepare()` and `build()`, which checks every imported CRC.

## Third-party projects and licenses

Own code in this repository (own files in `pkgbuilds/`, `tools/`, `image/` and the diagrams)
is licensed under the **MIT License**, see [LICENSE](LICENSE). Exceptions are code that has to
be GPL for the kernel: the modules of `plinius-kmod` and the BPF programs of `plinius-netlog`
(GPL-2.0-only). Patches in `pkgbuilds/` are under the license of the project they patch.
Packages that combine our code with third-party code carry both licenses, e.g.
`plinius-progress` (BuffyBox, GPL-3.0-or-later) and `gnome-control-center-plinius` (GNOME
Settings, GPL-2.0-or-later). The licenses of each package are recorded in its `PKGBUILD`
(`license=`).

### Upstream projects built from source

| Package | Upstream project | License | Our changes |
|---|---|---|---|
| `android-headers` | [Halium/android-headers](https://github.com/Halium/android-headers) | Apache-2.0 | none |
| `libhybris` | [libhybris/libhybris](https://github.com/libhybris/libhybris) | Apache-2.0, BSD-2-Clause | patches: rename libcamera to libcamera-hybris, GBM platform and dma-buf import, linux-dmabuf buffers for Wayland clients, swap with damage through the window system, the driver's shader cache on disk, windows of the surfaces that eglTerminate ends released, no window configs in formats that cannot go out as dma-bufs (FP16, 10 bit); own TLS padding for executables with TLS of their own (Firefox) |
| `hybris-gbm` | libgbm-hybris by D0gg0Man and Bardia Moshiri (FuriLabs) | BSD-2-Clause | reworked for linear gralloc buffers on real KMS, see `hybris_gbm.c` |
| `gl4es` | [ptitSeb/gl4es](https://github.com/ptitSeb/gl4es) | MIT | patches: builds with GCC 14, the EGL wrapper asks a GLES driver for a GLES config, a deleted program no longer stays the current one; a starter `gl4es <program>` |
| `vkmark-plinius` | [vkmark/vkmark](https://github.com/vkmark/vkmark) | LGPL-2.1-only | patches: fills the screen at a fractional output scale and in portrait, shows the scene and the score on screen |
| `lxc-android-halium` | [UBports lxc-android-config](https://gitlab.com/ubports/development/core/hybris-support/lxc-android-config) | GPL-3.0-or-later | the subset the Plinius uses under UT |
| `phoc-plinius` | [Phosh/phoc](https://gitlab.gnome.org/World/Phosh/phoc) | GPL-3.0-or-later | patches: GPU sync, keyboard only after a tap and unfolded by a tap into the field, 90/120 Hz, boot logo in the accent color, night light without CRTC gamma, custom accent color, animated background effect, outputs kept over a session pause, doze for an always-on display (also across a change of mode), virtual output on request and windows that follow the screen they were picked on, window scale that starts over when arranged anew, the camera opened from the lock screen shown above it (`plinius_lock_camera_manager_v1`, for Phosh only), a crash fix (built with embedded wlroots, see below) |
| `phosh-plinius` | [Phosh/phosh](https://gitlab.gnome.org/World/Phosh/phosh), PKGBUILD based on Arch's | GPL-3.0-or-later | patches: restart and Restart UI in the power menu, top bar from the panel data, notch search across apps, settings, contacts and events (GNOME search providers), camera light that follows a turned screen, unlock pattern, PIN keypad in a new random order each time, a camera button on the lock screen that opens the camera without unlocking (only with the camera always allowed, otherwise after the PIN), NFC, cast, USB and desktop-over-VNC quick settings, hotspot on `ap0`, accent color, dimming fade, brightness without visible steps, brightness slider in auto mode, flashlight tile follows the button, lock state to logind at startup, Bluetooth headset as one device per direction, each sound device listed once (no FM tuner, equalizer or stand-in microphone), modem with a SIM first, always-on display (half as bright in the dark), emergency button in the middle of the lock screen and a full-screen emergency menu on the lock screen's background, the lock screen's content at startup only once the top bar shows its status icons, unlocking on a second screen, folders sorted by name, "Remove from Folder" and "Dissolve Folder" in the folder menus, gradual automatic brightness, a swipe up closes the panel even while an open quick setting's page scrolls; libical 4 patch from Arch |
| `phosh-tour-plinius` | [Phosh/phosh-tour](https://gitlab.gnome.org/World/Phosh/phosh-tour), PKGBUILD based on Arch's | GPL-3.0-or-later | patch and own pictures: pages for what `phosh-plinius` adds (long press on a tile, pattern, fingerprint and face, emergency button, force quit, app order, notch search, volume per sound, camera light, always-on display), the power menu page as our list; Spanish translation of the whole tour |
| `stevia-plinius` | [Phosh/stevia](https://gitlab.gnome.org/World/Phosh/stevia) | GPL-3.0-or-later | patches: glass look of the password prompt at startup, glass or original look as a setting, microphone key for speech to text, word completion from frequency lists in every text field, symbol rows at full width, keys keep their height with a virtual output, starts along with Phosh |
| `gnome-control-center-plinius` | [GNOME/gnome-control-center](https://gitlab.gnome.org/GNOME/gnome-control-center), PKGBUILD based on Arch's | GPL-2.0-or-later | patches and own panels: phone display and notch, users with pattern, fingerprint and face unlock, encryption, Device Security, charging, eSIM, hotspot, NFC, VPN editors and dialogs as pages, accent color, Hardware page, beaconDB contribution, speech to text, Streaming, USB and Desktop over VNC panels, Memory and Swap, networks and password login allowed for SSH, scrambled PIN keypad, Password Store, forwarding between networks, always-on display, look of the on-screen keyboard, no automatic focus into text fields, panels that open without waiting, battery use per app, DNS Filter, Web Apps, Access Control, each sound device listed once |
| `snapshot-plinius` | [GNOME/snapshot](https://gitlab.gnome.org/GNOME/snapshot) | GPL-3.0-or-later | patches: the thumbnail opens the default app for pictures and videos, flash button, keep the camera used last, real photos with noise reduction, exposure and scene settings through camera-hal-bridge, tap to focus, top bar below the front camera, a locked mode over the lock screen that shows only the pictures taken then and opens no other app, smaller videos in H.265 with the hardware encoder (a switch, off by default) |
| `gnome-clocks-plinius` | [GNOME/gnome-clocks](https://gitlab.gnome.org/GNOME/gnome-clocks), PKGBUILD based on Arch's | GPL-2.0-or-later, MIT (plinius-alarm-wake) | patches: alarms ring with the window hidden (started in the background while an alarm is set), alarms another program sets are taken over, a ringing alarm turns the screen on; plinius-alarm-wake tells plinius-suspend when to wake the phone for an alarm |
| `gnome-user-share-plinius` | [GNOME/gnome-user-share](https://gitlab.gnome.org/GNOME/gnome-user-share), PKGBUILD based on Arch's | GPL-2.0-or-later | patch: the WebDAV server of File Sharing (Settings > Remote Access, its quick setting) takes requests only from local addresses (private IPv4, IPv6 link-local and unique local), never from the internet |
| `xdg-desktop-portal-plinius` | [flatpak/xdg-desktop-portal](https://github.com/flatpak/xdg-desktop-portal), PKGBUILD based on Arch's | LGPL-2.1-or-later | Arch's patch, own patch: an app started by D-Bus activation (Fractal) is known by its app id, so its permissions are its own |
| `xdg-desktop-portal-wlr-plinius` | [emersion/xdg-desktop-portal-wlr](https://github.com/emersion/xdg-desktop-portal-wlr) | MIT | patches: screencasts with shm buffers without a render node; own chooser: a window to pick the screen, Cancel, ends itself after a minute |
| `wpa_supplicant-plinius` | [hostap](https://w1.fi/wpa_supplicant/), PKGBUILD based on Arch's | BSD-3-Clause | Arch's patches, own patches: no PSK-SHA256 for a hotspot without PMF, the same scan failure only once in the log |
| `buffybox` | [postmarketOS/buffybox](https://gitlab.postmarketos.org/postmarketOS/buffybox) | GPL-3.0-or-later | patches: glass theme with wider keys, Cyrillic font, placeholder, texts of the shutdown dialog; the keys of `stevia-plinius` in the password prompt (layouts us, de, es, fr, it, nl, pl, pt, ru generated from Stevia's by `stevia2lv.py`, popups of accented letters, shift for one letter and caps lock, cursor on the space bar, Stevia's icons) |
| `plinius-progress` | own program on top of [postmarketOS/buffybox](https://gitlab.postmarketos.org/postmarketOS/buffybox) | GPL-3.0-or-later | the patches of `buffybox` for its look |
| `mobile-config-firefox` | [postmarketOS/mobile-config-firefox](https://gitlab.postmarketos.org/postmarketOS/mobile-config-firefox) | MPL-2.0 | own defaults, signed uBlock Origin and swipe gestures included, preloaded after login for a fast first start |
| `biomd` | [FuriLabs/biomd](https://github.com/FuriLabs/biomd) | GPL-2.0-only | patches from LuneOS (see below) and our own: AIDL wire format, sensor under the display, session handling, no fingerprint before the first PIN, real enrollment progress |
| `bluebinder` | [mer-hybris/bluebinder](https://github.com/mer-hybris/bluebinder) | GPL-2.0-or-later | patches: poll the device state, HAL before the vhci device, drop a stray Command Status |
| `libgbinder-tools` | [mer-hybris/libgbinder](https://github.com/mer-hybris/libgbinder) | BSD-3-Clause | only the command line tools |
| `libgbinder-radio` | [mer-hybris/libgbinder-radio](https://github.com/mer-hybris/libgbinder-radio) | BSD-3-Clause | none |
| `libncicore` | [mer-hybris/libncicore](https://github.com/mer-hybris/libncicore) | BSD-3-Clause | patch: poll passively for tags |
| `libnciplugin` | [mer-hybris/libnciplugin](https://github.com/mer-hybris/libnciplugin) | BSD-3-Clause | none |
| `nfcd-binder-plugin` | [mer-hybris/nfcd-binder-plugin](https://github.com/mer-hybris/nfcd-binder-plugin) | BSD-3-Clause | none |
| `ofono-binder-plugin` | [mer-hybris/ofono-binder-plugin](https://github.com/mer-hybris/ofono-binder-plugin) | GPL-2.0-only | patches: SIM status and APDU requests, only registration failures with the display off, IMS data profile with IWLAN allowed, emergency numbers through emergencyDial, the IRadio version of a call stays when the MediaTek extension also reports it |
| `ofono-sailfish` | [sailfishos/ofono](https://github.com/sailfishos/ofono) | GPL-2.0-only | patches: logical channels to the eUICC (eSIM), public warnings never taken for the cell's name |
| `libdbusaccess` | [sailfishos/libdbusaccess](https://github.com/sailfishos/libdbusaccess) | BSD-3-Clause | none |
| `libmce-glib` | [sailfishos/libmce-glib](https://github.com/sailfishos/libmce-glib) | BSD-3-Clause | none |
| `libnfcdef` | [sailfishos/libnfcdef](https://github.com/sailfishos/libnfcdef) | BSD-3-Clause | none |
| `mce-dev` | [sailfishos/mce-dev](https://github.com/sailfishos/mce-dev) | LGPL-2.1-or-later | none |
| `nfcd` | [sailfishos/nfcd](https://github.com/sailfishos/nfcd) | BSD-3-Clause | own sysusers/tmpfiles |
| `ofono-binder-plugin-ext-mtk` | [UBports hybris-support/ofono-binder-plugin-ext-mtk](https://gitlab.com/ubports/development/core/hybris-support/ofono-binder-plugin-ext-mtk) | GPL-2.0-only AND BSD-3-Clause | patches: voice domains per SIM (GSM, LTE, 5G, Wi-Fi), emergency calls through emergencyDial on the IMS slot and when the modem wants to redial |
| `ofono2mm` | [droidian/oFono2MM](https://github.com/droidian/oFono2MM) | BSD-3-Clause | patches: modems that appear later, SIM locks, online once a SIM is inserted, a data SIM if oFono has none, call waiting through oFono, ModemManager's CellBroadcast interface, radio on for an emergency call; own udev rule and sysusers |
| `gnome-calls-plinius` | [GNOME/calls](https://gitlab.gnome.org/GNOME/calls) | GPL-3.0-or-later | patch: an emergency call ends other calls first, tries again and reports failure |
| `chatty-plinius` | [World/Chatty](https://gitlab.gnome.org/World/Chatty) | GPL-3.0-or-later | patches: upstream's vCard fix for evolution-data-server 3.60, follows address books that appear later |
| `gnome-keyring-plinius` | [GNOME/gnome-keyring](https://gitlab.gnome.org/GNOME/gnome-keyring), PKGBUILD based on Arch's | GPL-2.0-or-later, LGPL-2.1-or-later | patches: unlock prompts wait until the lock screen was unlocked (`plinius-login-keyring`), keyring files keyed with scrypt (128 MiB per attempt) instead of SHA-256 rounds; Cinnamon autostart patch from Arch |
| `gnome-online-accounts-plinius` | [GNOME/gnome-online-accounts](https://gitlab.gnome.org/GNOME/gnome-online-accounts) | LGPL-2.0-or-later | patch: Refresh button; own helper so that apps get an account's data after a start |
| `libhandy-plinius` | [GNOME/libhandy](https://gitlab.gnome.org/GNOME/libhandy) | LGPL-2.1-or-later | patch: a slow swipe no longer makes the page jump |
| `geoclue-plinius` | [geoclue/geoclue](https://gitlab.freedesktop.org/geoclue/geoclue), PKGBUILD based on Arch's | LGPL-2.1-or-later (library), GPL-2.0-or-later (service) | Arch's patch, own patch: apps using its simple API (GNOME Maps) get every location after the first |
| `gnome-bluetooth-plinius` | [GNOME/gnome-bluetooth](https://gitlab.gnome.org/GNOME/gnome-bluetooth) (in place of Arch's `gnome-bluetooth-3.0`), PKGBUILD based on Arch's | LGPL-2.1-or-later | patch: headphone settings on the device page (codec, battery, the phone's equalizer, the headphones' own settings from `plinius-headset`), categories as pages of their own |
| `openscq30-cli` | [Oppzippy/OpenSCQ30](https://github.com/Oppzippy/OpenSCQ30), only the command line program | GPL-3.0-or-later | none; its translations of the settings' names installed for `plinius-headset` |
| `pipewire-audio-plinius` | [PipeWire](https://gitlab.freedesktop.org/pipewire/pipewire) (in place of Arch's `pipewire-audio`), PKGBUILD based on Arch's | MIT | patches: calls numbered from 1 for car kits, AT commands answered when their call goes away, in-band ringing for headsets and headphones, voice recognition (a headset's long press) for the voice assistant |
| `pipewire-pulse-plinius` | [PipeWire](https://gitlab.freedesktop.org/pipewire/pipewire) (in place of Arch's `pipewire-pulse`), PKGBUILD based on Arch's | MIT | patch: the source list holds only microphones (no monitors of the sinks, not the FM tuner); named, they are still there |
| `wayvnc-plinius` | [any1/wayvnc](https://github.com/any1/wayvnc) | ISC | patch: a resize keeps the output where it is; own PAM service |
| `lpac` | [estkme-group/lpac](https://github.com/estkme-group/lpac) | AGPL-3.0-only, LGPL-2.1-only | patch: APDU backend for oFono |
| `umtp-responder` | [viveris/uMTP-Responder](https://github.com/viveris/uMTP-Responder) | GPL-3.0-or-later | none (master after 1.8.1, for its path traversal fixes) |
| `bluez-obex-plinius` | [BlueZ](http://www.bluez.org/) (obexd only), PKGBUILD based on Arch's | GPL-2.0-only | patches: the phone book from evolution-data-server (for cars over PBAP), names for contacts that only have a display name, contacts of all address books |
| `gnome-usage-plinius` | [GNOME/gnome-usage](https://gitlab.gnome.org/GNOME/gnome-usage), PKGBUILD based on Arch's | GPL-3.0-or-later | patch: system services are not matched to apps |
| `onnxruntime-plinius` | [microsoft/onnxruntime](https://github.com/microsoft/onnxruntime) | MIT and others, see below | none (own build for aarch64) |
| `sherpa-onnx` | [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) | Apache-2.0 | none (speech recognition and VAD only, against `onnxruntime-plinius`) |
| `llama.cpp` | [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) | MIT | none (CPU only, for the Plinius' cores; without the web UI) |
| `ptts` | [gradium-ai/xn-ptts](https://github.com/gradium-ai/xn-ptts) | MIT OR Apache-2.0 | none (its C interface, for Phonon voices) |
| `plinius-tflite` | [tensorflow/tensorflow](https://github.com/tensorflow/tensorflow) (TensorFlow Lite) | Apache-2.0 and others, see below | patch: NNAPI delegate outside of Android; own C interface |
| `plinius-kernel` | UT's Halium kernel [`android14-6.1-halium`](https://gitlab.com/ubports/porting/community-ports/android12/generic/kernel-android-common), merged with Google's [ACK `android14-6.1`](https://android.googlesource.com/kernel/common/) and [linux-6.1.y](https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git); source in [misc-de/plinius-kernel](https://github.com/misc-de/plinius-kernel) | GPL-2.0-only | the interface of the prebuilt MediaTek modules kept (KMI, every imported CRC checked at build), stable fixes ported where 6.1.y lacks them, a fix for a NULL folio in the ext4 buddy cache of 6.1.y, no f2fs; a pacman hook writes each new kernel as the default and keeps the previous one as a fallback entry in the boot menu |
| `plinius-kmod` | `uleds` from the [UBports kernel](https://gitlab.com/ubports/porting/community-ports/android12/generic/kernel-android-common) | GPL-2.0-only | none; next to our own modules `plinius-backlight`, `plinius-novt` and `plinius-btsuspend` |
| `furios-gps-contribute` | [misc-de/furios_gps](https://github.com/misc-de/furios_gps), only the beaconDB contribution tool | MIT | patches: wait past geoclue's cached location for a fresh fix, time for a cold start |
| `furios-audio-bt-reconnect` | [misc-de/furios_audio](https://github.com/misc-de/furios_audio), only the Bluetooth reconnect watcher | MIT | patch: also dials when the display comes on, when music starts and after a reboot; headphones only, no car kits |
| `waydroid-plinius` | [waydroid/waydroid](https://github.com/waydroid/waydroid), PKGBUILD based on Arch's | GPL-3.0-or-later | patches: on Halium the devices keep the vendor's permissions and the host's nfcd keeps running, an option to keep the image's EGL libraries, Android's /metadata and internal storage (~/Android) of the user's own; own set-up of the container (VINTF entries of the HAL bridges, display size, devices), Android's screen following the phone's lock, the container frozen two seconds after Android sleeps (so that its last frame is done), and the helpers of Settings' Android page (set up, reset, remove, storage) |
| `schwupp` | [misc-de/Schwupp](https://github.com/misc-de/Schwupp) (own project) | MIT | none |
| `muga` | [misc-de/Muga](https://github.com/misc-de/Muga) (own project) | MIT | none |
| `emilia` | [misc-de/emilia](https://github.com/misc-de/emilia) (own project) | GPL-3.0-or-later | none |
| `warnings-de` | [misc-de/Warnings](https://github.com/misc-de/Warnings) (own project) | MIT | none; offered under Recommended, not preinstalled |
| `weather-radar-de` | [misc-de/WeatherRadar](https://github.com/misc-de/WeatherRadar) (own project) | MIT | none; offered under Recommended, not preinstalled |
| `salutations` | [ajdunevent/Salutations](https://github.com/ajdunevent/Salutations) | GPL-3.0-or-later, its bindings of evolution-data-server LGPL-2.1-or-later | patch: the window's own TLS starts at tp+64, off the bionic slots the GL driver writes; native instead of its Flatpak, the default for mailto links and saved messages |

### Embedded in the builds above

| Component | Used in | License |
|---|---|---|
| [wlroots](https://gitlab.freedesktop.org/wlroots/wlroots) 0.20.2 | `phoc-plinius` (statically embedded, as upstream phoc does) | MIT |
| [gvdb](https://gitlab.gnome.org/GNOME/gvdb) | `phoc-plinius` | LGPL-2.1-or-later |
| [libcall-ui](https://gitlab.gnome.org/World/Phosh/libcall-ui) | `phosh-plinius`, `gnome-calls-plinius` | LGPL-2.1-or-later |
| [libgnome-volume-control](https://gitlab.gnome.org/GNOME/libgnome-volume-control) | `phosh-plinius`, `gnome-control-center-plinius` | GPL-2.0-or-later |
| [libgxdp](https://gitlab.gnome.org/GNOME/libgxdp) | `gnome-control-center-plinius` | LGPL-2.1-or-later |
| [LVGL](https://github.com/lvgl/lvgl) | `buffybox`, `plinius-progress` | MIT |
| `fart_enums.h` from [FuriLabs/face-analysis-recognition-toolkit](https://github.com/FuriLabs/face-analysis-recognition-toolkit) | `biomd` (header only, libfart is not linked) | GPL-2.0-only |
| abseil, flatbuffers, gemmlowp, ruy, ml_dtypes, KleidiAI; XNNPACK; cpuinfo, pthreadpool; FP16, FXdiv, farmhash; Eigen; OouraFFT | `plinius-tflite` (statically linked) | Apache-2.0; BSD-3-Clause; BSD-2-Clause; MIT; MPL-2.0; own permissive license |
| ONNX Runtime's dependencies: onnx, protobuf (lite), abseil, re2, flatbuffers, Eigen, cpuinfo, pthreadpool, nlohmann-json, GSL, SafeInt, date, Boost.Mp11 and others (`cmake/deps.txt`) | `onnxruntime-plinius` (statically linked) | MIT; Apache-2.0; BSD-3-Clause; BSD-2-Clause; MPL-2.0; BSL-1.0 |
| kaldi-native-fbank, kaldi-decoder, OpenFst, simple-sentencepiece; nlohmann-json | `sherpa-onnx` (statically linked) | Apache-2.0; MIT |
| ggml, nlohmann-json, cpp-httplib, rotate-bits; xxhash; sha1, sha256, subprocess.h; miniaudio, stb | `llama.cpp` (vendored) | MIT; BSD-2-Clause; public domain; MIT or public domain |
| pyatv, pywebostv, miniaudio, tinytag; srptools | `schwupp` (vendored Python packages) | MIT; BSD-3-Clause |

### Third-party patches, models and artwork

| What | Origin | License | Used in |
|---|---|---|---|
| biomd patches `0001`–`0004` (build options, free-form finger names, AIDL backend) | Herman van Hazendonk, [LuneOS meta-webos-ports](https://github.com/webOS-ports/meta-webos-ports) | GPL-2.0-only (as biomd) | `biomd` |
| wpa_supplicant patches `0001`–`0008` and `wpa_supplicant_config` | Arch Linux package `wpa_supplicant` 2:2.12-2 | BSD-3-Clause (as wpa_supplicant) | `wpa_supplicant-plinius` |
| xdg-desktop-portal patch `allow-no-graphical-session-target.patch` | Arch Linux package `xdg-desktop-portal` 1.22.1-2 (by Alessandro Astone) | LGPL-2.1-or-later (as xdg-desktop-portal) | `xdg-desktop-portal-plinius` |
| geoclue patch `0001` (locked user account) | Arch Linux package `geoclue` 2.8.2-2 | GPL-2.0-or-later (as geoclue) | `geoclue-plinius` |
| Face detection YuNet, face recognition SFace (converted from ONNX to TFLite by `tools/face-models.sh`) | [OpenCV Zoo](https://github.com/opencv/opencv_zoo) | YuNet MIT, SFace Apache-2.0 | `plinius-face` |
| Speech recognition NeMo Parakeet TDT 0.6B v3 (int8) and Silero VAD v5, as converted to ONNX by sherpa-onnx | [NVIDIA NeMo](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3), [Silero VAD](https://github.com/snakers4/silero-vad) | Parakeet CC-BY-4.0, Silero VAD MIT | `plinius-dictate-models` |
| Speech recognition in a set language: NeMo Canary 180M Flash (int8), as converted to ONNX by sherpa-onnx | [NVIDIA NeMo](https://huggingface.co/nvidia/canary-180m-flash) | CC-BY-4.0 | `plinius-dictate-canary` |
| Language models of the voice assistant, not packaged: GNOME Settings downloads the one chosen into the user's folder (fixed revision, checked against its SHA-256): Gemma 4 E2B and E4B (QAT Q4_0, by Google), Qwen3.5 2B and 4B (GGUF by Unsloth) | [Google](https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf), [Unsloth](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF) | Apache-2.0 | none |
| Phonon 40m models and voices, not packaged: GNOME Settings downloads all voices of a language with the model into the user's folder after saying they are for personal use only | [Gradium](https://huggingface.co/gradium), from public mirrors of its models | weights CC-BY-NC-4.0, voices Apache-2.0 | none |
| Word lists by frequency (OpenSubtitles 2018) for the keyboard's word completion, cased and filtered with Arch's hunspell dictionaries by `make-words.py` | [FrequencyWords](https://github.com/hermitdave/FrequencyWords), Hermit Dave | CC-BY-SA-4.0 | `plinius-words` |
| Face Mesh (face landmarker v2) | [Google MediaPipe](https://github.com/google-ai-edge/mediapipe) | Apache-2.0 | `plinius-face` |
| Fonts and icons of the password prompt's keys: Adwaita Sans, ♠ ♣ ♦ from Noto Sans Symbols 2, Stevia's key icons, Adwaita's `edit-clear-symbolic` | [adwaita-fonts](https://gitlab.gnome.org/GNOME/adwaita-fonts), [Noto](https://github.com/notofonts/symbols), [Phosh/stevia](https://gitlab.gnome.org/World/Phosh/stevia), [adwaita-icon-theme](https://gitlab.gnome.org/GNOME/adwaita-icon-theme) | OFL-1.1; OFL-1.1; GPL-3.0-or-later; LGPL-3.0-or-later or CC-BY-SA-3.0 | `buffybox` |
| Background of the password prompt (`glass-background.bin`) | derived from the "blobs" wallpaper of [gnome-backgrounds](https://gitlab.gnome.org/GNOME/gnome-backgrounds) (cropped, blurred, darkened) | CC-BY-SA-3.0 | `plinius-crypt` |
| App icon | [GNOME Software](https://gitlab.gnome.org/GNOME/gnome-software) 51.1, renamed | GPL-2.0-or-later | `plinius-software` |

### Used unchanged, not part of this repository

| What | Origin | License |
|---|---|---|
| Base system and desktop (wlroots0.20, PipeWire, libgbinder, lxc, ModemManager, Firefox, GNOME apps, …) | [Arch Linux ARM](https://archlinuxarm.org) packages | per package |
| UT's kernel 6.1.145 (`android14-6.1-halium`), the base of `plinius-kernel`, and in the rescue system | [UBports kernel-android-common](https://gitlab.com/ubports/porting/community-ports/android12/generic/kernel-android-common) | GPL-2.0-only |
| Halium ramdisk, overlays | [UT reference port volla-ansuz](https://gitlab.com/ubports/porting/reference-device-ports/halium-14/volla-phone-plinius/volla-ansuz) | per file in that repository |
| Android vendor image and firmware (`vendor`, `vendor_dlkm`) | from a UT build of the port, not part of this repository and not redistributed: the image for download leaves them out, Plinius Boot copies them from Volla OS on the phone | proprietary (Volla/MediaTek) |
