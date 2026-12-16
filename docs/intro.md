---
title: What is Wattch?
sidebar_label: Introduction
description: Wattch reads hardware energy counters through a small privileged daemon and streams raw, timestamped samples to unprivileged tools.
slug: /intro
---

**Wattch is trace-first energy measurement for software and AI workloads.**

It reads hardware energy counters (RAPL today, Apple `powermetrics` on macOS)
through one small privileged daemon, streams raw, timestamped samples over a
strict local protocol, and lets unprivileged tools — a CLI, a Python client, a
profiler, energy tests, converters, a coding-agent adapter — turn those traces
into answers.

The question it is built around is not only:

```text
How much energy did this program consume?
```

but:

```text
What did this software version cause the system to do?
```

That covers direct energy and runtime, and over time wakeups, C-state
behaviour, scheduling effects, idle recovery, and AI-specific spans such as
requests, tokens, tool calls and agent steps.

:::info Status
Wattch **0.6.2**, wire protocol **v0.4**, active development. The backends
(`linux-rapl`, `linux-perf-rapl`, `nvidia-nvml`, `apple-powermetrics`, Linux OS
telemetry, `synthetic`), the `wattch` CLI, `wattch-mcp`, `pywattch`, and the
Java, JavaScript and Go clients work end to end.
APIs and the wire format may still change before v1.0.
:::

## Why a daemon?

On modern Linux, reading RAPL energy counters needs elevated privileges,
because fine-grained energy readings are a documented side channel
(PLATYPUS, CVE-2020-8694). Wattch keeps that privilege in one place:

```mermaid
flowchart LR
  HW[("RAPL · perf · NVML<br/>powermetrics")] --> D
  subgraph priv["privileged: root or CAP_PERFMON"]
    D["wattch-powerd<br/>reads counters, timestamps,<br/>batches, serves a socket"]
  end
  subgraph unpriv["unprivileged: your user"]
    CLI["wattch CLI"]
    PY["pywattch<br/>meter · profiler · energy tests"]
    OC["Java · JavaScript · Go<br/>clients"]
    CV["wattch-convert<br/>kWh · gCO2e"]
    MCP["wattch-mcp<br/>coding agents"]
    VS["VS Code extension"]
  end
  D -- "Unix socket +<br/>peer-credential check" --> CLI
  D --> PY
  D --> OC
  D --> MCP
  PY --> VS
  PY -- "energy record" --> CV
```

Your code, your tests and your profiler never run as root. The socket
permissions and a kernel-verified peer-credential check decide who may read
the counters. See [Running wattch-powerd](./powerd.md#privilege-model).

## Three rules that shape everything

**The daemon stays dumb.** It lists sources, describes them, reads raw values,
timestamps, sequences, batches and streams them. It does not aggregate CPU and
GPU, subtract idle baselines, compute joules per token, compare versions or
score impact. Interpretation belongs to clients and offline layers.

**Raw evidence first.** Every sample belongs to a source descriptor that says
what the value means: unit, counter or instant value, hierarchy, wrap range,
evidence class. Traces are written as replayable artifacts, so analysis can be
re-run later. See [Sources and samples](./concepts/sources-and-samples.md).

**Protocol first.** A versioned, binary-framed protocol over local Unix
sockets is the boundary between acquisition and everything else. See
[Protocol v0](./protocol-v0.md) and
[ADR 0001](./decisions/0001-protocol-first.md).

## What is in the box

| Component | Role |
| --- | --- |
| `wattch-powerd` | Privileged acquisition daemon: `linux-rapl`, `linux-perf-rapl`, `nvidia-nvml`, `apple-powermetrics`, Linux OS telemetry, `synthetic`. |
| `wattch-testd` | Deterministic daemon that serves scripted scenarios over the same protocol. |
| `wattch` | CLI: `sources`, `capture`, `run`, `inspect`, `validate`, `version`. |
| `wattch-mcp` | Unprivileged MCP stdio adapter for local coding agents. |
| `pywattch` | Python client: low-level client, pyJoules-style meter, handlers, profiler, energy tests, impact estimator, energy records. |
| `wattch-convert` and converter plugins | Convert an energy record to kWh or a carbon estimate, with every factor, source and limitation attached. Optional. |
| Java, JavaScript and Go clients | Ports of the `pywattch` core: protocol client, meter, handlers, higher-order measurement helpers. |
| VSCode Energy Tests | Editor view over `pywattch` energy tests. |

The [architecture page](./concepts/architecture.md) shows how they fit
together.

## Where to go next

- New here: [Installation](./getting-started/installation.md), then the
  [Quick start](./getting-started/quick-start.md).
- Measuring Python code: [Python client](./guides/python-client.md) and
  [Energy tests](./energy-tests.md).
- Turning joules into kWh or a carbon estimate:
  [Converting energy](./guides/converting-energy.md).
- Deploying on a Linux host with RAPL: [Running wattch-powerd](./powerd.md).
- Building on the protocol: [Protocol v0](./protocol-v0.md) and the
  [CLI reference](./reference/cli.md).

## What Wattch is not (yet)

```text
GPU / NPU acquisition beyond NVIDIA (AMD, Intel, NPUs)
PowerAPI / HWPC Sensor adapters
an impact-estimator daemon (wattch-impactd) and benchmark statistics
HTML reports, cluster coordination, web dashboards
```

These are kept out of the privileged daemon on purpose, and some are planned
as separate unprivileged layers.

## Lineage

Wattch builds on Chakib Belgaid’s work with the contributors to
[pyRAPL](https://github.com/powerapi-ng/pyRAPL),
[pyJoules](https://github.com/powerapi-ng/pyJoules),
[Jouleit](https://github.com/powerapi-ng/jouleit), and
[JouleHunter](https://github.com/powerapi-ng/joulehunter). Wattch handles
privileged collection in a daemon. Its unprivileged Python client carries
forward the pyJoules measurement API and the JouleHunter profiling workflow.
