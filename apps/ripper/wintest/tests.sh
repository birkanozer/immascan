# In the image of this folder: runs the test programs given.
set -eu
export HOME=/tmp/h WINEPREFIX=/tmp/h/.wine WINEDEBUG=-all WINEDLLOVERRIDES='mscoree,mshtml='
mkdir -p $HOME /tmp/t
export TMP='Z:\tmp\t' TEMP='Z:\tmp\t'
export DISPLAY=:9 # ripper-desktop's tests open windows
Xvfb :9 >/dev/null 2>&1 &
sleep 1
wineboot -i >/dev/null 2>&1
for exe in "$@"; do
    echo "== $(basename "$exe")"
    wine "$exe" --test-threads=2
done
