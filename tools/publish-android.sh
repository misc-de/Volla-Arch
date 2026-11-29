#!/bin/bash
# Publishes the Android image for Waydroid (system.img and vendor.img of our LineageOS build,
# docs/PLAN-ANDROID.md) to the channel beta, next to the packages: each image compressed with
# zstd under android/, described by android.json (the version, Android's version and security
# update, the build time, and per image its file, sizes and the SHA-256 of the file and of the
# image), and the stamp of beta signed anew, which names android.json by its SHA-256
# (write_stamp in lib.sh). Phones check the stamp and android.json (plinius-repo-stamp android)
# and each image against it (plinius-android-image in waydroid-plinius) before Waydroid gets it.
# The version and dates come from the system image's build.prop files. Needs the passphrase.
# Then tools/upload-repo.sh; after the test on a phone tools/release.sh takes the image over to
# stable with the packages.
#
# Usage: [ARCH=aarch64] tools/publish-android.sh IMAGES
#   IMAGES  a directory with system.img and vendor.img, or a .tar.zst of them (the build's
#           a16-images.tar.zst)
set -euo pipefail
. "$(dirname "$0")/lib.sh"

(($# == 1)) || die "usage: tools/publish-android.sh IMAGES"
images=$1
out=$(channel_dir beta "$PUBREPO")
[[ -e $out/plinius.db ]] || die "nothing published to beta in $out, run tools/publish.sh first: the stamp names the database"
fpr=$(sign_key)
[[ -n $fpr ]] || die "no signing key in $SIGN_GNUPG, run tools/keygen.sh first"

work=$(mktemp -d "$BUILD/android-publish.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
if [[ -f $images ]]; then
	msg "unpacking $images"
	tar -I zstd -xf "$images" -C "$work" system.img vendor.img
	images=$work
fi
for name in system vendor; do
	[[ -f $images/$name.img ]] || die "no $name.img in $images"
done

# prop NAME: the value in the system image's build.prop files (EROFS, as our build makes it)
props=$work/build.prop
for path in /system/build.prop /system/product/etc/build.prop /system/system_ext/etc/build.prop; do
	dump.erofs --cat --path="$path" "$images/system.img" 2>/dev/null || true
done > "$props"
prop() {
	sed -n "s/^$1=//p" "$props" | head -n 1
}
lineage=$(prop ro.lineage.version)
release=$(prop ro.build.version.release)
patch=$(prop ro.build.version.security_patch)
built=$(prop ro.build.date.utc)
[[ $lineage =~ ^([0-9]+(\.[0-9]+)?)- ]] || die "no LineageOS version in the system image: '$lineage'"
lineage=${BASH_REMATCH[1]}
[[ $release =~ ^[0-9]+(\.[0-9]+)*$ ]] || die "no Android version in the system image: '$release'"
[[ $patch =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "no security update in the system image: '$patch'"
[[ $built =~ ^[0-9]{9,11}$ ]] || die "no build time in the system image: '$built'"
version=$lineage-$(date -u -d "@$built" +%Y%m%d.%H%M)

mkdir -p "$out/android"
declare -A file size sha image_size image_sha
for name in system vendor; do
	file[$name]=android/$name-$version.img.zst
	if [[ ! -e $out/${file[$name]} ]]; then
		msg "$name: compressing to ${file[$name]}"
		zstd -q -19 -T0 --long=27 -o "$work/$name.img.zst" "$images/$name.img"
		mv -f "$work/$name.img.zst" "$out/${file[$name]}"
	fi
	size[$name]=$(stat -c %s "$out/${file[$name]}")
	sha[$name]=$(sha256sum < "$out/${file[$name]}" | cut -d' ' -f1)
	image_size[$name]=$(stat -c %s "$images/$name.img")
	image_sha[$name]=$(sha256sum < "$images/$name.img" | cut -d' ' -f1)
done

python3 -I - "$out/.android.json.part" "$version" "$lineage" "$release" "$patch" "$built" \
	"${file[system]}" "${size[system]}" "${sha[system]}" "${image_size[system]}" "${image_sha[system]}" \
	"${file[vendor]}" "${size[vendor]}" "${sha[vendor]}" "${image_size[vendor]}" "${image_sha[vendor]}" <<'PY'
import json, sys
a = sys.argv[1:]
def image(f, size, sha, image_size, image_sha):
    return {"file": f, "size": int(size), "sha256": sha, "image_size": int(image_size), "image_sha256": image_sha}
with open(a[0], "w") as f:
    json.dump({"format": 1, "version": a[1], "lineage": a[2], "android": a[3], "security_patch": a[4],
               "built": int(a[5]), "images": {"system": image(*a[6:11]), "vendor": image(*a[11:16])}},
              f, indent=1, sort_keys=True)
    f.write("\n")
PY
mv -f "$out/.android.json.part" "$out/android.json"

# Images beta no longer names
for f in "$out"/android/*; do
	[[ $f == "$out/${file[system]}" || $f == "$out/${file[vendor]}" ]] || rm -f -- "$f"
done
write_stamp beta "$out" "$fpr"
msg "Android $release (LineageOS $lineage, security update $patch) published to beta as $version; next: tools/upload-repo.sh"
