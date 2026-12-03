# 0002 — Perf RAPL acquisition and a fixed-point joule unit

## Status

Accepted for explicit backend selection. Physical-host comparison is pending;
powercap remains first in Linux auto selection.

## Context

The Linux `power` PMU exposes cumulative kernel-accumulated RAPL counts through
`perf_event_open`. Its exact scale is 2^-32 J. Powercap instead exposes integer
microjoules and may cover domains/models unavailable through perf, including
MMIO-only RAPL. Acquisition must preserve each kernel value and the daemon/client
privilege boundary. Neither path returns the original unscaled MSR count.

## Decision

- Discover type, cpumask, energy encodings and exact scale/unit from kernel sysfs.
  Use direct perf events through pinned `perf-event2` 0.7.4; no libpfm4. Its
  encoder would repeat those sysfs reads and its model tables can lag the kernel.
  Project code contains no unsafe blocks; syscall handling stays in the binding.
- Add `Unit::JouleTwoPowMinus32`, wire name `JOULE_2_NEG_32`, protobuf enum value
  11. Store the kernel u64 unchanged as `RawValue::I64` while representable;
  skip larger values with a warning. Joule conversion belongs offline.
- Open every counter once at daemon startup. Share the fd set across connection
  clones and preserve the accumulator epoch across captures. Reject the whole
  backend if any open fails. Timestamp individual reads at completion.
- Declare cumulative hardware evidence without `max_value`. Refuse hosts whose
  CPU flags report a hypervisor; emulated RAPL must not be called raw hardware.
- Infer hardware ESU from the matching package/domain's world-readable
  powercap `max_energy_range_uj`. Accept only ranges consistent with an exponent
  in 0..32 within 0.1 percent, and record the inferred exponent/provenance.
  **Leave `resolution` unknown:** providers use different integer multipliers
  (for example 65,535 versus 65,536 at ESU 16), and sysfs does not distinguish
  the provider. The range alone cannot prove the stored-count quantum. This
  corrects the implementation plan's stronger resolution assumption.
  Scope package, child-domain and PSYS metadata to the owning package.
- Deduplicate repeated package CPUs only when `die_id` metadata proves they
  belong to the same die. Reject multiple or ambiguous die scopes and retain
  powercap fallback, rather than dropping part of a die-scoped Intel counter
  topology. Per-die source identities are future work.
- Keep powercap for model/domain coverage and comparison. Linux auto remains
  powercap → perf → synthetic until the physical validation gate succeeds.
  Auto reads every powercap counter before selecting it; accessible metadata
  does not imply accessible `energy_uj` files.

## Consequences

Clients remain unprivileged; perf permission belongs only to the daemon
(`CAP_PERFMON` or a permissive perf policy). No client protocol message changes.
Old clients that reject unknown units need updating. The three Python offline
energy conversion paths recognize the new unit. Binary64 conversion can lose
integer precision above 2^53, while the integer raw trace stays exact.

A perf count starts at zero when its event opens, rather than at hardware boot.
Daemon restart changes that epoch. Read errors/hot-unplug create visible gaps.
Known powercap-PMU wrap defects on kernels 6.10–7.2 can produce backwards counts;
raw acquisition preserves them and offline processing rejects the window rather
than applying a nonexistent wrap range. Kernel release and original cpumask are
recorded when available. Hardware granularity is distinct from the 2^-32 J unit.

## Follow-up

- **Physical dual-capture result: pending.** The implementation host is macOS;
  deterministic fixtures and Linux cross-compilation do not prove hardware
  accuracy. Follow the [live checklist](../powerd.md#live-verification-checklist-perf-vs-powercap).
  Record kernel/CPU, ESU, per-package 60 s deltas and endpoint alignment with
  uncertainty. Only aligned windows may be judged against the proposed two
  hardware counts plus 1 µJ bound. Keep powercap first until acceptance.
- Rust 1.78.0 Linux compilation is verified; Clap 4.5.4 and indexmap 2.11.4 are
  pinned because newer resolutions outgrew the declared workspace MSRV.
- Establish exact provider-specific count resolution and support explicit
  die-level source topology before expanding the current conservative policy.
- Consider `PERF_FORMAT_GROUP` reads and sampler-thread CPU affinity after
  correctness and physical-host evidence, with measured overhead before claims.
