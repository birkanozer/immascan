# For run.sh and wintest/vm.sh, in the current folder: disc.iso, damaged.conf (QEMU's errors), and as $map and expected.bin
# what a read of it must give.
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
map='{"v":1,"sector_bytes":2048,"sectors":'$sectors',"ranges":[[0,1000,"good"],[1000,10,"bad"],[1010,6990,"good"],[8000,1,"bad"],[8001,'$((sectors - 8001))',"good"]]}'
