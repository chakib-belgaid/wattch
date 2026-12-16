---
title: Contributing
sidebar_label: Contributing
description: Build, test and lint Wattch, and the design rules a change must respect.
---

Wattch is a small codebase with strict boundaries. Most review feedback comes
from those boundaries, not from style, so read the design rules before writing
code.

## Set up

```bash
git clone https://github.com/chakib-belgaid/wattch.git
cd wattch
cargo build --workspace

cd clients/python
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,profiler]'
```

The repository uses [`just`](https://github.com/casey/just) as a task runner:

```bash
just --list
```

| Recipe | Runs |
| --- | --- |
| `just build` | `cargo build --workspace` |
| `just test` | Rust, Python and extension tests |
| `just test-rust` | `cargo test --workspace` |
| `just test-python` | builds `wattch-testd`, then `pytest clients/python/tests` (expects `clients/python/.venv`) |
| `just test-ext` | VSCode extension tests (`npm test` in `editors/vscode-energy-tests`) |
| `just lint` | `cargo clippy --workspace --all-targets -- -D warnings` and `cargo fmt --all --check` |
| `just fmt` | `cargo fmt --all` |
| `just docs` | live preview of this documentation site |
| `just docs-build` | the docs CI check: typecheck and production build |

## Verification gate

Run this before you open a pull request:

```bash
cargo fmt --all && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace
clients/python/.venv/bin/python -m pytest clients/python/tests
cd editors/vscode-energy-tests && npm run build && npm test
```

One workflow, `.github/workflows/ci.yml`, holds every check. Its first job
reads the list of changed files and starts only the suites that change can
break. A push to `main` is filtered the same way. A manual run (Actions, CI,
Run workflow) runs every suite.

| Change | Suites that run |
| --- | --- |
| `README.md`, `AGENTS.md`, `LICENSE`, `justfile` | none |
| `docs/`, `website/` | docs build |
| `crates/wattch-cli`, `wattch-mcp`, `wattch-powerd`, `proto/` | Rust |
| `crates/wattch-core`, `-protocol`, `-daemon`, `-testd`, `examples/scenarios/`, `Cargo.toml`, `Cargo.lock` | Rust and the four clients |
| `clients/python/` | Python client and converter plugins |
| `plugins/python/` | converter plugins |
| `clients/go/`, `clients/java/`, `clients/javascript/` | that client |
| `editors/` | VS Code extension |
| `.github/` | workflow lint; `ci.yml` itself runs every suite |
| `packaging/testbed/`, `packaging/wattch-powerd.service`, `.socket` | testbed image (pull requests only) |
| `packaging/` except `testbed/` and `rapl-fixture/` | system packages: build and install test (pull requests only) |

The table above is a summary. The rules themselves are in
`.github/scripts/changed-areas.sh`, the only place that maps paths to suites.
Pipe paths into it to see what a change would run:

```bash
git diff --name-only --no-renames main... | .github/scripts/changed-areas.sh
```

Three things run whatever changed, or need a note:

- **Versions agree** always runs. It fails when the packages do not all carry
  the same version, so a partial bump is caught on the pull request.
- **`wattch-testd` is built once** and handed to the client jobs, so their
  integration tests run against a real daemon instead of skipping.
- **Rust on macOS** (`cargo check`) runs after merge and on a manual run, not
  on pull requests, because macOS runners are slow to start.
- **The Rust suite also checks the musl target**, because the Alpine package
  is a musl build and musl's libc types differ from glibc's.

`CI result` fails when any suite that ran failed and passes when suites were
skipped. It is the check to require if `main` gets branch protection.

`docs-deploy.yml` publishes this documentation site (see
[Documentation site](./docs-site.md#publishing)) and `release.yml` builds and
publishes a tag (see [Releasing](./releasing.md)).

## Design rules

These come from the project's agent and contributor guide (`AGENTS.md` at the
repository root). They are hard constraints.

1. **The daemon stays dumb.** `wattch-powerd` lists, describes, reads,
   timestamps, sequences, batches and streams. It never aggregates, converts
   power to energy for claims, subtracts baselines, computes joules per token,
   compares versions, scores impact or writes reports. If you are about to add
   interpretation to the daemon, move it to a client or offline layer.
2. **Raw evidence first.** A sample without a source descriptor is invalid.
   Descriptors say what a value means; hot-path samples carry only
   `source_id`, `sequence_no`, `monotonic_ns`, `value`.
3. **Acquisition and interpretation are separate layers.**
4. **Deterministic daemon first.** New behaviour should be testable through
   `wattch-testd` before it touches hardware.
5. **The privilege boundary is architectural.** No design may require normal
   users to read RAPL counters directly.
6. **No HWPC Sensor / PowerAPI dependency** in this phase.
7. **No architecture theater.** Add a crate, trait or abstraction only when it
   protects protocol stability, privilege separation, hot-path overhead, trace
   replayability, testability or future backend substitution.

## Changing the protocol

The protocol is versioned and every frame must be interpretable by version. A
breaking change must update all of:

```text
proto/wattch/v0/wattch.proto
docs/protocol-v0.md
examples/scenarios/*
validation tests
```

Record the reasoning as an ADR in `docs/decisions/` (see the existing
[decision records](../decisions/0001-protocol-first.md)).

## Testing priorities

Prefer tests that pin behaviour, not implementation details:

```text
source descriptor validation       sequence monotonicity
unique source ids                  counter wrap scenarios
unit/temporality compatibility     gap detection scenarios
frame encoding/decoding            deterministic daemon reproducibility
CLI artifact creation
```

## Rust style

Stable Rust, 1.78 minimum (dependency pins in `Cargo.toml` preserve that
floor). Prefer clear domain types, enums for closed protocol concepts, small
modules, explicit errors and boring code. Avoid macro-heavy designs, large
generic abstractions, async without need, global mutable state, unmanaged
background threads, panics in library code, and silent unit conversions.

Dependencies are added only when they protect the foundation. `serde`,
`serde_json` (readable fixtures), `thiserror`, `clap` and `tracing` are the
expected early ones; be cautious with async frameworks, metrics stacks,
database clients and hardware-specific crates.

## Naming

Use precise domain names: `SourceDescriptor`, `RawSample`, `RawSampleBatch`,
`EvidenceClass`, `Temporality`, `SourceKind`, `ClockDomain`, `RunManifest`,
`CaptureSession`. Avoid `Data`, `Info`, `Thing`, `Manager`, `Processor`,
`Analyzer`.

## Commits

Small commits with direct, conventional messages:

```text
feat(protocol): add source descriptor model
feat(testd): stream deterministic sample batches
fix(daemon): enforce macOS peer credentials
test(core): validate source descriptor invariants
docs: define protocol v0 invariants
```

If a change is visible to users (a feature, a fix, a changed default, a
protocol bump), add one line for it under **Unreleased** in
[`docs/changelog.md`](../changelog.md), in the same pull request. Say what
changed for the user, not how the code changed.

## Documentation

Documentation lives in `docs/` and is published by this site. See
[Documentation site](./docs-site.md) for how to preview and add pages. Write
docs that say what exists now, what is out of scope, which invariant must not
break, and which future extension the design protects. Do not oversell
research claims.

## License

Wattch is licensed under the [Apache License 2.0](https://github.com/chakib-belgaid/wattch/blob/main/LICENSE). Contributions are accepted under the same license.
