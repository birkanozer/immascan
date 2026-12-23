#!/usr/bin/env bash
# On a CI Mac: unpacks the zip of probe.sh as its user does and starts the program without questions (`--check`): it must
# start, unmount a disc image the way it will unmount a disc, and leave a file on the Desktop without personal data.
set -euo pipefail
work="$(mktemp -d)"
ditto -xk "$1" "$work"
app="$work/ImmaScan Drive Check.app"
codesign --verify --strict "$app"
# `open` does this for a user; the notification centre refuses a program that macOS does not know
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app"
mkdir "$work/files"
echo hello > "$work/files/hello.txt"
hdiutil makehybrid -quiet -iso -joliet -default-volume-name PROBE_CHECK -o "$work/disc.iso" "$work/files"
disk="$(hdiutil attach "$work"/disc.iso* | sed -n 's|^/dev/\(disk[0-9]*\).*|\1|p' | head -n 1)"
trap 'hdiutil detach -quiet "$disk" || true' EXIT
mount | grep "$disk" || { echo "not mounted: $disk"; mount; exit 1; }

file=~/Desktop/immascan-probe.txt
mkdir -p ~/Desktop
rm -f "$file"
"$app/Contents/MacOS/mac_probe" --check "$disk" > "$work/shown.txt" || { cat "$work/shown.txt"; exit 1; }
echo "--- the file:"
cat "$file"
for wanted in "runs as an app: yes" "ConnectionRefused" "in Finder before: yes" "unmount: ok" "in Finder after: no" "send this text back"; do
  grep -q "$wanted" "$file" || { echo "missing: $wanted"; exit 1; }
done
for private in "$(id -un)" "$(hostname -s)" PROBE_CHECK localhost /Users/ "$work"; do
  if grep -qF "$private" "$file"; then echo "in the file: $private"; exit 1; fi
done
if mount | grep "$disk"; then echo "still mounted"; exit 1; fi
# a second run leaves the first answers alone
cp "$file" "$work/first.txt"
"$app/Contents/MacOS/mac_probe" --check > /dev/null
cmp "$file" "$work/first.txt"
rm -f "$file" ~/Desktop/immascan-probe-2.txt
echo "PROBE CHECK PASS"
