#!/bin/bash
# The window and the tray icon under Wine, in the image of this folder without a network:
#   ui.sh PROGRAM.exe OUT      types a wrong and a right code against server.py; pictures of every step in OUT
# LANG=tr_TR.UTF-8 gives the Turkish texts, DPI=192 a screen with 200 % scaling. Prints UI PASS.
set -eu
here=$(cd "$(dirname "$0")" && pwd); exe=$1 out=$2
export HOME=/tmp/h WINEPREFIX=/tmp/h/.wine WINEDEBUG=-all WINEDLLOVERRIDES='mscoree,mshtml=' DISPLAY=:9
export LANG="${LANG:-en_US.UTF-8}"; export LC_ALL=$LANG
mkdir -p "$HOME" "$out"
fail() { shot failed; echo "UI FAILED: $*"; pgrep -fa exe || true; cat "$conf/log.txt" 2>/dev/null || true; exit 1; }
shot() { import -window root "$out/$1.png"; }
until_() { local what=$1 i; shift; for i in $(seq 60); do if "$@" >/dev/null 2>&1; then return; fi; sleep 0.5; done; fail "$what"; }
Xvfb :9 -screen 0 1280x900x24 >/dev/null 2>&1 &
python3 "$here/server.py" > /tmp/server.log &
until_ "no screen" xdotool getmouselocation
wineboot -i >/dev/null 2>&1
if [ -n "${DPI:-}" ]; then wine reg add 'HKCU\Control Panel\Desktop' /v LogPixels /t REG_DWORD /d "$DPI" /f >/dev/null; wineserver -w; fi
conf=$(ls -d "$WINEPREFIX"/drive_c/users/*/AppData/Local | grep -v Public | head -1)/immascan-ripper
cp "$exe" /tmp/r.exe

# the command line still prints, to a pipe too
wine /tmp/r.exe --version | grep -q '^immascan-ripper ' || fail "--version"
timeout 8 wine /tmp/r.exe run > /tmp/run.txt 2>&1 || true
grep -q 'not paired yet' /tmp/run.txt || fail "run"
wineserver -k || true; wineserver -w

# Wine's desktop window has a taskbar, where the icon shows
wine explorer /desktop=t,1280x860 'Z:\tmp\r.exe' >/dev/null 2>&1 &
until_ "the program did not start" test -f "$conf/log.txt"
sleep 3; shot 1-window
# the first field has the keyboard; Tab goes on, Enter connects
xdotool type --delay 30 'http://127.0.0.1:8470/en/settings/'; xdotool key Tab
xdotool type --delay 30 'WRNG9999'; shot 2-typed; xdotool key Return
until_ "the wrong code was not sent" grep -q 'pair 403' /tmp/server.log
sleep 2; shot 3-refused
[ ! -e "$conf/config.json" ] || fail "a key after a wrong code"
xdotool type --delay 30 'ABCD2345'; xdotool key Return # the field was selected as a whole
until_ "not paired" grep -q 'pair 200' /tmp/server.log
until_ "the agent does not poll" grep -q 'poll 200' /tmp/server.log
sleep 2; shot 4-paired
grep -q test-key "$conf/config.json" || fail "no key"

# a second start leaves, and the first goes on
alone() { [ "$(pgrep -fc '^Z:.tmp.r.exe')" = 1 ]; }
wine explorer /desktop=t 'Z:\tmp\r.exe' >/dev/null 2>&1 &
sleep 3; until_ "the second start did not end" alone
timeout 30 wine /tmp/r.exe run 2>&1 | grep -q 'already running' || fail "a second reader with the same key"
n=$(grep -c poll /tmp/server.log); sleep 3
[ "$(grep -c poll /tmp/server.log)" -gt "$n" ] || fail "the first program ended"
if grep -iE 'test-key|ABCD2345|WRNG9999|127\.0\.0\.1' "$conf/log.txt"; then fail "a secret in the log"; fi
# Wine puts the icon into a small window in the upper left corner
# the rows of the menu are not exactly twice as high at 200 %: the points below lie in the right row at both
at() { xdotool mousemove $(($1 * ${DPI:-96} / 96)) $(($2 * ${DPI:-96} / 96)); }
at 13 38; sleep 2; shot 5-tooltip
xdotool click 3; sleep 2; shot 6-menu
at 80 88; xdotool click 1; sleep 3; shot 7-paused # by mouse: without a window manager the keys do not reach the menu here
grep -q ' paused$' "$conf/log.txt" || fail "the menu did not pause"
at 13 38; xdotool click 3; sleep 1; at 80 151; xdotool click 1; sleep 2; shot 8-unpair
[ -e "$conf/config.json" ] || fail "unpaired without an answer"
xdotool key Left Return; sleep 3 # "No" has the keyboard
[ ! -e "$conf/config.json" ] || fail "the key is still there"
n=$(grep -c poll /tmp/server.log); at 13 38; xdotool click 3; sleep 3; shot 9-unpaired
[ "$(grep -c poll /tmp/server.log)" = "$n" ] || fail "it still talks to the server"
cat "$conf/log.txt"
echo "UI PASS"
