#!/usr/bin/env bash
# read_disc.exe under Wine against vmtest's damaged CD in QEMU: `vm.sh FOLDER` with read_disc.exe (run.sh).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
if [ "${2:-}" != inside ]; then
    docker build -q -t immascan-vmtest - <"$here/../vmtest/Dockerfile" >/dev/null
    # the image of this folder as the machine's root file system
    box=$(docker create immascan-wintest)
    trap 'docker rm "$box" >/dev/null' EXIT
    docker export "$box" >"$1/root.tar"
    kvm=()
    [ -e /dev/kvm ] && kvm=(--device /dev/kvm --group-add "$(stat -c %g /dev/kvm)")
    docker run --rm --init -u "$(id -u):$(id -g)" "${kvm[@]}" --network none \
        -v "$here/../vmtest:/bench:ro" -v "$here:/wintest:ro" -v "$1:/work" immascan-vmtest /wintest/vm.sh /work inside
    exit
fi

cd /work
fail() { echo "WINE VM FAIL: $*"; exit 1; }
. /bench/disc.sh
mkdir add
cp /wintest/vm-inside.sh read_disc.exe add/
tar rf root.tar -C add --owner=0 --group=0 vm-inside.sh read_disc.exe
size=$(($(stat -c %s root.tar) / 1048576 * 5 / 4 + 1500)) # room for Wine's own folder
/usr/sbin/mke2fs -q -t ext4 -d root.tar root.img "${size}M"
rm root.tar
cp -r /vm/root root
cp /bench/init root/init
chmod 755 root/init
(cd root && find . | cpio -o -H newc --quiet) >initrd
truncate -s 256M out.tar
timeout 900 qemu-system-x86_64 -accel kvm -accel tcg -m 2048 -smp 2 -display none -no-reboot -serial file:serial \
    -kernel /vm/kernel -initrd initrd -append 'console=ttyS0 quiet panic=-1 wine=1' \
    -drive file=blkdebug:damaged.conf:disc.iso,format=raw,if=none,id=damaged,media=cdrom,readonly=on \
    -device ide-cd,drive=damaged \
    -drive file=out.tar,format=raw,if=virtio -drive file=root.img,format=raw,if=virtio,cache=unsafe || true
cat serial
grep -q '== done' serial || fail "the machine did not finish"
tar xf out.tar
grep -q 'uid=10001' serial || fail "not an ordinary user"
grep -q 'outcome Done' serial || fail "damaged disc not finished"
grep -q '"label":"BENCH_DISC"' serial || fail "disc description"
cmp out/image.bin expected.bin || fail "image differs from the disc"
[ "$(cat out/map.json)" = "$map" ] || fail "map: $(cat out/map.json)"
echo "WINE VM PASS"
