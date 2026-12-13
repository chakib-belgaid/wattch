// Package wattch is the Go client for Wattch daemons (wattch-powerd and
// wattch-testd).
//
// It speaks Wattch protocol v0.4 over a local Unix socket: binary WCH0 frames
// carrying JSON payloads. The daemon owns the privileged hardware boundary;
// this package never reads RAPL or any other counter directly, so Go
// programs measure energy without elevated privileges.
//
// The package has three layers:
//
//   - [Client] is one protocol connection: Hello handshake, start/stop
//     capture, record events. It validates every frame it receives against
//     the protocol invariants (sequence monotonicity, run and node identity,
//     accepted sources, event ordering, stop counts) and fails closed.
//   - [Meter] turns a capture into per-phase energy: cumulative counters
//     become wrap-corrected joule deltas, instant power sources are
//     integrated with the trapezoidal rule and reported as estimates.
//   - [Measure], [MeasureValue] and [Wrap] are higher-order helpers that run
//     a function under a Meter and hand the resulting [EnergyTrace] to a
//     [Handler].
//
// Every error returned by this package matches [ErrWattch] with errors.Is.
// Connection, protocol and daemon failures are also reported as
// [*ConnectionError], [*ProtocolError] and [*DaemonError], which match
// [ErrConnection], [ErrProtocol] and [ErrDaemon] respectively.
//
// Interpretation stays in the client: the daemon only streams raw samples.
// Tag boundaries are quantized to the sampling interval, and nested child
// domains (such as RAPL core or DRAM under package) are excluded from
// [EnergySample.TotalJoules] so they are never double counted.
package wattch
