#!/bin/sh
# After install or upgrade of the .deb or .rpm.
# deb calls it as `configure [old-version]`, rpm with 1 (install) or 2 (upgrade).
set -e

first_install=false
case "$1" in
  configure) [ -n "$2" ] || first_install=true ;;
  1) first_install=true ;;
esac

# The group exists so an administrator can grant it access. Nobody is added to
# it and the socket stays root-only until they do.
if ! getent group wattch > /dev/null 2>&1; then
  groupadd --system wattch
fi

# Not running under systemd (a container, a chroot): nothing to start.
[ -d /run/systemd/system ] || exit 0

systemctl daemon-reload
if [ "$first_install" = true ]; then
  # Socket activation: the daemon itself starts on the first connection.
  systemctl enable --now wattch-powerd.socket
else
  # Pick up the new binary if the daemon is running. An administrator who
  # disabled the socket keeps it disabled.
  systemctl try-restart wattch-powerd.service
fi
