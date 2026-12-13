---
title: Daemon and adapter flags
sidebar_label: Daemon flags
description: Command-line flags for wattch-powerd, wattch-testd and wattch-mcp, with socket paths, peer access grants, systemd socket activation and the built-in session limits.
---

This page lists the command-line interface of the three long-running Wattch
binaries in Wattch 0.4.0:

| Binary | Role | Operations guide |
| --- | --- | --- |
| `wattch-powerd` | Privileged acquisition daemon (RAPL, perf RAPL, powermetrics, OS telemetry, synthetic). | [wattch-powerd](../powerd.md) |
| `wattch-testd` | Deterministic daemon that serves a scenario file over the same protocol. | [Deterministic testing](../guides/deterministic-testing.md) |
| `wattch-mcp` | Unprivileged MCP stdio adapter for coding agents. | [MCP adapter](../mcp.md) |

Flags and defaults come from each binary's `--help` output and its `main.rs`
([powerd](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-powerd/src/main.rs),
[testd](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-testd/src/main.rs),
[mcp](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-mcp/src/main.rs)).
None of the three accepts `--version`. The daemon version is reported in the
protocol handshake; `wattch sources` prints it. The client side is in the
[wattch CLI reference](./cli.md).

## Shared daemon behaviour

`wattch-powerd` and `wattch-testd` share one runtime,
[`wattch-daemon`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-daemon/src/server.rs).
The socket, peer-access and limit rules below apply to both.

### Default socket path

When `--socket` is omitted, the daemon binds the first matching row:

| Condition | Bind path |
| --- | --- |
| Effective uid is 0 | `/run/wattch/<name>` |
| `XDG_RUNTIME_DIR` is set and non-empty | `$XDG_RUNTIME_DIR/wattch/<name>` |
| Otherwise | `/tmp/<stem>-<uid>.sock`, for example `/tmp/wattch-powerd-1000.sock` |

`<name>` is `wattch-powerd.sock` or `wattch-testd.sock`. A daemon running as
root ignores `XDG_RUNTIME_DIR`. Clients auto-discover only the first two rows;
a `/tmp` socket must be passed to clients with `--socket`. Client discovery
order is in [Daemon socket discovery](./cli.md#daemon-socket-discovery).

When the daemon binds the socket itself:

- It creates only the immediate parent directory, with mode `0750`, if that is
  missing. If the grandparent is also missing, startup fails.
- If a socket file already exists and accepts connections, startup fails with
  `another daemon is already listening on <path>`. A socket file that refuses
  connections is treated as stale and removed.
- After binding it sets the socket mode to `0660`.
- When running as root with exactly one `--allow-gid`, or exactly one non-root
  `--allow-uid`, it changes the socket's group to that gid (or that user's
  primary group). It does the same for the parent directory, but only if it
  created that directory.
- On `SIGINT` or `SIGTERM` it stops accepting connections and removes the
  socket file.

### Peer access

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--allow-uid <UID>` | integer, repeatable | none | Additional peer uid allowed to connect. |
| `--allow-gid <GID>` | integer, repeatable | none | Additional peer gid allowed to connect. Matches the peer's effective gid only. |

uid 0 and the daemon's own effective uid are always allowed. At accept time the
daemon reads the peer's credentials from the kernel (`SO_PEERCRED` on Linux,
`getpeereid` plus `LOCAL_PEERPID` on macOS) before any protocol traffic. A
peer whose uid and effective gid are both outside the allowed lists receives
error code 6 (`ACCESS_DENIED`) and is disconnected. On other platforms there is
no credential check and the daemon logs a warning at startup.

Supplementary groups never satisfy `--allow-gid`. Socket file permissions and
the peer policy must both admit a client, so a group grant needs group access to
the socket file and a matching `--allow-uid` per user (or `--allow-gid` when that
group is the user's effective gid). See
[Peer authentication](../powerd.md#peer-authentication).

### Built-in session limits

These limits are compiled in (`ServerLimits::default()`). No flag changes them.

| Limit | Value |
| --- | --- |
| Open connections | 64 total, 16 per peer uid |
| Active captures | 8 total, 2 per peer uid |
| Hello deadline after connect | 5 s |
| Idle session deadline (no request outside a capture) | 5 min |
| Maximum duration of one capture | 24 h |
| Socket write deadline | 5 s |
| Minimum periodic `interval_ms` | 10 ms (`1`–`9` is rejected with error 7) |
| Minimum spacing between two reads of one capture, periodic or event | 10 ms |
| Run id length | 1–256 UTF-8 bytes, no control characters |

`interval_ms = 0` selects milestone-only mode: one opening batch, a read at each
recorded event, and a closing batch on stop. It is rejected when a selected
source is `INTERVAL_AVERAGE`. Per-uid limits apply where the kernel reports
peer credentials. See [Bounded sessions](../powerd.md#bounded-sessions) and
[Protocol v0](../protocol-v0.md).

### Logging and startup line

Both daemons log through `tracing` to stdout. `wattch-powerd` honours
`RUST_LOG` (default `info`). `wattch-testd` always logs at `info` and ignores
`RUST_LOG`. Once serving, each prints one line:

```text
wattch-powerd (Synthetic) serving on /tmp/wattch-dev.sock (ctrl-c to stop)
wattch-testd serving on /run/user/1000/wattch/wattch-testd.sock (ctrl-c to stop)
```

The value in parentheses is the backend `wattch-powerd` actually selected:
`LinuxRapl`, `LinuxPerfRapl`, `ApplePowermetrics` or `Synthetic`. Startup
failures print `Error: …` with a cause chain on stderr and exit 1.

## wattch-powerd

```text
Usage: wattch-powerd [OPTIONS]
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--socket <SOCKET>` | path | see [Default socket path](#default-socket-path) | Socket to serve on. Startup error when combined with a systemd-activated socket. |
| `--backend <BACKEND>` | see below | `auto` | Powermeter backend. |
| `--node-id <NODE_ID>` | string | `local-node` | Node identity in the handshake and in every source descriptor. |
| `--seed <SEED>` | integer | `42` | Seed for the synthetic backend, including when `auto` falls back to it. |
| `--powercap-root <POWERCAP_ROOT>` | path | `/sys/class/powercap` | Powercap sysfs root for `linux-rapl`. Also read by `linux-perf-rapl` to infer the hardware energy unit. |
| `--perf-event-source-root <PERF_EVENT_SOURCE_ROOT>` | path | `/sys/bus/event_source/devices` | PMU sysfs root for perf RAPL discovery. |
| `--proc-cpuinfo <PROC_CPUINFO>` | path | `/proc/cpuinfo` | Read to refuse perf RAPL on hosts with the `hypervisor` flag. |
| `--powermetrics-interval-ms <POWERMETRICS_INTERVAL_MS>` | integer, ms | `1000` | Native `powermetrics` collection interval. Must be 100–10000. Faster client intervals emit only fresh Apple samples. |
| `--os-telemetry <OS_TELEMETRY>` | `auto`, `on`, `off` | `auto` | Compose Linux OS telemetry sources with the powermeter. |
| `--proc-stat <PROC_STAT>` | path | `/proc/stat` | OS telemetry: CPU time, context switches, interrupts, run queue. |
| `--cpu-sysfs-root <CPU_SYSFS_ROOT>` | path | `/sys/devices/system/cpu` | OS telemetry: cpufreq, cpuidle, throttle counts. Also the package topology for perf RAPL. |
| `--thermal-sysfs-root <THERMAL_SYSFS_ROOT>` | path | `/sys/class/thermal` | OS telemetry: thermal zones. |
| `--wakeup-sources-root <WAKEUP_SOURCES_ROOT>` | path | `/sys/class/wakeup` | OS telemetry: per-source wakeup event counters. |
| `--cgroup-switches <CGROUP_SWITCHES>` | `auto`, `perf`, `proc`, `off` | `auto` | Per-capture cgroup v2 telemetry mode. |
| `--allow-uid <UID>` | integer, repeatable | none | See [Peer access](#peer-access). |
| `--allow-gid <GID>` | integer, repeatable | none | See [Peer access](#peer-access). |

The path flags exist for containers and fixture tests. `/proc/schedstat` and
`/sys/fs/cgroup/cpu.stat` are read from fixed paths.

### `--backend`

| Value | Platform | Privilege | Exposes |
| --- | --- | --- | --- |
| `auto` | any | as selected | See the selection order below. |
| `linux-rapl` | Linux | read access to `energy_uj` (root on Linux 5.10+) | Cumulative µJ counters per powercap RAPL zone. |
| `linux-perf-rapl` | Linux, physical host | `CAP_PERFMON` or `perf_event_paranoid < 1` | Cumulative perf `power` PMU counts in units of 2^-32 J. |
| `apple-powermetrics` | macOS | root | CPU, GPU and ANE interval-average power in mW, plus each frame's elapsed time. |
| `synthetic` | any | none | Deterministic package, core and DRAM counters and a GPU instant-power source. |

`auto` resolves once, at startup:

- On macOS it selects `apple-powermetrics` and fails if that is unavailable.
- On every other platform it tries `linux-rapl` (only if every powercap counter
  can actually be read), then `linux-perf-rapl` (only if every counter opens),
  then `synthetic`. Each skipped candidate is logged at `info`.

Check the startup line or the `backend` field in `wattch sources --json`.
`auto` falls back to `synthetic` without an error. An explicitly selected
backend that is unavailable fails startup. For example:

```text
Error: linux-perf-rapl backend unavailable; needs Linux, CAP_PERFMON (or perf_event_paranoid < 1) and a kernel power PMU

Caused by:
    host reports the `hypervisor` cpu flag; perf RAPL values would be estimates, not hardware counters
```

Backend semantics, wrap tracking and measurement boundaries are in
[Backends](../powerd.md#backends).

### `--os-telemetry`

| Value | Behaviour |
| --- | --- |
| `auto` | Add every Linux OS telemetry source that can be read. Continue without them if none can (logged at `info`). |
| `on` | Require at least one OS telemetry source. Otherwise startup fails with `required Linux OS telemetry unavailable`. |
| `off` | Serve only the powermeter backend's sources. |

Composition assigns new local source ids across the powermeter and telemetry
sources and keeps every `source_uid`. On a Linux host, `--backend synthetic`
with the default `auto` advertises the 4 synthetic sources followed by
whatever OS telemetry sources that host exposes. Source list:
[Composed OS telemetry](../powerd.md#composed-os-telemetry).

### `--cgroup-switches`

This mode only matters when a client sends `cgroup_path` in `StartCapture`.
pywattch's impact tooling sends it; `wattch` and `wattch-mcp` do not. The
daemon then adds per-capture sources such as `cgroup/cpu/usage_ns` and
voluntary-switch counters
([ADR 0004](../decisions/0004-cgroup-telemetry-and-impact-estimator.md)).

| Value | Behaviour |
| --- | --- |
| `auto` | Use perf-filtered `sched_switch` with a high-rate guard. Fall back to `proc` if perf cannot be opened. |
| `perf` | Require perf-filtered `sched_switch` (Linux, `CAP_PERFMON`, tracefs). |
| `proc` | Sum `voluntary_ctxt_switches` from `/proc/<tid>/status`, paired with `/proc/stat` `ctxt`. No kernel hook. |
| `off` | No per-capture cgroup telemetry. A capture that sends `cgroup_path` is rejected. |

The mode is applied per capture, not at startup. A `perf` failure is returned
to the client as an `INVALID_REQUEST` error for that capture.

### systemd socket activation

If systemd passes a listening socket (`LISTEN_FDS`), `wattch-powerd` serves on
file descriptor 3 instead of binding:

- It must be a Unix stream listener with a filesystem path. Abstract or unnamed
  sockets are refused.
- The daemon neither changes the socket's mode nor removes it. The `.socket`
  unit controls path, mode, group and removal.
- Passing `--socket` as well is a startup error:
  `--socket <path> conflicts with a systemd-activated socket (LISTEN_FDS is set)`.
- Peer authentication and session limits apply unchanged.

`wattch-testd` does not support socket activation.

The repository ships
[`wattch-powerd.socket`](https://github.com/chakib-belgaid/wattch/blob/main/packaging/wattch-powerd.socket)
(`ListenStream=/run/wattch/wattch-powerd.sock`, `SocketMode=0660`) and
[`wattch-powerd.service`](https://github.com/chakib-belgaid/wattch/blob/main/packaging/wattch-powerd.service)
(`ExecStart=/usr/local/bin/wattch-powerd --backend linux-rapl --node-id %H`).
Installation steps are in [systemd](../powerd.md#systemd).

### Examples

```bash
# Development, no privilege needed. As non-root this binds
# $XDG_RUNTIME_DIR/wattch/wattch-powerd.sock, which clients auto-discover.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
wattch-powerd --backend synthetic

# Power meter only, on an explicit development socket.
wattch-powerd --backend synthetic --os-telemetry off --socket /tmp/wattch-dev.sock
wattch sources --socket /tmp/wattch-dev.sock

# Real RAPL as root, letting one unprivileged user connect.
sudo wattch-powerd --backend linux-rapl --node-id "$(hostname)" --allow-uid "$(id -u)"

# Perf RAPL against fixture sysfs trees.
wattch-powerd --backend linux-perf-rapl \
  --perf-event-source-root /fixture/pmu \
  --cpu-sysfs-root /fixture/cpu \
  --proc-cpuinfo /fixture/cpuinfo

# Try socket activation without installing units.
systemd-socket-activate -l /tmp/test.sock ./target/debug/wattch-powerd --backend synthetic
wattch sources --socket /tmp/test.sock
```

## wattch-testd

```text
Usage: wattch-testd [OPTIONS] --scenario <SCENARIO>
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--scenario <SCENARIO>` | path | required | Deterministic scenario JSON file. |
| `--socket <SOCKET>` | path | see [Default socket path](#default-socket-path) | Socket to serve on. |
| `--dry-run` | flag | off | Print generated batches to stdout and exit, without binding a socket. |
| `--allow-uid <UID>` | integer, repeatable | none | See [Peer access](#peer-access). |
| `--allow-gid <GID>` | integer, repeatable | none | See [Peer access](#peer-access). |

There is no `--node-id`: the node id, like every source descriptor, comes from
the scenario file. The scenario is parsed and validated at startup; an invalid
scenario or descriptor set exits 1.

How the scenario is used:

- **Served mode.** Each connection gets a fresh backend that starts at tick 0.
  Every read advances one tick, and values continue past the scenario's
  `ticks`. The daemon stamps timestamps from its own clock and uses the
  client's run id. The scenario's `tick_ns`, timestamp perturbations and
  `run_id` are not used.
- **`--dry-run`.** Prints three header lines (`# scenario:`, `# node:`,
  `# sources:`), then one JSON `RawSampleBatch` per line for ticks
  `0..ticks`, using the scenario's `run_id` and `tick_ns` timestamps.

Scenario files live in
[`examples/scenarios/`](https://github.com/chakib-belgaid/wattch/tree/main/examples/scenarios).
The format is described in [Deterministic testing](../guides/deterministic-testing.md).

Clients prefer `wattch-powerd` sockets during discovery. If both daemons are
running, pass `--socket` to reach `wattch-testd`.

```bash
$ wattch-testd --scenario examples/scenarios/laptop_cpu_gpu_nested.json --dry-run | head -3
# scenario: laptop_cpu_gpu_nested_v0
# node: local-dev
# sources: 6

$ wattch-testd --scenario examples/scenarios/laptop_cpu_gpu_nested.json --socket /tmp/testd.sock &
$ wattch sources --socket /tmp/testd.sock
daemon: wattch-testd 0.4.0 (node local-dev)
id   path                                     unit         temporality  kind
1    cpu/package/0/energy                     Joule        Cumulative   CpuPackageEnergy
2    cpu/package/0/core/0/energy              Joule        Cumulative   CpuCoreEnergy
3    cpu/package/0/dram/energy                Joule        Cumulative   DramEnergy
4    gpu/0/power                              Watt         Instant      GpuPower
5    cpu/package/0/cstate/c10_residency       Percent      Gauge        CStateResidency
6    scheduler/wakeups                        Counter      Cumulative   WakeupCounter
```

## wattch-mcp

```text
Usage: wattch-mcp [OPTIONS]
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--socket <SOCKET>` | path | discovery | Daemon socket. When omitted, the trusted `wattch-powerd` paths, then the `wattch-testd` paths, are probed (same order as the [CLI](./cli.md#daemon-socket-discovery)). `/tmp` sockets always need this flag. |
| `--runs-dir <RUNS_DIR>` | path | `runs` | Default artifact output root. Relative paths resolve against `--workspace-root`. |
| `--workspace-root <WORKSPACE_ROOT>` | path | `.` | Root for relative tool paths and the file-access boundary of the MCP tools. |
| `--max-active-captures <MAX_ACTIVE_CAPTURES>` | integer, 1–8 | `1` | Simultaneous background captures owned by this process. |
| `--max-capture-ms <MAX_CAPTURE_MS>` | integer, ms, > 0 | `3600000` | Safety deadline: a capture still running after this long is stopped automatically. |
| `--startup-timeout-ms <STARTUP_TIMEOUT_MS>` | integer, ms, > 0 | `10000` | Deadline for the first samples plus the `WATTCH_WINDOW_START` acknowledgement. |

Startup:

- `--workspace-root` must exist. It is canonicalized.
- `--runs-dir` must not contain a `..` component. It is created if missing,
  then canonicalized.
- The daemon is not contacted at startup. The socket is resolved on each tool
  call that needs it, so the daemon may start after the adapter.
- Invalid configuration prints `wattch-mcp: INVALID_CONFIG: <reason>` on
  stderr and exits 1. Command-line usage errors exit 2.

At runtime, stdout carries only newline-delimited JSON-RPC and diagnostics go to
stderr. The process exits when stdin closes, after stopping every capture it
owns. Tool arguments, the 10–60,000 ms capture interval bound and other limits
are part of the [MCP tool contract](../mcp.md#tool-contract) and
[Bounds and shutdown](../mcp.md#bounds-and-shutdown). The daemon's own limits
above still apply.

```bash
# Register with an MCP client (see the MCP page for client-specific commands).
wattch-mcp --workspace-root "$PWD" --runs-dir "$PWD/runs"

# Smoke test: initialize, then list tools.
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | wattch-mcp --workspace-root "$PWD" --socket /tmp/wattch-dev.sock
```

The `tools/list` response names `wattch_sources`, `wattch_capture_start`,
`wattch_capture_stop`, `wattch_inspect` and `wattch_validate`.
