---
title: Architecture
sidebar_label: Architecture
description: How the Wattch daemons, protocol, clients, energy record and converters fit together, and which layer owns which responsibility.
---

Wattch is a **protocol-first measurement spine**. A privileged daemon acquires
raw values; a strict, versioned protocol carries them; unprivileged clients
record, replay and interpret them. After the meter, one energy record carries
each result to the optional stages and the tools. This page describes the
boundaries and why they exist.

## Data flow

```mermaid
flowchart LR
  subgraph priv["Privileged"]
    SRC["producers<br/>RAPL · perf · NVML<br/>powermetrics · OS"]
    PD["wattch-powerd"]
    SRC -- "raw reads" --> PD
  end
  subgraph unpriv["Unprivileged"]
    M["meter<br/>samples to joules"]
    E["impact estimator<br/>optional"]
    C["converters<br/>optional"]
    U["consumers<br/>pywattch · Java · JS · Go"]
    T["presentation<br/>CLI · MCP · VS Code"]
  end
  PD -- "raw samples<br/>+ events" --> M
  PD -- "raw samples<br/>+ events" --> E
  M -- "energy record" --> C
  E -. "energy record<br/>(planned)" .-> C
  E -- "ImpactRecord<br/>(today)" --> U
  M -- "energy record" --> U
  C -- "record<br/>+ conversion" --> U
  U --> T
```

Data moves one way. The meter turns raw samples into joules and produces an
**energy record**: joules for one boundary, whether it was measured or
estimated, its validity verdict, and any conversions made from it. The
estimator and the converters are optional, and a consumer receives the same
record whether or not they ran. The dotted edge is planned: the estimator
still returns its own `ImpactRecord`. The decision is
[ADR 0006](../decisions/0006-energy-record-and-optional-stages.md).

Three rules keep this from becoming a pipeline that users have to assemble:

- **The stages share no interface.** The estimator needs raw samples and events,
  so it is a second way to produce a record. Only a converter has a record on
  both sides. There is no stage registry and no pipeline configuration.
- **Each stage is written once and reached by a command** that reads and writes
  the record as JSON, so another language calls it instead of porting it.
- **Nothing after the meter runs inside the measured window.** Records are built
  and converted after the workload has finished.

What exists today, and what does not:

| Part | State in 0.6 |
| --- | --- |
| Energy record | `pywattch.record`, with `EnergySample.records()` giving one record per domain |
| Converters | `pywattch.convert`, the `wattch-convert` command and two carbon plugins. See [Converting energy](../guides/converting-energy.md) |
| Estimator emitting the record | Not built. `wattch-impact` still returns its own `ImpactRecord` |
| Records from the Java, JavaScript and Go clients | Not built. They can call `wattch-convert` with a number of joules |
| One shared meter | Not built. Each client has its own |

## Components

```mermaid
flowchart TB
  subgraph priv["Privileged side"]
    HW["RAPL powercap / perf PMU<br/>NVIDIA NVML<br/>Apple powermetrics<br/>/proc, cgroups"]
    PD["wattch-powerd"]
    HW --> PD
  end
  TD["wattch-testd<br/>(scripted scenarios)"]
  subgraph unpriv["Unprivileged side"]
    CLI["wattch CLI"]
    PY["pywattch<br/>meter · profiler · energy tests · impact"]
    OC["Java · JavaScript · Go<br/>clients"]
    CV["wattch-convert<br/>+ converter plugins"]
    MCP["wattch-mcp"]
    VS["VSCode Energy Tests"]
  end
  RUNS[("runs/&lt;run-id&gt;/<br/>immutable artifacts")]
  PD -- "Unix socket<br/>protocol v0.4" --> CLI
  PD -- "Unix socket" --> PY
  PD -- "Unix socket" --> OC
  PY -- "energy record (JSON)" --> CV
  TD -- "same protocol" --> CLI
  TD -- "same protocol" --> PY
  CLI --> RUNS
  MCP -- "uses the wattch-cli library" --> CLI
  MCP --> RUNS
  VS --> PY
```

| Crate or package | Responsibility |
| --- | --- |
| `crates/wattch-core` | Domain model only: source descriptors, units, evidence classes, samples, manifests, descriptor validation and the raw stream validator. No daemon, CLI or hardware logic. |
| `crates/wattch-protocol` | Frame envelope, version constants, typed v0.4 messages, decoding of older v0.1–v0.3 frames, shared socket-path resolution. |
| `crates/wattch-daemon` | Shared daemon runtime: socket server, sessions, event reads, batching, peer-credential checks. |
| `crates/wattch-powerd` | The powermeter daemon and its backends: `linux-rapl`, `linux-perf-rapl`, `nvidia-nvml`, `apple-powermetrics`, `linux-os` telemetry, `synthetic`. |
| `crates/wattch-testd` | Deterministic daemon serving scenario files over the same runtime. |
| `crates/wattch-cli` | The `wattch` binary: `sources`, `capture`, `run`, `inspect`, `validate`, `version`. |
| `crates/wattch-mcp` | MCP stdio adapter so local coding agents can capture and read artifacts. |
| `clients/python` | `pywattch`: protocol client, pyJoules-style API, handlers, profiler, energy tests, impact estimator, the energy record and the converter interface with `wattch-convert`. |
| `plugins/python` | Converter plugins: `wattch-carbon-ember` and `wattch-carbon-electricitymaps`. |
| `clients/java`, `clients/javascript`, `clients/go` | Ports of pywattch's protocol client, meter, handlers and higher-order helpers. See [Java, JavaScript and Go clients](../guides/other-clients.md). |
| `editors/vscode-energy-tests` | VSCode test view over `pywattch` energy tests. |

Both daemons share `wattch-daemon`, so `wattch-testd` exercises the exact
server, batching and session code that `wattch-powerd` runs in production.

## The privilege boundary

Reading RAPL energy counters needs root (powercap `energy_uj` has been
root-only since Linux 5.10) or `CAP_PERFMON` (perf RAPL). Fine-grained energy
readings are a documented side channel, so that privilege must not spread.

```text
wattch-powerd runs with the privilege required to read the counters
the socket is the boundary: file permissions + peer credentials
clients never read RAPL files directly
```

Normal Python users, test runners and profilers stay unprivileged. This is an
architectural rule, not a deployment preference: no design may require a
client to read counters itself. Details: [Running wattch-powerd](../powerd.md#privilege-model).

## The daemon stays dumb

The daemon **may**:

```text
list sources
describe source capabilities
read raw values
timestamp samples
assign sequence numbers
batch samples
stream raw samples
stamp client-requested events (optionally with a source read)
record metadata
```

The daemon **must not**:

```text
aggregate energy sources
compute derived energy metrics
convert power to energy for benchmark claims
subtract idle baselines
compute joules/token
compare software versions
score impact
make optimization recommendations
generate reports
```

Keeping the privileged component small keeps it auditable, keeps the raw
evidence unbiased by any one interpretation, and lets analysis be re-run on
old traces when the method improves.

## Layers

Wattch separates five layers. This repository implements the first one fully
and parts of the client-side layers.

| Layer | Where it lives | Produces |
| --- | --- | --- |
| Acquisition | `wattch-powerd`, `wattch-testd` | raw values, timestamps, sequence numbers |
| Preprocessing | `pywattch`, `wattch inspect` | deltas, wrap handling, gap detection, energy records |
| Benchmark interpretation | `pywattch.energytest`, profiler | energy per test, per code region |
| Claim / impact analysis | `pywattch.impact` | counterfactual A/B estimates |
| Reporting | `pywattch.convert`, converter plugins | records converted to other units, with sources and limitations. Reports and dashboards are future work |

Interpretation always happens in an unprivileged process, on data that is also
saved raw.

## What happens during a capture

```mermaid
sequenceDiagram
  participant C as Client (wattch / pywattch)
  participant D as Daemon (wattch-powerd)
  participant B as Backend (RAPL, perf, OS, ...)
  C->>D: HelloRequest
  D-->>C: HelloResponse (node_id, clock_instance_id, sources[])
  C->>D: StartCapture (run_id, interval_ms, source_ids)
  D-->>C: StartCaptureAck (accepted_source_ids)
  loop every interval_ms
    D->>B: read selected sources
    D-->>C: RawSampleBatch (source_id, sequence_no, monotonic_ns, value)
  end
  C->>D: RecordEvent (e.g. TARGET_SPAWN)
  D-->>C: RecordEventAck + EventBatch (daemon-stamped)
  C->>D: StopCapture
  D-->>C: StopCaptureAck (batches_sent, samples_sent)
```

1. The **hello** exchange is the control plane. It carries every source
   descriptor once, plus the daemon's node id and clock instance.
2. **Raw sample batches** are the data plane. A sample holds only
   `source_id`, `sequence_no`, `monotonic_ns` and `value`. Metadata never
   repeats on the hot path.
3. **Events** are stamped by the daemon on its own monotonic clock, so markers
   and samples share one timeline.
4. The client writes every frame it receives to the run artifact unchanged,
   then interprets.

Setting `interval_ms = 0` selects milestone-only mode: the daemon reads at
start, at each event, and at stop, and nothing in between
([ADR 0003](../decisions/0003-milestone-mode-and-wrap-count.md)).

## Deterministic first

Real hardware brings noise, permissions, platform differences and clock
issues. `wattch-testd` serves scripted scenarios (nested RAPL-like topologies,
GPU-like instant power, C-state gauges, wakeup counters, counter wraps, gaps)
over the same protocol, so protocol behaviour and clients are validated before
touching hardware. New features are expected to be testable through
`wattch-testd` first. See
[Deterministic testing](../guides/deterministic-testing.md).

## Boundaries that are deliberately absent

A crate, trait or abstraction is added only when it protects protocol
stability, privilege separation, hot-path overhead, trace replayability,
testability or future backend substitution. Not added on purpose:

- No HWPC Sensor or PowerAPI dependency. A future adapter would import or
  bridge their data, not shape the core protocol.
- No pipeline engine. The stages after the meter are reached one command at a
  time, and nothing asks a user to wire them together
  ([ADR 0006](../decisions/0006-energy-record-and-optional-stages.md)).
- No GPU backend beyond NVIDIA, and no NPU backend.
- No impact estimation, reporting or dashboard inside the daemon. The impact
  estimator lives in `pywattch.impact`; a future `wattch-impactd` would be a
  separate unprivileged daemon
  ([ADR 0004](../decisions/0004-cgroup-telemetry-and-impact-estimator.md)).

## Further reading

- [Protocol v0](../protocol-v0.md): wire format, invariants, compatibility.
- [Sources and samples](./sources-and-samples.md): the data model.
- [ADR 0001: Protocol-first foundation](../decisions/0001-protocol-first.md).
- [ADR 0006: One energy record, optional estimator and converters](../decisions/0006-energy-record-and-optional-stages.md).
- [Starting architecture](../architecture-start.md): the original scope
  document, kept for history.
