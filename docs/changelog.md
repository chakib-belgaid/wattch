---
title: Changelog
sidebar_label: Changelog
description: What changed in each Wattch release, newest first, with the protocol version each release speaks.
toc_max_heading_level: 2
---

Every notable change to Wattch, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

How versions work:

- **One version for everything.** The daemons, the CLI, `wattch-mcp`, the
  Python, Java, JavaScript and Go clients and the VS Code extension are
  released together under the same version. See
  [Releasing](development/releasing.md).
- **The protocol has its own version.** Each release below names the protocol
  it speaks. A live session needs the client and the daemon on the same
  protocol `major.minor`, so upgrade both together when it changes. Raw traces
  from older protocols stay readable offline
  ([Compatibility](protocol-v0.md#compatibility)).
- **Before 1.0, a minor release may break things.** Breaking changes are
  listed under **Changed** and start with **Breaking:**.

## Unreleased

## 0.6.3 — 2026-12-17

Protocol 0.4.0 (unchanged).
[Release](https://github.com/chakib-belgaid/wattch/releases/tag/v0.6.3) ·
[Diff](https://github.com/chakib-belgaid/wattch/compare/v0.6.2...v0.6.3)

### Added

- Impact estimator: a null validation harness,
  `python -m pywattch.impact.validation`. It runs no-op targets and A/A
  comparisons under controlled background load, logs each raw observation,
  and scores bias, uncertainty coverage and confident-but-wrong `VALID`
  records. `replay` re-scores a saved log with a different estimator or
  model. See [Impact estimator](guides/impact-estimator.md#null-validation-harness).
- Website: the navigation bar shows the current release number, linked to
  this changelog.

### Changed

- Website: the homepage architecture map follows the 0.6 data flow. The
  unprivileged side is split into **Clients**, which read samples over the
  protocol, and **Results and tools**, which take the energy record after
  the run.

### Fixed

- The testbed image boots again with Secure Boot on machines that installed
  the 2024 bootloader revocations (Windows Update ships them). The 0.6.2
  image carried an old signed shim (15.4), and those machines stop with
  `SBAT self-check failed`. The image now carries the current one (15.8).

## 0.6.2 — 2026-12-16

Protocol 0.4.0 (unchanged). Version 0.6.1 was skipped: its tag pointed at a
commit whose packages still said 0.6.0, so the version check stopped the run
and nothing was published under it.
[Release](https://github.com/chakib-belgaid/wattch/releases/tag/v0.6.2) ·
[Diff](https://github.com/chakib-belgaid/wattch/compare/v0.6.0...v0.6.2)

### Added

- This changelog, linked from the navigation bar and from the release number
  on the homepage.
- ADR 0005 (NVIDIA NVML backend) in the **Design records** sidebar.

### Fixed

- Releases now include the bootable testbed image. The repository uses
  immutable releases, which refuse new files once published, so the release
  is created as a draft, the image is attached, and only then is it
  published. The 0.6.0 release has no testbed image.
- Publishing to npm: the tarball path is passed as `./dist/...`, so npm no
  longer reads it as a GitHub repository name.

## 0.6.0 — 2026-12-16

Protocol 0.4.0 (unchanged).
[Release](https://github.com/chakib-belgaid/wattch/releases/tag/v0.6.0) ·
[Diff](https://github.com/chakib-belgaid/wattch/compare/v0.5.3...v0.6.0)

### Added

- **Energy record** (`pywattch.record`): after the meter, a result travels as
  one JSON record per measured boundary, in joules only, marked `MEASURED` or
  `ESTIMATED` and carrying its validity verdict.
  [ADR 0006](decisions/0006-energy-record-and-optional-stages.md) is accepted.
- **`wattch-convert`** and a converter interface. A converter adds one
  conversion to a record, with its factors, sources and limits, and never
  changes the joules, the boundary or the validity.
  See [Converting energy](guides/converting-energy.md).
- Two optional converter packages in `plugins/python`:
  `wattch-carbon-ember` (pinned, hash-checked Ember data) and
  `wattch-carbon-electricitymaps` (uses your own Electricity Maps API key).
- **Linux system packages**: one `.deb`, `.rpm` or `.apk` for `amd64` and
  `arm64` holds `wattch`, `wattch-powerd`, `wattch-testd` and `wattch-mcp`,
  installs the service and creates the `wattch` group. The `.deb` and `.rpm`
  enable the systemd socket; the `.apk` installs an OpenRC service. The
  install grants measuring access to nobody but root.
  See [Linux system package](getting-started/installation.md#linux-system-package).
- Static musl release archives for `x86_64` and `aarch64` Linux. They run on
  any Linux but cannot load the NVIDIA backend.
- `EnergyRenderer`, a pyinstrument renderer that shows a profile in joules.
  `EnergyProfiler`'s text output now uses it. See
  [Energy profiler](guides/profiler.md).
- Website: a redesigned homepage built around measure, profile and test, and a
  [Research Impact](https://chakibbelgaid.com/wattch/research-impact) page
  with a verified dataset and BibTeX export.

### Changed

- The CI test suites run from one workflow. A pull request runs only the
  suites its changes can break, and every pull request runs the release
  version check. See
  [Contributing](development/contributing.md).

### Fixed

- `wattch-powerd` compiles for musl targets.
- The systemd unit now starts on virtual machines, containers and hosts
  without `/sys/class/powercap`. It used to fail with `status=226/NAMESPACE`
  before the daemon could report the missing counters.
- Website: the navigation bar highlights only the current item, and hovering
  a Mermaid diagram no longer logs tooltip errors.

## 0.5.3 — 2026-12-14

Protocol 0.4.0. Tagged, but no release was published for this tag. Its
changes first shipped in 0.6.0. Version 0.5.2 was skipped: its tag pointed at
a commit outside `main`'s history and nothing was published under it.
[Diff](https://github.com/chakib-belgaid/wattch/compare/v0.5.1...v0.5.3)

### Added

- **Java, JavaScript and Go clients**, each with the protocol client, an
  `EnergyMeter`, print and CSV handlers and higher-order helpers. None has
  runtime dependencies. They do not include the profiler, energy tests or the
  impact estimator. See [Java, JavaScript and Go clients](guides/other-clients.md).
- The release pipeline publishes these clients to Maven Central, npm and the
  Go module proxy.
- A bootable **testbed image** (Ubuntu 24.04, `amd64`) with `wattch-powerd`
  running. See [Testbed image](guides/testbed-image.md).

### Fixed

- The documented systemd group grant works. Release archives ship
  `wattch-powerd.tmpfiles` so `/run/wattch` has the `wattch` group before the
  socket binds. See [Let a user measure](getting-started/installation.md#let-a-user-measure).

## 0.5.1 — 2026-12-13

Protocol 0.4.0. Release pipeline changes only.
[Release](https://github.com/chakib-belgaid/wattch/releases/tag/v0.5.1) ·
[Diff](https://github.com/chakib-belgaid/wattch/compare/v0.5.0...v0.5.1)

### Changed

- The VS Code extension is published with Marketplace trusted publishing, so
  no token is stored.
- crates.io publishing can resume: a re-run skips crates already published.

## 0.5.0 — 2026-12-13

Protocol 0.4.0. The first release on GitHub Releases. It also ships everything
listed under 0.4.2 and 0.4.0.
[Release](https://github.com/chakib-belgaid/wattch/releases/tag/v0.5.0) ·
[Diff](https://github.com/chakib-belgaid/wattch/compare/v0.3.0...v0.5.0)

### Added

- **NVIDIA NVML backend** (`--backend nvidia-nvml`, or `--nvidia on` next to a
  CPU backend): cumulative GPU energy, board power, clocks, temperature,
  utilization and memory use on one daemon clock. `libnvidia-ml.so.1` is
  loaded at run time, so the daemon still runs on hosts without it.
  [ADR 0005](decisions/0005-nvidia-nvml-backend.md); physical GPU validation
  is pending.
- **Tag-driven release pipeline**: archives for Linux `x86_64` and `aarch64`
  and macOS `arm64`, crates for crates.io, a `pywattch` wheel, and the VS Code
  extension. See [Releasing](development/releasing.md).
- This documentation site, with figures from the synthetic daemon, VS Code
  screenshots and Mermaid diagrams.

### Changed

- Wattch is licensed under Apache-2.0 only (previously MIT or Apache-2.0).

## 0.4.2 — 2026-12-13

Protocol 0.4.0. Not tagged; first released in 0.5.0.

### Added

- Impact estimator: a validated operating envelope, selective source
  sampling, and abstention when calibration is too noisy or multimodal to
  trust. Estimator version `0.4.2-alpha`. See
  [Impact estimator](guides/impact-estimator.md).

### Changed

- The impact runner waits on the target with `pidfd` instead of a 20 Hz
  polling loop, removing its own idle power cost from the measurement.
- `wattch-powerd` checks its context-switch ceiling against the system-wide
  rate in `/proc/stat`.

### Fixed

- `wattch capture --interval-ms 0` no longer panics; milestone-only captures
  expect exactly an opening and a closing batch.
- `EnergyProfiler.total_joules` no longer counts nested RAPL zones (core,
  DRAM) on top of their package, and an empty source list means every source,
  as it does for the daemon.
- `wattch-impact compare` rejects failed workloads and incomplete ABBA blocks
  before applying `--budget-j`.

## 0.4.0 — 2026-12-06

Protocol 0.4.0. Not tagged; first released in 0.5.0.
[ADR 0004](decisions/0004-cgroup-telemetry-and-impact-estimator.md).

### Added

- Per-cgroup telemetry: `StartCapture.cgroup_path` adds sources for one
  cgroup v2 leaf (CPU time, context switches) for that capture only, listed in
  `StartCaptureAck.dynamic_sources`. C-state usage counts and
  `/proc/schedstat` CPU time join the OS sources.
- **Counterfactual impact estimator** (`pywattch.impact`): estimates the
  energy a workload added over what the host would have used without it, with
  two estimates per run and a validity verdict.
- `wattch-impact` with `status`, `calibrate`, `run` and `compare` (balanced
  ABBA A/B comparison), and `--budget-j` for CI gates.
- VS Code commands and views for impact runs, A/B comparisons and host
  calibration.
- An agent skill for coding agents (`docs/agent-skill/SKILL.md`).

### Changed

- **Breaking:** protocol 0.4. Clients and daemons must both be 0.4 to talk;
  traces from 0.1 to 0.3 stay readable.
- A root daemon started with one `--allow-uid` or `--allow-gid` gives the
  socket that group, keeping mode `0660`.

### Fixed

- Composed backends keep `wrap_count` and `wrap_discontinuous` on samples.

## 0.3.0 — 2026-12-04

Protocol 0.3.0.
[Tree](https://github.com/chakib-belgaid/wattch/tree/v0.3.0) ·
[ADR 0003](decisions/0003-milestone-mode-and-wrap-count.md).

### Added

- **Milestone-only capture** (`interval_ms = 0`): the daemon reads at start,
  at each recorded event and at stop, with no periodic wake-ups in between.
- `wrap_count` and `wrap_discontinuous` on raw samples, maintained by one
  wrap guard per daemon for `linux-rapl`, so long captures survive counter
  wraps without changing the raw value.

### Changed

- **Breaking:** protocol 0.3. Clients and daemons must both be 0.3; traces
  from 0.1 and 0.2 stay readable.
- The capture producer blocks on a command channel instead of waking every
  20 ms.

### Fixed

- macOS daemons enforce peer credentials (`getpeereid`).
- `pywattch` no longer double-counts nested RAPL zones, and
  `wattch-energytest` no longer passes a test that measured 0.0 J on macOS.

## 0.1.0 — development, before 2026-12-04

Never tagged. The workspace version stayed 0.1.0 while the protocol went from
0.1 to 0.2.1. This is the state the first tag started from.

### Added

- The protocol-first workspace: binary `WCH0` frames with JSON payloads,
  strict source descriptors, and the deterministic daemon `wattch-testd`.
- `wattch-powerd` backends `linux-rapl`, `linux-perf-rapl`
  ([ADR 0002](decisions/0002-perf-rapl-and-fixed-point-unit.md)),
  `apple-powermetrics`, `linux-os` and `synthetic`.
- Protocol 0.2.1: daemon-stamped events and opt-in `event_reads`.
- The `wattch` CLI (`sources`, `capture`, `run`, `inspect`, `validate`), the
  MCP adapter `wattch-mcp`, and `pywattch` with the profiler, energy tests and
  the VS Code extension.
- Peer-credential checks on the daemon socket (`--allow-uid`, `--allow-gid`,
  error code 6 `ACCESS_DENIED`) and systemd socket activation.

### Security

- Bounded daemon connections, captures, deadlines and control inputs, and
  stream validation in the Rust and Python clients.

### Fixed

- Duplicate RAPL zones reached through sysfs symlinks are counted once, and
  partial capture frames survive capture deadlines.
