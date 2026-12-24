# In the machine of vm.sh, as an ordinary user in the group cdrom.
export HOME=/var/tmp/h WINEPREFIX=/var/tmp/h/.wine WINEDEBUG=-all WINEDLLOVERRIDES='mscoree,mshtml='
export PATH=/usr/bin:/bin
mkdir -p $HOME /var/tmp/out
id
wineboot -i >/dev/null 2>&1
ln -sfn /dev/sr0 "$WINEPREFIX/dosdevices/d::"
# Wine calls every drive here a fixed disk, whatever its registry says, so `list` finds none: the device is named by hand
wine /read_disc.exe '\\.\D:' 'Z:\var\tmp\out' 2>&1 | cat # to a terminal Wine draws a console
wineserver -k
