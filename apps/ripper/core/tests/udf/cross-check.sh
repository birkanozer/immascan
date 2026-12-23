#!/usr/bin/env bash
# Writes sparable-201.img.gz and lets the Linux kernel's udf driver read every UDF image the tests use, in a
# throw-away virtual machine (needs docker and /dev/kvm). Run it after a change of tests/common or of `sample()`.
#   apps/ripper/core/tests/udf/cross-check.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../../../.." && pwd)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$repo/target}"
out="$CARGO_TARGET_DIR/tmp/udf-cross-check" # where the test `write_images` writes
rm -rf "$out" && mkdir -p "$out"

docker build -q -t immascan-udf-guest - >/dev/null <<'D'
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update && apt-get install -y --no-install-recommends \
    qemu-system-x86 busybox-static cpio udftools xz-utils zstd kmod && apt-get download linux-image-amd64 \
 && apt-get install -y --no-install-recommends --download-only linux-image-amd64 \
 && dpkg -x /var/cache/apt/archives/linux-image-6*.deb /kernel && rm -rf /var/lib/apt/lists/*
D

# guest DISKS... <script: runs `script` as init, the disks are /dev/vda and so on
guest() {
    docker run --rm -i --device /dev/kvm --group-add "$(stat -c %g /dev/kvm)" -u "$(id -u):$(id -g)" \
        -v "$out:$out" -w "$out" immascan-udf-guest bash -euc '
        root=$(mktemp -d); mkdir -p $root/{bin,dev,proc,mnt,src}; cp /bin/busybox $root/bin
        for applet in sh mount umount insmod find sort sha256sum cp rm sync poweroff cd echo sed; do ln -s busybox $root/bin/$applet; done
        modules=(/kernel/usr/lib/modules/* /kernel/lib/modules/*); base=${modules[0]}; [ -d $base ] || base=${modules[1]}
        {   echo "#!/bin/sh"; echo echo; echo "mount -t proc proc /proc; mount -t devtmpfs dev /dev"
            for m in virtio virtio_ring virtio_pci_legacy_dev virtio_pci_modern_dev virtio_pci virtio_blk crc-itu-t cdrom udf; do
                f=$(find $base -name "$m.ko*" | head -1); [ -n "$f" ] || continue
                case $f in *.xz) xz -dc $f ;; *.zst) zstd -dqc $f ;; *) cat $f ;; esac >$root/$m.ko
                echo "insmod /$m.ko"
            done
            cat; echo "poweroff -f"; } >$root/init
        chmod +x $root/init; [ -d tree ] && cp -r tree $root/src
        (cd $root && find . | cpio -o -H newc --quiet) >/tmp/initrd
        disks=(); for d in "$@"; do disks+=(-drive "file=$d,format=raw,if=virtio"); done
        exec timeout 120 qemu-system-x86_64 -accel kvm -m 512 -nographic -no-reboot -kernel /kernel/boot/vmlinuz-* \
            -initrd /tmp/initrd -append "console=ttyS0 quiet panic=-1 iocharset=utf8" "${disks[@]}"
    ' guest "$@" | tr -d '\r'
}

write_images() {
    "$repo/scripts/cargo.sh" test -q -p ripper-core --test index write_images -- --ignored >/dev/null
}
write_images
truncate -s 8M "$out/sparable.img"
docker run --rm -u "$(id -u):$(id -g)" -v "$out:$out" -w "$out" immascan-udf-guest \
    /usr/sbin/mkudffs -b 2048 -m cdrw -r 2.01 -l TEST sparable.img >/dev/null
guest sparable.img <<'S'
mount -t udf -o iocharset=utf8 /dev/vda /mnt || echo MOUNT FAILED
echo gone >/mnt/gone.txt
cp -r /src/tree/* /mnt/ && rm /mnt/gone.txt && sync && umount /mnt && echo FILLED
S
gzip -9nc "$out/sparable.img" >"$here/sparable-201.img.gz"
ls -l "$here/sparable-201.img.gz"

mkdir "$out/filled"
write_images
images=(vat150 vat201 metadata250 sparable201)
result="$(guest "${images[@]/%/.img}" <<'S'
for d in a b c d; do
    echo "DISK $d"
    mount -t udf -o ro,iocharset=utf8 /dev/vd$d /mnt || echo MOUNT FAILED
    cd /mnt; find . -type f -exec sha256sum {} + | sort -k 2; cd /; umount /mnt
done
echo END
S
)"
status=0
for i in "${!images[@]}"; do
    disk="$(printf '%b' "\\x$((61 + i))")"
    kernel="$(sed -n "/^DISK $disk$/,/^\(DISK .\|END\)$/p" <<<"$result" | grep -E '^[0-9a-f]{64}  ' || true)"
    wanted="$(cd "$out/${images[i]}" && find . -type f -exec sha256sum {} + | LC_ALL=C sort -k 2)"
    if [ "$(LC_ALL=C sort -k 2 <<<"$kernel")" = "$wanted" ]; then
        echo "${images[i]}: the kernel reads the same $(wc -l <<<"$wanted") files"
    else
        echo "${images[i]}: DIFFERENT"; status=1
        diff <(LC_ALL=C sort -k 2 <<<"$kernel") - <<<"$wanted" | head -5 || true
        grep -iE 'udf|fail' <<<"$result" | head -20 || true
    fi
done
exit $status
