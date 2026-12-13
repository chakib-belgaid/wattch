---
title: Sources and samples
sidebar_label: Sources and samples
description: The data model you need to read a Wattch trace, covering source descriptors, the closed enums, compact raw samples, source hierarchy, counter wraps, events, and the validation rules.
---

A Wattch trace has two parts:

- **Source descriptors**, sent once per source. They say what a number means: its unit, whether it is a counter or a reading, where it sits in the hardware topology, and how much trust it deserves.
- **Raw samples**, sent on the hot path. They carry only a numeric source id, a sequence number, a timestamp and a value.

A sample means nothing without its descriptor. Read the descriptors before you read the samples.

```mermaid
flowchart LR
  H["HelloResponse.sources[]<br/>(also manifest.json / sources.json)"] --> D["SourceDescriptor<br/>local_source_id = 1<br/>unit = MICROJOULE<br/>temporality = CUMULATIVE"]
  B["RawSampleBatch"] --> S["RawSample<br/>source_id = 1<br/>sequence_no, monotonic_ns, value"]
  S -- "source_id = local_source_id" --> D
```

The types live in [`crates/wattch-core/src/model.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-core/src/model.rs). The wire rules are in [Protocol v0](../protocol-v0.md). The schema draft is [`proto/wattch/v0/wattch.proto`](https://github.com/chakib-belgaid/wattch/blob/main/proto/wattch/v0/wattch.proto). Live frames carry JSON payloads, so the JSON names below are the ones you will see on disk.

## Source descriptors

| Field | Type | Required | Meaning |
|---|---|---|---|
| `local_source_id` | `u32` | yes | Numeric id that samples use as `source_id`. Valid only inside one daemon or run. |
| `source_uid` | string | yes | Stable logical identity, for example `synthetic://local-node/cpu/package/0/energy` or `rapl://<node>/intel-rapl:0`. |
| `node_id` | string | yes | Node that produced the source. `wattch-powerd` uses `local-node` unless you pass `--node-id`. |
| `backend` | string | yes | Producer name: `linux-rapl`, `linux-perf-rapl`, `apple-powermetrics`, `linux-os`, `synthetic`, or `deterministic` for `wattch-testd` scenarios. This is a free string, not an enum. |
| `kind` | `SourceKind` | yes | What is measured. |
| `unit` | `Unit` | yes | What the stored number means. |
| `temporality` | `Temporality` | yes | How the value behaves over time. |
| `evidence_class` | `EvidenceClass` | yes | What kind of claim the value can support. |
| `source_path` | string | yes | Stable hierarchical path, for example `cpu/package/0/energy` or `powercap/intel-rapl/0/1/energy`. |
| `parent_source_uid` | string or null | no | Parent in a nested topology, for example package → core. |
| `clock_domain` | string | yes | Clock that `monotonic_ns` is taken from. Every current backend writes `monotonic`. |
| `sampling_mode` | `SamplingMode` | yes | How values are acquired. |
| `nominal_period_ns` | `u64` or null | no | Native period of the source, when it has one. `apple-powermetrics` sets it, while RAPL and synthetic sources leave it null. |
| `max_value` | `f64` or null | no | Upper bound of the value. For wrapping counters this is the wrap range. For example, `linux-rapl` copies `max_energy_range_uj` here. |
| `resolution` | `f64` or null | no | Smallest step, in `unit`. |
| `labels` | map string → string | no (defaults to `{}`) | Backend details and reserved `wattch.*` linkage labels. |

:::note
There is no `ClockDomain` enum in the code today. `clock_domain` is a plain string. The daemon-wide clock epoch is identified separately by `clock_instance_id` in `HelloResponse` and in the run manifest (see [Run artifacts](./run-artifacts.md)).
:::

This is a real descriptor from a `wattch-powerd --backend synthetic` capture:

```json
{
  "local_source_id": 2,
  "source_uid": "synthetic://local-node/cpu/package/0/core/energy",
  "node_id": "local-node",
  "backend": "synthetic",
  "kind": "CPU_CORE_ENERGY",
  "unit": "MICROJOULE",
  "temporality": "CUMULATIVE",
  "evidence_class": "RAW_HARDWARE_COUNTER",
  "source_path": "cpu/package/0/core/energy",
  "parent_source_uid": "synthetic://local-node/cpu/package/0/energy",
  "clock_domain": "monotonic",
  "sampling_mode": "SYNTHETIC",
  "nominal_period_ns": null,
  "max_value": 262143328850.0,
  "resolution": 1.0,
  "labels": {}
}
```

### Reserved labels

Labels are mostly free-form backend detail. For example, `linux-rapl` records `zone`, `zone_name` and `driver_namespace`, and `linux-os` records `native_unit` and `conversion` when it normalizes kHz, µs or m°C (see [powerd](../powerd.md)). The following keys have defined meaning in `wattch-core`:

| Label | Allowed on | Meaning |
|---|---|---|
| `wattch.interval_duration_source_uid` | `INTERVAL_AVERAGE` only (required) | `source_uid` of the linked `SAMPLE_INTERVAL_DURATION` source. |
| `wattch.interval_anchor` | `INTERVAL_AVERAGE` only (required) | Must be `ENDS_AT_DAEMON_RECEIPT_TIMESTAMP`: the sample timestamp marks the end of the native interval on the daemon clock. |
| `wattch.interval_timeline_reconstruction` | `INTERVAL_AVERAGE` only (optional) | `AFFINE_NATIVE_ELAPSED_TO_DAEMON_RECEIPTS_V1` or `..._V2`, which names the offline reconstruction to use. |
| `wattch.wrap_guard_interval_ms` | wrap-guarded cumulative sources | The daemon's internal wrap-guard polling interval, in milliseconds. Set by `linux-rapl`. |

## Closed enums

Enum values are `SCREAMING_SNAKE_CASE` strings in JSON. Any other value fails to deserialize, so a trace or scenario with an unknown unit or kind is rejected rather than guessed at. The `.proto` draft also has `*_UNSPECIFIED = 0` entries. They are protobuf defaults, not valid JSON values.

### SourceKind

| Wire name | Meaning | Emitted today by |
|---|---|---|
| `CPU_PACKAGE_ENERGY` | CPU package energy domain | `linux-rapl`, `linux-perf-rapl`, `synthetic` |
| `PLATFORM_ENERGY` | Platform-level domain such as Intel RAPL PSys. Not interchangeable with package energy or whole-machine wall energy. | `linux-rapl` (`psys`), `linux-perf-rapl` (`energy-psys`) |
| `CPU_CORE_ENERGY` | Core sub-domain of a package | `linux-rapl`, `linux-perf-rapl`, `synthetic` |
| `DRAM_ENERGY` | DRAM domain | `linux-rapl`, `linux-perf-rapl`, `synthetic` |
| `CPU_POWER` | CPU power | `apple-powermetrics` |
| `GPU_POWER` | GPU power | `apple-powermetrics`, `synthetic` |
| `ANE_POWER` | Apple Neural Engine power | `apple-powermetrics` |
| `WALL_POWER` | Wall (outlet) power | no current backend |
| `C_STATE_RESIDENCY` | Time spent in a CPU idle state | `linux-os` (cumulative ns per CPU and state) |
| `P_STATE_FREQUENCY` | CPU frequency | `linux-os` |
| `WAKEUP_COUNTER` | Wakeup-like event counts | `linux-os` (cpuidle `usage`, wakeup-source `event_count`) |
| `CONTEXT_SWITCH_COUNTER` | Context switches | `linux-os`, per-capture cgroup sources |
| `INTERRUPT_COUNTER` | Interrupts | `linux-os` |
| `SAMPLE_INTERVAL_DURATION` | Native duration of an interval-average frame | `apple-powermetrics` (`elapsed_ns`) |
| `BENCHMARK_EVENT` | Benchmark event source | no current backend |
| `AI_SPAN_EVENT` | AI span event source | no current backend |
| `OTHER` | Anything else. Read `source_path` and `labels`. | `linux-os` (CPU time, run queue, thermal), cgroup sources, unrecognized RAPL zones |

The same kind can come with different units and temporalities. `linux-os` C-state residency is `NANOSECOND` / `CUMULATIVE`, while the `wattch-testd` nested scenario models it as `PERCENT` / `GAUGE`. Always read `unit` and `temporality`, not just `kind`.

### Unit

| Wire name | Meaning | Emitted today by |
|---|---|---|
| `JOULE` | joules | `wattch-testd` scenarios |
| `MICROJOULE` | microjoules (powercap `energy_uj`) | `linux-rapl`, `synthetic` |
| `JOULE_2_NEG_32` | value × 2⁻³² J, exact fixed point (Linux perf RAPL count) | `linux-perf-rapl` |
| `WATT` | watts | `synthetic` |
| `MILLIWATT` | milliwatts | `apple-powermetrics` |
| `NANOSECOND` | duration | `apple-powermetrics`, `linux-os`, cgroup sources |
| `PERCENT` | percent | `wattch-testd` scenarios |
| `COUNTER` | dimensionless count | `linux-os`, cgroup sources |
| `HERTZ` | frequency | `linux-os` |
| `CELSIUS` | temperature | `linux-os` |
| `BYTE` | bytes | no current backend |
| `UNKNOWN` | unspecified | no current backend; it is in the Rust enum but not in the `.proto` draft |

Energy and power backends never rescale hardware counts. A RAPL counter stays in µJ and a perf count stays in 2⁻³² J. Conversion is an offline step.

### Temporality

| Wire name | Meaning | How to use the value |
|---|---|---|
| `CUMULATIVE` | Monotonically increasing counter | Subtract two samples. Watch for wraps at `max_value`. |
| `INSTANT` | Instantaneous reading, for example watts at a timestamp | A point observation |
| `INTERVAL_AVERAGE` | Average over a source-reported native interval | Needs the linked duration source and the anchor label. See [Protocol v0](../protocol-v0.md). |
| `DELTA` | Already a delta over a known interval | Used by `SAMPLE_INTERVAL_DURATION` sources |
| `GAUGE` | State-like value: utilization, residency percent, frequency, temperature | A state observation |
| `EVENT` | Event-like counter or marker | — |

### EvidenceClass

Evidence classes exist to prevent overclaiming. A tool estimate must not be reported as if it were a hardware counter.

| Wire name | Meaning | Emitted today by |
|---|---|---|
| `RAW_HARDWARE_COUNTER` | Hardware counter as read | `linux-rapl`, `linux-perf-rapl`; `synthetic` energy counters imitate this class |
| `RAW_SENSOR_READING` | Direct sensor reading | `synthetic` GPU power |
| `OS_TELEMETRY` | Kernel-reported counters and state | `linux-os`, cgroup sources |
| `TOOL_DERIVED_ESTIMATE` | Output of a vendor tool's model | `apple-powermetrics` |
| `MODEL_DERIVED_ESTIMATE` | Attribution model output | no current backend |
| `BENCHMARK_MARKER` | Phase, request or token markers | no current backend |

### SamplingMode

| Wire name | Meaning | Emitted today by |
|---|---|---|
| `PERIODIC` | The source produces frames on its own native period | `apple-powermetrics` |
| `EVENT` | Event-driven (the `.proto` symbol is `SAMPLING_MODE_EVENT`, the JSON value is `EVENT`) | no current backend |
| `POLLED` | Read by the daemon when it samples | `linux-rapl`, `linux-perf-rapl`, `linux-os`, cgroup sources |
| `IMPORTED` | Imported from outside the daemon | no current backend |
| `SYNTHETIC` | Generated, not measured | `synthetic`, `wattch-testd` scenarios |

## Raw samples

The hot-path sample has no strings, no units and no backend names:

| Field | Type | Meaning |
|---|---|---|
| `source_id` | `u32` | `local_source_id` of the descriptor |
| `sequence_no` | `u64` | Per-source sequence number |
| `monotonic_ns` | `u64` | Daemon monotonic clock, in nanoseconds |
| `value` | tagged | `{"type": "i64" \| "f64" \| "bytes", "value": ...}` |
| `wrap_count` | `u64`, optional | Daemon-tracked wrap count. Omitted when absent. |
| `wrap_discontinuous` | bool, optional | `true` if wraps may have been missed. Omitted when `false`. |

Samples travel in a `RawSampleBatch` with `run_id`, `node_id`, `batch_sequence_no` and `samples[]`. A batch holds at most one sample per source. These are the first samples of a real synthetic capture:

```json
{"run_id":"run-1797173888187","node_id":"local-node","batch_sequence_no":0,"samples":[
  {"source_id":1,"sequence_no":0,"monotonic_ns":3043250777,"value":{"type":"i64","value":1000085674}},
  {"source_id":4,"sequence_no":0,"monotonic_ns":3043250777,"value":{"type":"f64","value":12.36}},
  {"source_id":5,"sequence_no":0,"monotonic_ns":3043410835,"value":{"type":"i64","value":7392}}
]}
```

Things to know when reading them:

- `monotonic_ns` is not Unix time. It belongs to the daemon clock epoch named by `clock_instance_id`. Do not align timestamps from different clock instances without an explicit synchronization anchor.
- Samples in one batch can have different timestamps. Above, source 5 (`linux-os`) was read about 160 µs after sources 1–4 (`synthetic`): a composite keeps each child backend's own instant.
- `sequence_no` moves forward per source, and `batch_sequence_no` moves forward per stream. Forward gaps are valid evidence and are reported as a quality signal. Replays and regressions are rejected.

Plotted, a cumulative counter is a rising line; the watts a reader expects
exist only after a client divides deltas by time:

![Raw cumulative package counter rising over a 2 second synthetic capture, and the derived power per 100 ms window for package, core, DRAM and GPU](../assets/figures/capture-power.light.svg#gh-light-mode-only)
![Raw cumulative package counter rising over a 2 second synthetic capture, and the derived power per 100 ms window for package, core, DRAM and GPU](../assets/figures/capture-power.dark.svg#gh-dark-mode-only)

*Synthetic backend, seed 7. Regenerate with `docs/assets/figures/generate.py`.*

## Source hierarchy

Nesting is expressed by `source_path` and `parent_source_uid`. This is the topology of the synthetic backend:

```mermaid
flowchart TD
  P["1 cpu/package/0/energy<br/>CPU_PACKAGE_ENERGY"] --> C["2 cpu/package/0/core/energy<br/>CPU_CORE_ENERGY"]
  P --> D["3 cpu/package/0/dram/energy<br/>DRAM_ENERGY"]
  G["4 gpu/0/power<br/>GPU_POWER (no parent)"]
```

On real Linux RAPL the same shape comes from powercap zones. `intel-rapl:0` is the package, and its subzones such as `intel-rapl:0:0` carry `parent_source_uid = rapl://<node>/intel-rapl:0`.

The daemon does not aggregate parents and children. A parent/child link records the topology the backend exposes. It does not guarantee that the child's energy is separate from the parent's. On RAPL, the core domain is a sub-domain of the package, so adding package and core counts the core energy twice.

The synthetic backend imitates this. On each tick it derives the core step (about half) and the DRAM step (about an eighth) from the package step. From the synthetic capture above, the deltas between the first two batches were:

| Source | Δ (µJ) |
|---|---|
| package | 164 162 |
| core (child) | 87 508 |
| dram (child) | 21 595 |

Adding all three gives 273 265 µJ, a number that describes nothing: the child steps were derived from the package step, not measured beside it. Over a whole capture the error is large:

![Bar chart: the package total compared with the naive sum of package, core and DRAM, which is about two thirds larger](../assets/figures/nested-double-count.light.svg#gh-light-mode-only)
![Bar chart: the package total compared with the naive sum of package, core and DRAM, which is about two thirds larger](../assets/figures/nested-double-count.dark.svg#gh-dark-mode-only)

*Synthetic backend, seed 7. The top-level total is what `pywattch` reports as `total_joules`.*

:::warning
Never sum parent and child counters. Do not sum independent sources either, unless an offline measurement boundary shows they are disjoint. `intel-rapl` and `intel-rapl-mmio` zones can expose overlapping views of the same physical domain. [powerd](../powerd.md) lists which claims each backend supports.
:::

## Counter wraps

Hardware RAPL registers are 32-bit counters with no overflow flag. Wattch handles this without touching the raw value:

- `max_value` on the descriptor gives the wrap range. For `linux-rapl` it is the zone's `max_energy_range_uj`.
- `value` is always the untouched hardware reading.
- On wrap-guarded sources, each sample also carries `wrap_count`, which counts wraps seen since the daemon started tracking. A background guard in the daemon polls at least as often as `wattch.wrap_guard_interval_ms`, so wraps are seen even when no capture is reading.
- `wrap_discontinuous: true` means the guard missed its safe window or detected a suspend jump, so wraps may have been lost. Once set for a zone, it stays set for the rest of the daemon's lifetime.

To compute a cumulative delta offline from two samples of one source:

```text
ΔE = (wrap_count_end − wrap_count_start) × max_value + (value_end − value_start)
```

Reject the window if either sample has `wrap_discontinuous: true` or if `wrap_count_end < wrap_count_start`. The design is in [ADR 0003](../decisions/0003-milestone-mode-and-wrap-count.md).

![Line chart: a raw counter climbs to 98 J, drops to 1 J at the wrap, and climbs again; the unwrapped series adds 100 J back and keeps rising](../assets/figures/counter-wrap.light.svg#gh-light-mode-only)
![Line chart: a raw counter climbs to 98 J, drops to 1 J at the wrap, and climbs again; the unwrapped series adds 100 J back and keeps rising](../assets/figures/counter-wrap.dark.svg#gh-dark-mode-only)

*Deterministic data from `wattch-testd --dry-run` on `examples/scenarios/quality_faults.json`. That scenario has no `wrap_count`, so the client can only infer one wrap per interval from the value going down; `wrap_count` removes that ambiguity on `linux-rapl`.*

Today only `linux-rapl` sets `wrap_count`. `linux-perf-rapl` counts are already accumulated by the kernel into 64-bit values. The synthetic backend declares a `max_value` but does not emit `wrap_count`. A wrap-tracked sample has this shape (illustrative values):

```json
{"source_id":1,"sequence_no":42,"monotonic_ns":91500000000,"value":{"type":"i64","value":1234567},"wrap_count":2}
```

## Events and markers

Benchmark markers are **not** samples and have no source descriptor. A client sends `RecordEvent { run_id, event_id, kind, labels }`, and the daemon stamps it with its own `node_id` and `monotonic_ns`. Clients never supply an authoritative timestamp.

| Field | Meaning |
|---|---|
| `event_id` | Unique within the capture. Non-empty, at most 256 bytes, no control characters. |
| `run_id`, `node_id` | Identity of the capture |
| `monotonic_ns` | Daemon receipt time, on the same clock as samples |
| `kind` | Free-form string, at most 256 bytes |
| `labels` | At most 64 entries. Keys are at most 128 bytes and values at most 1024 bytes. |
| `read` | Optional `{batch_sequence_no, read_start_ns, read_end_ns}` that links to a raw batch read for this event |

Events travel in their own `EventBatch` stream, which has its own `batch_sequence_no` space. Comparing raw and event batch numbers has no meaning. The one exception is `read.batch_sequence_no`, which names a raw batch. This is a real event from a milestone-only `wattch run --interval-ms 0`:

```json
{"event_id":"target-exit","run_id":"demo-milestone-r01","node_id":"local-node",
 "monotonic_ns":27102224636,"kind":"TARGET_EXIT","labels":{"returncode":"0"},
 "read":{"batch_sequence_no":1,"read_start_ns":27102343466,"read_end_ns":27102571571}}
```

In the same run, `TARGET_SPAWN` and `TARGET_EXEC` carried no `read`. They came less than 10 ms after the previous read, and the daemon keeps a minimum spacing between reads. Do not assume every event has one.

The `BENCHMARK_EVENT` and `AI_SPAN_EVENT` kinds, `EVENT` temporality and `BENCHMARK_MARKER` evidence class describe event-like *sources*. Daemon-stamped markers do not need them.

## Validation rules

Validation lives in [`crates/wattch-core/src/validate.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-core/src/validate.rs). It runs at daemon startup, in `wattch-testd` scenario loading, on the client handshake, when writing and reading run artifacts, and in `wattch validate`.

**Deserialization.** Every required field must be present, and every enum value must be a known variant. Optional fields may be null or omitted.

**Per descriptor** (`validate_source_descriptor`):

- `source_uid`, `node_id`, `backend`, `source_path` and `clock_domain` must not be empty or whitespace.
- An `INTERVAL_AVERAGE` source must carry `wattch.interval_duration_source_uid` and `wattch.interval_anchor=ENDS_AT_DAEMON_RECEIPT_TIMESTAMP`. If it carries `wattch.interval_timeline_reconstruction`, the value must be V1 or V2.
- Any other temporality must not carry those three interval labels.
- A `SAMPLE_INTERVAL_DURATION` source must be `NANOSECOND` and `DELTA`.

**Per source set** (`validate_source_set`):

- `local_source_id` values are unique.
- `source_uid` values are unique.
- Each `INTERVAL_AVERAGE` source's linked duration source exists, is `SAMPLE_INTERVAL_DURATION` / `NANOSECOND` / `DELTA`, and shares its `node_id`, `backend`, `clock_domain` and `evidence_class`.

**Per stream** (`RawStreamValidator`):

- Every descriptor's `node_id` equals the stream's `node_id`.
- Each batch's `run_id` and `node_id` match the capture.
- `batch_sequence_no` strictly increases.
- Every `source_id` is advertised and appears at most once per batch.
- Per source, `sequence_no` strictly increases and `monotonic_ns` never decreases.

These are real `wattch validate` outputs for malformed variants of `examples/scenarios/laptop_cpu_gpu_nested.json`:

| Defect | Error |
|---|---|
| Two descriptors with the same `source_uid` | `duplicate source uid: det://local-dev/cpu/package/0/energy` |
| Two descriptors with `local_source_id: 1` | `duplicate local source id: 1` |
| `source_path` is `" "` | `missing required field: source_path` |
| `clock_domain` omitted | `` missing field `clock_domain` `` |
| `unit: "KILOWATT_HOUR"` | ``unknown variant `KILOWATT_HOUR`, expected one of `JOULE`, …`` |
| `INSTANT` changed to `INTERVAL_AVERAGE` without labels | `INTERVAL_AVERAGE requires descriptor label "wattch.interval_duration_source_uid"` |
| `kind: SAMPLE_INTERVAL_DURATION` on a `WATT`/`INSTANT` source | `SAMPLE_INTERVAL_DURATION must use NANOSECOND and DELTA` |

:::note[What validation does not check today]
It does not check that `parent_source_uid` names a source in the set. It does not check general unit/temporality/kind compatibility beyond the `SAMPLE_INTERVAL_DURATION` rule. It does not check that values stay within `max_value`. Treat these as reader responsibilities.
:::
