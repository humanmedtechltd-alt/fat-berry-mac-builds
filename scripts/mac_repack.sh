#!/bin/bash
# Rebuild a live Mac installer (DMG holding one product PKG) with new plugin bundles, everything else unchanged.
#   mac_repack.sh LIVE.dmg NEW.vst3 NEW.component NEW_VERSION OUT_DIR [NEW.clap ...]
#   MAC_REPACK_MODE=binary mac_repack.sh ...   keep the live bundles and replace only Contents/MacOS/<executable>
#                                              and Contents/Info.plist (products whose bundles carry sample packs
#                                              that are not build inputs: Drum Berry, Mutant Brass, Fidelity)
#                                              and the shared Keychain helper when the new bundle carries one
#   MAC_REPACK_MIN_OS=11.0 mac_repack.sh ...   also lower (or raise) the installer's minimum macOS in the
#                                              Distribution (os-version min) to the bundles' new minimum
# Extra bundles after OUT_DIR (Double Cream's .clap) are replaced the same way as the VST3 and the AU.
# Used for products packaged by their own scripts (Attic Club, First Press), whose packagers need signing inputs
# and a clean Git checkout. The live PKG is expanded; in each component package the payload is unpacked, a bundle
# with the same name as a new one is replaced (ad hoc signed, every Mach-O then the bundle, as the packagers do),
# and the component is rebuilt with its own identifier, install location and scripts. productbuild then uses the
# live Distribution with the version updated. The DMG keeps the live volume name. Checks: same file list per
# component (lsbom), universal binaries, codesign --verify. Writes OUT_DIR/installer-mac.dmg and OUT_DIR/repack.txt.
set -euo pipefail
live_dmg=$1; new_vst3=$2; new_au=$3; version=$4; out=$5; shift 5
extra=("$@"); mode=${MAC_REPACK_MODE:-whole}
case $mode in whole|binary) ;; *) echo "MAC_REPACK_MODE must be whole or binary"; exit 2;; esac
rm -rf "$out"; mkdir -p "$out"; work="$out/work"; mkdir -p "$work/mnt"
hdiutil attach "$live_dmg" -nobrowse -readonly -mountpoint "$work/mnt" >/dev/null
volname=$(diskutil info "$work/mnt" | sed -n 's/^ *Volume Name: *//p')
live_pkg=$(ls "$work/mnt/"*.pkg | head -1); live_name=$(basename "$live_pkg")
cp "$live_pkg" "$work/live.pkg"; hdiutil detach "$work/mnt" -quiet
pkgutil --expand "$work/live.pkg" "$work/x"
old_version=$(sed -n 's/.*<pkg-ref[^>]* version="\([^"]*\)".*/\1/p' "$work/x/Distribution" | head -1)
{
echo "live $live_name volume '$volname' version $old_version -> $version (mode $mode)"
mkdir -p "$work/components"
for comp in "$work/x/"*.pkg; do
  name=$(basename "$comp")
  ident=$(sed -n 's/.*<pkg-info[^>]* identifier="\([^"]*\)".*/\1/p' "$comp/PackageInfo" | head -1)
  loc=$(sed -n 's/.*<pkg-info[^>]* install-location="\([^"]*\)".*/\1/p' "$comp/PackageInfo" | head -1)
  root="$work/root-$name"; mkdir -p "$root"
  (cd "$root" && gunzip -c "$comp/Payload" | cpio -i --quiet)
  lsbom -s "$comp/Bom" | sort > "$work/$name.live.txt"
  for new in "$new_vst3" "$new_au" ${extra[@]+"${extra[@]}"}; do
    while IFS= read -r -d '' hit; do
      if [ "$mode" = binary ]; then
        exe=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$new/Contents/Info.plist")
        live_exe=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$hit/Contents/Info.plist")
        if [ "$exe" != "$live_exe" ]; then echo "executable differs in ${hit#$root/}: $live_exe -> $exe"; exit 4; fi
        lipo "$new/Contents/MacOS/$exe" -verify_arch arm64 x86_64
        cp "$new/Contents/MacOS/$exe" "$hit/Contents/MacOS/$exe"
        cp "$new/Contents/Info.plist" "$hit/Contents/Info.plist"
        codesign --force --sign - "$hit/Contents/MacOS/$exe"
        helper="$new/Contents/Resources/fatberry-keychain-store"
        if [ -f "$helper" ]; then  # copied with its own signature (licensing client daf3928), never re-signed
          mkdir -p "$hit/Contents/Resources"; cp -p "$helper" "$hit/Contents/Resources/"
          codesign --verify --strict "$hit/Contents/Resources/fatberry-keychain-store"
        fi
      else
        rm -rf "$hit"; ditto "$new" "$hit"
        while IFS= read -r -d '' f; do
          # The shared Keychain helper keeps its own signature: every plugin ships the same helper, and the
          # login Keychain grants the device key to that code identity (licensing client daf3928).
          if [ "$(basename "$f")" = fatberry-keychain-store ]; then codesign --verify --strict "$f"; continue; fi
          if file -b "$f" | grep -q Mach-O; then
            lipo "$f" -verify_arch arm64 x86_64
            codesign --force --sign - "$f"
          fi
        done < <(find "$hit" -type f -print0)
      fi
      codesign --force --sign - "$hit"; codesign --verify --strict --deep "$hit"
      echo "replaced ${hit#$root/} in $name ($mode)"
    done < <(find "$root" -name "$(basename "$new")" -type d -prune -print0)
  done
  scripts=(); [ -d "$comp/Scripts" ] && scripts=(--scripts "$comp/Scripts")
  pkgbuild --analyze --root "$root" "$work/$name.plist" >/dev/null
  # Plugins must install where the package says, never be "relocated" to a copy found elsewhere on the disk.
  python3 - "$work/$name.plist" <<'PY'
import plistlib, sys
path = sys.argv[1]
entries = plistlib.load(open(path, 'rb'))
def fix(items):
    for item in items:
        item['BundleIsRelocatable'] = False
        fix(item.get('ChildBundles', []))
fix(entries)
plistlib.dump(entries, open(path, 'wb'))
PY
  # The Distribution below has every old version string replaced, the component's file name in its pkg-ref
  # included, so the rebuilt component must carry the new version in its name too. Before 14 December 2026 it kept
  # the old name, and a version change (Second Helping 1.0.1 -> 1.0.2) gave an empty 18 KB installer.
  new_comp="${name//$old_version/$version}"
  pkgbuild --root "$root" --component-plist "$work/$name.plist" --identifier "$ident" --version "$version" \
           --install-location "${loc:-/}" --ownership recommended ${scripts[@]+"${scripts[@]}"} "$work/components/$new_comp" >/dev/null
  rm -rf "$work/check"; pkgutil --expand "$work/components/$new_comp" "$work/check"
  lsbom -s "$work/check/Bom" | sort > "$work/$name.new.txt"
  # MAC_REPACK_ALLOW_ADDED: space-separated path endings a new bundle may add (for example the Keychain helper
  # Contents/Resources/fatberry-keychain-store and its Contents/Resources folder). Nothing may be removed.
  removed=$(comm -23 "$work/$name.live.txt" "$work/$name.new.txt")
  added=$(comm -13 "$work/$name.live.txt" "$work/$name.new.txt")
  for ending in ${MAC_REPACK_ALLOW_ADDED:-}; do added=$(printf '%s\n' "$added" | grep -v -- "${ending}\$" || true); done
  if [ -z "$removed" ] && [ -z "$added" ]; then
    if diff -q "$work/$name.live.txt" "$work/$name.new.txt" >/dev/null; then echo "$name: same file list"
    else echo "$name: same file list plus allowed additions:"; comm -13 "$work/$name.live.txt" "$work/$name.new.txt"; fi
  else
    echo "$name: FILE LIST DIFFERS"; diff "$work/$name.live.txt" "$work/$name.new.txt" | head -20; exit 3; fi
done
# The version appears in pkg-ref attributes and in the installer's title: replace every occurrence.
sed "s/${old_version//./\\.}/$version/g" "$work/x/Distribution" > "$work/Distribution"
grep -c "$version" "$work/Distribution" | sed 's/^/Distribution lines with the new version: /'
if [ -n "${MAC_REPACK_MIN_OS:-}" ]; then
  # FB-985, 14 December 2026: the live installer refused macOS 13.5 (built for 14.0); the rebuilt bundles say 11.0.
  sed -n 's/.*\(<os-version[^>]*min="[^"]*"\).*/live minimum: \1/p' "$work/Distribution"
  sed -i '' -E "s/(<os-version[^>]*min=\")[^\"]*\"/\1${MAC_REPACK_MIN_OS}\"/" "$work/Distribution"
  sed -n 's/.*\(<os-version[^>]*min="[^"]*"\).*/new minimum: \1/p' "$work/Distribution"
fi
new_name=${live_name//$old_version/$version}
mkdir -p "$work/dmg"
productbuild --distribution "$work/Distribution" --package-path "$work/components" "$work/dmg/$new_name" >/dev/null
# Every component the Distribution names must be inside the product, or the installer installs nothing.
rm -rf "$work/final"; pkgutil --expand "$work/dmg/$new_name" "$work/final"
for ref in $(sed -n 's/.*<pkg-ref[^>]*>#\([^<]*\)<\/pkg-ref>.*/\1/p' "$work/Distribution"); do
  [ -f "$work/final/$ref/Payload" ] || { echo "PRODUCT IS MISSING COMPONENT $ref"; exit 5; }
  echo "product holds $ref"
done
hdiutil create -quiet -volname "$volname" -srcfolder "$work/dmg" -format UDZO "$out/installer-mac.dmg"
shasum -a 256 "$out/installer-mac.dmg"; stat -f %z "$out/installer-mac.dmg"
echo "pkg $new_name"
} > "$out/repack.txt" 2>&1
cat "$out/repack.txt"
