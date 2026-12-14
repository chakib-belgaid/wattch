# Testbed image

A bootable Ubuntu 24.04 disk image (amd64, UEFI with Secure Boot) with
`wattch-powerd` already running, for a machine dedicated to measurement.
Every release attaches it as `wattch-testbed-X.Y.Z-amd64.img.xz`.

- `build.sh`: builds the image (`sudo packaging/testbed/build.sh`).
- `rootfs/`: files copied over the base system (units, drop-ins, boot setup).
- `data/`: the initial content of the `WATTCH` data partition.

How to flash, boot and use it: [docs/guides/testbed-image.md](../../docs/guides/testbed-image.md).
