---
title: wattch CLI reference
sidebar_label: wattch CLI
description: Every subcommand and flag of the unprivileged wattch command-line client, with socket discovery, exit status and one worked example per command.
---

`wattch` is the unprivileged client. It connects to a daemon (`wattch-powerd` or
`wattch-testd`) over a local Unix socket, writes run artifacts, and replays them
offline. It never reads hardware counters itself and it does not compute energy,
power, baselines or any other derived value.

This page describes Wattch 0.4.0 (protocol `0.4.0`, wire frame version 0.4).
Flags and defaults are taken from the `--help` output of that build and from
[`crates/wattch-cli/src/main.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-cli/src/main.rs).
Daemon flags are in [Daemon and adapter flags](./daemons.md).

## Synopsis

```text
$ wattch --help
Protocol-first energy and telemetry capture CLI

Usage: wattch <COMMAND>

Commands:
  version   Print protocol/client version
  sources   List sources exposed by a daemon
  capture   Capture a raw trace artifact from a daemon
  run       Capture one shell-free command into a reproducible run artifact
  inspect   Replay a run artifact offline and report per-source statistics
  validate  Validate source descriptors in a scenario or manifest file
  help      Print this message or the help of the given subcommand(s)

Options:
  -h, --help  Print help
```

There is no global `--version` flag; use `wattch version`. Running `wattch`
with no subcommand prints the help text and exits with status 2.

| Command | Talks to a daemon | Writes files | Purpose |
| --- | --- | --- | --- |
| `version` | no | no | Print the protocol version the client speaks. |
| `sources` | yes | no | List the source descriptors a daemon advertises. |
| `capture` | yes | `<out>/<run-id>/` | Record a fixed-duration raw trace. |
| `run` | yes | `<out>/<run-id>/` | Record a raw trace around one command, with process markers. |
| `inspect` | no | no | Replay an artifact and report per-source integrity statistics. |
| `validate` | no | no | Validate the `sources` array of a scenario or manifest file. |

## Daemon socket discovery

`sources`, `capture` and `run` share one rule for choosing the socket
([`resolve_socket`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-cli/src/main.rs),
[`socket.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-protocol/src/socket.rs)):

1. `--socket <path>` always wins. The path is used as given, without an
   existence check.
2. Otherwise the client probes these paths in order and uses the first one that
   exists:

   ```text
   /run/wattch/wattch-powerd.sock
   $XDG_RUNTIME_DIR/wattch/wattch-powerd.sock
   /run/wattch/wattch-testd.sock
   $XDG_RUNTIME_DIR/wattch/wattch-testd.sock
   ```

   The `$XDG_RUNTIME_DIR` entries are skipped when the variable is unset or
   empty. The `--help` text only names the two `wattch-powerd` paths; the
   `wattch-testd` paths are probed after them.
3. If none exists, the command fails with
   `no wattch daemon socket found; tried: <every path tried>`.

Discovery never probes `/tmp`. A daemon running without root and without
`XDG_RUNTIME_DIR` binds a per-uid path such as `/tmp/wattch-powerd-1000.sock`;
pass that path explicitly with `--socket`. Discovery only checks that a path
exists. A stale socket file at a higher-priority path still wins and then fails
to connect. If both daemons are running, discovery picks `wattch-powerd`, so
pass `--socket` to reach `wattch-testd`.

After connecting, the client sends `HelloRequest` and waits up to 5 seconds for
`HelloResponse`. Client and daemon must agree on the protocol major and minor
version (`0.4`). The client also rejects a daemon whose advertised source set
fails validation, whose `node_id` or `clock_instance_id` is empty, or whose
sources belong to a different node. See [Protocol v0](../protocol-v0.md).

## wattch version

```text
Usage: wattch version
```

Prints the protocol version compiled into the client and exits 0. It takes no
flags and does not contact a daemon.

```bash
$ wattch version
wattch protocol 0.4.0
```

The crate version (`0.4.0`) is recorded separately as `wattch_version` in every
`manifest.json` the CLI writes.

## wattch sources

```text
Usage: wattch sources [OPTIONS]
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--socket <SOCKET>` | path | discovery | Daemon socket. See [Daemon socket discovery](#daemon-socket-discovery). |
| `--json` | flag | off | Print exactly one JSON object on stdout instead of the table. |

The text output prints the daemon identity, then one row per source with
`id`, `path`, `unit`, `temporality` and `kind`. The text table prints enum
values with their Rust names (`Microjoule`, `Cumulative`), while `--json` uses
the wire names (`MICROJOULE`, `CUMULATIVE`).

The JSON object has the keys `daemon` (`name`, `version`, `node_id`),
`clock_instance_id`, `protocol_version` and `sources` (the full descriptor
array). Field meanings are in [Sources and samples](../concepts/sources-and-samples.md).

Example against `wattch-powerd --backend synthetic` on Linux (output trimmed;
the default `--os-telemetry auto` adds the scheduler sources):

```bash
$ wattch sources
daemon: wattch-powerd 0.4.0 (node local-node)
id   path                                     unit         temporality  kind
1    cpu/package/0/energy                     Microjoule   Cumulative   CpuPackageEnergy
2    cpu/package/0/core/energy                Microjoule   Cumulative   CpuCoreEnergy
3    cpu/package/0/dram/energy                Microjoule   Cumulative   DramEnergy
4    gpu/0/power                              Watt         Instant      GpuPower
5    scheduler/cpu/aggregate/time/user        Counter      Cumulative   Other
...
```

## wattch capture

```text
Usage: wattch capture [OPTIONS]
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--socket <SOCKET>` | path | discovery | Daemon socket. |
| `--out <OUT>` | path | `runs` | Output root. The artifact is written to `<out>/<run-id>/`. The root is created if missing. |
| `--duration-ms <DURATION_MS>` | integer, ms | `5000` | Client-side wall-clock window. When it elapses the client sends `StopCapture`. |
| `--interval-ms <INTERVAL_MS>` | integer, ms | `100` | Sampling interval requested from the daemon. The daemon rejects values from 1 to 9 (error 7). |
| `--run-id <RUN_ID>` | string | `run-<unix-ms>` | Run id and directory name. Generated from the wall clock when omitted. |

What it does, in order:

1. Connects, then checks the advertised source set.
2. Creates `<out>/<run-id>/` with `manifest.json`, `sources.json`, an empty
   `raw.trace.wch` and an empty `events.trace.wch`. It fails if the directory
   already exists; artifacts are never overwritten.
3. Starts a capture of every advertised source. Each `RawSampleBatch` is
   validated (run and node identity, known source ids, advancing sequence
   numbers and timestamps) before it is appended to `raw.trace.wch`.
4. Stops when `--duration-ms` elapses, or earlier once it has received 64
   batches more than `ceil(duration / interval)`. The daemon must acknowledge
   `StopCapture` within 5 seconds. More than 128 extra batches is an error.
5. Syncs the trace files and prints
   `captured <batches> batches / <samples> samples into <run-dir>`.

The manifest labels contain `wattch.clock_instance_id`, copied from the daemon
handshake. Artifact layout: [Run artifacts](../concepts/run-artifacts.md).

A run id must be non-empty, at most 256 UTF-8 bytes, free of control characters,
and a single portable filename component (no `/` or `\`, not `.` or `..`).

:::warning
In 0.4.0, `wattch capture --interval-ms 0` (milestone-only mode) panics in the
client before any sample is written, after the run directory has been created.
Use `wattch run --interval-ms 0` for milestone-only captures.
:::

If a capture fails after the run directory was created (for example the daemon
rejects the interval), the directory and its `manifest.json` stay on disk. Pick
a new `--run-id` or remove the directory before retrying.

Example:

```bash
$ wattch capture --duration-ms 1000 --interval-ms 50 --run-id demo-capture
captured 20 batches / 320 samples into runs/demo-capture
```

## wattch run

```text
Usage: wattch run [OPTIONS] --run-id <RUN_ID> -- <PROGRAM>...
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--socket <SOCKET>` | path | discovery | Daemon socket. |
| `--out <OUT>` | path | `runs` | Output root. A relative path is resolved against the current directory. |
| `--interval-ms <INTERVAL_MS>` | integer, ms | `100` | Sampling interval. `0` selects milestone-only mode (see below). |
| `--pre-spawn-delay-us <PRE_SPAWN_DELAY_US>` | integer, µs | `0` | Extra wait after pre-roll and before `TARGET_SPAWN`, while raw frames keep draining. Maximum `60000000`. |
| `--post-exit-capture-ms <POST_EXIT_CAPTURE_MS>` | integer, ms | `0` | Keep draining telemetry this long after `TARGET_EXIT`. Does not move the workload markers. Maximum `60000`. |
| `--timeout-ms <TIMEOUT_MS>` | integer, ms | none | Bound on the command's wall time. Must be greater than 0. |
| `--run-id <RUN_ID>` | string | required | Run id and directory name. Same rules as `capture`. |
| `--label <KEY=VALUE>` | repeatable | none | Condition metadata, for example `--label model=terra`. |
| `--json` | flag | off | Print exactly one JSON summary object on stdout. |
| `-- <PROGRAM>...` | argv | required | Program and arguments. The `--` separator is mandatory. |

### Command execution contract

- `argv` is executed directly; no shell is inserted. Write `-- sh -c '...'` if
  you need one.
- The command inherits the environment and runs in the current directory.
- stdin is `/dev/null`. stdout and stderr go to `target.stdout.log` and
  `target.stderr.log` in the run directory, not to the terminal.
- The command runs in its own process group. When the direct child exits, the
  whole group is cleaned up: `SIGTERM`, up to 500 ms, then `SIGKILL`, up to
  500 ms. Background processes left by the command are terminated.
- On `--timeout-ms` expiry the same group cleanup runs and `TARGET_EXIT`
  carries `timed_out=true`.

### Capture sequence

1. Create the run directory with `manifest.json`, `sources.json`,
   `command.json`, `command.lifecycle.jsonl` (a `STARTED` record) and the two
   target log files.
2. Start a capture of every advertised source.
3. Pre-roll: wait until every periodic, non-event source has emitted at least
   one sample. The deadline is the largest of 5 s, 3 × `--interval-ms` and
   3 × the longest `nominal_period_ns` of an `INTERVAL_AVERAGE` source. A daemon
   with no periodic non-event source is rejected.
4. Wait `--pre-spawn-delay-us`, then record `TARGET_SPAWN` and wait for its
   acknowledgement.
5. Spawn the command and record `TARGET_EXEC` with label `pid`.
6. When it exits, record `TARGET_EXIT` with `returncode`, plus `signal` if it
   was killed by a signal and `timed_out=true` after a timeout.
7. Tail: keep draining until every periodic source has a sample stamped at or
   after `TARGET_EXIT` (an `INTERVAL_AVERAGE` source needs two such samples, or
   one at least its nominal period later) and `--post-exit-capture-ms` has
   passed. The tail uses the same deadline as pre-roll.
8. Stop the capture, sync the traces, and append a `COMPLETE` record with the
   exit code and batch and sample counts.

All markers are daemon-stamped events. Their event ids are `target-spawn`,
`target-exec` and `target-exit`, and each carries every `--label` pair.

With `--interval-ms 0` the daemon emits one opening batch, reads sources at
each marker, and emits a closing batch on stop
([milestone-only mode](../protocol-v0.md)). The daemon rejects it when any
source is `INTERVAL_AVERAGE`, such as the `apple-powermetrics` power sources.

### Labels

- The value is split at the first `=`, so `--label note=a=b` stores key `note`
  with value `a=b`. The key must not be empty.
- Duplicate keys are rejected.
- The keys `wattch.clock_instance_id`, `pid`, `returncode`, `signal` and
  `timed_out` are reserved.
- Labels go into `manifest.json`, `command.json` and every `TARGET_*` event,
  so event label limits apply: keys up to 128 bytes, values up to 1024 bytes,
  no control characters, at most 64 labels per event including the runner's own
  keys. All markers are validated before the client connects.

### Output and exit status

Text output:
`captured <batches> batches / <samples> samples into <run-dir> (command exit <code>)`.
The JSON summary has the keys `run_id`, `run_dir`, `exit_code`, `signal`,
`batches` and `samples`.

`wattch run` exits with the command's exit code. A command killed by signal N
gives `128 + N`. Errors in `wattch` itself exit 1, and usage errors exit 2.
Those codes can also come from the command, so scripts that need to tell them
apart should check for the `--json` object on stdout (it is printed only when
the capture completed) or run `wattch inspect` on the run directory.

If `wattch run` fails after creating the run directory, it keeps the artifact.
It appends an `INCOMPLETE` lifecycle record with the reason, and the error
message includes `run artifact retained at <run-dir>`.

Examples:

```bash
$ wattch run --run-id sleep-r01 --label condition=baseline -- sleep 0.5
captured 7 batches / 112 samples into /home/me/project/runs/sleep-r01 (command exit 0)

$ wattch run --run-id fail-r01 --json -- sh -c 'echo hi; exit 3'
{"run_id":"fail-r01","run_dir":"/home/me/project/runs/fail-r01","exit_code":3,"signal":null,"batches":2,"samples":32}
$ echo $?
3

$ wattch run --run-id timeout-r01 --timeout-ms 300 -- sleep 5
captured 5 batches / 80 samples into /home/me/project/runs/timeout-r01 (command exit 143)
```

## wattch inspect

```text
Usage: wattch inspect [OPTIONS] --run <RUN>
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--run <RUN>` | path | required | Run directory, for example `runs/sleep-r01`. |
| `--json` | flag | off | Print exactly one JSON inspection object on stdout. |

`inspect` works offline and never contacts a daemon. It checks:

- `manifest.json` and `sources.json` (each at most 16 MiB) parse, the directory
  name equals `manifest.run_id`, `sources.json` equals `manifest.sources`, and
  the source set is valid;
- every batch in `raw.trace.wch` matches the run and node and references only
  known source ids, with per-source sequence numbers and timestamps that do not
  go backwards;
- `events.trace.wch` has unique event ids and non-decreasing timestamps (an
  artifact from protocol 0.1 may lack this file);
- when `command.json` or `command.lifecycle.jsonl` exists, the lifecycle
  ledger is well formed and a `COMPLETE` record's counts match the replay.

Any failed check exits 1. An `INCOMPLETE` command lifecycle is not an error: it
is printed as a warning and the command exits 0.

The `gaps` column counts how many times a source's sequence number jumped
forward, not how many samples are missing. `span_ms` is the time between that
source's first and last sample. The JSON object has `run_id`, `node_id`,
`batches`, `samples`, `event_batches`, `events`, `unknown_source_samples`,
`per_source` (keyed by source id), `per_event_kind` and `command_lifecycle`
(`null` for `capture` artifacts).

```bash
$ wattch inspect --run runs/timeout-r01
run: timeout-r01 (node local-node)
batches: 5  samples: 80  event_batches: 3  events: 3
command: COMPLETE  exit_code: 143  signal: 15
id   samples    first_seq    last_seq     gaps     span_ms
1    5          0            4            0        402.2
2    5          0            4            0        402.2
...
```

## wattch validate

```text
Usage: wattch validate --input <INPUT>
```

| Flag | Value | Default | Meaning |
| --- | --- | --- | --- |
| `--input <INPUT>` | path | required | JSON file with a top-level `sources` array. |

`validate` reads a JSON object and checks its `sources` array as a source set.
It checks the required non-empty fields (`source_uid`, `node_id`, `backend`,
`source_path`, `clock_domain`), unique `local_source_id` and `source_uid`
values, and the `INTERVAL_AVERAGE` duration-source linkage. Scenario files and
`manifest.json` work as input. Extra per-source fields such as a scenario's
`behavior` are ignored. A bare array such as `sources.json` is rejected with
``<file> has no `sources` array``. It does not read traces; use `inspect` for
that.

```bash
$ wattch validate --input examples/scenarios/laptop_cpu_gpu_nested.json
examples/scenarios/laptop_cpu_gpu_nested.json: 6 sources valid
```

## Exit status and errors

| Status | When |
| --- | --- |
| `0` | Success. For `run`, the command exited 0. |
| `1` | Runtime error: no socket found, connection or protocol failure, daemon error, invalid artifact, I/O error, reserved or duplicate `--label`. The message is printed on stderr, starting with `Error:`. |
| `2` | Command-line usage error: unknown flag, missing required flag, missing `--` before the `run` program, malformed `--label`, or no subcommand. |
| other | `run` only: the command's exit code, or `128 + N` after signal N. |

Errors returned by the daemon appear as `daemon error <code>: <message>`. The
codes are defined in
[`messages.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-protocol/src/messages.rs):

| Code | Name | Typical cause |
| --- | --- | --- |
| 1 | `PROTOCOL_VIOLATION` | Malformed frame or unexpected message. |
| 2 | `UNSUPPORTED_VERSION` | Client and daemon protocol major or minor differ. |
| 3 | `UNKNOWN_SOURCE_ID` | Capture requested a source id the daemon does not advertise. |
| 4 | `CAPTURE_ALREADY_ACTIVE` | Defined in the protocol; the 0.4.0 daemons do not send it. |
| 5 | `NO_ACTIVE_CAPTURE` | Stop or event sent with no capture running. |
| 6 | `ACCESS_DENIED` | Peer uid or gid is not allowed (see `--allow-uid` in [daemon flags](./daemons.md)). |
| 7 | `INVALID_REQUEST` | For example `interval_ms` between 1 and 9, or `interval_ms = 0` with an `INTERVAL_AVERAGE` source. |
| 8 | `RESOURCE_EXHAUSTED` | Connection or active-capture limit reached. |
| 9 | `TIMEOUT` | Hello, idle-session or maximum-capture deadline exceeded. |
| 100 | `INTERNAL` | Defined in the protocol; the 0.4.0 daemons do not send it. |

## Environment

| Variable | Effect |
| --- | --- |
| `XDG_RUNTIME_DIR` | Adds `$XDG_RUNTIME_DIR/wattch/…` to socket discovery. An empty value counts as unset. |

The CLI reads no configuration file and does not use `RUST_LOG`. `wattch run`
passes its whole environment to the command.
