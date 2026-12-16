#!/bin/sh
# Before removal of the .apk. Works without OpenRC installed (a container).
if command -v rc-service > /dev/null 2>&1; then
  rc-service --ifstarted wattch-powerd stop || true
  rc-update del wattch-powerd default > /dev/null 2>&1 || true
fi
exit 0
