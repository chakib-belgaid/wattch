#!/usr/bin/env bash
# Builds the Wattch system packages: one .deb, one .rpm and one .apk.
#
# Usage: packaging/build-packages.sh GLIBC_BIN_DIR MUSL_BIN_DIR [OUT_DIR]
#
#   GLIBC_BIN_DIR  release binaries linked against glibc (deb, rpm)
#   MUSL_BIN_DIR   release binaries linked statically against musl (apk)
#   OUT_DIR        where the packages go (default: target/packages)
#
# Environment:
#   PKG_VERSION  package version (default: the workspace version in Cargo.toml)
#   PKG_ARCH     amd64 or arm64 (default: this machine's)
#
# Needs nFPM on PATH (go install github.com/goreleaser/nfpm/v2/cmd/nfpm@latest)
# and objdump. See packaging/nfpm.yaml for what goes into the package.
set -euo pipefail

if [ "$#" -lt 2 ]; then
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
fi

REPO="$(cd "$(dirname "$0")/.." && pwd)"
glibc_bin="$(cd "$1" && pwd)"
musl_bin="$(cd "$2" && pwd)"
out="${3:-$REPO/target/packages}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
binaries=(wattch wattch-powerd wattch-testd wattch-mcp)

if [ -z "${PKG_VERSION:-}" ]; then
  PKG_VERSION="$(sed -n '/^\[workspace\.package\]/,/^\[/s/^version = "\(.*\)"/\1/p' "$REPO/Cargo.toml")"
fi
if [ -z "${PKG_ARCH:-}" ]; then
  case "$(uname -m)" in
    x86_64) PKG_ARCH=amd64 ;;
    aarch64 | arm64) PKG_ARCH=arm64 ;;
    *) echo "unsupported machine: $(uname -m)" >&2; exit 1 ;;
  esac
fi

for dir in "$glibc_bin" "$musl_bin"; do
  for bin in "${binaries[@]}"; do
    [ -x "$dir/$bin" ] || { echo "missing binary: $dir/$bin" >&2; exit 1; }
  done
done

# An Alpine package must not need glibc.
for bin in "${binaries[@]}"; do
  if grep -q NEEDED <<< "$(objdump -p "$musl_bin/$bin")"; then
    echo "$musl_bin/$bin is dynamically linked; the apk needs static musl binaries" >&2
    exit 1
  fi
done

# The oldest glibc the deb and rpm can run on, read from the binaries
# themselves so it follows the machine they were built on.
GLIBC_MIN="$(for bin in "${binaries[@]}"; do objdump -T "$glibc_bin/$bin"; done \
  | grep -o 'GLIBC_[0-9.]*' | sed 's/GLIBC_//' | sort -uV | tail -1)"
[ -n "$GLIBC_MIN" ] || { echo "no glibc symbol versions found in $glibc_bin" >&2; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
sed 's#/usr/local/bin/wattch-powerd#/usr/bin/wattch-powerd#' \
  "$REPO/packaging/wattch-powerd.service" > "$STAGE/wattch-powerd.service"
grep -q 'ExecStart=/usr/bin/wattch-powerd' "$STAGE/wattch-powerd.service" \
  || { echo "could not point the service file at /usr/bin" >&2; exit 1; }

export STAGE PKG_VERSION PKG_ARCH GLIBC_MIN
# Paths in nfpm.yaml are relative to the repository root.
cd "$REPO"
echo "wattch $PKG_VERSION for $PKG_ARCH, glibc >= $GLIBC_MIN"
BIN_DIR="$glibc_bin" nfpm package --config packaging/nfpm.yaml --packager deb --target "$out"
BIN_DIR="$glibc_bin" nfpm package --config packaging/nfpm.yaml --packager rpm --target "$out"
BIN_DIR="$musl_bin" nfpm package --config packaging/nfpm.yaml --packager apk --target "$out"
