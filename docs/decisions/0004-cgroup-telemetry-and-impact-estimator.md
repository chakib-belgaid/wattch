# 0004 — Per-cgroup telemetry, C-state visibility, and counterfactual impact estimation

## Status

Implemented in Wattch v0.4.2 (protocol wire format v0.4.0).

## Context

Bare-metal evaluations on Linux 7.0 / Intel Rocket Lake (i7-11700F) establish two
failure layers across existing software energy attribution tools:

1. **OS accounting / tick-aliasing layer (Scaphandre, Kepler, PowerJoular):**
   `/proc/stat` busy columns are 1 kHz tick-sampled on `NO_HZ` kernels while
   per-PID `utime+stime` is clock-measured runtime (`sum_exec_runtime`). Bursty
   or 1 kHz-aligned workloads (including real SQLite 3.45 queries) miss ticks,
   producing ~90× phase swings and 2.7× bystander spill in Kepler, 15.9–455 W
   explosions in PowerJoular, and 0.1–0.8% solo under-attribution.
2. **Linear PMU / average-share causality layer (PowerAPI / SmartWatts):**
   Hardware PMU counters eliminate `/proc/stat` aliasing and solo collapse, but
   splitting predicted package power proportionally to linear PMU counts
   (`cycles`, `instructions`, `LLC_misses`) ignores package C-state prevention
   and wakeup-driven power. SmartWatts fails 5/5 synthetic context pairs (up to
   7.9× over-attribution), over-attributes real `zlib_bg|sqlite1k` by 12.7×, and
   inverts the real causal ranking of `sqlite1k + stress_bg` (attributing 7.52 W
   to `stress_bg` and 2.48 W to `sqlite1k` against true causal impacts of 1.52 W
   and 5.95 W). It also exhibits 0/19 cold-start blindness under HWP frequency
   hopping at upstream `learn-min-samples-required=10` and a `+0.357–0.423 W`
   live idle observer tax (`+0.118 W` for `hwpc-sensor` alone).
3. **Instrumentation overhead ceiling:**
   While `wattch-powerd` v0.3.0 milestone-only capture (`interval_ms=0`, ADR
   0003) achieves zero measurable idle tax (`-0.011 W`), attaching `perf`
   `sched:sched_switch` tracepoints at extreme context-switch rates (~1 M/s)
   adds `+2.68–3.48 W` and reduces workload throughput by 13–17% (whereas at
   normal switch rates `<= 10k/s` it stays within `+0.030 W`).
4. **Offline counterfactual ablation:**
   Removing synthetic oracle work-rate features (`units_s`) degrades linear
   Ridge background models from 1.10 W to 3.67–7.40 W MAE; non-linear locally
   weighted kNN over observable `{wake_rate, cpu_frac}` recovers light-mix
   accuracy (0.79 W MAE, 0.40 W medAE) without synthetic features.

To answer *"what did launching this program cost on this machine, in this
context?"* without either failure layer—while keeping `wattch-powerd` strictly
raw and dumb—we need low-overhead per-cgroup & C-state telemetry in
`wattch-powerd` v0.4.0 paired with a separate counterfactual impact estimator
(`wattch-impactd` / `pywattch.impact`).

## Decision

### 1. Protocol v0.4.0 (`WIRE_VERSION_MINOR = 4`)
- Extend `StartCapture` with an optional, backward-compatible field:
  - `cgroup_path: Option<String>` (omitted on the wire when `None`).
  - Validated inside the host cgroup v2 mount (`/sys/fs/cgroup`), rejecting
    `..` traversal, control characters, and non-directory paths.
- Retain full offline decoding of v0.1, v0.2, and v0.3 traces.
- All new sources are cumulative counters compatible with ADR 0003
  milestone-only capture (`interval_ms == 0`), incurring zero daemon wakeups
  between `PRE_WINDOW_START`, `TARGET_SPAWN`, `TARGET_EXIT`, and `RECOVERY_END`.

### 2. Raw Low-Overhead Telemetry in `wattch-powerd` (Daemon Remains Dumb)
`wattch-powerd` never computes ratios, deltas, baselines, or impact. It exposes
raw cumulative counters on its monotonic clock:

- **Exact, tick-aliasing-free CPU runtime (zero per-switch cost, zero IPI):**
  - Target cgroup: `<cgroup_path>/cpu.stat` → `usage_usec` (`sum_exec_runtime`,
    hierarchical, preserves exited children).
  - Same-kind system total: sum of `/proc/schedstat` per-CPU `rq_cpu_time`
    (field 7, nanoseconds). Root `cpu.stat` and `/proc/stat` busy ticks are
    **never** used as the denominator/total for cgroup runtime subtraction.
- **Idle/C-state hardware visibility (zero per-switch cost, zero IPI):**
  - Per-CPU `cpuidle/state*/usage` (cumulative idle entry counts, adjacent to
    existing `state*/time`).
  - Package C-state residency via Linux `cstate_pkg` perf PMU when exposed
    (`/sys/bus/event_source/devices/cstate_pkg`), giving direct hardware
    visibility into the package-sleep transitions SmartWatts misses.
- **Dual-mode per-cgroup voluntary switches (`--cgroup-switches=auto|perf|proc|off`):**
  - `perf`: `perf_event_open` on `sched:sched_switch` (`sample_period=0`,
    filter `prev_state & 255`) per CPU for both `<cgroup_path>` (`PERF_FLAG_PID_CGROUP`)
    and system-wide (`pid=-1`), preserving exited children.
  - `proc`: zero-hook edge-only summation of `voluntary_ctxt_switches` across
    `/proc/<tid>/status` for threads in `<cgroup_path>/cgroup.threads` paired
    with `/proc/stat` `ctxt` (zero runtime overhead at any switch rate; misses
    exited short-lived threads).
  - `auto` (default): uses `perf` when `CAP_PERFMON` + tracefs are available
    and attaches a built-in **high-switch-rate guard** (`> 100_000 switches/s`
    threshold). Exceeding the ceiling disables the `perf` tracepoint for
    subsequent captures or flags `high_switch_rate` so high-IPC/pipe workloads
    never silently suffer Exp 15's `+2.68 W` instrumentation tax; falls back to
    `proc` when `perf` is unavailable.

### 3. Counterfactual Impact Estimator (`pywattch.impact` / `wattch-impactd`)
Implemented first in pure Python (`clients/python/pywattch/impact`, zero
third-party runtime dependencies) for rapid validation against replayed
`wattch-lab` traces and live `wattch-powerd` sockets, before porting the
stabilized core to Rust:

- **Two estimates in every `ImpactRecord` (never a single unannotated number):**
  1. `level` (Approach A): `P_measured - anchor_pre_post`, assuming a stationary
     rest-of-system background (zero treatment-period predictor assumptions).
  2. `drift_adjusted` (Approach B): `P_measured - (model(x_rest) + anchor)`,
     where `anchor` is calibrated against measured RAPL during the pre-launch
     window and self-checked during the post-exit recovery window.
- **Non-linear local counterfactual background model (`LocalKnnBackgroundModel`):**
  - Predicts rest-of-system package power from observable rest-of-system demand
    features (`rest_wake_rate`, `rest_cpu_frac`, transformed via
    `log1p(wake_rate)` + standardized `cpu_frac`), using distance-weighted local
    regression / kNN over a host-specific calibration bank.
  - Strictly excludes target-perturbed live package state (such as live
    package frequency or live PC2 residency during the run) from the
    counterfactual input; calibration-time package state is used only to inspect
    regime structure.
  - Explicitly computes standardized out-of-distribution (OOD) distance and
    falls back to `level` with widened uncertainty rather than extrapolating
    silently.
- **Explicit calibration & validity verdicts:**
  - `wattch-impact calibrate` runs a short (~60 s) wakeup × duty sweep on the
    host and persists a versioned, SHA-256-digested model file (eliminating
    SmartWatts-style per-100-MHz cold-start blindness).
  - Every `ImpactRecord` includes: measured boundary (`package-0`), both
    estimates (`J` and `W`), uncertainty interval, validity verdict (`VALID`,
    `DEGRADED`, `INVALID`) with explicit reason flags (`anchor_gap`,
    `out_of_calibrated_range`, `high_switch_rate`, `wrap_discontinuous`,
    `uncalibrated`), raw target counters, and observer cost metadata.

## Consequences

- `wattch-powerd` stays raw, minimal, and zero-tax in milestone mode (`interval_ms=0`)
  while supplying exact, tick-aliasing-free cgroup runtime, dual-mode switch
  counts, and package C-state residency.
- `pywattch.impact` can be validated immediately offline against all existing
  `wattch-lab` datasets (Exp 11 M1 864 triples, Exp 14 real SQLite/zlib/stress-ng,
  Exp 16 SmartWatts comparison) before live deployment on `wattch-lab` (Exp 17).
- High-switch-rate workloads are protected from `perf sched_switch` perturbation
  by the explicit rate guard and zero-hook fallback.

## Validated Operating Envelope (v0.4.2)

Bare-metal release-gate experiments on Linux 7.0 / Intel Rocket Lake (`i7-11700F`,
8C/16T, HWP `powersave` / `balance_performance`) establish the v0.4.2 operating
bounds:

1. **Observer overhead:** Across `13 / 26 / 52 s` duration scaling, active
   `pidfd_poll` + selective-source `GUARD_CHECK` capture decomposes into a
   `+0.262 J` one-shot `PerfSwitchPair` setup cost (`~300–333` cross-CPU `CAL`
   IPIs from opening/closing 32 per-CPU `perf` descriptors) plus a `+0.0281 W`
   (`SE = 0.0081 W`) sustained floor (`+0.0066 W` guard delta over milestone-only;
   `+0.0266 W` total at `52 s`, `+0.0475 W` at `26 s`, all inside the `<= +0.070 W`
   budget). The `100,000 switches/s` ceiling sits cleanly below the `101,574 ctxt/s`
   empirical perturbation knee and trips `3/3` to `4/4` on pipe/thread storms.
2. **Stationary & drift accuracy:** On stationary `idle_light` and `moderate`
   backgrounds (`cpu_frac <= 0.05`, `15/15` within the `5 W` LOO calibration band),
   matched-run MAE against independently measured `W`-only baselines is
   `0.235–0.315 W` (`0.120–0.128 W` on regime-matched references; `0.715 W`
   unconditional when background HWP/wake regimes jump across runs), while
   transient background drift error drops `4.7–22.9×` vs unadjusted pre/post
   level (`level`).
3. **Abstention boundary:** On heavy single-core and multi-core Turbo Boost
   regimes (`cpu_frac > 0.05`), 2D `(wake_s, cpu_frac)` P-state degeneracy and
   tickless `/proc/schedstat` flush lag yield `0/7` `5 W` LOO band coverage.
   `pywattch.impact` detects the local multimodal residual spread and abstains
   explicitly (`DEGRADED` when anchored by pre/post windows, `INVALID` / `None`
   when unanchored with `calibration_high_variance`).
