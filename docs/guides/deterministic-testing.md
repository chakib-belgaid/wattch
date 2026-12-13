---
title: Deterministic testing with wattch-testd
sidebar_label: Deterministic testing
description: Run wattch-testd with a scripted scenario file to exercise the Wattch protocol, clients and fault handling without hardware.
---

`wattch-testd` is a Wattch daemon whose values come from a JSON scenario file instead of hardware. It serves the same protocol (`0.4.0`, wire version 0.4) on a Unix socket. Any client that talks to `wattch-powerd` can talk to it unchanged: the `wattch` CLI, `wattch-mcp`, and `pywattch`.

## Why a deterministic daemon exists

`wattch-testd` and `wattch-powerd` share one runtime, the `wattch-daemon` crate. It owns the socket server, peer checks, session handling, timestamps, sequence numbers, batching, event stamping and milestone-only mode. Only the backend differs. `wattch-testd` uses `DeterministicBackend`, which computes each value from a tick index. That gives you:

- **Protocol validation.** Clients exercise the real daemon code path, with no root, no RAPL and no platform differences.
- **Golden tests.** A value depends only on the scenario and the tick, so assertions can use exact numbers.
- **Repeatable faults.** Counter wraps, gaps, disappearing sources and sampling aliases are scripted, and they reach clients as plain raw evidence. The daemon does not interpret them.

:::warning
Numbers from `wattch-testd` measure nothing. The energy a client "sees" depends on how many reads the daemon made, not on what your workload did. `wattch-mcp` adds the warning `deterministic/testd telemetry validates plumbing only and does not measure workload energy` when the daemon is `wattch-testd` or any source has backend `deterministic`.
:::

## Running wattch-testd

```bash
cargo build --workspace
SOCK=/tmp/wattch-testd-dev.sock

./target/debug/wattch-testd \
  --scenario examples/scenarios/laptop_cpu_gpu_nested.json \
  --socket "$SOCK" &

./target/debug/wattch sources --socket "$SOCK"
./target/debug/wattch capture --socket "$SOCK" --out runs \
  --duration-ms 200 --interval-ms 20 --run-id laptop-demo
./target/debug/wattch inspect --run runs/laptop-demo
```

Output from a real run (the exact batch count depends on timing):

```text
daemon: wattch-testd 0.4.0 (node local-dev)
id   path                                     unit         temporality  kind
1    cpu/package/0/energy                     Joule        Cumulative   CpuPackageEnergy
2    cpu/package/0/core/0/energy              Joule        Cumulative   CpuCoreEnergy
3    cpu/package/0/dram/energy                Joule        Cumulative   DramEnergy
4    gpu/0/power                              Watt         Instant      GpuPower
5    cpu/package/0/cstate/c10_residency       Percent      Gauge        CStateResidency
6    scheduler/wakeups                        Counter      Cumulative   WakeupCounter
captured 11 batches / 66 samples into runs/laptop-demo
```

The run directory has the usual capture artifact: `manifest.json`, `sources.json`, `raw.trace.wch` and `events.trace.wch`. `wattch run --socket "$SOCK" --run-id <id> -- <program>` works against `wattch-testd` too. See the [CLI reference](../reference/cli.md).

| Flag | Meaning |
| --- | --- |
| `--scenario <path>` | Scenario file (required). |
| `--socket <path>` | Socket to bind. Default: `/run/wattch/wattch-testd.sock` when running as root, else `$XDG_RUNTIME_DIR/wattch/wattch-testd.sock`, else `/tmp/wattch-testd-<uid>.sock`. |
| `--dry-run` | Print the generated batches as JSON lines and exit. No socket is bound. |
| `--allow-uid <uid>` | Extra uid allowed to connect (repeatable). uid 0 and the daemon's own effective uid are always allowed. |
| `--allow-gid <gid>` | Extra gid allowed to connect (repeatable). Matches the peer's effective gid only. |

On startup the daemon parses the scenario, checks every behavior, and validates the source set: ids and uids must be unique, and required strings must be non-empty. Any failure stops it before it binds. It prints `wattch-testd serving on <path> (ctrl-c to stop)`. SIGINT and SIGTERM shut it down and remove the socket file. Socket and peer rules are the same as for `wattch-powerd`. See [daemons](../reference/daemons.md).

:::tip Socket discovery
Without `--socket`, `wattch` and `wattch-mcp` use the first of these paths that exists: `/run/wattch/wattch-powerd.sock`, `$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`, `/run/wattch/wattch-testd.sock`, then `$XDG_RUNTIME_DIR/wattch/wattch-testd.sock`. The two `$XDG_RUNTIME_DIR` paths are tried only when that variable is set. A running `wattch-powerd` therefore wins over `wattch-testd`. `pywattch` only auto-discovers `wattch-powerd.sock`, so pass the `wattch-testd` socket path explicitly there (for example `python -m pywattch.energytest run --socket "$SOCK"`). Paths under `/tmp` are never auto-discovered.
:::

### Dry run

`--dry-run` prints three header lines (`# scenario:`, `# node:`, `# sources:`), then one JSON `RawSampleBatch` per tick for ticks `0` to `ticks - 1`. Use it to check that a scenario file loads and to see exactly what the behaviors produce:

```bash
./target/debug/wattch-testd --scenario examples/scenarios/quality_faults.json --dry-run
```

## How ticks map onto a live capture

The scenario defines values per tick. A live daemon maps ticks onto reads, not onto wall time:

- **Every read advances one tick.** This covers periodic reads, event reads, and the opening and closing reads of a milestone-only capture (`interval_ms = 0`).
- **Each client connection starts at tick 0.** The daemon builds a fresh backend per connection. Several captures on one connection keep counting ticks, `sequence_no` and `batch_sequence_no` from where the previous capture stopped.
- **`ticks` only bounds the dry run.** Live captures keep evaluating behaviors past it.
- **`tick_ns` and `timestamp` only affect the dry run.** The live cadence is the client's `interval_ms` (at least 10 ms, or 0 for milestone-only). Live timestamps come from the daemon clock, and every sample in a batch shares one timestamp.
- **Sequence numbers differ between modes.** In a dry run, `sequence_no` is the tick, so a skipped tick shows up as a sequence gap. In a live capture, the daemon numbers each source's emitted samples, so a skipped tick shows up only as a missing sample in that batch. `wattch inspect` then reports `0` gaps for the source.
- **Requests with `cgroup_path` are refused.** `DeterministicBackend` does not support per-cgroup telemetry.

## Scenario file format

A scenario is one JSON object. Unknown keys are ignored at every level, so a misspelled optional key silently falls back to its default. Run `--dry-run` after you edit a scenario.

| Field | Type | Meaning |
| --- | --- | --- |
| `scenario_id` | string | Printed in the dry-run header only. |
| `run_id` | string | `run_id` of dry-run batches. Live captures use the client's run id. |
| `node_id` | string | The daemon's `node_id` in `HelloResponse` and in live batches. |
| `tick_ns` | integer, > 0 | Dry-run timestamp spacing in nanoseconds. |
| `ticks` | integer | Number of dry-run batches. Also bounds `record_events` ticks. |
| `sources` | array | Synthetic sources, described below. |
| `record_events` | array, optional | Scheduled client-side events, described below. Default `[]`. |

### Sources

Each entry is a full source descriptor with three extra keys: `behavior`, `emission` and `timestamp`. The descriptor fields are flattened into the entry. See [sources and samples](../concepts/sources-and-samples.md) for what the fields mean.

| Field | Required | Notes |
| --- | --- | --- |
| `local_source_id` | yes | `u32`, unique within the scenario. The id that samples carry. |
| `source_uid` | yes | Non-empty, unique. The bundled scenarios use `det://<node>/<path>`. |
| `node_id` | yes | Non-empty. Must equal the scenario `node_id`. `wattch-testd` does not check this, but `wattch sources` and `wattch capture` then fail with `protocol integrity error: source ... belongs to node ...`. |
| `backend` | yes | Non-empty string. The bundled scenarios use `deterministic`. |
| `kind` | yes | `CPU_PACKAGE_ENERGY`, `PLATFORM_ENERGY`, `CPU_CORE_ENERGY`, `DRAM_ENERGY`, `CPU_POWER`, `GPU_POWER`, `ANE_POWER`, `WALL_POWER`, `C_STATE_RESIDENCY`, `P_STATE_FREQUENCY`, `WAKEUP_COUNTER`, `CONTEXT_SWITCH_COUNTER`, `INTERRUPT_COUNTER`, `SAMPLE_INTERVAL_DURATION`, `BENCHMARK_EVENT`, `AI_SPAN_EVENT`, `OTHER` |
| `unit` | yes | `JOULE`, `WATT`, `MILLIWATT`, `MICROJOULE`, `JOULE_2_NEG_32`, `NANOSECOND`, `PERCENT`, `COUNTER`, `HERTZ`, `CELSIUS`, `BYTE`, `UNKNOWN` |
| `temporality` | yes | `CUMULATIVE`, `INSTANT`, `INTERVAL_AVERAGE`, `DELTA`, `GAUGE`, `EVENT` |
| `evidence_class` | yes | `RAW_HARDWARE_COUNTER`, `RAW_SENSOR_READING`, `OS_TELEMETRY`, `TOOL_DERIVED_ESTIMATE`, `MODEL_DERIVED_ESTIMATE`, `BENCHMARK_MARKER` |
| `source_path` | yes | Non-empty hierarchical path, for example `cpu/package/0/energy`. |
| `clock_domain` | yes | Non-empty string. |
| `sampling_mode` | yes | `PERIODIC`, `EVENT`, `POLLED`, `IMPORTED`, `SYNTHETIC`. The bundled scenarios use `SYNTHETIC`. |
| `parent_source_uid` | no | Nests a domain under another source, for example core or DRAM under package. |
| `nominal_period_ns`, `max_value`, `resolution` | no | Numbers or `null`. |
| `labels` | no | String map. Default `{}`. |

The descriptor rules are the same as on a real daemon. An `INTERVAL_AVERAGE` source needs the interval linkage labels described in the [protocol](../protocol-v0.md). A `SAMPLE_INTERVAL_DURATION` source must be `NANOSECOND` and `DELTA`. None of the bundled scenarios use interval averages.

### `behavior`: value generators

Every value is emitted as `{"type": "f64", "value": ...}`, and every number in a behavior must be finite.

| Behavior | JSON shape | Value at tick `t` |
| --- | --- | --- |
| linear (no `type` key) | `{"start": 1000.0, "step_per_tick": 0.42}` | `start + step_per_tick * t` |
| `constant` | `{"type": "constant", "value": 55.0}` | `value` |
| `piecewise_linear` | `{"type": "piecewise_linear", "segments": [{"start_tick": 0, "start": 100.0, "step_per_tick": 1.0}, ...]}` | Uses the last segment whose `start_tick <= t`: `start + step_per_tick * (t - start_tick)`. The first segment must start at tick 0, and segment starts must strictly increase. Each segment states its own `start`, so a counter can stay continuous or jump on purpose. |
| `sequence` | `{"type": "sequence", "values": [0.0, 100.0], "repeat": true}` | `values[t % len]` with `repeat`. Without `repeat` (the default is `false`), the last value is held. `values` must not be empty. |
| `wrapped_counter` | `{"type": "wrapped_counter", "start": 95.0, "step_per_tick": 3.0, "modulus": 100.0}` | `(start + step_per_tick * t)` reduced into `[0, modulus)`. `modulus` must be > 0. |

`wattch-testd` never sets the `wrap_count` field. A scripted wrap appears only as a drop in the raw value. The daemon-tracked `wrap_count` comes from the `linux-rapl` backend.

### `emission`: gaps, late start, disappearance

`emission` is optional. A source emits at tick `t` when all of these hold: `t >= start_tick`, `t <= stop_after_tick` (when set), `t` is not in `skip_ticks`, and `(t - start_tick)` is a multiple of `every_n_ticks`.

| Field | Default | Use |
| --- | --- | --- |
| `start_tick` | `0` | Source appears late. |
| `stop_after_tick` | none | Last tick that emits (inclusive). After it the source disappears from batches but stays advertised in `HelloResponse`. Must not be less than `start_tick`. |
| `skip_ticks` | `[]` | Gaps: these ticks produce no sample. |
| `every_n_ticks` | `1` | Sub-sampling. Must be > 0. |

### `timestamp`: drift and jitter (dry run only)

`timestamp` is optional. In a dry run, a sample's `monotonic_ns` is `t * tick_ns + offset_ns + t * drift_ns_per_tick + jitter_ns[t % len]`, clamped to the `u64` range. All three fields default to zero or empty. A live daemon ignores `timestamp` because it owns the clock.

### `record_events`: scheduled markers

`wattch-testd` never emits these itself. A client that drives the fixture sends each one as an ordinary `RecordEvent`. It does so after it receives the raw batch whose `batch_sequence_no` equals `record_after_tick`, and the daemon stamps the time it receives the request. This models a marker that arrives late without backdating it. `crates/wattch-testd/tests/serve.rs` drives events this way. `wattch capture` does not send them, and the dry run does not print them.

| Field | Notes |
| --- | --- |
| `event_id` | Unique within the scenario. |
| `kind` | Event kind, for example `TARGET_SPAWN`. |
| `intended_tick` | Tick at which the action conceptually happened. Must be `< ticks`. |
| `record_after_tick` | Must be `< ticks` and `>= intended_tick`. |
| `labels` | Optional string map. |

The event must also pass the protocol's `RecordEvent` checks (non-empty ids, size limits, no control characters).

### Faults at a glance

| Fault | How to script it | Bundled example |
| --- | --- | --- |
| Counter wrap | `wrapped_counter` behavior | `quality_faults.json` source 1 |
| Trace gap | `emission.skip_ticks` | `quality_faults.json` source 2 |
| Source disappearance | `emission.stop_after_tick` | `quality_faults.json` source 3 |
| Clock drift and jitter | `timestamp` (dry run only) | `quality_faults.json` source 5 |
| Sampling alias | `sequence` with `repeat` plus `emission.every_n_ticks` | `quality_faults.json` source 6 |
| Delayed marker | `record_events` | `quality_faults.json` event `target-spawn-delayed` |
| Phase changes, jumps | `piecewise_linear` | `causal_*.json` |

The same faults, as the dry run prints them:

![Five small charts, one per source of quality_faults.json: a counter wrap, a two-tick trace gap, a source that stops after tick 5, timestamps drifting 100 microseconds per tick, and a 0/100 W signal that sampling every second tick sees as constant 0](../assets/figures/quality-faults.light.svg#gh-light-mode-only)
![Five small charts, one per source of quality_faults.json: a counter wrap, a two-tick trace gap, a source that stops after tick 5, timestamps drifting 100 microseconds per tick, and a 0/100 W signal that sampling every second tick sees as constant 0](../assets/figures/quality-faults.dark.svg#gh-dark-mode-only)

*Byte-for-byte deterministic: `wattch-testd --dry-run --scenario examples/scenarios/quality_faults.json`.*

## A minimal scenario

This file was loaded with `--dry-run`, served live, and captured with `wattch capture`. It has a wrapping energy counter and a GPU power source with one gap:

```json
{
  "scenario_id": "minimal_v0",
  "run_id": "run-minimal",
  "node_id": "dev-box",
  "tick_ns": 10000000,
  "ticks": 6,
  "sources": [
    {
      "local_source_id": 1,
      "source_uid": "det://dev-box/cpu/package/0/energy",
      "node_id": "dev-box",
      "backend": "deterministic",
      "kind": "CPU_PACKAGE_ENERGY",
      "unit": "JOULE",
      "temporality": "CUMULATIVE",
      "evidence_class": "RAW_HARDWARE_COUNTER",
      "source_path": "cpu/package/0/energy",
      "clock_domain": "monotonic",
      "sampling_mode": "SYNTHETIC",
      "max_value": 100.0,
      "behavior": { "type": "wrapped_counter", "start": 95.0, "step_per_tick": 3.0, "modulus": 100.0 }
    },
    {
      "local_source_id": 2,
      "source_uid": "det://dev-box/gpu/0/power",
      "node_id": "dev-box",
      "backend": "deterministic",
      "kind": "GPU_POWER",
      "unit": "WATT",
      "temporality": "INSTANT",
      "evidence_class": "RAW_SENSOR_READING",
      "source_path": "gpu/0/power",
      "clock_domain": "monotonic",
      "sampling_mode": "SYNTHETIC",
      "behavior": { "type": "sequence", "values": [20.0, 35.0, 50.0] },
      "emission": { "skip_ticks": [2] }
    }
  ]
}
```

Dry-run values:

| Tick | Source 1 | Source 2 |
| --- | --- | --- |
| 0 | 95.0 | 20.0 |
| 1 | 98.0 | 35.0 |
| 2 | 1.0 | no sample |
| 3 | 4.0 | 50.0 |
| 4 | 7.0 | 50.0 |
| 5 | 10.0 | 50.0 |

A live 100 ms capture at `--interval-ms 10` printed `captured 10 batches / 19 samples`. Source 1 kept counting past tick 5 (13.0, 16.0, …). Source 2 had 9 samples numbered `0..8`, with no sequence gap.

`wattch validate --input scenario.json` checks only the descriptors in `sources`. It does not check behaviors or the node match. `wattch-testd --dry-run` checks the whole file.

## Bundled scenarios

All bundled scenarios live in [`examples/scenarios/`](https://github.com/chakib-belgaid/wattch/tree/main/examples/scenarios). The `causal_*` and `quality_faults` scenarios have known-answer files in [`crates/wattch-testd/tests/fixtures/truth/`](https://github.com/chakib-belgaid/wattch/tree/main/crates/wattch-testd/tests/fixtures/truth). [`scenario_fixtures.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-testd/tests/scenario_fixtures.rs) checks them offline from the behaviors. The daemon computes none of these answers.

| Scenario | Node, ticks × `tick_ns` | What it simulates | Useful for |
| --- | --- | --- | --- |
| [`laptop_cpu_gpu_nested.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/laptop_cpu_gpu_nested.json) | `local-dev`, 10 × 10 ms | Six linear sources: package energy (J, cumulative), core 0 and DRAM energy nested under package, GPU instant power (W), C10 residency gauge (%), system wakeup counter. | Default development daemon. Used by the Python, MCP and `serve.rs` integration tests. |
| [`perf_rapl_fixed_point.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/perf_rapl_fixed_point.json) | `local-dev`, 10 × 10 ms | Package and nested DRAM counters in `JOULE_2_NEG_32` (value × 2^-32 J), the unit used by `linux-perf-rapl`. Package starts at 2^32 (1 J). | Testing client handling of fixed-point counts. See [ADR 0002](../decisions/0002-perf-rapl-and-fixed-point-unit.md). |
| [`quality_faults.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/quality_faults.json) | `deterministic-lab`, 10 × 10 ms | Ids 1, 2, 3, 5, 6: a counter wrapping at 100 (95, 98, 1, …), a gauge with ticks 3–4 missing, a sensor that stops after tick 5, a wakeup counter with drift and jitter in clock domain `synthetic-drifting`, a 0/100 W alternating source sampled every 2 ticks (always reads 0.0). Also one delayed `TARGET_SPAWN` marker (intended tick 1, sent after tick 4). | Gap, wrap and disappearance handling in clients and artifact readers. |
| [`causal_additive_null.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/causal_additive_null.json) | `deterministic-lab`, 25 × 1 s | Package energy, frequency, C10 residency, wakeups in 4-tick phases: idle control, background control, then P1 and P2 each alone and with background. | Null case: each program's extra energy per tick is the same with and without background (0.4 and 0.25 J/tick). |
| [`causal_interference_reversal.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/causal_interference_reversal.json) | `deterministic-lab`, 25 × 1 s | Same sources and phase layout. | Ranking reversal: P1 uses 0.2 J/tick more than P2 alone, but 0.35 J/tick less under background load. |
| [`causal_low_priority_dvfs.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/causal_low_priority_dvfs.json) | `deterministic-lab`, 29 × 1 s | Package energy, frequency, C10 residency, and a completed-work counter (`BENCHMARK_MARKER`). Four arms each complete 100 work units. | Low priority runs longer and uses less energy (10.8 vs 12 J) only while it avoids the high frequency state. In the fixed-frequency arms it uses more (9.6 vs 8.8 J). |
| [`causal_carryover_confounding.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/causal_carryover_confounding.json) | `deterministic-lab`, 25 × 1 s | Package energy, temperature, throttling %, deep-idle residency. A hot predecessor run, then P2 immediately and again after a washout. | Order bias: P2 reads 8.8 J right after the hot run and 11.2 J when rested. |
| [`causal_treatment_timing_confounding.json`](https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/causal_treatment_timing_confounding.json) | `deterministic-lab`, 17 × 1 s | Package energy and an exogenous background-demand gauge. The same treatment starts in a quiet and a busy phase. | Matched controls: raw energy is 6 vs 10 J, but both increments are 2 J after subtracting the matching control window. |

## How the tests use wattch-testd

- [`clients/python/tests/test_integration_testd.py`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/tests/test_integration_testd.py) starts the real binary `target/debug/wattch-testd` with `laptop_cpu_gpu_nested.json` on a unique `/tmp` socket passed via `--socket`. It waits up to 5 s for the socket and terminates the process afterwards. The module is skipped when the binary is missing, so build it first (`cargo build -p wattch-testd`; `just test-python` and the CI Python job both do this). It covers the hello and source list (6 sources), periodic capture, abandoning a stream mid-capture, `EnergyMeter` energy, event reads tied to a batch, and milestone-only `EnergyMeter(interval_ms=0)` (3 batches: opening, event read, closing). The rest of the Python suite uses the pure-Python `FakeDaemon` in `conftest.py` instead.
- [`crates/wattch-testd/tests/serve.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-testd/tests/serve.rs) runs the server in-process. It checks that live backend values equal the dry-run golden values, serves the laptop scenario over a socket, and sends `quality_faults.json` across a live socket, including the delayed marker.
- [`crates/wattch-testd/tests/scenario_fixtures.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-testd/tests/scenario_fixtures.rs) validates every extended scenario and checks the truth fixtures.
- `crates/wattch-mcp/tests/capture.rs` serves the laptop scenario through `DeterministicBackend` to test MCP capture artifacts.
- The `wattch` CLI has no testd-specific mode. It finds a `wattch-testd` socket through the discovery order above, and `wattch validate` accepts scenario files. The CLI's own tests use small in-process backends.

## Related: `examples/bench/polling_vs_batching.toml`

[`polling_vs_batching.toml`](https://github.com/chakib-belgaid/wattch/blob/main/examples/bench/polling_vs_batching.toml) is not a scenario and is not read by `wattch-testd` or any other code. It is a spec for a benchmark layer that does not exist yet. The file says so itself: `status = "spec only; benchmark layer not implemented in the starting phase"`. It describes two workload versions, warmup, measurement and cooldown phases, 10 paired-randomized repetitions, and the signals to collect. The worker commands it names under `examples/workloads/` do not exist in the repository.
