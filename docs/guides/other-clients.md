---
title: Java, JavaScript and Go clients
sidebar_label: Java, JavaScript, Go clients
description: Measure the energy of Java, Node.js and Go code through a Wattch daemon, with the same meter, handlers and higher-order helpers as pywattch.
---

Wattch ships three more unprivileged clients next to
[`pywattch`](./python-client.md). Each one is a port of pywattch's core: the
protocol client with its stream validation, the pyJoules-style
`EnergyMeter`, the print and CSV handlers, and higher-order helpers that
measure a function or a block of code. Like pywattch, they never read RAPL
files: they connect to `wattch-powerd` or `wattch-testd` over the local Unix
socket and do the arithmetic on the client side.

| Client | Directory | Package | Needs | Runtime dependencies |
| --- | --- | --- | --- | --- |
| Java | `clients/java` | `io.github.chakib-belgaid:wattch-client` | Java 17+ | none |
| JavaScript | `clients/javascript` | `wattch-client` (npm, ESM, typed) | Node.js 22+ | none |
| Go | `clients/go` | `github.com/chakib-belgaid/wattch/clients/go` | Go 1.22+ | none |

[![npm](https://img.shields.io/npm/v/wattch-client.svg)](https://www.npmjs.com/package/wattch-client)
[![Maven Central](https://img.shields.io/maven-central/v/io.github.chakib-belgaid/wattch-client.svg)](https://central.sonatype.com/artifact/io.github.chakib-belgaid/wattch-client)
[![Go Reference](https://pkg.go.dev/badge/github.com/chakib-belgaid/wattch/clients/go.svg)](https://pkg.go.dev/github.com/chakib-belgaid/wattch/clients/go)

All three carry the Wattch version, speak protocol 0.4 (wire version 0.4), and
are released with every Wattch version tag. Each directory has a README with
the full API.

## Install

Java (Maven; use the version on the badge above):

```xml
<dependency>
  <groupId>io.github.chakib-belgaid</groupId>
  <artifactId>wattch-client</artifactId>
  <version>VERSION</version>
</dependency>
```

JavaScript:

```bash
npm install wattch-client
```

Go:

```bash
go get github.com/chakib-belgaid/wattch/clients/go@latest
```

From a checkout instead: `mvn install` in `clients/java`, `npm ci && npm run
build` in `clients/javascript`, and a `replace` directive (or `go work use`)
pointing at `clients/go`.

## What is the same as pywattch

- **Socket discovery.** Without an explicit path, a client tries
  `/run/wattch/wattch-powerd.sock`, then
  `$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`. It never probes `/tmp`; pass a
  development path explicitly.
- **Meter semantics.** Tag boundaries are quantized to the sampling interval
  (10 ms by default). Cumulative counters become wrap-corrected joule deltas
  (`energy`); instant power sources are integrated trapezoidally into
  `estimated_energy`. `total_joules` sums only non-overlapping top-level
  domains, so RAPL `core`/`dram` are never counted twice under `package`.
- **Milestone-only mode.** An interval of zero makes the daemon read its
  counters only at start, at each `record`, and at stop
  ([ADR 0003](../decisions/0003-milestone-mode-and-wrap-count.md)).
- **Handlers.** The print handler writes the same lines as pywattch's
  `PrintHandler`, and the CSV handler appends the same
  `tag,duration_s,domain,joules,kind` rows.
- **Stream validation.** Each client checks the Hello response, sequence
  numbers, accepted source ids, event acknowledgements and the final
  `StopCaptureAck` counts, as `pywattch.WattchClient` does.

## What differs

- **Not ported:** the energy profiler, energy tests and the impact estimator
  stay Python-only.
- **Converters are not ported, on purpose.** A converter is written once and
  reached through the `wattch-convert` command, which takes a number of joules
  or an energy record as JSON and returns the record as JSON. These clients do
  not build energy records yet. See
  [Converting energy](./converting-energy.md).
- **No pull API.** There is no `read_batch`/`stream`: during a capture one
  reader owns the socket and hands batches to a callback. A one-call
  `capture(duration)` covers the common case.
- **Fail closed.** A protocol violation, an I/O error or a timeout closes the
  connection instead of leaving it out of sync. A daemon error answering
  `StartCapture` keeps the connection usable.

## Java

```java
import io.github.chakibbelgaid.wattch.*;
import java.time.Duration;

MeterConfig config = MeterConfig.builder()
        .interval(Duration.ofMillis(10))   // Duration.ZERO: milestone-only
        .build();                          // socket auto-detected

// Run once, get the value and its trace.
Measured<Model> trained = Energy.measure(config, "train", () -> train(data));
System.out.println(trained.trace().totalJoules());

// Measure every call, like @measure_energy (PrintHandler by default).
Function<Batch, Loss> step = Energy.wrap(config, "step", new CsvHandler(Path.of("energy.csv")), this::trainStep);

// Scoped phases, like EnergyContext.
try (EnergyContext ctx = EnergyContext.open(config, "phase1", new PrintHandler())) {
    workOne();
    ctx.record("phase2");
    workTwo();
}
```

Checked exceptions thrown by measured code propagate unchanged, and the meter
is always stopped. Tests:

```bash
cargo build -p wattch-testd
```

```bash
cd clients/java && mvn -q verify
```

## JavaScript

```js
import { CSVHandler, measure, measureEnergy, withEnergyContext } from "wattch-client";

// Measure every call, like @measure_energy (PrintHandler on stdout by default).
const trainEpoch = measureEnergy(
  async function trainEpoch(model, data) { /* ... */ },
  { intervalMs: 10, handler: new CSVHandler("energy.csv") },
);
await trainEpoch(model, data);

// Scoped phases, like EnergyContext.
const result = await withEnergyContext({ tag: "phase1" }, async (ctx) => {
  await workOne();
  await ctx.record("phase2");
  return workTwo();
});

// Value and trace, no handler.
const { value, trace } = await measure(() => solve(problem));
```

Every helper takes the same options object (`socketPath`, `intervalMs`,
`sourceIds`, `firstSampleTimeoutMs`, `tag`, `handler`); a handler is a
function or an object with `process(trace)`. The API is asynchronous.
Protocol integers that are 64-bit unsigned on the wire (`monotonic_ns`,
sequence numbers, `wrap_count`) are decoded as `bigint`, because
`monotonic_ns` passes 2^53 after about 104 days of uptime. Tests:

```bash
cargo build -p wattch-testd
```

```bash
cd clients/javascript && npm ci && npm test
```

## Go

```go
import wattch "github.com/chakib-belgaid/wattch/clients/go"

// Scoped phases, like EnergyContext.
trace, err := wattch.Measure(ctx, func(ctx context.Context, s *wattch.Scope) error {
	workOne()
	if err := s.Record(ctx, "phase2"); err != nil {
		return err
	}
	workTwo()
	return nil
}, wattch.WithTag("phase1"), wattch.WithInterval(10*time.Millisecond))

// Measure every call, like @measure_energy (PrintHandler on stdout by default).
measured := wattch.Wrap(trainEpoch, wattch.WithHandler(wattch.CSVHandler{Path: "energy.csv"}))
accuracy, err := measured(ctx)
```

`MeasureValue` does the same as `Measure` for a function that returns a value.
The function's error comes back as is; the meter is stopped even when the
function fails or panics. Tests:

```bash
cargo build -p wattch-testd
```

```bash
cd clients/go && go vet ./... && go test -race ./...
```
