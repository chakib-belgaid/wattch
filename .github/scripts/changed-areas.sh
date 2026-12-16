#!/usr/bin/env bash
# Decides which CI suites a change can break.
#
# Reads changed paths on stdin, one per line, and prints one `area=true|false`
# line per area, in the form GITHUB_OUTPUT takes. ALL=true turns every area on
# except `testbed` and `packages` (a manual run, or a diff that could not be
# computed).
#
# This file is the only place that maps paths to suites. A path that matches
# nothing below (README.md, AGENTS.md, LICENSE, justfile) runs no suite.
set -euo pipefail

rust=false       # the Rust workspace
testd=false      # what the clients' integration tests run against
python=false     # clients/python
plugins=false    # plugins/python, which import pywattch
go=false
java=false
javascript=false
vscode=false
docs=false
testbed=false    # the bootable disk image: slow, only when its own files change
packages=false   # the .deb, .rpm and .apk: release builds, only when packaging changes
workflows=false  # lint the workflow files
all=${ALL:-false}

while IFS= read -r path; do
  [ -n "$path" ] || continue

  case "$path" in
    .github/workflows/ci.yml | .github/scripts/changed-areas.sh) all=true ;;
  esac
  case "$path" in
    .github/workflows/testbed-image.yml | packaging/testbed/* | \
      packaging/wattch-powerd.service | packaging/wattch-powerd.socket)
      testbed=true
      ;;
  esac
  case "$path" in
    packaging/testbed/* | packaging/rapl-fixture/*) ;;
    .github/workflows/packages.yml | packaging/*) packages=true ;;
  esac

  case "$path" in
    .github/*) workflows=true ;;

    crates/wattch-core/* | crates/wattch-protocol/* | crates/wattch-daemon/* | \
      crates/wattch-testd/* | examples/scenarios/* | Cargo.toml | Cargo.lock)
      rust=true
      testd=true
      ;;
    crates/* | proto/* | examples/*) rust=true ;;

    clients/python/*)
      python=true
      plugins=true
      ;;
    plugins/python/*) plugins=true ;;
    clients/go/*) go=true ;;
    clients/java/*) java=true ;;
    clients/javascript/*) javascript=true ;;
    editors/*) vscode=true ;;

    docs/* | website/*) docs=true ;;
  esac
done

if [ "$all" = true ]; then
  rust=true testd=true plugins=true vscode=true docs=true workflows=true
fi
# Every client talks to wattch-testd in its integration tests.
if [ "$testd" = true ]; then
  python=true go=true java=true javascript=true
fi

need_testd=false
for client in "$python" "$go" "$java" "$javascript"; do
  if [ "$client" = true ]; then need_testd=true; fi
done

cat <<EOF
rust=$rust
need_testd=$need_testd
python=$python
plugins=$plugins
go=$go
java=$java
javascript=$javascript
vscode=$vscode
docs=$docs
testbed=$testbed
packages=$packages
workflows=$workflows
EOF
