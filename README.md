# Wattch

[![CI](https://github.com/chakib-belgaid/wattch/actions/workflows/ci.yml/badge.svg)](https://github.com/chakib-belgaid/wattch/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/chakib-belgaid/wattch?sort=semver)](https://github.com/chakib-belgaid/wattch/releases/latest)
[![crates.io](https://img.shields.io/crates/v/wattch-cli.svg)](https://crates.io/crates/wattch-cli)
[![PyPI](https://img.shields.io/pypi/v/pywattch.svg)](https://pypi.org/project/pywattch/)
[![npm](https://img.shields.io/npm/v/wattch-client.svg)](https://www.npmjs.com/package/wattch-client)
[![Maven Central](https://img.shields.io/maven-central/v/io.github.chakib-belgaid/wattch-client.svg)](https://central.sonatype.com/artifact/io.github.chakib-belgaid/wattch-client)
[![Go Reference](https://pkg.go.dev/badge/github.com/chakib-belgaid/wattch/clients/go.svg)](https://pkg.go.dev/github.com/chakib-belgaid/wattch/clients/go)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Docs](https://img.shields.io/badge/docs-chakibbelgaid.com%2Fwattch-0b7a68.svg)](https://chakibbelgaid.com/wattch/)
[![Research Impact](https://img.shields.io/badge/research-impact-0b7a68.svg)](https://chakibbelgaid.com/wattch/research-impact)

**Trace-first energy measurement for software and AI workloads.**

Full documentation: **https://chakibbelgaid.com/wattch/** (sources in [`docs/`](docs/), site in [`website/`](website/)). What changed in each release: [changelog](docs/changelog.md).

Wattch reads hardware energy counters (RAPL today) through a small privileged daemon, streams raw, timestamped samples over a strict local protocol, and lets unprivileged tools — a CLI, a Python client, a profiler, energy tests — turn those traces into answers.

The question it is built around is not only:

```text
How much energy did this program consume?
```

but:

```text
What did this software version cause the system to do?
```

That covers direct energy and runtime, and over time wakeups, C-state behaviour, scheduling effects, idle recovery, and AI-specific spans such as requests, tokens, tool calls and agent steps.

> **Status: v0.6.0, active development.** Protocol v0.4.0 (with daemon-stamped events, milestone-only capture via `--interval-ms 0`, daemon-tracked RAPL `wrap_count`, and per-capture cgroup/C-state telemetry per ADR 0004), the `linux-rapl`, `linux-perf-rapl`, `nvidia-nvml`, `apple-powermetrics`, Linux OS telemetry, and `synthetic` backends, the `wattch` CLI (`sources`, `capture`, `run`, `inspect`, `validate`), `wattch-mcp`, `pywattch`, `wattch-impact`, `wattch-convert`, and the Java, JavaScript and Go clients work end to end. APIs and the wire format may still change before v1.0.

### Research heritage

Wattch builds upon years of academic research and open-source development in software energy measurement, including [pyRAPL](https://github.com/powerapi-ng/pyRAPL), [pyJoules](https://github.com/powerapi-ng/pyJoules), [Jouleit](https://github.com/powerapi-ng/jouleit), and [JouleHunter](https://github.com/powerapi-ng/joulehunter).

Its predecessors have been used in verified independent published research across sustainable software engineering, machine learning, autonomous systems, and LLM energy efficiency — including studies in *Nature Communications*, *Scientific Reports*, *Empirical Software Engineering*, *Insights into Imaging*, ACM/IEEE ESEM, SPLC, and HotCarbon.

Explore the project's research lineage, verified scientific adoption, and downloadable BibTeX bibliography on the **[Research Impact page](https://chakibbelgaid.com/wattch/research-impact)** (backed by [`website/static/data/research-impact/corpus.json`](website/static/data/research-impact/corpus.json)).

## Why a daemon?

On modern Linux, reading RAPL counters usually needs elevated privileges. Wattch keeps that privilege in one place:

```text
privileged                      unprivileged
──────────                      ────────────
wattch-powerd                   wattch CLI
  reads RAPL counters    ──▶    pywattch (pyJoules-style API)
  timestamps + batches          energy profiler (pyinstrument)
  serves a Unix socket          energy tests + VSCode extension
                                wattch-convert (kWh, gCO2e)
```

Your code, your tests and your profiler never run as root.

## Install

Every tagged release ships all of these at the same version. Pick what you need:

| What | Get it from | Command |
| --- | --- | --- |
| Daemons + CLI (`wattch-powerd`, `wattch`, `wattch-testd`, `wattch-mcp`) as a Linux system package | `.deb`, `.rpm` or `.apk` on [GitHub Releases](https://github.com/chakib-belgaid/wattch/releases/latest) | `sudo apt install ./wattch_<version>-1_amd64.deb`, see [installation](docs/getting-started/installation.md#linux-system-package) |
| Same binaries, as an archive | [GitHub Releases](https://github.com/chakib-belgaid/wattch/releases/latest) | see below |
| Same binaries, built locally | [crates.io](https://crates.io/crates/wattch-cli) | `cargo install wattch-cli wattch-powerd wattch-testd wattch-mcp` |
| Python client, profiler, energy tests, `wattch-impact` | [PyPI](https://pypi.org/project/pywattch/) | `pip install pywattch` |
| Java client | [Maven Central](https://central.sonatype.com/artifact/io.github.chakib-belgaid/wattch-client) | `io.github.chakib-belgaid:wattch-client` |
| JavaScript client | [npm](https://www.npmjs.com/package/wattch-client) | `npm install wattch-client` |
| Go client | [pkg.go.dev](https://pkg.go.dev/github.com/chakib-belgaid/wattch/clients/go) | `go get github.com/chakib-belgaid/wattch/clients/go@latest` |
| VSCode "Energy & Impact" extension | VS Code Marketplace / Open VSX, or the `.vsix` on the release page | `code --install-extension wattch-energy-tests-<version>.vsix` |
| Bootable testbed: Ubuntu 24.04 with `wattch-powerd` running (amd64) | `wattch-testbed-<version>-amd64.img.xz` on the release page | write it to a USB stick, see [the testbed guide](docs/guides/testbed-image.md) |

Release archives exist for `x86_64-unknown-linux-gnu`, `aarch64-unknown-linux-gnu` (glibc 2.35+), `x86_64-unknown-linux-musl`, `aarch64-unknown-linux-musl` (static, no NVIDIA GPU backend) and `aarch64-apple-darwin`. Each holds `bin/`, `LICENSE`, and on Linux the systemd units. `SHA256SUMS` covers every file on the release page.

```bash
VERSION=0.6.0
TARGET=x86_64-unknown-linux-gnu
curl -LO "https://github.com/chakib-belgaid/wattch/releases/download/v$VERSION/wattch-$VERSION-$TARGET.tar.gz"
tar -xzf "wattch-$VERSION-$TARGET.tar.gz"
sudo install -m 755 "wattch-$VERSION-$TARGET"/bin/* /usr/local/bin/
wattch version
```

To run `wattch-powerd` as a systemd service with the units from `systemd/`, see [docs/powerd.md](docs/powerd.md).

## Quick start (from source)

Needs Rust 1.78+ (and Python 3.10+ for the Python client). Real energy data needs Linux with RAPL (Intel or AMD powercap); the synthetic backend runs anywhere, macOS included, without privileges.

### Rust daemon + CLI

```bash
cargo build --workspace

# Clients find the daemon socket under $XDG_RUNTIME_DIR (or /run/wattch when the daemon runs as root).
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"

# Synthetic laptop-like counters, no privilege needed.
./target/debug/wattch-powerd --backend synthetic &

./target/debug/wattch sources
./target/debug/wattch capture --out runs --duration-ms 2000
./target/debug/wattch inspect --run runs/<run-id>
```

For real RAPL counters, run `wattch-powerd` as root or as a systemd service. Socket paths, peer access (`--allow-uid`), group access and socket activation are covered in [docs/powerd.md](docs/powerd.md).

### Python

```bash
cd clients/python
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,profiler]'
```

```python
from pywattch import EnergyMeter

with EnergyMeter() as meter:
    workload()

print(meter.get_trace().total_joules)
```

`pywattch` keeps pyJoules' concepts (meter, decorator, context manager, handlers) but reads energy through the daemon instead of RAPL files. More in [clients/python/README.md](clients/python/README.md).

### Counterfactual impact CLI (`wattch-impact`) & validated envelope (v0.4.2)

```bash
wattch-impact calibrate --quick --format text
wattch-impact run --format text -- python3 script.py
wattch-impact compare --repeats 2 --cmd-a "python3 old.py" --cmd-b "python3 new.py"
```

Bare-metal validation on Linux 7.0 / Intel Rocket Lake (`i7-11700F`, 8C/16T, HWP `balance_performance`, ADR 0004):

- **Instrumentation overhead:** milestone-only RAPL agreement within `0.04%` (`142.8 µs` median event-read age); active `pidfd` + selective-sampling capture adds `+0.0281 W` (`<= +0.030 W`) sustained overhead (`+0.0066 W` selective guard delta over milestone-only) plus `+0.262 J` one-shot `perf_event_open`/`close` setup per capture (`+0.0266 W` total at `52 s`, `+0.0475 W` at `26 s`). An automatic `100,000 switches/s` guard (`101.6k ctxt/s` empirical knee) trips to zero-hook fallback on high-switch-rate workloads.
- **Supported regime & explicit abstention:** `100%` (`15/15`) `5 W` leave-one-out calibration band coverage across stationary `idle_light` (`cpu_frac <= 0.01`) and `moderate` (`0.01 < cpu_frac <= 0.05`) backgrounds (`0.235–0.315 W` stationary matched-run MAE; `0.120–0.128 W` regime-matched, rising to `0.715 W` unconditional when background HWP/wake regimes shift across launches; `4.7–22.9×` MAE reduction under transient background drift vs unadjusted pre/post level). On heavy single-core and multi-core Turbo Boost cliffs (`cpu_frac > 0.05`, `0/7` `5 W` LOO band coverage under `(wake_s, cpu_frac)` P-state degeneracy and `/proc/schedstat` tickless flush lag), `wattch-impact` explicitly abstains (`DEGRADED` when anchored, `INVALID` when unanchored with `calibration_high_variance`).

### Energy tests

Unit tests that assert on joules, with a VSCode "Energy Tests" view on top:

```bash
python -m pywattch.energytest run --root examples/energy-tests --json
```

See [docs/energy-tests.md](docs/energy-tests.md).

### Deterministic test daemon

Same protocol, scripted data — for protocol work and golden tests without hardware noise:

```bash
cargo run -p wattch-testd -- --scenario examples/scenarios/laptop_cpu_gpu_nested.json
```

## Design rules

**The daemon stays dumb.** It lists sources, describes them, reads raw values, timestamps, sequences, batches and streams them. It does not aggregate CPU + GPU, subtract idle baselines, compute joules per token, compare versions or score impact. Interpretation belongs to clients and offline layers.

**Raw evidence first.** Every sample belongs to a source descriptor that says what the value means (unit, counter vs. instant, hierarchy, wrap range). Traces are written as replayable artifacts, so analysis can be re-run later.

**One energy record after the meter.** A result is joules for one boundary, with whether it was measured or estimated and its validity verdict. The impact estimator and the converters are optional, and each is written once and reached by a command that reads and writes that record as JSON. There is no pipeline to configure. Rationale: [docs/decisions/0006-energy-record-and-optional-stages.md](docs/decisions/0006-energy-record-and-optional-stages.md).

```text
producers -> wattch-powerd -> meter -> [impact estimator] -> [converter] -> consumers -> presentation
backends     raw samples      joules   optional              optional       clients      mcp, vscode, cli
```

**Protocol first.** Protocol v0.4.0 runs over local Unix sockets (binary frames, JSON payloads, daemon-stamped events, milestone-only capture with `interval_ms = 0`, sibling `wrap_count` tracking, and v0.1/v0.2 trace readability). Rules and invariants: [docs/protocol-v0.md](docs/protocol-v0.md); schema draft: [proto/wattch/v0/wattch.proto](proto/wattch/v0/wattch.proto); rationale: [docs/decisions/0001-protocol-first.md](docs/decisions/0001-protocol-first.md), [docs/decisions/0002-perf-rapl-and-fixed-point-unit.md](docs/decisions/0002-perf-rapl-and-fixed-point-unit.md), and [docs/decisions/0003-milestone-mode-and-wrap-count.md](docs/decisions/0003-milestone-mode-and-wrap-count.md).

## Repository layout

```text
crates/wattch-core       domain model: sources, units, evidence classes, samples, manifests, validation
crates/wattch-protocol   frame envelope, typed v0.4.0 messages, v0.1/v0.2 trace decoding, stream helpers
crates/wattch-daemon     shared daemon runtime: socket server, sessions, event reads, batching, peer checks
crates/wattch-powerd     powermeter daemon: linux-rapl, linux-perf-rapl, nvidia-nvml, apple-powermetrics, linux-os, synthetic
crates/wattch-testd      deterministic daemon serving scenario files
crates/wattch-cli        `wattch` CLI: sources, capture, run, inspect, validate, version
crates/wattch-mcp        unprivileged MCP stdio adapter for local coding agents (see docs/mcp.md)

clients/python           pywattch: client, pyJoules-style API, handlers, profiler, energy tests, energy record, converters
plugins/python           converter plugins: wattch-carbon-ember, wattch-carbon-electricitymaps
clients/java             Java client: meter, handlers, Energy.measure/wrap, EnergyContext
clients/javascript       Node.js client (wattch-client): meter, handlers, measureEnergy, withEnergyContext
clients/go               Go client: meter, handlers, Measure/MeasureValue/Wrap
editors/vscode-energy-tests   VSCode extension
packaging/               systemd service + socket units and RAPL fixture for wattch-powerd
packaging/testbed        bootable testbed disk image (Ubuntu 24.04 + wattch-powerd)
.github/workflows/       CI, docs site, and the release pipeline (release.yml)
examples/                scenarios, demo energy tests, benchmark specs
docs/                    protocol, daemon, MCP, energy tests, architecture, decisions
website/                 Docusaurus site, Research Impact page, verified bibliography corpus
```

## Not yet

```text
GPU / NPU acquisition beyond NVIDIA (AMD, Intel, NPUs)
PowerAPI / HWPC Sensor adapters
impact estimator daemon (`wattch-impactd`) and benchmark statistics
impact estimator emitting the energy record; energy records in the Java, JavaScript and Go clients
one shared meter in place of the four per-client meters
HTML reports, cluster coordination
```

## Lineage

Wattch builds on Chakib Belgaid’s work with the contributors to [pyRAPL](https://github.com/powerapi-ng/pyRAPL), [pyJoules](https://github.com/powerapi-ng/pyJoules), [Jouleit](https://github.com/powerapi-ng/jouleit), and [JouleHunter](https://github.com/powerapi-ng/joulehunter). Wattch handles privileged collection in a daemon. Its unprivileged Python client (`pywattch`) carries forward the pyJoules measurement API (`EnergyMeter`) and the JouleHunter profiling workflow (`EnergyProfiler` over upstream `pyinstrument`). See the **[Research Impact page](https://chakibbelgaid.com/wattch/research-impact)** for the full timeline, source-backed publication dataset, and BibTeX export.

## Development

```bash
just --list        # build, test, test-rust, test-python, test-java, test-js, test-go, test-ext, lint, fmt
```

Full verification gate:

```bash
cargo fmt --all && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace
clients/python/.venv/bin/python -m pytest clients/python/tests
cd editors/vscode-energy-tests && npm run build && npm test
just test-java test-js test-go   # Java, JavaScript and Go clients
```

CI runs the Rust, Python, Java, JavaScript, Go and extension suites and a macOS build on every push to `main`. A pull request runs only the suites its changes can affect; see [Contributing](docs/development/contributing.md).

## License

Licensed under the Apache License, Version 2.0 ([LICENSE](LICENSE) or http://www.apache.org/licenses/LICENSE-2.0).

Code published before the switch to Apache-2.0 was also offered under the MIT license; that grant stays valid for those earlier revisions.
