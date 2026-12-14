# gowattch

[![Go Reference](https://pkg.go.dev/badge/github.com/chakib-belgaid/wattch/clients/go.svg)](https://pkg.go.dev/github.com/chakib-belgaid/wattch/clients/go)
[![Docs](https://img.shields.io/badge/docs-other%20clients-0b7a68.svg)](https://chakibbelgaid.com/wattch/docs/guides/other-clients)

Energy measurement for Go, backed by a Wattch daemon. This is the Go port of
`pywattch`: the same concepts (meter, measured function, tagged phases,
handlers) and the same protocol semantics, reading energy through the Wattch
protocol socket instead of touching RAPL files, so Go code never needs
elevated privileges.

Standard library only. Module `github.com/chakib-belgaid/wattch/clients/go`,
package `wattch`, Go 1.22+. Every Wattch release tags the module as
`clients/go/vX.Y.Z`:

```bash
go get github.com/chakib-belgaid/wattch/clients/go@latest
```

```go
import wattch "github.com/chakib-belgaid/wattch/clients/go"

ctx := context.Background()

// Explicit meter
meter := wattch.NewMeter() // auto-detects the daemon socket
if err := meter.Start(ctx, "setup"); err != nil { ... }
loadData()
_ = meter.Record(ctx, "compute")
compute()
if err := meter.Stop(ctx); err != nil { ... }
trace, err := meter.Trace()
for _, sample := range trace.Samples {
	fmt.Println(sample.Tag, sample.TotalJoules())
}

// Measure: the EnergyContext equivalent; s.Record starts a new phase.
trace, err := wattch.Measure(ctx, func(ctx context.Context, s *wattch.Scope) error {
	workOne()
	if err := s.Record(ctx, "phase2"); err != nil {
		return err
	}
	workTwo()
	return nil
}, wattch.WithTag("phase1"), wattch.WithHandler(wattch.PrintHandler{}))

// MeasureValue: same, for a function that returns a value.
accuracy, trace, err := wattch.MeasureValue(ctx,
	func(ctx context.Context, s *wattch.Scope) (float64, error) { return trainEpoch(ctx) })

// Wrap: the measure_energy decorator equivalent. Every call is measured and
// its trace handed to the handler (PrintHandler on stdout by default).
measuredEpoch := wattch.Wrap(trainEpoch, wattch.WithHandler(wattch.CSVHandler{Path: "energy.csv"}))
accuracy, err := measuredEpoch(ctx)
```

`EnergyTrace` marshals to JSON with the same keys and values as pywattch's
`EnergyTrace.to_dict()`: `samples[].tag`, `duration_s`, `energy_joules`,
`estimated_energy_joules`, `total_joules`, and the trace's `total_joules`
(number formatting and key order follow `encoding/json`).

## Options

Shared by `NewMeter`, `Measure`, `MeasureValue` and `Wrap`:

| Option | Default | Meaning |
| --- | --- | --- |
| `WithSocketPath(path)` | auto-detect | Daemon socket. |
| `WithInterval(d)` | `10ms` | Periodic sampling interval, a whole number of milliseconds. `0` selects milestone-only mode. |
| `WithSourceIDs(ids...)` | all | Capture only these static sources. |
| `WithFirstSampleTimeout(d)` | `5s` | How long starting waits for the first raw batch. |
| `WithTag(tag)` | `"start"`; `Wrap`: function name | Name of the first phase. Ignored by `NewMeter` (`Start` takes the tag). |
| `WithHandler(h)` | none; `Wrap`: `PrintHandler{}` | Receives each trace. Ignored by `NewMeter`. |
| `WithClientName(name)` | `"gowattch"` | Client name sent in the Hello handshake. |

Error contract of the helpers: `fn`'s error is returned as is (compare it with
`==` or `errors.Is`). The meter is always stopped and its connection closed,
also when `fn` fails or panics; a panic continues after cleanup, without
calling the handler. When `fn` fails, the trace of the work done is still
returned and handled. If the meter or the handler fails too, the result is
`errors.Join(fnErr, meterErr)`.

## Handlers

```go
type Handler interface { Process(trace *EnergyTrace) error }
```

- `PrintHandler{Writer: w}` prints one line per phase and domain, in
  pywattch's format (`Writer` nil means `os.Stdout`):

  ```text
  compute: 512.3 ms, 4.200000 J
    cpu/package/0/energy: 4.200000 J
    gpu/0/power: 1.100000 J (estimated)
  ```

- `CSVHandler{Path: p}` appends long-format rows
  `tag,duration_s,domain,joules,kind` (`kind` is `measured` or `estimated`).
  The header is written only when the file is created. Rows are
  byte-identical to pywattch's `CSVHandler`.
- `HandlerFunc(func(*EnergyTrace) error)` adapts a function, like
  `http.HandlerFunc`.

## Low-level client

```go
client, err := wattch.Dial(ctx, "/tmp/wattch-testd.sock") // "" auto-detects
defer client.Close()

for _, source := range client.Sources() {
	fmt.Println(source.LocalSourceID, source.SourcePath, source.Unit)
}

// One-call periodic capture.
batches, err := client.Capture(ctx, 100*time.Millisecond, 10*time.Millisecond)

// Streaming capture: a single reader goroutine validates every frame and
// dispatches batches to the callbacks; acks go to the waiting call.
ack, err := client.StartCapture(ctx, "run-1", wattch.CaptureOptions{
	Interval:   10 * time.Millisecond, // 0 = milestone-only, forces event reads
	EventReads: true,                  // check ack.EventReads: the daemon may decline
	OnRawBatch: func(b wattch.RawSampleBatch) error { ...; return nil },
})
event, err := client.RecordEvent(ctx, "run-1", "spawn", "TARGET_SPAWN", map[string]string{"arm": "C1"})
stop, err := client.StopCapture(ctx, "run-1") // drains in-flight batches until the ack
```

`Dialer{ClientName: ...}.Dial` sets the client name. Blocking calls honour
their context; without a deadline, control exchanges are bounded by 5 s and
the stop (including the drain) by 5 s. Callbacks run on the reader goroutine:
keep them short and do not call `RecordEvent`, `StopCapture` or `Close` from
them. `StopCapture` and `Close` end the reader goroutine.

The client validates the stream against the protocol invariants (handshake
identity and version, run and node identity, strictly increasing batch and
per-source sequence numbers, non-decreasing timestamps, accepted sources only,
event ordering and read stamps, acks matching their authoritative
`EventBatch`, stop counts matching the observed batches). It fails closed: an
invalid stream or a socket failure closes the connection. A daemon `Error`
answering `StartCapture` keeps the session usable.

### Errors

Every error matches `wattch.ErrWattch` with `errors.Is`. In addition:

| Type | Sentinel | When |
| --- | --- | --- |
| `*ConnectionError` | `ErrConnection` | The socket could not be reached, an I/O operation failed or timed out, or the connection is closed. |
| `*ProtocolError` | `ErrProtocol` | A frame or message violated protocol v0.4, a request failed client-side validation, or the daemon did not acknowledge before the deadline. |
| `*DaemonError` | `ErrDaemon` | The daemon answered with an `Error` frame; `Code` and `Message` carry it. |

Context errors are wrapped, so `errors.Is(err, context.DeadlineExceeded)`
works too.

## Daemon

Start one of the Wattch daemons first:

```bash
# Private runtime directory: NewMeter() / Dial(ctx, "") auto-discover this socket.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
wattch-powerd --backend synthetic

# Explicit development path (including /tmp): pass it to both sides.
wattch-powerd --backend synthetic --socket /tmp/wattch-powerd.sock
# wattch.NewMeter(wattch.WithSocketPath("/tmp/wattch-powerd.sock"))

sudo wattch-powerd --backend linux-rapl # Linux RAPL
```

Automatic discovery probes `/run/wattch/wattch-powerd.sock`, then
`$XDG_RUNTIME_DIR/wattch/wattch-powerd.sock`, and connects to the first that
exists. It never probes `/tmp`: an existence check cannot authenticate a Unix
socket in an attacker-writable directory. When discovery fails, the error
lists every probed path.

## Semantics

- Tag boundaries are quantized to the sampling interval (default 10 ms). In
  periodic mode, `Stop` waits for one sample taken after it was called, so
  phases shorter than the interval are not reported as 0 J.
- Milestone-only mode (`WithInterval(0)`): the daemon reads its counters only
  at `Start`, at each `Record` (a `MILESTONE` event with labels
  `{"tag": tag}` and ids `milestone-1`, `milestone-2`, ...) and at `Stop`,
  with no periodic wake-ups in between.
- Cumulative counters (RAPL-style) become wrap-corrected joule deltas — the
  `Energy` values. When the daemon reports `wrap_count` on both ends it is
  authoritative, also across several wraps; a `wrap_discontinuous` sample,
  a regressed wrap count or a backwards step that cannot be corrected is an
  error, never a guess.
- Instant power sources (`WATT`, `MILLIWATT`) are integrated trapezoidally
  and reported separately as `EstimatedEnergy`. Integration is streaming:
  meter memory stays constant as capture duration grows.
- `TotalJoules` sums the top-level cumulative domains only: nested children
  (RAPL core/DRAM under package) are excluded, duplicate `intel-rapl-mmio`
  zones are dropped, psys is not added on top of package, and GPU energy
  stays separate from CPU domains unless every domain declares one
  `wattch.disjoint_group` with unique `wattch.disjoint_member` labels. A
  phase with only instant power reports its estimates instead of 0 J.
- `INTERVAL_AVERAGE` sources (such as `apple-powermetrics`) need offline
  boundary-aware analysis and are not summed by the meter.

Not ported from pywattch: the profiler, energy tests, the impact estimator,
artifact writing, and the synchronous `read_batch`/`stream` pull API (Go uses
the reader goroutine with callbacks, and `Capture` for the one-call form).

## Development

```bash
cargo build -p wattch-testd   # from the repository root, for integration tests
cd clients/go
gofmt -l .                    # no output expected
go vet ./...
go test ./...
go test -race ./...
```

Integration tests spawn `../../target/debug/wattch-testd` with
`examples/scenarios/laptop_cpu_gpu_nested.json` on a private socket and are
skipped when the binary is missing. Unit tests use a scripted in-process fake
daemon and need nothing else.
