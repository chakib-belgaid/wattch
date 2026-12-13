---
title: Quick start
sidebar_label: Quick start
description: Start a daemon, list its sources, capture a trace, measure a command, and measure Python code, in about ten minutes.
---

This walkthrough uses the `synthetic` backend so it works on any machine
without privileges. Every command and output below was run against Wattch
0.4.0. Swap in a real backend later; nothing else changes.

It assumes you are in the repository root and have built the workspace as in
[Installation](./installation.md), which puts the binaries in `target/release/`:

```bash
cargo build --workspace --release
```

## 1. Start a daemon

```bash
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
./target/release/wattch-powerd --backend synthetic &
```

The daemon binds `$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`. Clients probe
`/run/wattch/` first, then `$XDG_RUNTIME_DIR/wattch/`, so no `--socket` flag is
needed. They never auto-discover sockets under `/tmp`.

:::tip Running as root?
A root daemon always binds `/run/wattch/wattch-powerd.sock`. If you want
several daemons side by side, give each one an explicit path with
`--socket /some/dir/x.sock` and pass the same `--socket` to clients.
:::

## 2. List sources

```bash
./target/release/wattch sources
```

```text
daemon: wattch-powerd 0.4.0 (node local-node)
id   path                                     unit         temporality  kind
1    cpu/package/0/energy                     Microjoule   Cumulative   CpuPackageEnergy
2    cpu/package/0/core/energy                Microjoule   Cumulative   CpuCoreEnergy
3    cpu/package/0/dram/energy                Microjoule   Cumulative   DramEnergy
4    gpu/0/power                              Watt         Instant      GpuPower
5    scheduler/cpu/aggregate/time/user        Counter      Cumulative   Other
...
13   scheduler/context_switches               Counter      Cumulative   ContextSwitchCounter
14   scheduler/interrupts                     Counter      Cumulative   InterruptCounter
15   scheduler/run_queue/runnable             Counter      Gauge        Other
16   scheduler/run_queue/blocked              Counter      Gauge        Other
```

Each row is a **source descriptor**. The numeric `id` is what hot-path samples
carry; the descriptor carries everything else: unit, temporality (cumulative
counter, instant reading, gauge), kind, and hierarchy. Note that
`cpu/package/0/core/energy` is a *child* of the package counter: summing them
would double-count. [Sources and samples](../concepts/sources-and-samples.md)
explains every field.

## 3. Capture a raw trace

```bash
./target/release/wattch capture --out runs --duration-ms 2000 --run-id demo-1
```

```text
captured 20 batches / 320 samples into runs/demo-1
```

The run directory holds immutable raw evidence:

```text
runs/demo-1/
  manifest.json        run id, node, protocol and Wattch versions, clock instance, labels
  sources.json         every source descriptor seen in the capture
  raw.trace.wch        raw sample frames, exactly as received
  events.trace.wch     daemon-stamped event frames
```

See [Run artifacts](../concepts/run-artifacts.md) for the exact formats.

## 4. Inspect it offline

```bash
./target/release/wattch inspect --run runs/demo-1
```

```text
run: demo-1 (node local-node)
batches: 20  samples: 320  event_batches: 0  events: 0
id   samples    first_seq    last_seq     gaps     span_ms
1    20         0            19           0        1911.0
2    20         0            19           0        1911.0
...
```

`inspect` replays the trace from disk. It reports per-source sample counts,
sequence ranges, and gaps; it does not need the daemon.

What such a capture contains, plotted: the daemon sends the raw cumulative
counter (top); watts appear only when a client divides counter deltas by time
(bottom).

![Raw cumulative package counter rising over a 2 second synthetic capture, and the power per 100 ms window that a client derives for package, core, DRAM and GPU](../assets/figures/capture-power.light.svg#gh-light-mode-only)
![Raw cumulative package counter rising over a 2 second synthetic capture, and the power per 100 ms window that a client derives for package, core, DRAM and GPU](../assets/figures/capture-power.dark.svg#gh-dark-mode-only)

*Synthetic backend, seed 7. Regenerate with `docs/assets/figures/generate.py`.*

## 5. Measure a command

`wattch run` captures one command into a run artifact, with lifecycle events
around it. No shell is inserted, so `--` is required:

```bash
./target/release/wattch run --out runs --run-id sleep-1 --label case=demo --json -- sleep 0.5
```

```json
{"run_id":"sleep-1","run_dir":"runs/sleep-1","exit_code":0,"signal":null,"batches":7,"samples":112}
```

On top of the capture files, the run directory records the command, its
lifecycle, and the target's stdout and stderr:

```text
runs/sleep-1/
  command.json  command.lifecycle.jsonl  target.stdout.log  target.stderr.log
  manifest.json  sources.json  raw.trace.wch  events.trace.wch
```

All flags are in the [CLI reference](../reference/cli.md).

## 6. Measure Python code

Install the client (see [Installation](./installation.md#install-the-python-client)),
then:

```python
from pywattch import EnergyMeter

def workload():
    sum(i * i for i in range(2_000_000))

with EnergyMeter() as meter:
    workload()

print(meter.get_trace().total_joules)
```

`EnergyMeter` connects to the same daemon socket, streams samples while the
block runs, and computes energy **client-side**. The daemon only supplied raw
counters. Pass `socket_path=` if your daemon is not on a default path.

## 7. Stop the daemon

```bash
kill %1
```

The next start cleans up the stale socket file.

## Where next

- Real counters on Linux: [Running wattch-powerd](../powerd.md).
- Asserting on energy in tests: [Energy tests](../energy-tests.md).
- Finding which code burns energy: [Energy profiler](../guides/profiler.md).
- Reproducible scripted data: [Deterministic testing](../guides/deterministic-testing.md).
