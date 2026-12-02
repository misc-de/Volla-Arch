#!/bin/bash
# Builds every package of pkgbuilds/ into the local repo build/repo/local, each one after the
# packages of ours it needs, for a project of your own that takes nothing prebuilt from anyone.
# FORK.md describes the whole way from a clone to an image and a repository of your own.
#
# Before the first build it checks what would otherwise stop the run hours later:
# - the build chroot of $ARCH, and the x86_64 one when a package is cross built (plinius-kernel)
# - pkgbuilds/plinius-keyring carries your signing key (tools/keygen.sh): phones trust only the
#   key in that package, so an image with another one would refuse every update you publish
# - every local file a PKGBUILD lists in source=() is there (the face models of plinius-face come
#   from tools/face-models.sh, they are too large for git)
#
# The order comes from depends, makedepends and checkdepends, those of split packages included.
# A package already in the local repo at the version its PKGBUILD names is skipped, so after a
# failed build the next run goes on where it stopped; the run stops at the first failure.
# Only directories git knows are built (in a tree without git: all of them), and only those whose
# arch=() names $ARCH or any.
#
# Usage: [ARCH=aarch64] tools/build-all.sh [--list]
#   --list  print the order and what is built already, build nothing
set -euo pipefail
. "$(dirname "$0")/lib.sh"

list=0
case ${1:-} in
	--list) list=1 ;;
	"") ;;
	*) die "usage: tools/build-all.sh [--list]" ;;
esac
command -v bsdtar >/dev/null || die "bsdtar missing (libarchive)"

# pkg_dirs: the package directories, as git knows them (a fresh clone holds nothing else)
pkg_dirs() {
	local f
	if git -C "$VOLLA_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
		git -C "$VOLLA_DIR" ls-files -- 'pkgbuilds/*/PKGBUILD' | while read -r f; do
			f=${f%/PKGBUILD}
			echo "${f#pkgbuilds/}"
		done
	else
		for f in "$PKGBUILDS"/*/PKGBUILD; do
			f=${f%/PKGBUILD}
			echo "${f##*/}"
		done
	fi
}

# pkg_info DIR: what the PKGBUILD in DIR says, one item per line:
#   name NAME (each package it makes), version V, arch A (each), dep NAME (each dependency,
#   without its version), cross (built for aarch64 in the x86_64 chroot), src FILE (each local
#   source file). Read in a clean environment; a PKGBUILD that does not load stops the run.
pkg_info() {
	(cd "$PKGBUILDS/$1" && env -i PATH=/usr/bin:/bin CARCH="$ARCH" bash -c '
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
	') || die "pkgbuilds/$1/PKGBUILD does not load"
}

declare -A owner=() version=() first=() deps=() cross=() repo=()

# read_repo: the versions in the local repo into repo[NAME] (read again after each build)
read_repo() {
	local name v
	repo=()
	[[ -f $LOCALREPO/plinius-local.db.tar.gz ]] || return 0
	while read -r name v; do
		repo[$name]=$v
	done < <(bsdtar -xOf "$LOCALREPO/plinius-local.db.tar.gz" '*/desc' | awk '
		/^%NAME%$/ { getline; name = $0; next }
		/^%VERSION%$/ { getline; print name, $0 }')
}

# built_version NAME: the version of NAME in the local repo, nothing if it is not there
built_version() {
	echo "${repo[$1]:-}"
}

dirs=()
missing=()
while read -r dir; do
	[[ -n $dir ]] || continue
	info=$(pkg_info "$dir")
	grep -qxE "arch ($ARCH|any)" <<< "$info" || continue
	dirs+=("$dir")
	version[$dir]=$(awk '$1 == "version" { print $2 }' <<< "$info")
	first[$dir]=$(awk '$1 == "name" { print $2; exit }' <<< "$info")
	while read -r name; do owner[$name]=$dir; done < <(awk '$1 == "name" { print $2 }' <<< "$info")
	deps[$dir]=$(awk '$1 == "dep" { sub(/[<>=].*/, "", $2); print $2 }' <<< "$info")
	grep -qx cross <<< "$info" && cross[$dir]=1
	while read -r f; do
		[[ -z $f || -e $PKGBUILDS/$dir/$f ]] || missing+=("pkgbuilds/$dir/$f")
	done < <(awk '$1 == "src" { print $2 }' <<< "$info")
done < <(pkg_dirs)
((${#dirs[@]})) || die "no packages for $ARCH in $PKGBUILDS"

# Build order: tsort reads "before after" pairs; every package names itself so that one without
# dependencies of ours is listed too
order=$(for dir in "${dirs[@]}"; do
	echo "$dir $dir"
	while read -r d; do
		if [[ -n $d && -n ${owner[$d]:-} && ${owner[$d]} != "$dir" ]]; then
			echo "${owner[$d]} $dir"
		fi
	done <<< "${deps[$dir]}"
done | tsort) || die "the packages depend on each other in a circle (tsort above names it)"

read_repo
if ((list)); then
	for dir in $order; do
		v=$(built_version "${first[$dir]}")
		if [[ $v == "${version[$dir]}" ]]; then
			echo "$dir ${version[$dir]} built"
		else
			echo "$dir ${version[$dir]}"
		fi
	done
	exit 0
fi

[[ -d $CHROOT/usr ]] || die "build chroot missing, run tools/chroot-init.sh first"
for dir in "${!cross[@]}"; do
	[[ $ARCH != aarch64 || -d $BUILD/chroot-x86_64/root/usr ]] ||
		die "$dir is built in the x86_64 chroot, run ARCH=x86_64 tools/chroot-init.sh first"
done
if ((${#missing[@]})); then
	die "source files missing: ${missing[*]}
  (the face models of plinius-face come from tools/face-models.sh)"
fi
if [[ -n ${owner[plinius-keyring]:-} ]]; then
	fpr=$(sign_key)
	[[ -n $fpr ]] || die "no signing key in $SIGN_GNUPG: run tools/keygen.sh first (FORK.md)"
	trusted=$(cut -d: -f1 "$PKGBUILDS/plinius-keyring/plinius-trusted" 2>/dev/null | head -n1)
	[[ ${trusted^^} == "${fpr^^}" ]] ||
		die "pkgbuilds/plinius-keyring carries another key than yours ($fpr): run tools/keygen.sh"
fi

total=$(wc -w <<< "$order")
n=0 built=0
for dir in $order; do
	n=$((n + 1))
	if [[ $(built_version "${first[$dir]}") == "${version[$dir]}" ]]; then
		continue
	fi
	msg "[$n/$total] $dir ${version[$dir]}"
	"$VOLLA_DIR/tools/build.sh" "$dir" || die "$dir failed to build; run tools/build-all.sh again after fixing it"
	read_repo
	[[ $(built_version "${first[$dir]}") == "${version[$dir]}" ]] ||
		die "$dir built, but ${first[$dir]} ${version[$dir]} is not in $LOCALREPO"
	built=$((built + 1))
done
msg "Done: $built built, $((total - built)) already there, all $total in $LOCALREPO"
