#!/usr/bin/env bash
# Installs each package from packaging/build-packages.sh on its distribution,
# measures through the installed daemon, and removes the package again.
#
# Usage: packaging/test-packages.sh [PACKAGE_DIR]   (default: target/packages)
#
# Needs Docker and the right to run privileged containers.
#
#   .deb, .rpm  a container that boots systemd: the socket must be enabled
#               after the install, the first client must start the daemon,
#               and a user who was granted nothing must be refused.
#   .apk        an Alpine container: the daemon is started through its OpenRC
#               service.
#
# The machine has no energy counters, so the daemon runs its synthetic
# backend. Everything else is what the package installed.
#
# Environment: DEB_IMAGE, RPM_IMAGE, APK_IMAGE choose other distributions.
set -euo pipefail

dir="$(cd "${1:-target/packages}" && pwd)"
DEB_IMAGE="${DEB_IMAGE:-debian:12}"
RPM_IMAGE="${RPM_IMAGE:-fedora:latest}"
APK_IMAGE="${APK_IMAGE:-alpine:latest}"

container="wattch-package-test-$$"
cleanup() { docker rm -f "$container" > /dev/null 2>&1 || true; }
trap cleanup EXIT

# Runs inside the systemd container once the package is installed.
read -r -d '' systemd_checks << 'CHECKS' || true
test "$(systemctl is-enabled wattch-powerd.socket)" = enabled
test "$(systemctl is-active wattch-powerd.socket)" = active
# Socket activation: nothing privileged runs until a client connects.
test "$(systemctl is-active wattch-powerd.service || true)" = inactive
grep -q '^wattch:' /etc/group
wattch version

# No RAPL here: swap the backend and drop the powercap path it protects.
mkdir -p /etc/systemd/system/wattch-powerd.service.d
printf '[Service]\nReadOnlyPaths=\nExecStart=\nExecStart=/usr/bin/wattch-powerd --backend synthetic --node-id test\n' \
  > /etc/systemd/system/wattch-powerd.service.d/test.conf
systemctl daemon-reload

wattch sources | head -n 3
test "$(systemctl is-active wattch-powerd.service)" = active
if systemd-run --quiet --wait --pipe --uid=nobody wattch sources > /dev/null 2>&1; then
  echo "a user who was granted nothing reached the daemon" >&2
  exit 1
fi
CHECKS

read -r -d '' removed_checks << 'CHECKS' || true
test ! -e /usr/bin/wattch
test ! -e /usr/lib/systemd/system/wattch-powerd.socket
test "$(systemctl is-active wattch-powerd.socket || true)" != active
CHECKS

# systemd_leg IMAGE PREPARE INSTALL REMOVE
#   PREPARE runs while the image is built and must install systemd.
systemd_leg() {
  local image=$1 prepare=$2 install=$3 remove=$4
  echo "::group::$image (systemd)"
  docker build --quiet --tag "$container" - << EOF
FROM $image
RUN $prepare
CMD ["/sbin/init"]
EOF
  docker run --detach --name "$container" --privileged --cgroupns=host \
    --tmpfs /run --tmpfs /run/lock -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
    -v "$dir:/packages:ro" "$container" > /dev/null
  local state=""
  for _ in $(seq 60); do
    state="$(docker exec "$container" systemctl is-system-running 2> /dev/null || true)"
    case "$state" in running | degraded) break ;; esac
    sleep 1
  done
  case "$state" in
    running | degraded) ;;
    *) echo "systemd did not come up in $image (state: ${state:-none})" >&2; exit 1 ;;
  esac
  docker exec "$container" sh -euc "$install
$systemd_checks
$remove
$removed_checks"
  cleanup
  docker rmi --force "$container" > /dev/null
  echo "::endgroup::"
}

systemd_leg "$DEB_IMAGE" \
  "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq systemd systemd-sysv > /dev/null" \
  "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq /packages/wattch_*.deb > /dev/null" \
  "DEBIAN_FRONTEND=noninteractive apt-get remove -y -qq wattch > /dev/null"

# The package's own dependencies (glibc, libgcc) are in the base image, so the
# install itself needs no repository.
systemd_leg "$RPM_IMAGE" \
  "dnf install -y -q systemd" \
  "dnf install -y -q --disablerepo='*' /packages/wattch-*.rpm" \
  "dnf remove -y -q --disablerepo='*' wattch"

echo "::group::$APK_IMAGE (OpenRC)"
docker run --rm -v "$dir:/packages:ro" "$APK_IMAGE" sh -euc '
apk add --quiet --no-network --allow-untrusted /packages/wattch_*.apk
grep -q "^wattch:" /etc/group
wattch version

apk add --no-cache --quiet openrc
# OpenRC is not running in a container; this is the least it needs to start
# one service.
mkdir -p /run/openrc && touch /run/openrc/softlevel
sed -i "s/--backend linux-rapl/--backend synthetic/" /etc/conf.d/wattch-powerd
rc-service wattch-powerd start
for _ in $(seq 50); do [ -S /run/wattch/wattch-powerd.sock ] && break; sleep 0.1; done
wattch sources | head -n 3
rc-service wattch-powerd stop

apk del --quiet wattch
test ! -e /usr/bin/wattch
test ! -e /etc/init.d/wattch-powerd
'
echo "::endgroup::"

echo "all three packages install, run and remove cleanly"
