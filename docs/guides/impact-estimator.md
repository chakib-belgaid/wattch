---
title: Impact estimator
sidebar_label: Impact estimator
description: Estimate the counterfactual whole-package energy impact of one command, or compare two commands, with the unprivileged wattch-impact CLI.
---

`wattch-impact` answers one question: **what did launching this command cost on this machine, in this context?** The answer is an *energy impact*: the package energy measured while the command ran, minus an estimate of what the rest of the system would have used without it. It is not the command's private energy, and every result says so in its `claim_wording` field.

The estimator lives in [`clients/python/pywattch/impact/`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/impact/) (pure Python, standard library only). It reports `estimator_version` `0.4.2-alpha`. The decision behind it is [ADR 0004](../decisions/0004-cgroup-telemetry-and-impact-estimator.md).

:::note Not yet an energy record
`wattch-impact` returns its own `ImpactRecord` JSON. It does not emit the shared energy record that the converters take. That is step 2 of [ADR 0006](../decisions/0006-energy-record-and-optional-stages.md) and is not built.
:::

:::warning Alpha, not a validated method
The repository contains no validation results for this estimator. The figures quoted in ADR 0004 come from bare-metal lab runs on one machine. The validation that the design spec plans has not been run here. Treat results as estimates with stated assumptions, and always read `validity` and `reasons`.
:::

## Where the interpretation happens

AGENTS.md has a hard rule: **the daemon stays dumb**. `wattch-powerd` only reads raw cumulative counters, timestamps them and attaches a raw read to each client event. Deltas, rates, baselines, the background model and the validity verdict are all computed in the unprivileged client.

```mermaid
flowchart LR
  subgraph privileged
    P["wattch-powerd<br/>raw counters + event reads"]
  end
  subgraph unprivileged
    R["ImpactRunner<br/>spawns target, stamps events"]
    E["ImpactEstimator + LocalKnnBackgroundModel<br/>baselines, uncertainty, verdict"]
    C["wattch-impact CLI<br/>JSON / text"]
  end
  P -- Unix socket --> R --> E --> C
  C --> V[VS Code extension]
  C --> A[coding agents]
```

The raw sources it uses come from `wattch-powerd` (see [Running wattch-powerd](../powerd.md)): the package energy counter, system CPU time (`scheduler/schedstat/cpu_time_ns`, falling back to `system/cpu/usage_ns`), context switches, and per-capture cgroup counters that appear when a capture names a `cgroup_path`: `cgroup/cpu/usage_ns`, `cgroup/scheduler/voluntary_switches`, `system/scheduler/voluntary_switches` and the `cgroup/scheduler/high_switch_rate` guard flag. The daemon's `--cgroup-switches auto|perf|proc|off` option controls how the switch counters are read.

## Install and first run

The CLI is the `wattch-impact` entry point of `pywattch` (`pywattch.impact.cli:main`). `python -m pywattch.impact.cli` runs the same CLI. The `[dev,profiler]` extras are only needed for the test suite and the profiler. The estimator itself has no third-party dependencies.

```bash
cd clients/python
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,profiler]'
. .venv/bin/activate

wattch-impact status --format text                 # daemon + cached model
wattch-impact calibrate --quick --format text      # once per host
wattch-impact run --format text -- python3 bench.py
wattch-impact compare --format text --repeats 2 \
  --cmd-a "python3 baseline.py" --cmd-b "python3 optimized.py"
```

`--socket PATH` is a global option and goes before the subcommand (`wattch-impact --socket /path/to.sock status`). Without it the client auto-detects the daemon socket.

Text output of `run` against the synthetic backend, with no calibrated model (the numbers are not physical):

```text
wattch-impact [DEGRADED (model_uncalibrated)]  run=impact-a941dfeafc59  boundary=cpu/package/0/energy
  measured : 0.14 W  (0.14 J over 1.00 s, exit=0)
  level (A): +0.04 W  (+0.04 J)  ± 0.07 W  [base 0.10 W]
  drift (B): +0.04 W  (+0.04 J)  ± 0.07 W  [base 0.10 W]
  counters : horizon(2.0s)=-0.00 J
  claim    : Measured whole-package energy impact (measured boundary minus estimated rest-of-system counterfactual baseline); not the target's private energy.
```

:::note Synthetic and deterministic daemons
`wattch-impact` connects to `wattch-powerd --backend synthetic` and to `wattch-testd`. Use them to check the wiring. Their values do not respond to the command you launch, so the impact numbers they produce mean nothing.
:::

## How one run works

`ImpactRunner.run_command` opens a milestone-only capture (`interval_ms=0`, `event_reads=True`) that subscribes only to the sources it needs. It then stamps four events. The daemon attaches a raw counter read to each one:

```mermaid
sequenceDiagram
  participant R as ImpactRunner
  participant D as wattch-powerd
  participant T as target command
  R->>D: StartCapture (interval_ms=0, event_reads=true, cgroup_path)
  R->>D: RecordEvent PRE_WINDOW_START
  Note over R,D: pre window (--pre-s): rest-of-system baseline
  R->>T: spawn inside the transient cgroup
  R->>D: RecordEvent TARGET_SPAWN
  R->>D: RecordEvent GUARD_CHECK (0.25 s, doubling to 2 s)
  T-->>R: exit
  R->>D: RecordEvent TARGET_EXIT
  Note over R,D: post window (--post-s): recovery baseline
  R->>D: RecordEvent RECOVERY_END
  R->>D: StopCapture
  Note over R: windows, deltas, baselines and verdict are computed here, never in the daemon
```

Each `RecordEvent` comes back with a raw counter read attached, so every
window boundary is one daemon read:

```text
PRE_WINDOW_START --pre-s--> TARGET_SPAWN --target runs--> TARGET_EXIT --post-s--> RECOVERY_END
```

- **Cgroup isolation.** Unless `--cgroup-path` is given, the runner tries to create a transient cgroup v2 leaf named `wattch-impact-<run>-<pid>-<hex>`. It tries three places in order: as a sibling of its own cgroup, inside its own cgroup, then directly under `/sys/fs/cgroup`. It passes the leaf to the daemon and puts the target into it before `exec`. The leaf is removed afterwards. If no leaf can be created, or the daemon refuses cgroup capture, the run continues with system-wide counters only.
- **Guard checks.** While the target runs inside a cgroup, the runner stamps `GUARD_CHECK` events. The first comes after `--guard-check-s` (default 0.25 s), then the interval doubles up to 2 s. Checks stop once the daemon raises `high_switch_rate`.
- **Short commands.** If the daemon throttles a boundary read, the runner retries with a fresh event id, so start and end never share one read.
- **Features.** For each window the runner computes package power from the wrap-safe energy delta. It also computes the *rest-of-system* features: wake rate (system voluntary switches minus the target cgroup's, per second; total context switches from `scheduler/context_switches` when the per-capture counter is absent) and CPU fraction (system CPU time minus cgroup CPU time, divided by duration × CPUs).
- **Contaminated recovery.** The post window is dropped when processes are still alive in the cgroup after exit, or when the cgroup's counters still move during that window.

On macOS (`apple-powermetrics`, interval-average power) a separate path polls every 100–250 ms and computes overlap-weighted average power. It takes CPU fractions from Mach CPU ticks and child `rusage` instead of a cgroup, and it has no wake-rate feature. It also records GPU and ANE power. The design spec lists macOS as a non-goal, so treat this path as outside the design's scope.

## Two estimates in every record

| Estimate | Baseline | Assumption |
| --- | --- | --- |
| `level` (Approach A) | mean package power of the pre and post windows (or the one that exists) | the rest of the system did not change by itself during the run |
| `drift_adjusted` (Approach B) | `max(0, model(rest features during run) + anchor)`, where `anchor` is the mean of `pre.pkg_w − model(pre.rest)` and `post.pkg_w − model(post.rest)` | the command did not change the rest of the system's demand |

Impact is `measured_pkg_w − baseline_w`, and `impact_j = impact_w × duration_s`. Uncertainties, in watts:

- `level`: `hypot(0.07, raw_anchor_gap_w / 2)`. The 0.07 W is the estimator's default repeat-noise floor.
- `drift_adjusted`: `hypot(0.07, model_anchor_gap_w / 2, m)`. When an anchor exists, `m` is the model's local uncertainty, capped at the distance between the A and B baselines plus 0.07 W.

`drift_adjusted` never extrapolates silently. If the model is missing, lacks a required feature, is out of its calibrated range (during the run or at an anchor), has a high-variance neighbourhood, or the target was not isolated, it falls back to the `level` baseline with a widened uncertainty. With `--pre-s 0 --post-s 0` there is no level baseline to fall back on. The estimate is then model-only and flagged (`unanchored_model_only` or a range reason). It abstains with `null` values instead when the target was not isolated or the neighbourhood is too noisy.

The two estimates can disagree by more than 0.75 W. The record is then flagged `level_drift_divergence`, unless the gap is well explained: a two-sided anchor within tolerance, in range, and a gap of at least twice the model's local uncertainty.

## Background model and calibration

`LocalKnnBackgroundModel` predicts rest-of-system package power from `log1p(wake_s)` and `cpu_frac`. For each query it fits a locally weighted ridge regression over the k = 12 nearest calibration points, with 3 Huber reweighting passes. It reports:

- leave-one-out errors (`loo_mae_w`, `loo_med_ae_w`, `loo_rmse_w`);
- an out-of-distribution threshold (`ood_threshold`: 2.5 × the 90th-percentile nearest-neighbour distance in standardized feature units, at least 1.25);
- a local spread. Above 5 W the estimator abstains with `calibration_high_variance`.

`wattch-impact calibrate` builds the calibration bank by running only background load. It spawns Python worker processes at set wake-up rates and duty cycles and measures each point. Slices with a counter wrap discontinuity or a tripped switch guard are skipped.

| Schedule | Points | Duration at default settings |
| --- | --- | --- |
| `--quick` | 12 (idle, wake-ups, 1 to 8 busy workers depending on CPU count) | about 26 s |
| default | 22 (idle, wake-up ramp to 3000/s, single- and multi-core duty ramp) | about 50 s |

The model is saved as JSON to `$XDG_CACHE_HOME/wattch/host_model.json` (default `~/.cache/wattch/host_model.json`). The file holds the parameters, the calibration points and a 16-hex `model_digest` (truncated SHA-256 over the algorithm name, the parameters and the points). It is refit from its points on load. A model describes one host; the design does not support moving it to another host.

## Validity verdict

| Verdict | When |
| --- | --- |
| `INVALID` | `invalid_measurement_window` (non-positive duration or non-finite power), `wrap_discontinuous`, `power_coverage_gap` (interval power samples, as on macOS, cover less than 90 % of a measured window), or `no_baseline_available` (no pre/post window and no usable model) |
| `DEGRADED` | any other reason: `model_uncalibrated`, `missing_model_features`, `target_not_isolated`, `unanchored_model_only`, `anchor_gap_exceeded`, `out_of_calibrated_range`, `anchor_out_of_calibrated_range`, `calibration_high_variance`, `level_drift_divergence`, `high_switch_rate` |
| `VALID` | no reason was raised |

`target_not_isolated` means the target's own CPU time and wake-ups could not both be subtracted from the system totals. This happens when the target did not run in a cgroup, when the daemon reads switches in `proc` mode, or when the perf switch guard tripped. A `VALID` drift-adjusted record therefore needs all of these: a calibrated model, a writable cgroup v2 leaf, and per-cgroup switch counters in `perf` mode (`CAP_PERFMON` and tracefs on the daemon side). `anchor_gap_exceeded` compares the pre/post model anchors against `--anchor-gap-tol`. By default that tolerance is `max(0.5 W, model loo_med_ae_w)`.

## A/B comparison (`compare`)

`compare` runs the two commands in a balanced ABBA order (`A, B, B, A` per block, `--repeats` blocks). Each run is a full `run` with its own pre and post windows, and run ids are `cmp-01-a`, `cmp-02-b`, and so on. The ordering is there to cancel *linear* thermal and background drift between the two arms. These are the only statistics it computes:

- A run is *usable* when it exited 0, is not `INVALID`, and has a `drift_adjusted.impact_j`. Only complete blocks with four usable runs enter the comparison.
- Per arm: `impact_j`/`impact_w` are **medians** of `drift_adjusted` over those runs (`level_impact_*` are the same for `level`), plus counts of valid, degraded, invalid and failed runs.
- `delta` = median B − median A, with `pct_change_j` relative to `|A|`. `b_lower_pairs`/`total_pairs` counts the pairs (A1, B1) and (A2, B2) in which B's impact was lower.
- `comparison_valid` is false when any run exited non-zero or no complete block was usable.

There are no confidence intervals, no significance tests and no bootstrap. A `VALID` comparison can be built from `DEGRADED` runs, so check `valid_count`. Use more `--repeats` when the pair counts are split.

## CLI reference

All subcommands take `--format json|text` (default `json`). They print to stdout. `calibrate` prints its per-point progress to stderr.

| Subcommand and flags | Default | Meaning |
| --- | --- | --- |
| `status --model PATH` | cached model path | model file to inspect |
| `calibrate --model PATH` | cached model path | where to write the model |
| `calibrate --quick` | off | 12-point schedule |
| `calibrate --point-duration-s S` / `--settle-s S` | 2.0 / 0.25 | measurement and settle time per point |
| `calibrate --cgroup-path PATH` | transient leaf | existing empty cgroup v2 path |
| `calibrate --quiet` | off | no per-point progress lines |
| `run --model PATH` / `--no-model` | cached model if present | model to use, or level only |
| `run --pre-s S` / `--post-s S` | 3.0 / 3.0 | baseline and recovery windows |
| `run --cgroup-path PATH` | transient leaf | existing cgroup v2 leaf for the target |
| `run --run-id ID` | `impact-<hex>` | explicit run id |
| `run --guard-check-s S` | 0.25 | first guard check; `0` disables |
| `run --anchor-gap-tol W` | auto | pre/post anchor gap tolerance |
| `run --budget-j J` | none | energy budget (see exit codes) |
| `run --output PATH` | none | also write the JSON record to a file |
| `run --quiet-target` | off | send target stdout/stderr to `/dev/null` |
| `run -- COMMAND...` | required | target command and its arguments |
| `compare --cmd-a CMD --cmd-b CMD` | required | baseline and candidate commands |
| `compare --shell` | off | run via `/bin/sh -c` instead of `shlex` splitting |
| `compare --repeats N` | 1 | ABBA blocks (4 runs each) |
| `compare` also takes | | `--pre-s`, `--post-s`, `--model`, `--no-model`, `--cgroup-path`, `--guard-check-s`, `--anchor-gap-tol`, `--output`, `--quiet-target` |

Exit codes:

| Command | 0 | 1 | 2 |
| --- | --- | --- | --- |
| `status` | daemon reachable | daemon unreachable | |
| `run` | record is not `INVALID` | `--budget-j` set and the estimate is over budget | `INVALID`, or `--budget-j` set and the target exited non-zero |
| `compare` | `comparison_valid` | | comparison invalid |

Argument errors exit 2 for every subcommand. `calibrate` exits 0 when it has written the model. Uncaught errors end with a Python traceback and exit 1. An unreachable daemon during `calibrate`, `run` or `compare` is one example, so for `run` an exit status of 1 alone does not mean "over budget". The budget check uses `drift_adjusted.impact_j`, or `level.impact_j` when that is null. A `DEGRADED` record can pass a budget. Without `--budget-j`, a target that fails still exits 0 unless the record is `INVALID`, so read `exit_code` in the output.

## Output schema

Every JSON document has `schema_version: 1`. Fields of `run` (the `ImpactRecord` from [`schema.py`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/impact/schema.py), plus CLI fields):

| Field | Meaning |
| --- | --- |
| `run_id`, `boundary`, `claim_wording` | run id; measured source path (first `CPU_PACKAGE_ENERGY` source, normally `cpu/package/0/energy`); the permitted claim |
| `duration_s`, `measured_pkg_w`, `measured_pkg_j` | target window and measured package power and energy |
| `level`, `drift_adjusted` | each `{baseline_w, impact_w, impact_j, uncertainty_w}`; values may be `null` |
| `validity`, `reasons` | `VALID` / `DEGRADED` / `INVALID` and reason flags |
| `anchor_w`, `raw_anchor_gap_w`, `model_anchor_gap_w` | model anchor and the pre/post gaps (raw power, and after the model) |
| `ood_distance`, `ood_threshold`, `in_calibrated_range` | model range check for the run window |
| `estimator_version`, `model_digest` | estimator version; model digest or `uncalibrated` |
| `observer_cost_w` | reserved; the CLI leaves it `null` |
| `target_counters` | `sys_/tgt_/rest_wake_s`, `sys_/tgt_/rest_cpu_frac`, `horizon_duration_s` and `horizon_impact_j` (both windows present), `gpu_w`/`ane_w` (macOS) |
| `exit_code`, `command`, `cgroup_path`, `model_path` | added by the CLI |
| `budget_joules`, `budget_passed`, `budget_reason` | with `--budget-j`; `budget_reason` is `workload_failed_exit` or `invalid_measurement` |

`horizon_impact_j` is the energy from `TARGET_SPAWN` to `RECOVERY_END` minus the pre-window power over the same span. It can be negative.

`compare` returns `design: "ABBA"`, `abba_blocks`, `cmd_a`, `cmd_b`, `model_path`, `comparison_valid`, `comparison_reasons` (`workload_failed_exit`, `invalid_measurements_excluded`, `incomplete_abba_blocks_excluded`, `insufficient_balanced_blocks`), `summary.a`/`summary.b`, `delta`, and `runs` (each run's record plus `arm`, `index`, `exit_code`). `status` returns `daemon` (connection, versions, `source_count`, boundary source and unit, `is_interval_power`, `cgroup_v2_available`, `error`) and `model` (`exists`, `path`, `digest`, `points`, LOO errors, `ood_threshold`). `calibrate` returns `model_path`, `model_digest`, `points`, `loo_mae_w`, `loo_med_ae_w`, `ood_threshold` and `use_cpu_frac`.

The library can be used directly. These names are exported from `pywattch.impact`:

```python
from pywattch.impact import ImpactEstimator, ImpactRunner, LocalKnnBackgroundModel

model = LocalKnnBackgroundModel.load("/home/me/.cache/wattch/host_model.json")
runner = ImpactRunner(estimator=ImpactEstimator(model=model))
result = runner.run_command(["python3", "bench.py"], pre_s=3.0, post_s=3.0)
print(result.record.validity, result.record.drift_adjusted.impact_j, result.exit_code)
```

## Limits

- **Boundary.** Only one package energy source is measured. DRAM, other sockets and discrete GPUs are not included.
- **Assumptions.** `drift_adjusted` feeds the rest-of-system CPU fraction *during the run* into the model. The design spec excluded that feature because the target can shift it: lab data (synthetic programs, one machine) showed a median −12.2 % change in the background's CPU time. ADR 0004 includes it. The only check on this assumption is the divergence flag.
- **One target, launched by the tool.** It cannot attach to a running process or measure two targets at once.
- **Calibration is per host.** The skill file recommends recalibrating once per machine or boot. Background points are generated by synthetic Python workers, which may not resemble your real background.
- **Fixed thresholds.** The noise floor (0.07 W), divergence tolerance (0.75 W) and abstention spread (5 W) are constructor defaults. The CLI does not expose them.
- **Privilege.** Isolation needs a cgroup v2 leaf the user can write to. With `--cgroup-switches=proc` the target is never treated as isolated.

## Designed versus implemented

The [design spec of 2026-12-02](https://github.com/chakib-belgaid/wattch/blob/main/docs/superpowers/specs/2026-12-02-impact-estimator-daemon-design.md) says "nothing described here is built". That is no longer accurate:

| Spec part | State on `main` |
| --- | --- |
| Raw counter read at each event | Implemented (`event_reads`) |
| Raw per-cgroup source next to same-kind system counters | Implemented in `wattch-powerd` (`--cgroup-switches`) |
| Pure, clock-free estimator core | Implemented in Python. It uses a calibration bank with a local ridge model instead of the spec's layers with non-negative weights, rolling history and error-triggered refits |
| Launcher that starts the program in a cgroup | Implemented inside `ImpactRunner` |
| Estimator daemon (`wattch-impactd`) serving records on its own socket | **Not built.** `wattch-impact` is a one-shot client of `wattch-powerd` |
| Rust port, 1 s sampling, provisional time series, "layer used", measured observer cost in each record | Not built. Linux runs use milestone-only capture instead of sampling |
| Validation in wattch-lab | Not in this repository. The [null validation harness](#null-validation-harness) is here, its results are not |

### Deterministic causal scenarios

[`examples/scenarios/causal_*.json`](https://github.com/chakib-belgaid/wattch/tree/main/examples/scenarios) are `wattch-testd` scenarios with known truth. They cover the pitfalls an impact estimate has to survive: additive effects (`causal_additive_null`), a ranking that reverses under interference (`causal_interference_reversal`), a low-priority run that saves energy only while it avoids a higher frequency state (`causal_low_priority_dvfs`), thermal carryover from fixed ordering (`causal_carryover_confounding`), and launch timing against background phases (`causal_treatment_timing_confounding`). Rust tests in `crates/wattch-testd/tests/scenario_fixtures.rs` check them against truth files. `pywattch.impact` does not use them yet: its tests use an in-process fake daemon and synthetic calibration curves. See [Deterministic testing](./deterministic-testing.md).

## Null validation harness

`pywattch.impact.validation` scores the estimator on trials whose true answer is known to be zero. It produces no validation result by itself: you run it on a bare-metal host with a real energy source, and it tells you how the estimator behaves there.

| Trial | What runs | Truth |
| --- | --- | --- |
| null | `sleep` as the target, under one background condition | impact = 0 W |
| A/A | `wattch-impact compare` with the same busy loop in both arms | delta = 0 W |

A no-op target has zero impact whatever the background does, so the background conditions test the baseline and the verdict, not the target:

| Condition | Background load | What it exposes |
| --- | --- | --- |
| `idle` | none | noise floor and bias |
| `steady` | workers running before, during and after the run | the same, at a higher operating point |
| `step` | workers start mid-target and stay | a pre/post gap; the record should not be `VALID` with a tight uncertainty |
| `pulse` | workers start and stop inside the target window | a change neither anchor sees; `level` cannot detect it |

`idle` and `steady` are the default. Workers are the calibration workers (`--bg-workers`, `--bg-wake-hz`, `--bg-duty`), so keep them inside the calibrated range. Trials run in a seeded random order (`--seed`) so that time does not track the condition.

```bash
wattch-impact calibrate --format text
python -m pywattch.impact.validation run --out runs/null-baseline
python -m pywattch.impact.validation summary runs/null-baseline/trials.jsonl
python -m pywattch.impact.validation replay runs/null-baseline/trials.jsonl
```

With the defaults (30 null trials per condition, 5 A/A trials per condition of 2 ABBA blocks each) a campaign takes about 25 minutes. Choose a fresh `--out` directory for each campaign. If either of the following files already exists, `run` stops before capture and preserves both files.

- `trials.jsonl` contains a campaign header and a line per trial with the record, the timing of each background worker and, for null trials, the raw `RunObservation`.
- `summary.json` contains the scores below, also printed as text.

In log schema 2, null-trial worker times are relative to the acknowledgement of `TARGET_SPAWN`. The harness records the end just before requesting `TARGET_EXIT`. Each pulse must start and finish inside this interval. A step must start inside it and stay active through recovery. Steady workers run from before capture until teardown, including the entire A/A comparison for custom commands.

If any worker misses its window or exits early, the harness keeps the trial and counts it in `n_background_invalid`. It excludes the trial from scores, including on replay. The same applies to non-idle trials from schema 1 logs, which lack worker timing evidence.

For each condition and each estimate (`level`, `drift_adjusted`):

| Score | Meaning |
| --- | --- |
| `median_error_w` | bias: median of impact minus truth |
| `p95_abs_error_w` | size of the worst ordinary error |
| `coverage_1u`, `coverage_2u` | share of trials whose error is within one and two `uncertainty_w` |
| `valid_miss_2u` | `VALID` records whose error exceeds two `uncertainty_w`: confident and wrong |
| `validity`, `reasons` | verdict counts and reason counts, per condition |

`INVALID` records and failed targets are counted but not scored. The estimator does not say what probability `uncertainty_w` stands for, so the harness reports coverage and sets no pass threshold.

A/A run counts include both arms of every comparison, even if an entire block was excluded. Only valid comparisons contribute to the median and largest absolute delta. A trial counts toward `unanimous_pair_trials` only if every usable pair strictly favors the same arm in joules. A tie breaks unanimity.

`replay` re-estimates every logged null trial from its raw observation with the estimator and model you have now. This is how two estimators are compared on the same measurements: freeze one `trials.jsonl`, then replay it after each change. A/A trials are not replayed, because `compare` logs its report and not the observations behind it.

What the harness does not cover: a target with non-zero impact has no known truth here, so DVFS effects, displaced background work and the `causal_*.json` scenarios are out of its scope.

## Agent skill

[`docs/agent-skill/SKILL.md`](https://github.com/chakib-belgaid/wattch/blob/main/docs/agent-skill/SKILL.md) is a skill file for coding agents. It is not rendered on this site. Its YAML front matter (`name: wattch-impact`, `description`) tells an agent when to load it. The body lists the four commands above and these reporting rules:

- report both `level` and `drift_adjusted` in W and J, with uncertainty, `validity` and `reasons`;
- never call the number a process's private or exclusive energy;
- treat `INVALID` runs as unusable and re-run them;
- for `DEGRADED`, show the reasons and suggest a re-run or more `--repeats`.

To use it, copy the file into your agent's skill directory (for example `.claude/skills/wattch-impact/SKILL.md` for Claude Code). The agent then runs `wattch-impact` in its shell, so the CLI must be on `PATH` and a daemon must be reachable. No persistent server is involved. The [MCP adapter](../mcp.md) does not expose the impact estimator. One correction to the skill file: besides `INVALID` records, `run --budget-j` also exits `2` when the target command fails.

## Related

- [VS Code extension](./vscode-extension.md): Measure, Compare, Calibrate and Status commands on top of this CLI.
- [Python client](./python-client.md) and [Energy tests](../energy-tests.md): direct energy measurement without a counterfactual.
- [ADR 0004](../decisions/0004-cgroup-telemetry-and-impact-estimator.md): rationale and the raw telemetry added to `wattch-powerd`.
