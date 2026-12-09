# Shared paths and helper functions for the build scripts (sourced, not executed).
# Everything runs without root: user namespace (unshare --map-auto) + qemu-binfmt.
# ARCH selects the target (aarch64 default, x86_64 for the KVM preview); MIRRORS and
# SIGN_GNUPG can be overridden from the environment.

VOLLA_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PKGBUILDS=$VOLLA_DIR/pkgbuilds
BUILD=$VOLLA_DIR/build
DOWNLOADS=$BUILD/downloads
# Sources (git clones, tarballs) of all PKGBUILDs, architecture independent (makepkg SRCDEST)
SRCCACHE=$BUILD/cache/sources
# Signing key of the [plinius] repo (tools/keygen.sh), deliberately outside build/:
# build/ can be deleted, the key cannot be replaced (devices trust only this key)
SIGN_GNUPG=${SIGN_GNUPG:-$HOME/.local/share/plinius/gnupg}
# Published repo [plinius], one subdirectory per architecture (tools/publish.sh)
PUBREPO=$BUILD/repo/plinius
# What every download from these scripts says it is (curl -A; pacman in the chroots through
# HTTP_USER_AGENT, see in_chroot)
USER_AGENT="Plinius Arch Linux"

# Channels of [plinius] (docs/PAKETIERUNG.md, hosting): beta gets every published state,
# stable only what tools/release.sh takes over from beta after testing. Both carry the repo
# name [plinius], so a device switches by its Server line alone. Stable stays at the top level,
# where the devices installed before the channels point.
# Prints the directory of channel $1 below the repo root $2 (local $PUBREPO or the server path)
channel_dir() {
	case $1 in
		stable) echo "$2/$ARCH" ;;
		beta) echo "$2/beta/$ARCH" ;;
		*) die "unknown channel: $1" ;;
	esac
}

# Prints "name version" for every package in the database $1, sorted by name
db_versions() {
	bsdtar -xOf "$1" '*/desc' | awk '
		/^%NAME%$/ { getline; name = $0 }
		/^%VERSION%$/ { getline; print name, $0 }' | LC_ALL=C sort -k1,1
}

# repo_send_filter DIR: rsync filter rules for sending the local repo DIR to a build host: its
# databases and what plinius-local.db.tar.gz names (the newest build of each package, with its
# signature). The older builds repo-add left next to them no build needs; they stay here.
repo_send_filter() {
	local db=$1/plinius-local.db.tar.gz
	echo "+ /plinius-local.*"
	if [[ -f $db ]]; then
		bsdtar -xOf "$db" '*/desc' | awk '/^%FILENAME%$/ { getline; print "+ /" $0; print "+ /" $0 ".sig" }'
	fi
	echo "- *"
}

# android_image_missing DB DIR: true when the database DB holds waydroid-plinius, which sets
# Android up from the channel's image only, but the channel DIR has no Android image
# (android.json, tools/publish-android.sh): phones of that channel could not set Android up
android_image_missing() {
	[[ ! -f $2/android.json ]] && db_versions "$1" | grep -q '^waydroid-plinius '
}

# Prints the number of parallel compile jobs. A machine with a battery is a notebook: from 20:00
# to 06:00 it builds with 80 % of its threads to keep the fans down. A build host always uses all.
build_jobs() {
	local threads hour bat
	threads=$(nproc)
	hour=$(date +%H)
	hour=$((10#$hour))
	for bat in /sys/class/power_supply/BAT*; do
		if [[ -e $bat ]] && (( hour >= 20 || hour < 6 )); then
			threads=$(( threads * 80 / 100 ))
			break
		fi
	done
	echo $(( threads > 0 ? threads : 1 ))
}

# Signs the freshness stamp of a published channel (docs/PAKETIERUNG.md, hosting): DIR/plinius.stamp
# says which channel this is, since when, and which database it vouches for: the SHA-256 of the
# file plinius.db links to (plinius.db.tar.gz, what pacman downloads as plinius.db) and of its
# signature. plinius.stamp.sig is signed with the repo key. Devices (plinius-repo-stamp in
# plinius-software) compare it with the database pacman fetched: a server that hands out an old
# database (devices would never hear of updates again), beta's on the stable path, or a stamp
# without its database is noticed. A channel with an Android image (android.json, see
# tools/publish-android.sh) has it named too, by its SHA-256 (plinius-repo-stamp android). Run it
# after the database is in place. Needs the passphrase.
# Usage: write_stamp CHANNEL DIR FINGERPRINT
write_stamp() {
	local stamp=$2/plinius.stamp db sig
	db=$(readlink -f -- "$2/plinius.db") && [[ -f $db ]] || die "write_stamp: no database $2/plinius.db"
	sig=$(readlink -f -- "$2/plinius.db.sig") && [[ -f $sig ]] || die "write_stamp: no signature $2/plinius.db.sig"
	printf 'channel=%s\ntime=%s\ndb=%s\ndb_sha256=%s\nsig_sha256=%s\n' "$1" "$(date +%s)" "${db##*/}" \
		"$(sha256sum < "$db" | cut -d' ' -f1)" "$(sha256sum < "$sig" | cut -d' ' -f1)" > "$stamp.part"
	if [[ -f $2/android.json ]]; then
		printf 'android=android.json\nandroid_sha256=%s\n' "$(sha256sum < "$2/android.json" | cut -d' ' -f1)" >> "$stamp.part"
	fi
	rm -f "$stamp.sig.part"
	GNUPGHOME=$SIGN_GNUPG gpg --batch --yes --quiet --local-user "$3" --detach-sign --no-armor \
		-o "$stamp.sig.part" "$stamp.part"
	mv -f "$stamp.sig.part" "$stamp.sig"
	mv -f "$stamp.part" "$stamp"
}

# Prints the fingerprint of the signing key; prints nothing if there is no key
sign_key() {
	[[ -d $SIGN_GNUPG ]] || return 0
	GNUPGHOME=$SIGN_GNUPG gpg --batch --list-secret-keys --with-colons 2>/dev/null |
		awk -F: '$1 == "fpr" { print $10; exit }'
}

# Target architecture: aarch64 (device, default) or x86_64 (fast KVM preview only).
# Each architecture has its own build chroot, local repo and pacman cache.
ARCH=${ARCH:-aarch64}
case $ARCH in
	aarch64)
		CHROOT=$BUILD/chroot/root
		LOCALREPO=$BUILD/repo/local
		PKGCACHE=$BUILD/cache/pacman
		KEYRING=archlinuxarm
		# Directly from ALARM mirrors until our own snapshots exist (docs/PAKETIERUNG.md).
		# Several, because individual mirrors hang now and then; pacman then tries the next one.
		# de3 is the only one with a valid certificate: first, over https. The databases of
		# ALARM are unsigned, over http they could be swapped for old ones (updates held back);
		# the others only as a fallback. Packages are signed either way.
		MIRRORS=${MIRRORS:-"https://de3.mirror.archlinuxarm.org http://de.mirror.archlinuxarm.org http://eu.mirror.archlinuxarm.org http://mirror.archlinuxarm.org"}
		MIRROR_PATH='$arch/$repo'
		;;
	x86_64)
		CHROOT=$BUILD/chroot-x86_64/root
		LOCALREPO=$BUILD/repo/local-x86_64
		PKGCACHE=$BUILD/cache/pacman-x86_64
		KEYRING=archlinux
		MIRRORS=${MIRRORS:-"https://geo.mirror.pkgbuild.com https://mirror.rackspace.com/archlinux https://ftp.fau.de/archlinux"}
		MIRROR_PATH='$repo/os/$arch'
		;;
	*)
		echo "Error: ARCH=$ARCH not supported (aarch64, x86_64)" >&2
		exit 1
		;;
esac
MIRROR=${MIRRORS%% *}

# Prints the pacman mirrorlist for $MIRRORS
mirrorlist() {
	local m
	for m in $MIRRORS; do echo "Server = $m/$MIRROR_PATH"; done
}

# die: print an error and exit; msg: progress message (both to stderr)
die() { echo "Error: $*" >&2; exit 1; }
msg() { echo "==> $*" >&2; }

# repo_key KEYDIR KBX: the repository key KEYDIR/plinius.gpg as the gpgv keyring KBX, once it is
# the trusted one (KEYDIR/plinius-trusted) and not revoked (KEYDIR/plinius-revoked); prints its
# fingerprint for repo_verify. gpg works in $GNUPGHOME, which the caller sets to an empty
# directory of its own: nothing of the user's GnuPG setup is read or changed.
repo_key() {
	local keyring=$1/plinius.gpg trusted=$1/plinius-trusted revoked=$1/plinius-revoked fpr
	gpg --batch --quiet --dearmor -o "$2" < "$keyring" || die "cannot read the key in $keyring"
	fpr=$(gpg --batch --with-colons --show-keys "$keyring" | awk -F: '$1 == "fpr" { print $10; exit }')
	grep -q "^$fpr:" "$trusted" || die "the key in $keyring is not the trusted one in $trusted"
	[[ ! -f $revoked ]] || ! grep -qi "^$fpr:" "$revoked" || die "the key in $keyring is revoked ($revoked)"
	echo "$fpr"
}

# repo_verify FILE KBX FPR: the detached signature FILE.sig must be made by the key FPR in KBX
repo_verify() {
	gpgv --status-fd 1 --keyring "$2" "$1.sig" "$1" 2>/dev/null |
		awk -v fpr="$3" '$1 == "[GNUPG:]" && $2 == "VALIDSIG" && ($3 == fpr || $NF == fpr) { ok = 1 }
			END { exit !ok }'
}

# Checks that the host can run the build: user namespaces with subordinate IDs and, for
# aarch64, a qemu binfmt handler usable inside a chroot.
check_host() {
	unshare --map-auto --map-root-user true 2>/dev/null ||
		die "user namespaces with --map-auto not possible (check /etc/subuid)"
	# On an aarch64 host (the device itself) the chroot runs natively, without qemu
	[[ $ARCH == aarch64 && $(uname -m) != aarch64 ]] || return 0
	local f=/proc/sys/fs/binfmt_misc/qemu-aarch64
	[[ -r $f ]] || die "qemu-aarch64 binfmt missing (package qemu-user-static-binfmt)"
	# F = interpreter is opened at registration time, otherwise qemu does not work in the chroot
	grep -q '^flags: .*F' "$f" || die "qemu-aarch64 binfmt without F flag"
}

# overlay_mount LOWER UPPER WORK MERGED: LOWER overlaid by UPPER at MERGED, as namespace root.
# The kernel's own overlay where it allows one in a user namespace (5.11 and later); an older
# kernel, such as the vendor kernel of an aarch64 phone used as build host, through fuse-overlayfs.
overlay_mount() {
	local err
	# userxattr: without it, rmdir on a directory of the lower layer fails with EIO in an
	# unprivileged overlay (kernel 7.2), and pacman leaves half-removed entries in its database
	err=$(mount -t overlay overlay -o "userxattr,lowerdir=$1,upperdir=$2,workdir=$3" "$4" 2>&1) && return
	command -v fuse-overlayfs >/dev/null ||
		die "the kernel allows no overlay here (${err:-mount failed}) and fuse-overlayfs is missing"
	# allow_other: makepkg runs as the chroot's builder, not as the namespace root that mounts
	fuse-overlayfs -o "allow_other,lowerdir=$1,upperdir=$2,workdir=$3" "$4"
}

# ns_run SCRIPT [ARGS...]
# Runs a bash script as namespace root (own mount and PID namespace; everything mounted
# disappears with it). ARGS become $1... of the script. The script can use the helpers
# chroot_mounts, install_root, image_first_boot and in_chroot defined below, and die, msg and
# overlay_mount from this file.
ns_run() {
	local script=$1; shift
	mkdir -p "$PKGCACHE"
	PKGCACHE=$PKGCACHE KEYRING=$KEYRING unshare --map-auto --map-root-user --mount --pid --fork --kill-child -- \
		/bin/bash -euo pipefail -c "
			$(declare -f die msg overlay_mount)
			# Prepares \$r as a chroot: dev/proc/sys/tmp, shared pacman cache, host resolv.conf
			chroot_mounts() {
				local r=\$1
				mount --bind \"\$r\" \"\$r\"   # pacman needs / to be a mount point (CheckSpace)
				mount --rbind /dev \"\$r/dev\"
				mount -t proc proc \"\$r/proc\"
				mount --rbind /sys \"\$r/sys\"
				mount -t tmpfs tmpfs \"\$r/tmp\"
				mkdir -p \"\$r/var/cache/pacman/pkg\"
				mount --bind \"\$PKGCACHE\" \"\$r/var/cache/pacman/pkg\"
				rm -f \"\$r/etc/resolv.conf\"
				cp -L /etc/resolv.conf \"\$r/etc/resolv.conf\"
			}
			# Replacement for pacstrap: pacstrap and arch-chroot mount a fresh sysfs,
			# which is not allowed in a user namespace without its own network namespace.
			# Installs into \$r\$t (seen from inside the build chroot \$r: \$t).
			install_root() {
				local r=\$1 t=\$2; shift 2
				mkdir -p \"\$r\$t\"/{dev,proc,sys,tmp,etc,var/lib/pacman,var/cache/pacman/pkg}
				mount --rbind /dev \"\$r\$t/dev\"
				mount -t proc proc \"\$r\$t/proc\"
				mount --rbind /sys \"\$r\$t/sys\"
				mount -t tmpfs tmpfs \"\$r\$t/tmp\"
				# base does not pull in the ALARM keyring (on Arch x86_64 it does, no harm)
				# Use the build chroot's cache (= PKGCACHE) so nothing ends up in the image
				in_chroot \"\$r\" pacman -r \"\$t\" --cachedir /var/cache/pacman/pkg \
					-Sy --noconfirm --needed \"\$KEYRING-keyring\" \"\$@\"
				in_chroot \"\$r\$t\" pacman-key --init
				in_chroot \"\$r\$t\" pacman-key --populate \"\$KEYRING\"
			}
			# Leaves out of the image at \$1/target what each device must create for itself on its
			# first start: the pacman keyring (plinius-pacman-init.service) and the machine ID.
			# systemd writes a new ID into an empty machine-id. Empty, not missing and not
			# \"uninitialized\": those make it a first boot (machine-id(5)), on which systemd enables
			# what the presets name (systemd-resolved, systemd-homed, networkd-wait-online …) and
			# systemd-firstboot asks for time zone and root password on the console.
			image_first_boot() {
				local r=\$1 t=\$1/target
				rm -rf \"\$t/etc/pacman.d/gnupg\"
				install -m644 \"$VOLLA_DIR/image/plinius-pacman-init.service\" \"\$t/etc/systemd/system/\"
				in_chroot \"\$r\" systemctl --root=/target enable plinius-pacman-init.service
				: > \"\$t/etc/machine-id\"
			}
			# Runs a command in chroot \$1 with a clean environment
			in_chroot() {
				local r=\$1; shift
				chroot \"\$r\" /usr/bin/env -i HOME=/root LANG=C.UTF-8 TERM=dumb HTTP_USER_AGENT=\"$USER_AGENT\" \
					PATH=/usr/local/sbin:/usr/local/bin:/usr/bin \"\$@\"
			}
			$script" ns_run "$@"
}

# Deletes directories containing files owned by mapped UIDs (not removable as the host user).
ns_rm() {
	unshare --map-auto --map-root-user rm -rf -- "$@"
}

# pkg_info DIR: what the PKGBUILD in pkgbuilds/DIR (or in DIR, a path with a slash) says, one item
# per line:
#   name NAME (each package it makes), version V, arch A (each), dep NAME (each dependency,
#   without its version), cross (built for aarch64 in the x86_64 chroot), src FILE (each local
#   source file). Read in a clean environment; a PKGBUILD that does not load stops the run.
pkg_info() {
	local dir=$1
	[[ $dir == */* ]] || dir=$PKGBUILDS/$dir
	(cd "$dir" && env -i PATH=/usr/bin:/bin CARCH="$ARCH" bash -c '
		set -e
		source ./PKGBUILD >/dev/null
		for n in "${pkgname[@]}"; do echo "name $n"; done
		echo "version ${epoch:+$epoch:}$pkgver-$pkgrel"
		for a in "${arch[@]}"; do echo "arch $a"; done
		for d in "${depends[@]}" "${makedepends[@]}" "${checkdepends[@]}"; do echo "dep $d"; done
		for n in "${pkgname[@]}"; do
			declare -F "package_$n" >/dev/null || continue
			declare -f "package_$n" | grep -oE "(^|[^a-z])depends=\([^)]*\)" |
				sed -E "s/.*depends=\(//; s/\)$//" | tr " " "\n" | tr -d "\"'\''" |
				grep -v "^$" | sed "s/^/dep /" || true
		done
		for s in "${source[@]}"; do
			[[ $s == *://* || $s == *::*://* ]] && continue
			echo "src ${s#*::}"
		done
		grep -qx "# plinius-build: cross" PKGBUILD && echo cross || true
	') || die "${dir#"$VOLLA_DIR/"}/PKGBUILD does not load"
}

# pkg_copy_excludes DIR: the files and directories git ignores in DIR (downloaded sources, bare
# source mirrors, caches), one "./PATH" a line for tar --exclude-from, without those the PKGBUILD
# names as local sources. makepkg fetches the others into SRCDEST again; copied along, they made
# every build of plinius-kernel copy gigabytes of old source archives. Nothing outside a checkout.
pkg_copy_excludes() {
	local dir=$1 f
	local -A keep=()
	git -C "$dir" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
	while read -r f; do keep[$f]=1; done < <(pkg_info "$dir" | awk '$1 == "src" { print $2 }')
	while IFS= read -r -d '' f; do
		f=${f%/}
		[[ -n ${keep[$f]:-} ]] || printf './%s\n' "$f"
	done < <(git -C "$dir" ls-files -z --others --ignored --exclude-standard --directory -- .)
}

# tree_copy_excludes: pkg_copy_excludes of every package with such files, as "/pkgbuilds/PKG/PATH"
# a line for rsync --exclude-from (anchored at the tree); a directory below pkgbuilds/ that git
# ignores as a whole is left out whole. Nothing outside a checkout.
tree_copy_excludes() {
	local f pkg
	local -A seen=()
	git -C "$PKGBUILDS" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
	while IFS= read -r -d '' f; do
		pkg=${f%%/*}
		[[ -z ${seen[$pkg]:-} ]] || continue
		seen[$pkg]=1
		if [[ $f == "$pkg/" || ! -f $PKGBUILDS/$pkg/PKGBUILD ]]; then
			printf '/pkgbuilds/%s/\n' "$pkg"
		else
			pkg_copy_excludes "$PKGBUILDS/$pkg" | sed "s|^\./|/pkgbuilds/$pkg/|"
		fi
	done < <(git -C "$PKGBUILDS" ls-files -z --others --ignored --exclude-standard --directory -- .)
}
