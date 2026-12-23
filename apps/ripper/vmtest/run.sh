#!/usr/bin/env bash
# Virtual-drive bench: the real Linux drive code against QEMU's IDE and SCSI CD drives with injected read errors and an eject.
# Prints VMTEST PASS. Outside the gate; needs Docker, and /dev/kvm to be quick.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"

if [ "${1:-}" != inside ]; then
    target=x86_64-unknown-linux-musl
    "$repo/scripts/cargo.sh" build --release -p ripper-core --example read_disc --target $target
    docker build -q -t immascan-vmtest - <"$here/Dockerfile" >/dev/null
    kvm=()
    [ -e /dev/kvm ] && kvm=(--device /dev/kvm --group-add "$(stat -c %g /dev/kvm)")
    exec docker run --rm --init -u "$(id -u):$(id -g)" "${kvm[@]}" --tmpfs /work:mode=1777 --network none \
        -v "$here:/bench:ro" \
        -v "${CARGO_TARGET_DIR:-$repo/target}/$target/release/examples/read_disc:/read_disc:ro" \
        immascan-vmtest /bench/run.sh inside
fi

cd /work
part() { sed -n "/== $1/,/== $2/p" serial; }
reading() { grep -q 'pass 1 sector [1-9][0-9]\{3,\}' <(part "$1" "$2"); }
fail() { echo "VMTEST FAIL: $*"; exit 1; }

# a disc with a known name, and the same disc with sectors 1000-1009 and 8000 unreadable
mkdir files
for i in 1 2 3 4 5; do head -c 8000000 /dev/urandom >"files/photo $i.jpg"; done
genisoimage -quiet -J -R -V BENCH_DISC -o disc.iso files
sectors=$(($(stat -c %s disc.iso) / 2048))
bad_sector() { # blkdebug counts in 512 bytes
    for part in 0 1 2 3; do
        printf '[inject-error]\nevent = "read_aio"\nerrno = "5"\nsector = "%s"\n\n' $(($1 * 4 + part))
    done
}
cp disc.iso expected.bin
for s in 1000 1001 1002 1003 1004 1005 1006 1007 1008 1009 8000; do
    bad_sector $s >>damaged.conf
    dd if=/dev/zero of=expected.bin bs=2048 seek=$s count=1 conv=notrunc status=none
done
bad_sector 500 >eject.conf
cp disc.iso dvd.iso
truncate -s 800M dvd.iso # more than a CD holds: QEMU then calls it a DVD

cp -r /vm/root root
cp /bench/init root/init
cp /read_disc root/bin/
chmod 755 root/init root/bin/read_disc
(cd root && find . | cpio -o -H newc --quiet) >initrd
truncate -s 256M out.tar
touch serial

mkfifo monitor
qemu-system-x86_64 -accel kvm -accel tcg -m 1024 -display none -no-reboot -serial file:serial -monitor stdio \
    -kernel /vm/kernel -initrd initrd -append 'console=ttyS0 quiet panic=-1' \
    -drive file=blkdebug:damaged.conf:disc.iso,format=raw,if=none,id=damaged,media=cdrom,readonly=on \
    -device ide-cd,drive=damaged \
    -device virtio-scsi-pci -device scsi-cd,scsi-id=1,drive=eject -device scsi-cd,scsi-id=2,drive=unplug,id=unplugged \
    -drive file=blkdebug:eject.conf:dvd.iso,format=raw,if=none,id=eject,media=cdrom,readonly=on,throttling.bps-read=8000000 \
    -drive file=dvd.iso,format=raw,if=none,id=unplug,media=cdrom,readonly=on,throttling.bps-read=8000000 \
    -drive file=out.tar,format=raw,if=virtio <monitor >monitor.log 2>&1 &
qemu=$!
trap '' PIPE # the machine may be off before the last command
exec 3>monitor

for _ in $(seq 300); do
    # these two are slow: pull the disc out, or the whole drive, while it reads
    if [ -z "${ejected:-}" ] && reading eject empty; then
        echo 'eject -f eject' >&3
        ejected=1
    fi
    if [ -z "${unplugged:-}" ] && reading unplug readonly; then
        echo 'device_del unplugged' >&3
        unplugged=1
    fi
    grep -q '== done' serial && break
    kill -0 $qemu 2>/dev/null || break
    sleep 0.5
done
echo quit >&3 || true
wait $qemu || true
cat serial monitor.log
grep -q '== done' serial || fail "the machine did not finish"
tar xf out.tar

grep -q 'uid=10001' serial && grep -q 'CapEff:[[:space:]]*0000000000000000' serial || fail "not an ordinary user"
ids=$(grep -m1 '^drives' serial | grep -o ' id: "[^"]*"')
[ "$(sort -u <<<"$ids" | wc -l)" = 3 ] || fail "drive ids: $ids"
grep -q '"28 sense' <(part damaged eject) || fail "no read error seen"
grep -q 'not permitted' <(part damaged empty) && fail "the kernel refused a command"
grep -q '"bb Operation not permitted' <(part readonly done) || fail "speed command allowed on a read-only device file: update CLAUDE.md"
grep -q '"label":"BENCH_DISC"' <(part damaged eject) || fail "disc description"
grep -q 'outcome Done' <(part damaged eject) || fail "damaged disc not finished"
cmp out/damaged/image.bin expected.bin || fail "image differs from the disc"
map='{"v":1,"sector_bytes":2048,"sectors":'$sectors',"ranges":[[0,1000,"good"],[1000,10,"bad"],[1010,6990,"good"],[8000,1,"bad"],[8001,'$((sectors - 8001))',"good"]]}'
[ "$(cat out/damaged/map.json)" = "$map" ] || fail "map: $(cat out/damaged/map.json)"
grep -q '"media":"dvd".*"sectors":409600,"label":"BENCH_DISC".*"encrypted":false' <(part eject empty) || fail "DVD description"
grep -q 'outcome NoMedium' <(part eject empty) || fail "eject not noticed"
grep -q '"unread"' out/eject/map.json || fail "ejected too late"
grep -q '"bad"' out/eject/map.json && fail "an eject marked sectors bad"
good=$(sed 's/.*"ranges":\[\[0,\([0-9]*\),"good".*/\1/' out/eject/map.json)
cmp -n $((good * 2048)) out/eject/image.bin disc.iso || fail "image before the eject differs"
grep -q 'state Empty' <(part empty unplug) || fail "empty drive"
grep -Eq 'outcome (Device|NoMedium)' <(part unplug readonly) || fail "unplugged drive not noticed"
grep -q '"unread"' out/unplug/map.json || fail "unplugged too late"
grep -q '"bad"' out/unplug/map.json && fail "unplugging marked sectors bad"
[ "$(cat out/readonly/map.json)" = "$map" ] || fail "retry with a read-only device file"
echo "VMTEST PASS"
