---
title: Testbed image
sidebar_label: Testbed image
description: Boot a dedicated measurement machine from a USB stick with Ubuntu 24.04 and wattch-powerd already installed and running.
---

The testbed image is a bootable disk image for a machine you dedicate to
measurement. Write it to a USB stick, put your SSH key on the stick, boot
from it, and `wattch-powerd` is already running with the `linux-rapl`
backend, readable by the `wattch` user. Nothing is installed on the
machine's own disks, so you can borrow a desktop for an evening of runs and
give it back unchanged.

It is the image behind Wattch's own lab machine, minus the lab's
experiment runner.

## What is inside

| What | Details |
| --- | --- |
| OS | Ubuntu 24.04 (noble), amd64, UEFI with Secure Boot (Canonical-signed shim, GRUB and HWE kernel) |
| Wattch | `wattch-powerd`, `wattch`, `wattch-testd`, `wattch-mcp` from the same release, in `/usr/local/bin` |
| Daemon | `wattch-powerd.socket` enabled: `/run/wattch/wattch-powerd.sock`, open to the `wattch` user only |
| Tools | `perf` (`linux-tools`), `stress-ng`, `msr-tools`, `lm-sensors`, `dmidecode`, `htop`, `git`, Python 3 |
| Quiet by default | no automatic package updates (`apt-daily`, `unattended-upgrades` off), persistent journal capped at 200 MB |
| Provenance | `/usr/share/wattch-testbed/wattch-version.txt` (source version, commit, SHA-256 of each binary) and `kernel-packages.txt` |

The disk has three partitions: the EFI system partition, the root file
system (`wattch-root`, ext4, 5 GiB) and a FAT32 data partition labelled
`WATTCH` that any computer can read. The data partition holds your SSH key
and settings, and is mounted on the testbed at `/data`.

## Get the image

Every release attaches `wattch-testbed-X.Y.Z-amd64.img.xz` and its
`.sha256` to the [GitHub Release](https://github.com/chakib-belgaid/wattch/releases/latest).
It is a 7 GiB disk once decompressed, so it fits an "8 GB" stick.

```bash
sha256sum -c wattch-testbed-*-amd64.img.xz.sha256
```

Write it with [balenaEtcher](https://etcher.balena.io/) (any OS, reads
`.xz` directly), or on Linux:

```bash
xz -dc wattch-testbed-*-amd64.img.xz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress
```

`/dev/sdX` is the whole stick, not a partition. Check it with `lsblk` first:
`dd` overwrites whatever you point it at.

## Prepare the stick

After writing, unplug and replug the stick. A volume named `WATTCH` appears.

1. Put your SSH public key (for example the content of
   `~/.ssh/id_ed25519.pub`) in `ssh/authorized_keys`, one key per line.
2. For Wi-Fi, set `ssid` and `password` under `[wifi]` in `config.toml`.
   Ethernet needs nothing.

The testbed reads both at every boot, so you can change them later the same
way.

## Boot and measure

Boot the machine from the stick with its firmware's one-time boot menu
(often F12, F11 or F8). The console logs in by itself and shows the IP
address. From another computer on the same network:

```bash
ssh wattch@wattch-testbed.local
```

```bash
wattch sources
```

```bash
wattch capture --duration-ms 5000 --out /data/runs
```

Captures written under `/data` can be read on any computer once the stick is
back. The clients work as anywhere else; for example, install `pywattch` in a
virtual environment and use the [Python client](./python-client.md).

### If Secure Boot refuses the stick

Firmware and Windows updates revoke old bootloaders, so the message tells you
what to do:

- `SBAT self-check failed`: the stick carries an old shim. The 0.6.2 image
  does; write a newer image.
- `Verification failed: (0x1A) Security Violation`: the machine can require a
  newer GRUB than Ubuntu 24.04 ships. Turn Secure Boot off for the session.
  If Windows on that machine uses BitLocker, have its recovery key at hand
  first: changing Secure Boot can make Windows ask for it.

## Defaults to know about

- **The `wattch` user is root-equivalent.** It has no password, logs in with
  SSH keys only, and has passwordless `sudo`. The local console logs in as
  `wattch` automatically, so anyone at the keyboard has root. Treat the
  testbed as a dedicated machine.
- **Other disks are read-only.** At boot, every disk except the stick is set
  read-only, so a run cannot damage the machine's own OS. This is an accident
  guard, not security: `sudo blockdev --setrw /dev/nvme0n1` undoes it, and
  `read_only_others = false` under `[disks]` in `config.toml` turns it off.
- **RAPL access is granted to `wattch` only.** The socket grant (group
  `wattch`, `--allow-uid 1000`) lives in drop-ins under
  `/etc/systemd/system/wattch-powerd.service.d/` and `wattch-powerd.socket.d/`.
  RAPL readings are a side channel (see
  [Running wattch-powerd](../powerd.md#privilege-model)); on a dedicated
  machine that is the point.
- **The backend is `linux-rapl`.** On a machine without RAPL (or in a virtual
  machine) the daemon exits and `systemctl status wattch-powerd` says why. To
  use another backend, change `--backend` in
  `/etc/systemd/system/wattch-powerd.service.d/10-testbed.conf`, then
  `sudo systemctl daemon-reload && sudo systemctl restart wattch-powerd`.

## What it does not do

- No experiment runner: the image boots to a shell. Scheduling runs, repeats
  and cooldowns is up to your scripts.
- amd64 only. There is no Arm image.
- No automatic updates. `sudo apt update && sudo apt upgrade` works when you
  want them; note the kernel version in your results when it changes.

## Build it yourself

The build script is
[`packaging/testbed/build.sh`](https://github.com/chakib-belgaid/wattch/tree/main/packaging/testbed).
It needs Linux, root, `debootstrap`, `dosfstools`, `mtools`, `gdisk` and about
8 GB of scratch space, and uses no loop devices, so it also runs in a
privileged container.

```bash
cargo build --release -p wattch-powerd -p wattch-cli -p wattch-testd -p wattch-mcp
```

```bash
sudo apt-get install debootstrap dosfstools mtools gdisk
```

```bash
sudo packaging/testbed/build.sh
```

The image lands in `target/testbed/wattch-testbed.img`. `WATTCH_BIN_DIR`
picks other binaries (for example a release archive's `bin/`), and
`IMG_SIZE_GB` / `ROOT_SIZE_GB` change the disk and root sizes; the data
partition takes the rest.

In CI, `.github/workflows/testbed-image.yml` builds the image. `ci.yml` calls
it for pull requests that change it, and the release workflow builds it from the
release's own binaries and attaches it to the GitHub Release.
