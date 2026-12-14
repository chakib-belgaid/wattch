# wattch-client

[![npm](https://img.shields.io/npm/v/wattch-client.svg)](https://www.npmjs.com/package/wattch-client)
[![Docs](https://img.shields.io/badge/docs-other%20clients-0b7a68.svg)](https://chakibbelgaid.com/wattch/docs/guides/other-clients)

Energy measurement for Node.js, backed by a Wattch daemon. This is the
JavaScript/TypeScript port of the Python client (`pywattch`). It keeps the
same concepts (meter, wrapped function, context, handlers) and the same
protocol semantics, and reads energy through the Wattch protocol socket
instead of touching RAPL files, so Node code never needs elevated privileges.

ESM only, Node >= 22, no runtime dependencies, TypeScript types included.
Released to npm with every Wattch version tag:

```bash
npm install wattch-client
```

```js
import {
  CSVHandler,
  EnergyMeter,
  PrintHandler,
  measure,
  measureEnergy,
  withEnergyContext,
} from "wattch-client";

// Explicit meter
const meter = new EnergyMeter(); // auto-detects the daemon socket
await meter.start("setup");
await loadData();
await meter.record("compute");
await compute();
await meter.stop();
for (const sample of meter.trace) console.log(sample.tag, sample.totalJoules);

// Wrapped function (pywattch's @measure_energy): every call is measured
const trainEpoch = measureEnergy(
  async function trainEpoch(model, data) { /* ... */ },
  { handler: new CSVHandler("energy.csv") },
);
await trainEpoch(model, data);

// Phases in a block (pywattch's EnergyContext)
const result = await withEnergyContext({ tag: "phase1" }, async (ctx) => {
  await workOne();
  await ctx.record("phase2");
  return workTwo();
});

// Value and trace, no handler
const { value, trace } = await measure(() => solve(problem));
console.log(value, trace.totalJoules, JSON.stringify(trace));
```

## Higher-order helpers

All helpers take the same options object:

| Option | Default | Meaning |
|---|---|---|
| `socketPath` | auto-detect | daemon socket (see [Daemon](#daemon)) |
| `intervalMs` | `10` | sampling interval; `0` selects milestone-only capture |
| `sourceIds` | all | source ids to capture |
| `firstSampleTimeoutMs` | `5000` | how long `start` waits for the first sample |
| `tag` | function name, else `"start"` | tag of the first phase |
| `handler` | `PrintHandler` on stdout | receives the `EnergyTrace` |

- `measureEnergy(fn, options?)` returns an async function with `fn`'s
  parameters (and `this`, and name). `fn` may be sync or async. Each call
  opens a meter, runs `fn`, stops the meter and hands the trace to the
  handler.
- `withEnergyContext(options, async (ctx) => ...)` runs the callback between
  start and stop, returns its result and hands the trace to the handler.
  `ctx.record(tag)` closes the current phase and opens the next one;
  `ctx.meter` is the underlying `EnergyMeter`.
- `measure(fn, options?)` resolves to `{ value, trace }`. It calls a handler
  only when one is given.

Errors: whatever the measured code throws propagates unchanged. The meter is
always stopped and its socket closed first. As in pywattch, the handler still
receives the trace of a call that threw; if stopping or the handler also
fails, the measured code's error is the one thrown. `withEnergyContext`
defaults to a `PrintHandler` (pywattch's `EnergyContext` defaults to none)
because a callback-style API has no other way to hand the trace back.

## Handlers

A handler is a function `(trace) => void | Promise<void>` or an object with a
`process(trace)` method.

- `new PrintHandler(stream = process.stdout)` prints one line per phase and
  domain, in pywattch's format:

  ```text
  phase1: 500.0 ms, 1.250000 J
    cpu/package/0/energy: 1.250000 J
    gpu/0/power: 0.750000 J (estimated)
  ```

- `new CSVHandler(path)` appends long-format rows
  `tag,duration_s,domain,joules,kind` (`kind` is `measured` or `estimated`)
  and writes the header only when the file does not exist yet. The format
  matches pywattch's `CSVHandler` (CRLF rows, minimal quoting, joules in
  Python's `repr` float notation), so both clients can append to one file.

`EnergyTrace.toJSON()` uses pywattch's `to_dict()` keys (`samples[].tag`,
`duration_s`, `energy_joules`, `estimated_energy_joules`, `total_joules`, and
a top-level `total_joules`), so `JSON.stringify(trace)` just works.

## Low-level client

```js
import { WattchClient } from "wattch-client";

const client = await WattchClient.connect({ socketPath: "/tmp/wattch-testd.sock" });
try {
  for (const source of client.sources) console.log(source.localSourceId, source.sourcePath);
  const batches = await client.capture(1000, { intervalMs: 50 });

  const ack = await client.startCapture("run-1", {
    intervalMs: 1000,
    eventReads: true,
    onRawBatch: (batch) => console.log(batch.batchSequenceNo, batch.samples.length),
  });
  const { event } = await client.recordEvent("run-1", "e1", "TARGET_SPAWN", { phase: "load" });
  console.log(ack.eventReads, event.read); // read may be null: see docs/protocol-v0.md
  const { ack: stopAck } = await client.stopCapture("run-1");
} finally {
  await client.close();
}
```

- `connect` performs the Hello handshake and validates the response (same
  major.minor protocol, non-empty node and clock identity, unique source ids
  and uids, every source on the daemon's node).
- `startCapture(runId, { intervalMs = 50, sourceIds, eventReads, cgroupPath,
  onRawBatch, onEventBatch, onError })`. `intervalMs: 0` selects
  milestone-only mode and always requests event reads. Batches without a
  callback are buffered for `takeRawBatches()` / `takeEventBatches()` and
  `stopCapture`'s `batches`.
- `recordEvent(runId, eventId, kind, labels?)` resolves after the daemon's
  authoritative `EventBatch` and matching ack were validated; with event
  reads, the read batch has already been dispatched by then.
- `stopCapture(runId)` keeps dispatching in-flight batches until the ack
  arrives and checks the ack's batch and sample counts against what the client
  saw.
- `capture(durationMs, { intervalMs, sourceIds, runId })` is start, wait,
  stop, returning every batch.

One socket reader validates every frame against the stream invariants of
`docs/protocol-v0.md` (run and node identity, per-source sequence and
timestamp monotonicity, accepted source ids, event ordering and read stamps,
ack/batch agreement). Control requests are serialized. Each acknowledgement
has a deadline (5 s; `controlTimeoutMs` and `stopGraceMs` in `connect`
options).

Errors are `WattchError` subclasses:

- `WattchConnectionError`: the socket could not be reached, timed out or
  dropped.
- `WattchProtocolError`: a frame or message broke the protocol (also invalid
  requests, rejected before anything is sent).
- `WattchDaemonError`: the daemon sent an Error frame; `code` and
  `daemonMessage` carry its content. An Error answering a request rejects that
  request and the connection stays usable.

A protocol violation, an unsolicited daemon Error, a missed deadline or a
socket failure closes the connection: `onError` is called once (if a capture
is active) and every later call rejects with that same error.

## Daemon

Start one of the Wattch daemons first:

```bash
# Private runtime directory: new EnergyMeter() auto-discovers this socket.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
wattch-powerd --backend synthetic

# Explicit development path (including /tmp): pass it to both sides.
wattch-powerd --backend synthetic --socket /tmp/wattch-powerd.sock
# new EnergyMeter({ socketPath: "/tmp/wattch-powerd.sock" })

sudo wattch-powerd --backend linux-rapl # Linux RAPL
```

Auto-detection tries `/run/wattch/wattch-powerd.sock`, then
`$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`, and uses the first that exists
(else the first). A failed auto-detected connection lists every path it
tried. Automatic discovery never probes `/tmp`: an existence check cannot
authenticate a Unix socket in an attacker-writable directory.

## Semantics

- Tag boundaries are quantized to the sampling interval (default 10 ms).
  `stop()` waits for one sample taken after it was called, so short phases
  are not reported as 0 J (they may include up to one extra interval).
- `intervalMs: 0` is milestone-only capture: the daemon reads its sources only
  at `start`, each `record`, and `stop`, with no periodic wake-ups. A record
  closer than the daemon's minimum read spacing (10 ms by default) to the
  previous read reuses that read.
- Cumulative counters (RAPL-style) become wrap-corrected joule deltas; these
  are the `energy` values. Daemon-reported `wrap_count` values are
  authoritative for multi-wrap intervals; a reported discontinuity throws
  instead of guessing.
- Instant power sources (watts, milliwatts) are integrated trapezoidally and
  reported separately as `estimatedEnergy`. Integration is streaming: meter
  memory stays constant as capture duration grows.
- `totalJoules` sums non-overlapping top-level domains only: nested children
  (core/dram under package), duplicate MMIO RAPL zones and psys on top of
  packages are excluded, and `GPU_ENERGY` stays out of CPU totals unless the
  sources declare a shared `wattch.disjoint_group`. Without cumulative
  energy, it is the instant-power estimate.
- `INTERVAL_AVERAGE` sources are not integrated by the meter.

### Integers: u64 is always `bigint`

`JSON.parse` rounds integers above 2^53, and a daemon's `monotonic_ns` passes
2^53 after about 104 days of uptime. Payloads are therefore parsed losslessly
(Node's `JSON.parse` reviver `context.source`), with one fixed representation
per protocol type:

| Protocol type | JavaScript |
|---|---|
| u64 (`sequenceNo`, `monotonicNs`, `batchSequenceNo`, `wrapCount`, `readStartNs`, `readEndNs`, `nominalPeriodNs`, `batchesSent`, `samplesSent`) | `bigint`, always |
| i64 raw sample value | `bigint` |
| f64 raw sample value, `maxValue`, `resolution` | `number` |
| u32 (`localSourceId`, `sourceId`, `acceptedSourceIds`, error `code`) | `number` |
| bytes raw sample value | `Uint8Array` |

The meter subtracts `bigint`s exactly and converts only the difference to
`number` (nanosecond deltas, counter deltas), so precision does not degrade
with uptime or counter size. Plain `JSON.stringify` throws on `bigint`; use
the exported `stringifyJson(value)` to log or persist decoded protocol
objects (it writes each `bigint` as an exact JSON integer).

## Development

```bash
npm ci
npm test        # clean, build dist/, compile tests, run node --test
npm run build   # dist/ only
```

Tests use the built-in `node:test` runner. Unit tests cover framing, message
decoding, meter math and handlers; client, meter and helper tests run against
a scripted in-process fake daemon. The integration tests spawn the real
`wattch-testd` (`target/debug/wattch-testd`, or `$WATTCH_TESTD`) and are
skipped when it is missing:

```bash
cargo build -p wattch-testd
```
