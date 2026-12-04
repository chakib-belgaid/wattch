# 0003 — Milestone-only capture mode and wrap-tracked cumulative counters

## Status

Accepted for Wattch v0.3.0.

## Context

Monitoring tools such as PowerAPI, Scaphandre, and Kepler poll hardware power
counters at a fixed cadence to plot average-power time series. Wattch's primary
question is total energy and system energy impact between explicit boundaries
(`START`, milestones, `END`).

Hardware RAPL energy registers (`MSR_PKG_ENERGY_STATUS` and siblings) are
32-bit unsigned cumulative counters with **no overflow interrupt, no wrap flag,
and no reset event**:

- On Linux `powercap` (`linux-rapl`), the kernel translates the current 32-bit
  MSR value on demand and exposes `max_energy_range_uj` ($E_{\max}$), but does
  not accumulate wraps across reads. A consumer reading only `START` and `END`
  can recover at most one wrap; a multi-wrap span silently loses multiples of
  $E_{\max}$.
- On Linux `perf` `power` PMU (`linux-perf-rapl`), an in-kernel `hrtimer`
  accumulates wraps into a 64-bit `JOULE_2_NEG_32` count.
- On macOS (`apple-powermetrics`), power is reported as `INTERVAL_AVERAGE`
  frames with no cumulative hardware counter.

Emitting periodic wrap-guard samples onto the client wire during a milestone
capture would shift filtering onto every receiver and risk mis-averaging or
mis-aligning synthetic ticks. Anyone who wants periodic power samples can run
the capture in periodic mode (`interval_ms > 0`).

## Decision

1. **Bump protocol and workspace version to `0.3.0`** (`WIRE_VERSION_MINOR = 3`,
   retaining offline decoding of `0.1` and `0.2` raw traces).
2. **Add milestone-only capture mode (`StartCapture.interval_ms == 0`):**
   - Valid when no selected source has `Temporality::IntervalAverage`.
     Selecting an `INTERVAL_AVERAGE` source with `interval_ms == 0` returns
     `INVALID_REQUEST`, because such backends require continuous native frames.
   - Automatically enables `event_reads = true` in `StartCaptureAck`.
   - Emits an opening `RawSampleBatch` at `StartCapture`, one bracketed
     `RawSampleBatch` per `RecordEvent` (spaced by `ServerLimits.min_interval_ms`),
     and a closing `RawSampleBatch` unconditionally on `StopCapture`.
   - Between milestones the capture producer blocks on `mpsc::Receiver::recv()`
     with **zero** periodic wake-ups.
3. **Add optional wrap-tracking sibling fields on `RawSample`:**
   - `wrap_count: Option<u64>` (omitted on the wire when `None`)
   - `wrap_discontinuous: bool` (omitted on the wire when `false`)
   - Raw `value` (`energy_uj`) remains 100% untouched. When both fields are
     absent, the JSON wire shape of `RawSample` is byte-identical to v0.2.
   - Offline cumulative delta when `wrap_count` is present and
     `!wrap_discontinuous`:
     $$\Delta E = (\text{wrap\_end} - \text{wrap\_start}) \cdot E_{\max} + (e_{\text{end}} - e_{\text{start}})$$
     Consumers must reject or flag windows where `wrap_discontinuous` is `true`
     or `wrap_end < wrap_start`.
4. **Run one shared daemon-wide internal wrap-guard inside `RaplBackend`:**
   - For each zone with `max_energy_range_uj` ($E_{\max}$), read available
     powercap limits (`constraint_*_power_limit_uw`, `constraint_*_max_power_uw`)
     and set a conservative power ceiling $P_{\max} = \max(\text{constraints}, 500\text{ W})$.
   - Compute the safe guard interval with safety factor $k = 3$:
     $$T_{\text{guard}} = \text{clamp}\!\left(\frac{E_{\max}}{3 \cdot P_{\max}},\, 5\text{ s},\, 3600\text{ s}\right)$$
     and expose `wattch.wrap_guard_interval_ms` in the zone's `SourceDescriptor.labels`.
   - One background guard thread per daemon polls zones at $T_{\text{guard}}$
     without emitting wire samples. Both guard reads and client reads update
     the same per-zone tracker under a mutex using strict **`raw_new < raw_prev`**
     (never `<=`, because idle subdomains and sub-1 ms reads legitimately return
     equal values).
   - Read errors are skipped without mutating `raw_prev` or `wrap_count`.
   - If elapsed monotonic time exceeds $E_{\max} / P_{\max}$ or wall-clock vs.
     monotonic drift jumps by more than 10 s (e.g., host suspend/resume where
     RAPL resets to 0), the tracker sets `wrap_discontinuous = true` rather
     than fabricating a wrap increment.

## Consequences

- Milestone-only captures on `linux-rapl` and `linux-perf-rapl` emit strictly
  `START`, milestone, and `STOP` batches with zero periodic wire noise and
  near-zero observer bias (zero daemon capture wake-ups; one shared ~0.006 Hz
  wrap guard on `linux-rapl`, zero on `linux-perf-rapl`).
- Multi-hour captures on `linux-rapl` remain wrap-exact without changing raw
  `energy_uj` values or asking clients to filter synthetic guard ticks.
- `INTERVAL_AVERAGE` backends (`apple-powermetrics`) remain honest and explicit
  about requiring periodic native-frame collection.
