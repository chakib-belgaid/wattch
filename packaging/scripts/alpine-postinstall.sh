#!/bin/sh
# After install of the .apk. The service is not started: on OpenRC there is no
# socket activation, so starting it would leave a root daemon running.
set -e

if ! grep -q '^wattch:' /etc/group; then
  addgroup -S wattch
fi

cat <<'MSG'
wattch: to start the daemon now and at boot, run
  rc-update add wattch-powerd default
  rc-service wattch-powerd start
MSG
