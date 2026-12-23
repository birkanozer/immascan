# QEMU, a Debian kernel and a tiny root file system for run.sh and agent.py. Never shipped.
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update && apt-get install -y --no-install-recommends \
      qemu-system-x86 busybox-static cpio e2fsprogs genisoimage kmod libarchive13t64 xz-utils \
 && cd /tmp && kernel=$(apt-cache depends linux-image-amd64 | sed -n 's/.*Depends: \(linux-image-6[^ ]*\).*/\1/p') \
 && apt-get download "$kernel" && dpkg-deb -x ./*.deb /tmp/k && rm -rf /var/lib/apt/lists/* ./*.deb \
 && mkdir -p /vm/root/bin /vm/root/lib && mv /tmp/k/boot/vmlinuz-* /vm/kernel && cp /bin/busybox /vm/root/bin/ \
 && version=$(ls /tmp/k/usr/lib/modules) && ln -s usr/lib /tmp/k/lib && depmod -b /tmp/k "$version" \
 # the drivers of the emulated drives, the disks and the network card, in loading order
 && for m in ata_piix virtio_pci virtio_blk virtio_scsi virtio_net sr_mod ext4; do \
      modprobe -d /tmp/k -S "$version" --show-depends "$m" | sed -n 's/^insmod //p'; \
    done | awk '!seen[$1]++ {print $1}' > /tmp/list \
 && while read -r m; do \
      f=$(basename "$m" .xz); xz -dc "$m" > "/vm/root/lib/$f"; echo "/lib/$f" >> /vm/root/lib/order; \
    done < /tmp/list && rm -rf /tmp/k /tmp/list
