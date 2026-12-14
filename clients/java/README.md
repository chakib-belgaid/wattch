# wattch-client (Java)

[![Maven Central](https://img.shields.io/maven-central/v/io.github.chakib-belgaid/wattch-client.svg)](https://central.sonatype.com/artifact/io.github.chakib-belgaid/wattch-client)
[![javadoc](https://javadoc.io/badge2/io.github.chakib-belgaid/wattch-client/javadoc.svg)](https://javadoc.io/doc/io.github.chakib-belgaid/wattch-client)
[![Docs](https://img.shields.io/badge/docs-other%20clients-0b7a68.svg)](https://chakibbelgaid.com/wattch/docs/guides/other-clients)

Energy measurement for Java, backed by a Wattch daemon. This is the Java port
of [`pywattch`](../python/README.md): the same pyJoules-style concepts (meter,
measured functions, scoped context, handlers) and the same protocol v0.4
semantics, reading energy through the Wattch socket instead of touching RAPL
files, so the JVM never needs elevated privileges.

- Maven coordinates: `io.github.chakib-belgaid:wattch-client`, released to
  Maven Central with every Wattch version tag (latest on the badge above).
- Package: `io.github.chakibbelgaid.wattch`. Java 17+. No runtime dependencies.

```java
import io.github.chakibbelgaid.wattch.*;
import java.time.Duration;

// Explicit meter. close() stops it, so try-with-resources works;
// declare it outside the try to read the trace afterwards.
EnergyMeter meter = EnergyMeter.builder().interval(Duration.ofMillis(10)).build();
try (meter) {
    meter.start("setup");
    loadData();
    meter.record("compute");
    compute();
}
for (EnergySample sample : meter.trace()) {
    System.out.println(sample.tag() + " " + sample.totalJoules());
}
```

## Higher-order API

One configuration record is shared by every helper:

```java
MeterConfig config = MeterConfig.builder()
        .socketPath("/tmp/wattch-powerd.sock")   // omit to auto-detect
        .interval(Duration.ofMillis(10))         // Duration.ZERO / milestoneOnly(): milestone-only
        .sourceIds(1, 3)                         // omit to capture every source
        .firstSampleTimeout(Duration.ofSeconds(5))
        .build();
```

Run once and get the value with its trace:

```java
Measured<Model> trained = Energy.measure(config, "train", () -> train(data));
double joules = trained.trace().totalJoules();

EnergyTrace trace = Energy.run(config, "warmup", () -> warmUp());
```

`measure` and `run` take a `CheckedSupplier` / `CheckedRunnable`, so a checked
exception thrown by your code (an `IOException`, say) propagates unchanged and
the compiler only asks you to handle what your lambda actually throws.

Measure every call, like pywattch's `@measure_energy` decorator. The handler
receives each call's trace; the default handler is `PrintHandler`:

```java
Function<Batch, Result> infer = Energy.wrap(config, "infer", new CsvHandler("energy.csv"), model::infer);
infer.apply(batch);                                   // one CSV block per call

Supplier<Report> report = Energy.wrap("report", this::buildReport);  // prints to System.out
Runnable job = Energy.wrap(config, "job", trace -> log(trace.toJson()), this::runJob);
```

Scoped context, like pywattch's `EnergyContext`: opening starts a meter,
`record` opens a new phase, and closing stops it and calls the handler:

```java
try (EnergyContext ctx = EnergyContext.open(config, "phase1", new PrintHandler())) {
    workOne();
    ctx.record("phase2");
    workTwo();
}
```

Failure rules for all helpers: the meter is always stopped and its socket
closed, even when your code throws; your exception propagates unchanged; a
failure while stopping or reporting is attached to it as suppressed. As in
pywattch, `wrap` and `EnergyContext` still pass the trace of a failed call to
the handler. If the daemon cannot be reached, the work is not run.

A lambda that always throws fits both `Supplier` and `Runnable`; Java then
picks the `Supplier` overload of `wrap`. Pass a typed `Runnable` variable if
you need the other one.

## Handlers

`EnergyHandler` is a functional interface (`void process(EnergyTrace trace)`),
so any lambda is a handler.

- `PrintHandler` (default `System.out`, or any `PrintStream`) prints pywattch's
  format:

  ```text
  compute: 512.3 ms, 4.210000 J
    cpu/package/0/energy: 4.210000 J
    gpu/0/power: 12.500000 J (estimated)
  ```

- `CsvHandler(path)` appends long-format rows
  `tag,duration_s,domain,joules,kind` (`kind` is `measured` or `estimated`).
  The header is written only when the file is new. Rows use Python's csv
  dialect (minimal quoting, CRLF) and Python float formatting, so files written
  by pywattch and by this client can be mixed.
- `EnergyTrace.toJson()` has the keys of pywattch's `EnergyTrace.to_dict()`.

## Low-level client

```java
try (WattchClient client = WattchClient.connect(Path.of("/tmp/wattch-testd.sock"))) {
    client.sources().forEach(s -> System.out.println(s.sourcePath() + " " + s.unit()));
    List<RawSampleBatch> batches = client.capture(Duration.ofSeconds(1), CaptureOptions.everyMillis(50));

    client.startCapture("run-1", CaptureOptions.everyMillis(1000).withEventReads(true),
            CaptureListener.ofRawBatches(batch -> store(batch)));
    RecordEventAck ack = client.recordEvent("run-1", "spawn", "TARGET_SPAWN", Map.of("program", "p1"));
    ack.event().read().ifPresent(read -> System.out.println(read.batchSequenceNo()));
    StopCaptureAck stop = client.stopCapture("run-1");
}
```

Each connection has one named daemon reader thread
(`jwattch-reader[<socket>]`) that owns the socket. It validates every frame
against the protocol's stream invariants (run and node identity, batch and
per-source sequence monotonicity, accepted source set, event ordering and read
stamps, stop-ack counts), delivers batches to the capture's `CaptureListener`
in stream order, and hands acknowledgements to the waiting call. Control calls
wait at most 5 s (StopCapture: 5 s grace); `connect` is bounded the same way,
so a silent daemon cannot hang it. `close()` stops the reader thread.

Errors are unchecked and typed:

| Exception | Meaning |
|-----------|---------|
| `WattchException` | Base class; also meter misuse and untrustworthy counters |
| `WattchConnectionException` | Socket unreachable, closed, or a timeout |
| `WattchProtocolException` | A frame, payload, or stream violated protocol v0.4 |
| `WattchDaemonException` | The daemon sent an Error frame: `code()` and `daemonMessage()` |

A protocol violation, a daemon error during a capture, a timeout, or an
exception from your listener is fatal for the connection: it is closed and
later calls report the original failure. A daemon error answering
`startCapture` is not: the connection stays usable.

## Daemon

Start one of the Wattch daemons first:

```bash
# Private runtime directory: EnergyMeter() auto-discovers this socket.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
wattch-powerd --backend synthetic

# Explicit development path (including /tmp): pass it to both sides.
wattch-powerd --backend synthetic --socket /tmp/wattch-powerd.sock
# MeterConfig.builder().socketPath("/tmp/wattch-powerd.sock")

sudo wattch-powerd --backend linux-rapl # Linux RAPL
```

Automatic discovery tries `/run/wattch/wattch-powerd.sock`, then
`$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`, and uses the first that exists
(else the first). It never probes `/tmp`: an existence check cannot
authenticate a Unix socket in an attacker-writable directory. When discovery
fails, the error lists every path it tried.

## Semantics

- Tag boundaries are quantized to the sampling interval (default 10 ms).
  `stop()` waits for one sample taken after it is called, so short phases are
  not reported as 0 J.
- Milestone-only mode (`interval` zero) makes the daemon read only at
  `start`, each `record` (a `MILESTONE` event, labels `{tag: <tag>}`, ids
  `milestone-N`, with an event read), and `stop`, with no periodic wake-ups.
- Cumulative counters (RAPL-style) become wrap-corrected joule deltas: these
  are the `energy()` values. Daemon-reported `wrap_count` is authoritative
  for multi-wrap intervals; a reported `wrap_discontinuous` fails instead of
  guessing; a counter that goes backwards without `max_value` fails.
- Units are converted explicitly (`JOULE`, `MILLIJOULE`, `MICROJOULE`,
  `JOULE_2_NEG_32`; `WATT`, `MILLIWATT`). Sources in other units are not
  energy domains.
- Point-in-time `INSTANT` power sources (watts) are integrated trapezoidally
  as samples stream in and reported separately as `estimatedEnergy()`; meter
  memory stays constant as capture duration grows. Native
  `INTERVAL_AVERAGE` sources need offline analysis and are not summed.
- `totalJoules()` sums only non-overlapping top-level domains: nested children
  (RAPL core/DRAM under package) are excluded, duplicate `intel-rapl-mmio`
  zones and `PLATFORM_ENERGY` (psys) next to `CPU_PACKAGE_ENERGY` are dropped,
  and `GPU_ENERGY` stays out of CPU totals unless every top-level domain
  declares one `wattch.disjoint_group` with unique `wattch.disjoint_member`
  labels. With no measured domain, it reports the instant-power estimates.
- All interpretation happens here, in the unprivileged client. The daemon only
  streams raw values.

Protocol notes: wire frames are written as `WCH0` 0.4 and read for minors
0.1 through 0.4; the daemon must speak protocol `0.4.x`. JSON integers are
parsed exactly. `u64` fields are held in Java `long`, so a value above
`Long.MAX_VALUE` is rejected as a protocol error rather than wrapped.

## Development

```bash
cargo build -p wattch-testd   # from the repository root, for the integration tests
cd clients/java
mvn -q test
```

Integration tests spawn `../../target/debug/wattch-testd` with
`examples/scenarios/laptop_cpu_gpu_nested.json` on a unique `/tmp` socket and
are skipped when the binary is missing. Unit tests use an in-process fake
daemon and need nothing else.

Out of scope for this client, for now: the profiler, energy tests, the impact
estimator, and run-artifact writing (see pywattch).
