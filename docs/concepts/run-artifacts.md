---
title: Run artifacts
sidebar_label: Run artifacts
description: What wattch capture and wattch run write to disk, which files are immutable raw evidence, and how wattch inspect and wattch validate read them back.
---

Every `wattch capture` and `wattch run` writes one directory, `<out>/<run-id>/`. It holds raw evidence exactly as the daemon sent it: source descriptors, framed raw sample batches and framed events. A `wattch run` directory also holds the command declaration and the command's output.

An artifact contains no energy totals, no unit conversions and no derived metrics. Replaying these files offline is the authoritative way to analyse a run. The code is in [`crates/wattch-cli/src/artifact.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-cli/src/artifact.rs) and [`crates/wattch-cli/src/runner.rs`](https://github.com/chakib-belgaid/wattch/blob/main/crates/wattch-cli/src/runner.rs). All flags are listed in the [CLI reference](../reference/cli.md).

## Directory layout

These directories were produced against `wattch-powerd --backend synthetic`, which advertises 16 sources: 4 synthetic power/energy sources plus 12 composed `linux-os` sources. File sizes are in bytes.

```text
$ wattch capture --out runs --duration-ms 1000
captured 11 batches / 176 samples into runs/run-1797173888187

runs/run-1797173888187/
  events.trace.wch         0
  manifest.json        10542
  raw.trace.wch        17844
  sources.json          9536
```

```text
$ wattch run --run-id demo-sleep-r01 --label variant=baseline -- sh -c 'echo hello; sleep 0.3'
captured 5 batches / 80 samples into runs/demo-sleep-r01 (command exit 0)

runs/demo-sleep-r01/
  command.json               457
  command.lifecycle.jsonl    184
  events.trace.wch           797
  manifest.json            10566
  raw.trace.wch             8173
  sources.json              9536
  target.stderr.log            0
  target.stdout.log            6
```

`wattch capture` sends no markers, so its `events.trace.wch` is empty. The file is still created, and newer artifacts must have it.

## Files

| File | Written by | Format | Contents |
|---|---|---|---|
| `manifest.json` | capture, run | pretty-printed JSON | `RunManifest`: run identity, daemon clock identity, versions, every source descriptor, labels |
| `sources.json` | capture, run | pretty-printed JSON array | The same descriptors as `manifest.sources`. Readers require an exact match. |
| `raw.trace.wch` | capture, run | concatenated `WCH0` frames | One `RawSampleBatch` (frame kind 10) per frame |
| `events.trace.wch` | capture, run | concatenated `WCH0` frames | One `EventBatch` (frame kind 11) per frame. May be empty. |
| `command.json` | run | pretty-printed JSON | Shell-free command declaration |
| `command.lifecycle.jsonl` | run | JSON lines | `STARTED`, then exactly one terminal record (`COMPLETE` or `INCOMPLETE`) |
| `target.stdout.log`, `target.stderr.log` | run | raw bytes | The command's stdout and stderr |
| `trial.json`, `quality.json`, `checksums.json` | not written by the CLI | JSON | Optional sidecars that experiment or offline layers may add (see below) |

The artifact module recognizes `trial.json`, `quality.json` and `checksums.json` as known sidecars. They can be added to an existing artifact through `write_json_sidecar`, which first checks that the directory is a valid artifact. Writes are create-only and limited to 16 MiB. Their schemas belong to the experiment and offline-analysis layers, and the CLI does not interpret them.

:::note[What is not in an artifact today]
There is no normalized trace, no energy total, no claims file and no report. The trace files use the `.wch` extension and carry JSON payloads inside binary frames, not protobuf. The frame header reserves a flag bit for a future protobuf payload.
:::

## Run ids

- `wattch capture --run-id` is optional. When it is omitted, the id is `run-<unix-ms>` from the wall clock, for example `run-1797173888187`.
- `wattch run --run-id` is required, because agent and benchmark workflows should encode the trial condition in it.
- A run id must be non-empty, at most 256 UTF-8 bytes, and free of control characters. It must also be one portable file-name component: no `/` or `\`, and not `.` or `..`.
- The run directory must not already exist. The writer fails with `run directory <path> already exists` rather than overwriting or merging.
- When an artifact is read back, the directory name must equal `manifest.run_id`.

## manifest.json

A real manifest, trimmed to the first of its 16 sources:

```json
{
  "run_id": "run-1797173888187",
  "node_id": "local-node",
  "protocol_version": "0.4.0",
  "clock_instance_id": "wattch-clock-108e-18f0d8206fec023b-0",
  "wattch_version": "0.4.0",
  "created_unix_ns": 1797173888189453835,
  "sources": [
    {
      "local_source_id": 1,
      "source_uid": "synthetic://local-node/cpu/package/0/energy",
      "node_id": "local-node",
      "backend": "synthetic",
      "kind": "CPU_PACKAGE_ENERGY",
      "unit": "MICROJOULE",
      "temporality": "CUMULATIVE",
      "evidence_class": "RAW_HARDWARE_COUNTER",
      "source_path": "cpu/package/0/energy",
      "parent_source_uid": null,
      "clock_domain": "monotonic",
      "sampling_mode": "SYNTHETIC",
      "nominal_period_ns": null,
      "max_value": 262143328850.0,
      "resolution": 1.0,
      "labels": {}
    }
  ],
  "labels": {
    "wattch.clock_instance_id": "wattch-clock-108e-18f0d8206fec023b-0"
  }
}
```

| Field | Meaning |
|---|---|
| `run_id` | The run id, equal to the directory name |
| `node_id` | `HelloResponse.node_id` from the daemon |
| `protocol_version` | The protocol version the daemon reported in `HelloResponse` |
| `clock_instance_id` | Daemon monotonic-clock epoch. Every `monotonic_ns` in the traces belongs to it. It must be non-empty for v0.2+ artifacts and at most 256 bytes. |
| `wattch_version` | Version of the `wattch` CLI that wrote the artifact |
| `created_unix_ns` | Wall-clock time when the artifact was created. This is the only wall-clock value. Samples and events use the daemon monotonic clock. |
| `sources` | Every source the daemon advertised in `HelloResponse`. The CLI captures all of them. |
| `labels` | Always `wattch.clock_instance_id`, which must equal `clock_instance_id`. `wattch run` adds each `--label KEY=VALUE`. |

`--label` rejects duplicate keys and the reserved keys `wattch.clock_instance_id`, `pid`, `returncode`, `signal` and `timed_out`. The CLI does not request per-capture cgroup sources, so `manifest.sources` is always the daemon's static source set. Descriptor fields are explained in [Sources and samples](./sources-and-samples.md).

## Trace files

`raw.trace.wch` and `events.trace.wch` are the protocol frames written back to back, byte-identical in format to what crosses the socket (see [Protocol v0](../protocol-v0.md)). Each frame has a 16-byte little-endian header followed by a JSON payload. This is the first header of the real `raw.trace.wch` above:

```text
57 43 48 30   00 00   04 00   0a 00   00 00   45 06 00 00
"WCH0"        major 0 minor 4 kind 10 flags 0 length 1605
```

Its 1605-byte payload is a `RawSampleBatch`:

```json
{"run_id":"run-1797173888187","node_id":"local-node","batch_sequence_no":0,"samples":[{"source_id":1,"sequence_no":0,"monotonic_ns":3043250777,"value":{"type":"i64","value":1000085674}}, ...]}
```

Readers accept frame headers from wire version 0.1 through 0.4, so older traces stay replayable. Legacy v0.1 artifacts may lack `events.trace.wch` and may have an empty `clock_instance_id`. Offline replay also accepts v0.1 raw frames up to 256 MiB, while the 16 MiB live limit applies to everything else.

For quick exploration, a few lines of Python are enough to walk a trace. This sketch does **none** of the integrity checks below, so use `wattch inspect` before trusting a file.

```python
import json, struct, sys

def read_frames(path):
    data = open(path, "rb").read()
    off = 0
    while off < len(data):
        magic, major, minor, kind, flags, length = struct.unpack_from("<4sHHHHI", data, off)
        assert magic == b"WCH0" and flags == 0, "not a JSON WCH0 frame"
        yield kind, json.loads(data[off + 16 : off + 16 + length])
        off += 16 + length

for kind, batch in read_frames(sys.argv[1]):
    items = batch.get("samples", batch.get("events", []))
    print(kind, batch["batch_sequence_no"], len(items))
```

## What `wattch run` adds

`wattch run` executes one command directly, with no shell. The command inherits the environment, runs in the current directory with a null stdin, and gets its own process group. Its stdout and stderr go to the two log files. The real `command.json` from the run above, with whitespace compacted:

```json
{
  "schema_version": 1,
  "run_id": "demo-sleep-r01",
  "argv": ["sh", "-c", "echo hello; sleep 0.3"],
  "cwd": "/home/user/wattch",
  "environment": {"inherit": true},
  "stdio": {"stdin": "null", "stdout": "target.stdout.log", "stderr": "target.stderr.log"},
  "process_group": "dedicated",
  "timeout_ms": null,
  "pre_spawn_delay_us": 0,
  "post_exit_capture_ms": 0,
  "labels": {"variant": "baseline"}
}
```

The runner brackets the command with three daemon-stamped markers in `events.trace.wch`. Each marker also carries every `--label`.

| Event id | Kind | Added labels | Recorded |
|---|---|---|---|
| `target-spawn` | `TARGET_SPAWN` | — | after every non-event source has emitted at least one sample (pre-roll), and after `--pre-spawn-delay-us` |
| `target-exec` | `TARGET_EXEC` | `pid` | right after the process is spawned |
| `target-exit` | `TARGET_EXIT` | `returncode`, plus `signal` if killed by a signal, and `timed_out=true` on `--timeout-ms` expiry | after the process exits and its process group is cleaned up |

After `TARGET_EXIT`, the runner keeps draining until every non-event source has a sample timestamped at or after the exit marker and `--post-exit-capture-ms` has elapsed. Only then does it stop the capture. This ensures the raw trace covers the command on both sides. An `INTERVAL_AVERAGE` source needs two such samples, or one at least a nominal period after the marker. In milestone-only mode (`--interval-ms 0`), the closing batch the daemon emits on stop provides this boundary.

`command.lifecycle.jsonl` is append-only and synced after each line. The real ledger:

```text
{"state":"STARTED","schema_version":1,"run_id":"demo-sleep-r01"}
{"state":"COMPLETE","schema_version":1,"run_id":"demo-sleep-r01","exit_code":0,"signal":null,"batches":5,"samples":80}
```

If anything fails after the directory is created, the partial artifact is kept and the terminal record is `INCOMPLETE` with a `reason`. `wattch run` exits with the command's exit code, or `128 + signal` when the command is killed by a signal.

## Immutable raw evidence

`manifest.json`, `sources.json`, `raw.trace.wch` and `events.trace.wch` are the raw evidence. The writer handles them like this:

- Every file is created with create-new semantics, so an existing file is never overwritten.
- `manifest.json` and `sources.json` are written and synced once, before the capture starts.
- Before a raw batch is appended, it must pass the stream validator: matching `run_id` and `node_id`, advancing batch and per-source sequence numbers, known source ids, and per-source timestamps that never regress. Event batches pass an equivalent event check. A batch that fails is not written, and the command reports an error.
- Both trace files are synced when the capture finishes.

No Wattch tool edits these files afterwards. `command.json` and the log files are also create-only, and the lifecycle ledger is append-only. Put derived results in new files, never in edits to these.

## Reading artifacts back

### `wattch inspect --run <dir> [--json]`

`inspect` replays an artifact and checks it, in this order:

1. `manifest.json` parses (16 MiB limit), and the run id and clock identity rules above hold.
2. The directory name equals `manifest.run_id`.
3. `sources.json` exactly equals `manifest.sources`, and the source set passes [descriptor validation](./sources-and-samples.md#validation-rules).
4. `raw.trace.wch` contains only `RawSampleBatch` frames, and every batch passes the stream validator.
5. `events.trace.wch` contains only non-empty `EventBatch` frames, with consecutive batch numbers, unique event ids, non-decreasing timestamps and in-bounds fields.
6. If `command.json` or `command.lifecycle.jsonl` exists, the ledger must start with `STARTED`, hold at most one terminal record, and match the run id. A missing ledger or missing terminal record is reported as `INCOMPLETE`, not as an error. A `COMPLETE` record requires `command.json`, and its batch and sample counts must equal what was replayed.

It reports counts and per-source sequence statistics. It reports no energy:

```text
run: demo-sleep-r01 (node local-node)
batches: 5  samples: 80  event_batches: 3  events: 3
command: COMPLETE  exit_code: 0  signal: none
id   samples    first_seq    last_seq     gaps     span_ms
1    5          0            4            0        401.9
...
```

With `--json`, it prints one object with `run_id`, `node_id`, `batches`, `samples`, `event_batches`, `events`, `unknown_source_samples`, `per_source` (`samples`, `first_sequence_no`, `last_sequence_no`, `sequence_gaps`, `first_monotonic_ns`, `last_monotonic_ns`), `per_event_kind` and `command_lifecycle`. Forward sequence gaps are counted, not rejected.

These are real failures, produced by modifying copies of the capture artifact:

| Change | `wattch inspect` error |
|---|---|
| Edited one unit in `sources.json` | `run metadata mismatch: sources.json does not exactly match manifest.sources` |
| Renamed the run directory | `run metadata mismatch: run directory name does not match manifest.run_id` |
| Truncated `raw.trace.wch` mid-frame | `invalid trace frame in .../raw.trace.wch: io error: failed to fill whole buffer` |
| Deleted `events.trace.wch` | `io error on .../events.trace.wch: No such file or directory (os error 2)` |

:::warning
A `wattch capture` artifact records no expected batch count. A trace truncated exactly at a frame boundary still replays cleanly, just with fewer batches. `wattch run` artifacts catch this through the `COMPLETE` record's counts.
:::

### `wattch validate --input <file>`

`validate` checks source descriptors only. It reads any JSON file with a top-level `sources` array, such as a run's `manifest.json` or a `wattch-testd` scenario. It then applies descriptor deserialization and source-set validation. It does not read trace files.

```text
$ wattch validate --input runs/run-1797173888187/manifest.json
runs/run-1797173888187/manifest.json: 16 sources valid

$ wattch validate --input runs/run-1797173888187/sources.json
Error: runs/run-1797173888187/sources.json has no `sources` array
```

`sources.json` is a bare array, so point `validate` at `manifest.json` instead. To check a whole artifact, traces included, use `wattch inspect`.
