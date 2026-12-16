---
title: Python client (pywattch)
sidebar_label: Python client
description: Install pywattch, connect it to a Wattch daemon, and measure the energy of Python code with the low-level protocol client or the pyJoules-style API.
---

`pywattch` is the unprivileged Python client for Wattch. It never reads RAPL
files or other hardware counters itself: it connects to a running daemon
(`wattch-powerd` or `wattch-testd`) over a local Unix socket, receives raw
samples, and does the arithmetic on the client side. Python code never needs
root, `CAP_PERFMON` or access to `/sys/class/powercap`.

This page covers `pywattch` 0.4.0, which speaks protocol 0.4 (wire version 0.4).

| Name | What it is |
| --- | --- |
| `WattchClient` | Low-level, blocking protocol client: sources, raw sample batches, events. |
| `EnergyMeter`, `measure_energy`, `EnergyContext` | pyJoules-style API: tagged phases, results in joules. |
| `pywattch.handlers` | `PrintHandler` and `CSVHandler`. |
| `EnergyProfiler` | Call-tree energy attribution, see [Energy profiler](./profiler.md). |
| `energy_test`, `wattch-energytest` | Assertions on joules, see [Energy tests](../energy-tests.md). |
| `pywattch.impact`, `wattch-impact` | See [Impact estimator](./impact-estimator.md). |

## Installation

`pywattch` needs Python 3.10 or newer and has no third-party runtime
dependencies. Install it from a repository checkout:

```bash
cd clients/python
python3 -m venv .venv
.venv/bin/pip install -e .                  # client, meter, handlers
.venv/bin/pip install -e '.[profiler]'      # + pyinstrument, for EnergyProfiler
.venv/bin/pip install -e '.[dev,profiler]'  # + pytest, for the test suite
.venv/bin/python -c "import pywattch; print(pywattch.__version__, pywattch.PROTOCOL_VERSION)"
# 0.4.0 0.4.0
```

The `profiler` extra installs `pyinstrument>=5.0`; `dev` installs `pytest>=8`
and `pyinstrument>=5.0`. `import pywattch` works without either:
`EnergyProfiler` is imported lazily on first use. The install also adds the
`wattch-energytest` and `wattch-impact` console scripts.

## Connecting to a daemon

Start a daemon first. The synthetic backend needs no privileges:

```bash
cargo build --workspace
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
./target/debug/wattch-powerd --backend synthetic
```

Backends, socket permissions and peer access (`--allow-uid`) are covered in
[Running wattch-powerd](../powerd.md).

Every entry point (`WattchClient`, `EnergyMeter`, `EnergyContext`,
`measure_energy`, `EnergyProfiler`) takes an optional `socket_path`. When it is
`None`, `pywattch` uses the first of these paths that exists:

1. `/run/wattch/wattch-powerd.sock` (root-owned runtime directory).
2. `$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`, if `XDG_RUNTIME_DIR` is set
   and non-empty.

If neither exists, the first path is used and the connection fails with a
`WattchConnectionError` that lists every candidate tried. Discovery never
probes `/tmp`: an existence check cannot authenticate a socket in a
world-writable directory. No other environment variable changes discovery.
`default_socket_path()` returns the path discovery would pick now;
`DEFAULT_SOCKET_PATH` is the same value frozen at import time, kept for
backward compatibility.

:::note
`/run/wattch` is checked first, so a system daemon there wins over a private
daemon under `$XDG_RUNTIME_DIR`. Pass `socket_path` to choose explicitly.
:::

A daemon started with `--socket /tmp/wattch-powerd.sock` is reached with
`WattchClient("/tmp/wattch-powerd.sock")` or
`EnergyMeter(socket_path="/tmp/wattch-powerd.sock")`.

The handshake runs when the client connects. A daemon whose protocol version
differs in major or minor number (anything but `0.4.x`) is rejected with
`WattchProtocolError`, as are malformed source descriptors (empty required
fields, duplicate ids or uids, a `node_id` other than the daemon's).

## Low-level client: `WattchClient`

`WattchClient(socket_path=None, client_name="pywattch", connect_timeout_s=5.0)`
is one connection. Use it as a context manager or call `close()`.

```python
from pywattch import WattchClient

with WattchClient() as client:
    print(client.hello.daemon_name, client.protocol_version, client.node_id)
    for source in client.sources:
        print(source.local_source_id, source.source_path, source.unit,
              source.temporality, source.parent_source_uid)
```

Against `wattch-powerd --backend synthetic`:

```text
wattch-powerd 0.4.0 local-node
1 cpu/package/0/energy MICROJOULE CUMULATIVE None
2 cpu/package/0/core/energy MICROJOULE CUMULATIVE synthetic://local-node/cpu/package/0/energy
3 cpu/package/0/dram/energy MICROJOULE CUMULATIVE synthetic://local-node/cpu/package/0/energy
4 gpu/0/power WATT INSTANT None
5 scheduler/cpu/aggregate/time/user COUNTER CUMULATIVE None
...
```

On Linux the daemon also exposes OS telemetry sources by default. The
descriptor fields are explained in
[Sources and samples](../concepts/sources-and-samples.md). Besides `sources`,
the client exposes `hello` (`daemon_name`, `daemon_version`,
`protocol_version`, `node_id`, `clock_instance_id`, `sources`), the shortcuts
`node_id`, `protocol_version` and `clock_instance_id`, and
`source_by_id(source_id)`, which raises `KeyError` for an unknown id.

### Capturing raw samples

```python
from pywattch import WattchClient

with WattchClient() as client:
    # Fixed duration: returns a list of RawSampleBatch.
    batches = client.capture(duration_s=0.2, interval_ms=50, source_ids=[1, 4])
    for batch in batches:
        for sample in batch.samples:
            source = client.source_by_id(sample.source_id)
            print(source.source_path, sample.sequence_no, sample.monotonic_ns, sample.value)

    # Generator: stops when should_stop() is true or after max_batches.
    # Leaving the loop early also stops the capture cleanly.
    for batch in client.stream("my-run", interval_ms=20, max_batches=3):
        print(len(batch.samples))

    # Explicit start / read / stop.
    ack = client.start_capture("my-run-2", interval_ms=20, source_ids=[1])
    batch = client.read_batch()          # RawSampleBatch, or StopCaptureAck
    stop_ack, drained = client.stop_capture("my-run-2")
```

A `RawSample` has `source_id`, `sequence_no`, `monotonic_ns` (daemon monotonic
clock), `value` (`int`, `float` or `bytes`), an optional `wrap_count` and
`wrap_discontinuous`; `numeric_value` returns the value as a `float`. Values
are raw: a `MICROJOULE` cumulative counter arrives as an ever-growing integer,
not a per-interval delta, and no unit conversion happens here.

Rules:

- One active capture per connection. `source_ids=None` captures every
  advertised source; unknown or duplicate ids are rejected before sending.
- `wattch-powerd` accepts `interval_ms` of 0 (milestone-only) or at least 10;
  other values return `WattchDaemonError` code 7. `capture()` requires
  `interval_ms > 0`.
- `run_id` must be non-empty, without control characters, at most 256 UTF-8
  bytes. `capture()` generates one if omitted.
- The client checks every batch (run id, node id, batch and per-source
  sequence order, timestamps) and the final `StopCaptureAck` counts, and
  raises `WattchProtocolError` on a violation.

### Events, milestone mode and callbacks

`record_event(run_id, event_id, kind, labels=None)` asks the daemon to stamp a
marker in its monotonic clock during an active capture:

```python
with WattchClient() as client:
    client.start_capture("run-1", interval_ms=20, source_ids=[1])
    ack = client.record_event("run-1", "ev-1", "MILESTONE", {"phase": "warmup"})
    print(ack.event.monotonic_ns, ack.event.read)
    event_batches = client.take_event_batches()   # EventBatch objects seen so far
    client.stop_capture("run-1")
```

Further keyword arguments of `start_capture()`:

- `event_reads=True` asks the daemon to read the sources at each event. Check
  `ack.event_reads`: the daemon may decline. Even when granted, an event too
  close to the previous read (10 ms by default) has `read = None`; see
  [Protocol v0](../protocol-v0.md).
- `interval_ms=0` selects milestone-only capture: reads happen only at start,
  at each event and at stop, and `event_reads` is enabled automatically.
- `on_raw_batch=` / `on_event_batch=` start a reader thread that calls them as
  batches arrive. `read_batch()` is then unavailable; `record_event()` and
  `stop_capture()` still work.
- `cgroup_path=` requests per-capture cgroup sources, returned in
  `ack.dynamic_sources` (used by the [impact estimator](./impact-estimator.md)).

## pyJoules-style API

### `EnergyMeter`

`EnergyMeter(socket_path=None, interval_ms=10, source_ids=None, first_sample_timeout_s=5.0)`

```python
from pywattch import EnergyMeter

meter = EnergyMeter()
meter.start(tag="setup")
load_data()
meter.record(tag="compute")
compute()
meter.stop()

trace = meter.get_trace()
for sample in trace:
    print(sample.tag, sample.duration_s, sample.total_joules)
    print("  measured: ", sample.energy)
    print("  estimated:", sample.estimated_energy)
print(trace.total_joules)

with EnergyMeter() as meter:     # one phase, tagged "start"
    workload()
print(meter.get_trace().total_joules)
```

`start()` connects, starts a capture and waits up to `first_sample_timeout_s`
for the first batch. `record(tag)` closes the current phase and opens the next.
`get_trace()` raises `WattchError` until `stop()` has run. `meter.domains`
lists the cumulative energy source paths seen at `start()`.

An `EnergyTrace` is a sequence of `EnergySample` (iterate, index, `len()`)
with `total_joules` and `to_dict()`. Each `EnergySample` has:

| Field | Meaning |
| --- | --- |
| `tag` | phase name |
| `duration_s` | client wall-clock time between the two markers |
| `energy` | joules per `source_path`, from cumulative energy counters |
| `estimated_energy` | joules per `source_path`, integrated from instant power |
| `top_level_domains` | the `energy` keys that `total_joules` sums |
| `total_joules` | see [How totals are computed](#how-totals-are-computed) |

`sample.records(run_id=None)` returns one energy record per domain, measured
ones first, then the estimates. Records are what the converters take: see
[Converting energy](./converting-energy.md).

### `measure_energy` and `EnergyContext`

```python
from pywattch import EnergyContext, measure_energy
from pywattch.handlers import CSVHandler, PrintHandler

@measure_energy
def work():
    ...

@measure_energy(handler=CSVHandler("energy.csv"), tag="train", interval_ms=10)
def train_epoch():
    ...

with EnergyContext(handler=PrintHandler(), tag="phase1") as ctx:
    work_one()
    ctx.record(tag="phase2")
    work_two()
```

Each decorated call runs its own `EnergyMeter` and daemon connection, tagged
with `tag` or the function name, and passes the return value through. Without
a `handler` the decorator prints the trace with `PrintHandler`. `EnergyContext`
takes `handler`, `tag`, `socket_path` and `interval_ms`, and calls the handler
on exit; with `handler=None` it prints nothing and the trace is available as
`ctx.meter.get_trace()`. Calling the bare `work()` above against the synthetic
daemon prints:

```text
work: 15.4 ms, 0.164162 J
  cpu/package/0/core/energy: 0.087508 J
  cpu/package/0/dram/energy: 0.021595 J
  cpu/package/0/energy: 0.164162 J
  gpu/0/power: 0.097047 J (estimated)
```

### Milestone-only measurement

`EnergyMeter(interval_ms=0)` makes the daemon read counters only at `start()`,
each `record()` and `stop()`, with no periodic wake-ups in between
([ADR 0003](../decisions/0003-milestone-mode-and-wrap-count.md)). Each
`record()` sends a `MILESTONE` event labelled with the tag. A `record()` that
comes sooner than the daemon's minimum read spacing gets no fresh read, so that
boundary falls on the previous read. Milestone-only mode is rejected for
`INTERVAL_AVERAGE` sources such as `apple-powermetrics`.

### How totals are computed

The meter keeps the latest sample of every source and snapshots it at each
marker, so with periodic sampling a phase boundary is quantized to
`interval_ms` (10 ms by default). In this mode `stop()` waits for one sample
taken after the call, so the last phase covers all of its work but may include up to one
extra interval. For phases close to `interval_ms` or shorter, quantization
dominates the result.

Per source, between two markers:

- **Cumulative energy counters** (`CUMULATIVE`, unit `JOULE`, `MICROJOULE` or
  `JOULE_2_NEG_32`) give end minus start, scaled to joules, in `energy`. With a
  daemon `wrap_count` on both ends the delta is
  `(wrap_end - wrap_start) * max_value + (end - start)`; without it, a
  backwards step is corrected as one wrap using `max_value`. A backwards step
  without `max_value`, a regressing `wrap_count` or a `wrap_discontinuous`
  flag raises `WattchError` instead of guessing.
- **Instant power** (`INSTANT`, unit `WATT` or `MILLIWATT`) is integrated with
  the trapezoidal rule as samples arrive, in `estimated_energy`. Memory use
  stays constant as captures get longer.
- **Everything else** (OS telemetry, `INTERVAL_AVERAGE` power from
  `apple-powermetrics`) is ignored by the meter. Interval-average sources need
  the offline analysis path.

`EnergySample.total_joules` sums `energy` over `top_level_domains`. If
`energy` is empty (a daemon with only instant power), it sums
`estimated_energy` instead; measured and estimated joules are never added
together. `EnergyTrace.total_joules` sums the samples' totals.

### Avoiding nested RAPL double counting

RAPL zones are nested: core and DRAM zones name the package zone as their
`parent_source_uid`. `top_level_domains` therefore keeps only:

1. captured cumulative energy sources whose parent is not itself a captured
   cumulative energy source;
2. of those, the `intel-rapl` zones when both `intel-rapl` and
   `intel-rapl-mmio` (label `driver_namespace`) are present;
3. `CPU_PACKAGE_ENERGY` zones when a `PLATFORM_ENERGY` (psys) zone is also
   present.

A 50 ms phase on the synthetic daemon (synthetic values):

```text
energy            {'cpu/package/0/energy': 0.275698,
                   'cpu/package/0/core/energy': 0.146833,
                   'cpu/package/0/dram/energy': 0.036944}
top_level_domains ('cpu/package/0/energy',)
total_joules      0.275698
```

Child zones stay in `energy`; they are only left out of the total. Whether a
child zone is physically part of its parent's counter depends on the hardware,
and the meter does not decide that. If your claim needs a different set of
domains, sum `sample.energy` yourself.

Only captured sources take part in the selection. If `source_ids` names a
child zone without its parent, the child zone is top-level and counts toward
`total_joules`. `source_ids=None` and `source_ids=[]` both capture every
source.

## Handlers

A handler is any object with a `process(trace)` method, or any callable that
takes an `EnergyTrace`. `measure_energy` and `EnergyContext` call it once,
after the measurement, even if the measured code raised.

- `PrintHandler(stream=None)` writes to `stream` (default `sys.stdout`) one
  line per phase with its duration and `total_joules`, then one line per
  measured domain and one per estimated domain, marked `(estimated)`.
- `CSVHandler(path)` appends long-format rows on every `process()` call and
  writes the header only when the file does not exist yet. `kind` is
  `measured` for `energy` and `estimated` for `estimated_energy`. There is no
  total row, so summing the `joules` column double counts nested zones. The
  `train_epoch()` example above writes:

```text
tag,duration_s,domain,joules,kind
train,0.015510,cpu/package/0/core/energy,0.087508,measured
train,0.015510,cpu/package/0/dram/energy,0.021595,measured
train,0.015510,cpu/package/0/energy,0.164162,measured
train,0.015510,gpu/0/power,0.09650923675,estimated
```

For other formats, pass a callable such as
`lambda trace: print(json.dumps(trace.to_dict()))`. `to_dict()` returns
`{"samples": [{"tag", "duration_s", "energy_joules", "estimated_energy_joules",
"total_joules"}, ...], "total_joules": ...}`.

## Errors

All exceptions derive from `pywattch.WattchError`.

| Exception | Raised when |
| --- | --- |
| `WattchConnectionError` | the socket cannot be reached, the daemon closes the connection, or a socket read or write fails or times out |
| `WattchProtocolError` | a frame or payload is malformed, the protocol version is incompatible, a request fails client-side checks (empty `run_id`, unknown source id, event field limits), or the stream breaks an invariant |
| `WattchDaemonError` | the daemon sent an Error frame; `.code` and `.message` hold its fields (codes in [Protocol v0](../protocol-v0.md)) |
| `WattchError` itself | meter misuse (`meter already started`, `meter is not running`, `stop the meter before reading the trace`), no first sample within `first_sample_timeout_s`, a failed capture reader, or an untrustworthy counter delta |

```python
from pywattch import EnergyMeter, WattchConnectionError, WattchDaemonError

try:
    with EnergyMeter(interval_ms=5) as meter:
        workload()
except WattchConnectionError as exc:
    print("no daemon:", exc)
except WattchDaemonError as exc:
    print(exc.code, exc.message)   # 7 interval_ms must be 0 (milestone-only) or at least 10
```

## Migrating from pyJoules

The decorator, the context manager, `start()`/`record(tag=...)`/`stop()`/
`get_trace()` and the handler `process(trace)` call keep their pyJoules shape.
What changes:

| pyJoules | pywattch |
| --- | --- |
| reads RAPL (and other devices) in the Python process | reads through a daemon; Python stays unprivileged, but a daemon must be running |
| `from pyJoules.energy_meter import measure_energy, EnergyContext, EnergyMeter` | `from pywattch import measure_energy, EnergyContext, EnergyMeter` |
| `domains=[RaplPackageDomain(0), ...]`, devices from `DeviceFactory` | no domain objects: the daemon advertises its sources; `EnergyMeter(source_ids=[...])` selects a subset (not available on the decorator or context manager) |
| domain names such as `package_0` | `source_path` keys such as `cpu/package/0/energy` |
| `EnergyContext(..., start_tag="foo")` | `EnergyContext(..., tag="foo")` |
| `EnergySample.duration` | `EnergySample.duration_s`; there is no `timestamp` field |
| energy in each device's own unit | always joules; instant-power estimates are kept apart in `estimated_energy` |
| `CSVHandler(...)` then `save_data()` | `CSVHandler(path)` appends on every `process()`; no `save_data()` |
| `PandasHandler` | not provided; build a DataFrame from `trace.to_dict()` or the CSV |

Source: [`clients/python/pywattch`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/__init__.py).
