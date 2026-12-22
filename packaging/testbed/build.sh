#!/usr/bin/env bash
# Build the Wattch testbed: a bootable disk image (Ubuntu 24.04, UEFI with
# Secure Boot, amd64) with wattch-powerd, wattch, wattch-testd and wattch-mcp
# installed and the daemon socket open to the "wattch" login user.
#
# Needs: Linux, root, debootstrap, dosfstools, mtools, gdisk (sgdisk),
# e2fsprogs >= 1.43. No loop devices and no mounts of the image: filesystems
# are built from directories (mkfs.ext4 -d, mtools) and placed into the GPT
# image with dd, so it also runs inside a privileged container.
#
# Usage: sudo packaging/testbed/build.sh [OUTPUT_IMG]
#        (default: target/testbed/wattch-testbed.img)
# Env:   WATTCH_BIN_DIR  directory holding the four binaries
#                        (default: target/release; build them first)
#        IMG_SIZE_GB (default 7, fits an "8 GB" stick), ROOT_SIZE_GB (default 5),
#        MIRROR, SUITE, WORK (scratch directory, about 8 GB)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
OUT="${1:-$REPO/target/testbed/wattch-testbed.img}"
BIN_DIR="${WATTCH_BIN_DIR:-$REPO/target/release}"
SUITE="${SUITE:-noble}"
MIRROR="${MIRROR:-http://archive.ubuntu.com/ubuntu}"
IMG_SIZE_GB="${IMG_SIZE_GB:-7}"
ROOT_SIZE_GB="${ROOT_SIZE_GB:-5}"
ESP_MB=256
WORK="${WORK:-$REPO/target/testbed/build}"
ROOTFS="$WORK/rootfs"
BINARIES=(wattch-powerd wattch wattch-testd wattch-mcp)

log() { printf '\n[build] %s\n' "$*"; }
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)"; exit 1; }
for t in debootstrap mkfs.ext4 mkfs.vfat mcopy mmd sgdisk; do
  command -v "$t" >/dev/null || { echo "missing tool: $t"; exit 1; }
done
for b in "${BINARIES[@]}"; do
  [ -x "$BIN_DIR/$b" ] || { echo "missing binary: $BIN_DIR/$b (set WATTCH_BIN_DIR)"; exit 1; }
done
[ "$(uname -m)" = x86_64 ] || echo "warning: building amd64 on $(uname -m); needs binfmt/qemu"

mkdir -p "$WORK" "$(dirname "$OUT")"

cleanup() {
  for m in dev/pts dev proc sys run; do
    mountpoint -q "$ROOTFS/$m" 2>/dev/null && umount -l "$ROOTFS/$m" || true
  done
}
trap cleanup EXIT

# ---------------------------------------------------------------- 1. base system
if [ ! -f "$ROOTFS/.debootstrap-done" ]; then
  log "debootstrap $SUITE from $MIRROR"
  rm -rf "$ROOTFS"
  debootstrap --arch=amd64 --variant=minbase --components=main,universe \
    "$SUITE" "$ROOTFS" "$MIRROR"
  touch "$ROOTFS/.debootstrap-done"
fi

mount --bind /dev "$ROOTFS/dev"; mount --bind /dev/pts "$ROOTFS/dev/pts"
mount -t proc proc "$ROOTFS/proc"; mount -t sysfs sys "$ROOTFS/sys"
mount -t tmpfs tmpfs "$ROOTFS/run"

cat > "$ROOTFS/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main universe
deb $MIRROR $SUITE-updates main universe
deb $MIRROR $SUITE-security main universe
EOF
# Keep a resolver inside the chroot during the build.
rm -f "$ROOTFS/etc/resolv.conf"; cp -L /etc/resolv.conf "$ROOTFS/etc/resolv.conf"
# No service starts inside the chroot; the bootloader is assembled below.
printf '#!/bin/sh\nexit 101\n' > "$ROOTFS/usr/sbin/policy-rc.d"; chmod +x "$ROOTFS/usr/sbin/policy-rc.d"

PKGS=(
  # Kernel and firmware (Realtek/Intel NICs and Wi-Fi need linux-firmware).
  # The HWE kernel follows newer CPUs' RAPL and powercap support.
  linux-image-generic-hwe-24.04 linux-tools-generic-hwe-24.04 linux-firmware initramfs-tools
  systemd-sysv systemd-resolved udev kmod sudo
  # network and remote access
  netplan.io wpasupplicant iproute2 openssh-server avahi-daemon libnss-mdns
  ca-certificates curl rsync
  # measurement and load
  python3 stress-ng msr-tools dmidecode lm-sensors util-linux
  # quality of life
  less vim-tiny htop git pciutils usbutils
)
log "installing packages"
printf 'do_symlinks = yes\nlink_in_boot = yes\n' > "$ROOTFS/etc/kernel-img.conf"
chroot "$ROOTFS" /usr/bin/env DEBIAN_FRONTEND=noninteractive bash -euc "
  apt-get update -qq
  # Signed bootloader files are only downloaded and extracted (not installed),
  # so no grub hooks ever run against the build machine.
  rm -rf /tmp/bl && mkdir -p /tmp/bl && cd /tmp/bl && apt-get download -qq shim-signed grub-efi-amd64-signed
  apt-get install -y -qq --no-install-recommends ${PKGS[*]}
  apt-get clean
"

# ---------------------------------------------------------------- 2. configure
log "configuring system"
# Overlay files: root-owned with normal modes, whatever the checkout's owner/umask.
( cd "$HERE/rootfs" && find . -type f ) | while read -r f; do
  install -D -o root -g root -m 0644 "$HERE/rootfs/$f" "$ROOTFS/$f"
done
chmod 0440 "$ROOTFS/etc/sudoers.d/wattch"
chmod 0600 "$ROOTFS/etc/netplan/01-ethernet.yaml"
chmod 0755 "$ROOTFS/usr/local/sbin/wattch-testbed-setup"

log "installing wattch from $BIN_DIR"
for b in "${BINARIES[@]}"; do
  install -o root -g root -m 0755 "$BIN_DIR/$b" "$ROOTFS/usr/local/bin/$b"
done
install -o root -g root -m 0644 "$REPO/packaging/wattch-powerd.service" \
  "$REPO/packaging/wattch-powerd.socket" "$ROOTFS/etc/systemd/system/"
mkdir -p "$ROOTFS/usr/share/wattch-testbed"
# Provenance: which source and which exact binaries this image carries.
{
  echo "wattch $(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO/Cargo.toml" | head -1), $("$ROOTFS/usr/local/bin/wattch" version)"
  echo "source commit $(git -c safe.directory="$REPO" -C "$REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
  ( cd "$ROOTFS/usr/local/bin" && sha256sum "${BINARIES[@]}" )
} > "$ROOTFS/usr/share/wattch-testbed/wattch-version.txt"
cat "$ROOTFS/usr/share/wattch-testbed/wattch-version.txt"

echo wattch-testbed > "$ROOTFS/etc/hostname"
printf '127.0.0.1 localhost\n127.0.1.1 wattch-testbed\n' > "$ROOTFS/etc/hosts"
cat > "$ROOTFS/etc/fstab" <<'EOF'
LABEL=wattch-root  /          ext4  defaults,noatime                                       0 1
LABEL=WATTCH-ESP   /boot/efi  vfat  umask=0077,nofail,x-systemd.device-timeout=10s          0 2
LABEL=WATTCH       /data      vfat  uid=1000,gid=1000,umask=0022,flush,nofail,x-systemd.device-timeout=10s 0 2
EOF
mkdir -p "$ROOTFS/boot/efi" "$ROOTFS/data"

chroot "$ROOTFS" bash -euc '
  id wattch >/dev/null 2>&1 || useradd -m -u 1000 -U -s /bin/bash -G sudo,adm wattch
  passwd -l wattch >/dev/null              # no password: SSH keys only
  ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf.new
  systemctl enable systemd-networkd systemd-resolved avahi-daemon ssh.socket \
                   wattch-testbed-setup.service wattch-powerd.socket >/dev/null
  # No background package updates while measuring.
  systemctl disable apt-daily.timer apt-daily-upgrade.timer motd-news.timer 2>/dev/null || true
  systemctl mask    unattended-upgrades.service 2>/dev/null || true
  # Fresh SSH host keys are generated on first boot by wattch-testbed-setup.
  rm -f /etc/ssh/ssh_host_*
  update-initramfs -c -k all >/dev/null 2>&1 || update-initramfs -u -k all
'
log "installed kernels: $(ls "$ROOTFS"/boot/vmlinuz-* | xargs -n1 basename | tr '\n' ' ')"
chroot "$ROOTFS" dpkg-query -W -f='${Package} ${Version}\n' 'linux-image-*' 'linux-tools-*' 'linux-modules-*' \
  > "$ROOTFS/usr/share/wattch-testbed/kernel-packages.txt" || true
cat "$ROOTFS/usr/share/wattch-testbed/kernel-packages.txt"
rm -f "$ROOTFS/usr/sbin/policy-rc.d"
mv -f "$ROOTFS/etc/resolv.conf.new" "$ROOTFS/etc/resolv.conf"
cleanup

# ---------------------------------------------------------------- 3. bootloader (signed shim + grub)
log "assembling EFI system partition"
BL="$WORK/bootloader"; rm -rf "$BL"; mkdir -p "$BL"
mv "$ROOTFS"/tmp/bl/*.deb "$BL/"; rm -rf "$ROOTFS/tmp/bl"
for d in "$BL"/*.deb; do dpkg-deb -x "$d" "$BL/x"; done
# Kernel/initrd symlinks used by grub.cfg
( cd "$ROOTFS/boot"
  [ -e vmlinuz ]    || ln -sf "$(ls vmlinuz-* | sort -V | tail -1)" vmlinuz
  [ -e initrd.img ] || ln -sf "$(ls initrd.img-* | sort -V | tail -1)" initrd.img )
# The package ships two signed shims: .latest, and .previous, an old one (15.4) that
# SBAT revocations refuse. Windows installs those, so name the file: a glob can pick .previous.
SHIM="$BL/x/usr/lib/shim/shimx64.efi.signed.latest"
MM="$(ls "$BL"/x/usr/lib/shim/mmx64.efi* | head -1)"
GRUB="$BL/x/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed"
for f in "$SHIM" "$MM" "$GRUB"; do [ -f "$f" ] || { echo "bootloader file missing: $f"; exit 1; }; done

# console=ttyS0 as well as tty0: a VM or a serial line also shows the boot.
cat > "$BL/grub.cfg" <<'EOF'
set timeout=3
set default=0
search --no-floppy --label --set=root wattch-root
menuentry "wattch-testbed" {
  linux  /boot/vmlinuz root=LABEL=wattch-root ro rootwait quiet console=ttyS0,115200 console=tty0
  initrd /boot/initrd.img
}
menuentry "wattch-testbed (verbose boot)" {
  linux  /boot/vmlinuz root=LABEL=wattch-root ro rootwait console=ttyS0,115200 console=tty0
  initrd /boot/initrd.img
}
EOF

# ---------------------------------------------------------------- 4. filesystem images
ESP_IMG="$WORK/esp.vfat"; ROOT_IMG="$WORK/root.ext4"; DATA_IMG="$WORK/data.vfat"
DATA_MB=$(( IMG_SIZE_GB*1024 - ROOT_SIZE_GB*1024 - ESP_MB - 4 ))

log "ESP ($ESP_MB MiB)"
rm -f "$ESP_IMG"; mkfs.vfat -C -F 32 -n WATTCH-ESP "$ESP_IMG" $((ESP_MB*1024)) >/dev/null
export MTOOLS_SKIP_CHECK=1
mmd -i "$ESP_IMG" ::/EFI ::/EFI/BOOT ::/EFI/ubuntu
mcopy -i "$ESP_IMG" "$SHIM" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$ESP_IMG" "$GRUB" ::/EFI/BOOT/grubx64.efi
mcopy -i "$ESP_IMG" "$MM"   ::/EFI/BOOT/mmx64.efi
mcopy -i "$ESP_IMG" "$BL/grub.cfg" ::/EFI/BOOT/grub.cfg
mcopy -i "$ESP_IMG" "$BL/grub.cfg" ::/EFI/ubuntu/grub.cfg   # signed grub may look here

log "root filesystem (${ROOT_SIZE_GB} GiB)"
rm -f "$ROOT_IMG"
mv "$ROOTFS/.debootstrap-done" "$WORK/.debootstrap-done"
mkfs.ext4 -q -F -L wattch-root -d "$ROOTFS" "$ROOT_IMG" "${ROOT_SIZE_GB}G"
mv "$WORK/.debootstrap-done" "$ROOTFS/.debootstrap-done"

log "data partition (${DATA_MB} MiB, FAT32, label WATTCH)"
rm -f "$DATA_IMG"; mkfs.vfat -C -F 32 -n WATTCH "$DATA_IMG" $((DATA_MB*1024)) >/dev/null
mcopy -i "$DATA_IMG" -s "$HERE"/data/* ::/

# ---------------------------------------------------------------- 5. disk image
log "GPT disk image ${IMG_SIZE_GB} GiB -> $OUT"
rm -f "$OUT"; truncate -s "${IMG_SIZE_GB}G" "$OUT"
sgdisk -Z "$OUT" >/dev/null
sgdisk -n 1:1MiB:+${ESP_MB}MiB -t 1:ef00 -c 1:WATTCH-ESP \
       -n 2:0:+${ROOT_SIZE_GB}GiB -t 2:8304 -c 2:wattch-root \
       -n 3:0:+${DATA_MB}MiB -t 3:0700 -c 3:WATTCH "$OUT" >/dev/null
put() { # partnum image
  local start; start=$(sgdisk -i "$1" "$OUT" | awk '/First sector/{print $3}')
  dd if="$2" of="$OUT" bs=1M seek=$(( start*512/1048576 )) conv=notrunc,sparse status=none
}
put 1 "$ESP_IMG"; put 2 "$ROOT_IMG"; put 3 "$DATA_IMG"
sgdisk -v "$OUT" | tail -1
log "done: $OUT"
ls -lhs "$OUT"
