# 0006 — One energy record, with an optional estimator and optional converters

## Status

Accepted, 2026-12-15. Step 1 of the build order is implemented: the record
(`pywattch.record`), the converters and the `wattch-convert` command. Steps 2
and 3 are not built. The first packaging step of section 7 is built: a `.deb`,
an `.rpm` and an `.apk` on the GitHub Release.

The record replaces the converter interface drafted in
[pull request 41](https://github.com/chakib-belgaid/wattch/pull/41), which took
a bare number of joules as input.

## Context

What the code looks like today:

- Four parts of `pywattch` produce joules, each with its own result type:
  `EnergyTrace` (meter), `FrameEnergy` (profiler), `RunMeasurement` (energy
  tests) and `ImpactRecord` (impact estimator).
- The meter, which turns raw samples into joules, is written four times: in the
  Python, Go, Java and JavaScript clients.
- The impact estimator exists only in `pywattch`. The VS Code extension reaches
  it by running `python -m pywattch.impact.cli` and parsing its JSON. The Go,
  Java and JavaScript clients list it as not ported. `wattch-mcp` and the
  `wattch` CLI are Rust, read the daemon directly, and have no estimator.
- The converter draft takes a `float` of joules and a free-text label. Converting
  an impact estimate that way drops its boundary, its uncertainty and its
  validity verdict, so an `INVALID` estimate comes out as a clean carbon number.

Two requirements pull against each other:

- A converter (joules to kWh, to a CO2 estimate, to a water-stress estimate)
  should be written once and usable from every language.
- Users must not have to assemble a pipeline. The maintainer's experience with
  PowerAPI users is that wiring a sensor, a formula and a database together is
  where they gave up.

## Decision

### 1. The model

```text
producers -> wattch-powerd -> meter -> [impact estimator] -> [converter] -> consumers -> presentation
backends     raw samples      joules   optional              optional       clients      mcp, vscode, cli
```

This is the model users are shown. Data moves one way, the two bracketed stages
are optional, and every consumer receives the same record.

### 2. One energy record is the bridge

Every stage after the meter hands on an `EnergyRecord`, a versioned JSON object:

```text
schema_version
joules                  the canonical value
boundary                what was measured, e.g. package-0, or wall for an external meter
kind                    MEASURED or ESTIMATED
uncertainty_joules      optional
validity, reasons       VALID, DEGRADED or INVALID, with the reason flags
run_id                  where the value came from
conversions             appended by converters; empty when none ran
```

A record holds one boundary. A run that measures several, such as a CPU package
and a GPU during inference, yields one record per boundary, all with the same
`run_id`. Records are summed only where the sources declare a shared
`wattch.disjoint_group`, which is the rule `pywattch` already applies
([ADR 0005](0005-nvidia-nvml-backend.md)).

The record belongs to the interpretation layer. It never enters
`wattch-powerd`, the hot-path sample or the wire protocol.

### 3. Joules are the only unit inside

- Inbound: a source declares its unit in its descriptor, and the meter
  normalises it to joules once. This is what the clients already do. A meter
  that reports kWh is a new source unit, not a new converter.
- Outbound: a converter takes joules and nothing else. It never needs to know
  what unit the meter reported.
- `boundary` keeps a wall-socket value and a RAPL package value from being
  compared or converted as if they were the same quantity.

### 4. The stages do not share an interface

- The meter takes raw samples and returns a record.
- The impact estimator takes raw samples and events and returns a record with
  `kind: ESTIMATED`. It is a second way to produce a record, not a transformer
  of one, because it needs more than a joules total
  ([ADR 0004](0004-cgroup-telemetry-and-impact-estimator.md)).
- A converter takes a record and the result is the same record with one
  conversion appended. It is the only stage with a record on both sides. A
  converter plugin only reads the record and returns the conversion, so it
  cannot change the joules, the boundary or the validity verdict.

There is no common `Stage` type, no stage registry and no pipeline
configuration file. The line in section 1 is how the data flows, not a
framework users configure.

### 5. Each stage is written once and reached by a command

A stage has one implementation, exposed as a command that reads and writes the
record as JSON. Other languages call that command and parse the result. They do
not port the stage. This is the pattern the VS Code extension already uses for
the estimator.

The JSON record is the stable contract. The implementation behind it can move,
for example from Python to the Rust `wattch` binary, without breaking a client.

### 6. The minimal path needs no configuration, and the stages are opt-in

- The minimal path is `wattch-powerd`, `wattch` and one consumer. It works with
  no configuration file and no flags.
- The estimator and the converters run only when the user asks for them. A
  stage that is not installed is never an error on the minimal path.
- A converter that needs outside input, such as a location or an API key, asks
  for it when it is used, not at install time.
- Records are built and converted after the measured window has closed. No
  stage after the meter runs while the workload is being measured, so the
  record and the converters add nothing to the measured energy.

### 7. Installation

A user should need as few install commands as possible, and none of them may
hide a privileged action.

- **System packages carry the binaries and the daemon.** Packages for system
  package managers, such as apt and Homebrew, install `wattch`,
  `wattch-powerd`, `wattch-testd` and `wattch-mcp`, the service definition and
  the `wattch` group. A system package manager already runs with privilege, so
  installing the package is the one explicit privileged step. A user never
  copies binaries or unit files by hand.
- **Language clients stay pure.** `pywattch` and the other clients bundle no
  binary. A client that finds no daemon, or needs `wattch` and does not find it
  on `PATH`, names the system command to run.
- **A binary package on PyPI or npm is deferred, not rejected.** It is worth
  building once a client has to call the `wattch` binary, which no client does
  today.

Order of work: a `.deb`, an `.rpm` and an Alpine `.apk` attached to the GitHub
Release, which need no registry account and no signing key; then a Homebrew
tap; then package repositories, so the package installs by name. The first step
is built: `packaging/nfpm.yaml` describes the package once for the three
formats.

The package grants access to nobody. It installs the service and creates the
`wattch` group, and the daemon socket stays root-only until an administrator
opens it, because RAPL counters are a side channel.

Two limits apply:

- A language package manager cannot call a system one. Installing a client does
  not install the daemon, so two commands remain: the system package, then the
  client.
- macOS has no service definition yet. `packaging/` holds systemd units and an
  OpenRC script, so a Homebrew package needs a launchd one first.
- The Alpine package has no NVIDIA GPU backend. Its binaries are static musl
  builds, which cannot load NVML, and NVIDIA ships no musl library.

## Build order

1. The record, and the converters behind one command. This reworks the code in
   pull request 41.
2. The impact estimator emits the record.
3. The meter moves out of the four clients into one implementation. This is the
   largest change and gets its own decision record. It is the only step that
   can add work inside the measured window, so its observer cost must be
   measured against the in-client meters before it is accepted.

## Consequences

Positive:

- A converter is written once and works from every language.
- A conversion cannot drop the validity verdict of the value it converts.
- New users are shown one line, and the minimal path has nothing to configure.
- The VS Code extension can run energy tests for any language whose runner
  emits the `discover` and `run` JSON it already reads from
  `pywattch.energytest`, with no extension per language.

Negative:

- A client in another language needs the command installed to use the optional
  stages.
- Until step 3, four meters remain and can drift apart.
- Readers of today's `ImpactRecord` JSON, including the VS Code extension, need
  a migration when the estimator emits the record.

## Out of scope

- A pipeline engine, or any file in which users wire stages together.
- An external power meter backend.
- Energy test runners for languages other than Python.
- The Homebrew tap and the package repositories of section 7, and signing the
  packages.
- Any change to `wattch-powerd` or the wire protocol.
