#!/bin/sh
# Before removal of the .deb or .rpm. Does nothing on an upgrade.
# deb calls it as `remove` or `upgrade`, rpm with 0 (removal) or 1 (upgrade).
set -e

case "$1" in
  remove | 0) ;;
  *) exit 0 ;;
esac

[ -d /run/systemd/system ] || exit 0
systemctl disable --now wattch-powerd.socket wattch-powerd.service || true
