#!/bin/sh
# After removal of the .deb or .rpm. The `wattch` group is left in place.
set -e

[ -d /run/systemd/system ] || exit 0
systemctl daemon-reload || true
