#!/bin/bash
# The installer without its pages: install, install again over the running program, over one that does not end, uninstall.
# About five minutes: setup and uninstaller wait 70 s for a program that does not end.
#   setup.sh SETUP.exe      in the image of this folder without a network, or in Git Bash on a Windows without the disc reader
# Prints SETUP PASS.
set -eu
setup=$1
if command -v wine >/dev/null; then
    export HOME=/tmp/h WINEPREFIX=/tmp/h/.wine WINEDEBUG=-all WINEDLLOVERRIDES='mscoree,mshtml=' DISPLAY=:9
    mkdir -p "$HOME"
    Xvfb :9 >/dev/null 2>&1 &
    sleep 1
    wineboot -i >/dev/null 2>&1
    run() { wine "$@" 2>/dev/null | tr -d '\r'; return "${PIPESTATUS[0]}"; }
    others() { false; } # Wine has no icacls
    appdata=$(find "$WINEPREFIX/drive_c/users" -maxdepth 2 -name AppData -not -path '*/Public/*')
else
    export MSYS_NO_PATHCONV=1 # or /S becomes a path
    run() { "$@" | tr -d '\r'; return "${PIPESTATUS[0]}"; }
    appdata=$(cygpath "$LOCALAPPDATA/..")
    others() { icacls "$(cygpath -w "$1")" | grep -E 'Everyone|BUILTIN.Users|Authenticated Users'; }
fi
program="$appdata/Local/Programs/ImmaScan Disc Reader" data=$appdata/Local/immascan-ripper
exe=$program/immascan-ripper.exe
link="$appdata/Roaming/Microsoft/Windows/Start Menu/Programs/ImmaScan Disc Reader.lnk"
key='HKCU\Software\Microsoft\Windows\CurrentVersion'

fail() { echo "SETUP FAILED: $*"; cat "$data/log.txt" 2>/dev/null || true; ls -l "$program" || true; exit 1; }
until_() { local what=$1; shift; for _ in $(seq 180); do if "$@"; then return; fi; sleep 0.5; done; fail "$what"; }
starts() { [ "$(grep -c ' started$' "$data/log.txt" 2>/dev/null)" = "$1" ]; }
uninstalled() { ! run tasklist | grep -qiE '^(uninstall|un(_[a-z])?)\.exe'; }
running() { [ "$(run tasklist | grep -ci '^immascan-ripper')" = "$1" ]; }
autostart() { run reg query "$key\\Run" /v ImmaScanDiscReader 2>/dev/null | grep -q '"C:\\.*\\Programs\\ImmaScan Disc Reader\\immascan-ripper.exe"'; }
gone() { [ ! -e "$1" ]; }
[ ! -e "$program" ] && [ ! -e "$data" ] || fail "the disc reader is installed here"

run "$setup" /S || fail "exit code $?"
until_ "it did not start" starts 1
for file in "$program/LICENSE.txt" "$program/THIRD-PARTY-LICENSES.txt" "$program/RUST-LIBRARY-LICENSES.html" "$link"; do
    [ -s "$file" ] || fail "missing: $file"
done
autostart || fail "it does not start with the computer"
run reg query "$key\\Uninstall\\ImmaScanDiscReader" | grep -E 'DisplayName|DisplayVersion|EstimatedSize|UninstallString'

echo '{"url":"http://127.0.0.1:9","key":"test-key"}' > "$data/config.json"
if others "$data/config.json"; then fail "others can read the key"; fi
cp "$data/config.json" "$data/../before.json"
run reg delete "$key\\Run" /v ImmaScanDiscReader /f >/dev/null
run "$setup" /S || fail "over the running program: exit code $?"
until_ "the new one did not start" starts 2
running 1 || fail "the old one runs too"
cmp "$data/config.json" "$data/../before.json" || fail "the pairing changed"
rm "$data/../before.json"
if autostart; then fail "it starts with the computer again, which was switched off"; fi

# the window goes, but the file stays in use, as while a drive does not answer: setup gives up, and the reader is there again
chmod a-w "$exe"
if run "$setup" /S; then fail "installed over a file in use"; fi
until_ "it was not started again" starts 3
running 1 || fail "not one reader after setup gave up"
chmod u+w "$exe"

# one from the command line has no window to close
run taskkill /F /IM immascan-ripper.exe >/dev/null || fail "taskkill"
until_ "it was not killed" running 0
run "$exe" run >/dev/null &
until_ "it did not start on the command line" running 1
sum=$(sha256sum < "$exe")
if run "$setup" /S; then fail "installed over a program that runs"; fi
[ "$(sha256sum < "$exe")" = "$sum" ] || fail "the program was damaged"
running 1 || fail "a second reader next to the one on the command line"
run "$program/uninstall.exe" /S # goes on in a copy of itself, Un*.exe
sleep 2; until_ "the uninstaller did not give up" uninstalled
[ -e "$data/config.json" ] && [ -e "$exe" ] || fail "half uninstalled"
run taskkill /F /IM immascan-ripper.exe >/dev/null || fail "taskkill"

run "$setup" /S || fail "the third time: exit code $?"
until_ "the third one did not start" starts 4
run reg add "$key\\Run" /v ImmaScanDiscReader /d x /f >/dev/null
run "$program/uninstall.exe" /S
until_ "the program is still there" gone "$program"
until_ "the key is still there" gone "$data"
running 0 || fail "it still runs"
gone "$link" || fail "the Start menu entry is still there"
if run reg query "$key\\Run" /v ImmaScanDiscReader >/dev/null 2>&1; then fail "the Run value is still there"; fi
if run reg query "$key\\Uninstall\\ImmaScanDiscReader" >/dev/null 2>&1; then fail "it is still among the apps"; fi
echo "SETUP PASS"
