# Impact estimator daemon: design

Date: 2026-12-02. Status: **approved to plan (user, 2026-12-02)**: approach B, both estimates in
every record, and the lab reopened for its experiments. The items under "Calls I made" are Claude's
proposals that the user has not objected to. Nothing described here is built.

Claims are tagged **proof** (seen in a file or on hardware), **decided** (user, 2026-12-02),
**proposal** (Claude's call, open to correction) or **unknown**.

## Intent

Give one trustworthy answer to "what did launching this program cost on this machine, in this
context?", live and without a second run of the machine without the program.

The answer is an **energy impact**: measured energy with the program, minus the energy the rest of
the system would have used without it. It is not the program's private energy, and it is always named
after the measured boundary (RAPL package first).

Why now: the lab's offline estimator (one fixed model for every background) beat every CPU-share
formula but missed its accuracy bars (**proof**, wattch-lab `NOTEBOOK.md`, 2026-12-02 conclusion:
1.100 W mean error against a 0.5 W bar, 12.2 % sign errors against 2 %). Its error was small on light
backgrounds (0.702 W) and large on heavy ones (1.896 W). A fixed set of weights does not hold across
workloads.

Who it is for (**decided**), in this order of dependence on the base:

1. a CLI for researchers;
2. a VS Code extension with a dashboard for developers;
3. an MCP tool for agents that optimise code, later with context on *why* a program has its impact
   (the JouleHunter legacy);
4. energy assessments for companies that can be defended, unlike current share-based estimates.

All four read the same result record. That record and the estimator behind it are the base. This
document covers the base only.

## Goals

- One estimator process that consumes `wattch-powerd`, calibrates itself against the meter, and
  reports impact for a program the tool launches.
- Weights that follow the workload: wake-ups matter on a light machine, and the model must not assume
  they matter equally on a busy one.
- Every result carries its uncertainty and a validity verdict it checks itself.
- An observer cost small enough to state and to measure.
- One result record that the four consumers can use unchanged.
- Development and testing on replayed traces, without lab time.

## Non-goals (for the base)

- The four front ends.
- More than one measured cgroup, or two measurements at once (**decided**: one cgroup, `wattch`).
- Attaching to a program that is already running. The tool launches it (**decided**).
- Forced stops of the program. Kept as a later optional mode for long runs.
- A neural network. The interface allows swapping the model later.
- Function-level explanation of the impact. The base only emits what a profiler needs to line up with.
- macOS / `powermetrics`, GPUs, wall power, moving a calibrated model between hosts.

## Anti-goals

- A number without its uncertainty and validity verdict.
- A silent guess outside what the estimator has seen on this host.
- An estimator that changes the baseline it predicts (observer bias, a threat to validity by itself:
  **decided**).
- Interpretation inside `wattch-powerd`. `AGENTS.md` keeps the daemon dumb: it reads, timestamps and
  streams raw values.
- Wording that presents the result as the process's own energy.

## Constraints

- **Which branch this describes (proof, `git`, 2026-12-02).** Every wattch-core fact below was read on
  `feat/linux-perf-rapl-backend` at `0dfbf506`. `main` is at protocol `0.1.0`, has no events, and had
  the impact study reverted (`dcc8830d`, "remove incomplete hypothesis from main"). So events, the
  runner's signals, `docs/energy-impact-study.md` and `pywattch/analysis/model.py` exist on that
  branch line only. Which branch the estimator work is based on is **the user's call, not yet made**.
- `wattch-powerd` streams raw samples at a client-chosen interval (floor 10 ms, a request-limit
  default in `wattch-daemon/src/server.rs`) and stamps client events with a timestamp only
  (**proof**, `docs/protocol-v0.md`).
- Its Linux telemetry is system-wide: CPU time, context switches, interrupts, per-CPU frequency and
  idle residency (**proof**, `docs/energy-impact-study.md`). There is no per-cgroup source.
- The runner already emits `PRE_WINDOW_START`, `TARGET_SPAWN`, `TARGET_EXEC`, `TARGET_EXIT` and
  `RECOVERY_END` (**proof**, same document). These are the estimator's signals.
- **Conflict with the existing rule (proof).** The offline counterfactual model in
  `pywattch/analysis/model.py` is an autoregressive baseline trained on background-only episodes. It
  rejects any input named after wake-ups, context switches, utilisation or interrupts, and
  `docs/energy-impact-study.md` says not to use treatment-period wake-ups or utilisation as
  predictors, because they are downstream effects of the program. Approach B uses rest-of-system
  wake-ups *during the run*. So B is not the online form of that model. See "Two estimates, two
  assumptions" for how this is handled (**decided**).
- **How far a program moves its neighbours' counters (proof,** wattch-lab
  `results/day-prep/estimator-split-20261129.txt`, 864 triples, synthetic fixed-work programs, one
  machine**).** Adding the program changed the background's wake-up rate by a median of 0.4 % (largest
  13.5 %) and its work rate by 0.0 % (largest 0.35 %), but its CPU time by a median of −12.2 % (largest
  36.4 %). The background's CPU time is a downstream effect of the program. Its wake-up and work rates
  were close to untouched.
- The lab's "wake-up" feature is the voluntary context switches of the program's own tasks per second
  (**proof**, `scripts/wattch-estimator.py`). powerd's existing "wakeup" telemetry is the kernel's
  wakeup-source `event_count`, which is a different quantity.
- Sampling has a cost. On the lab machine a 1 kHz program is exactly the load that moves a light
  machine's power, Scaphandre alone costs 0.32 W at idle, and 5 kHz counter reads made an idle core
  step from 800 to 4800 MHz (**proof**, wattch-lab notebook and measurement checklist).
- The lab's experiments ended by user decision on 2026-11-30 and were **reopened on 2026-12-02
  (decided)** for the next generation of experiments, which this estimator starts. No run is planned
  or pre-registered yet.

## Approaches

| | Baseline "without the program" | Trade-off |
|---|---|---|
| A. Level only | Mean power before the launch and after the exit, interpolated | No model, no new source. Wrong as soon as the rest of the system moves during the run |
| **B. Level + drift (chosen)** | Level from the window before the launch, plus weights times the drift of the rest-of-system features | Follows a moving background. Needs a per-cgroup source and history that covers the workload |
| C. Forced stops | Pause the program on a random schedule and observe the rest directly | Robust to any drift. Intrusive, lengthens the run, and measures "paused", not "absent" |
| D. One offline model for all backgrounds | The lab's estimator | Already tested: missed both accuracy bars |

**B was chosen (decided)**. A is B with zero weights, so A is the fallback and the baseline B must
beat. C stays optional for later. D is dropped.

## Design

### Parts, in build order

1. **`wattch-powerd`: a counter read at each event (decided).** When the daemon stamps an event it
   also reads the primary sources and emits those raw readings tied to the event. This removes
   interpolation at the window edges. It stays a raw read, so the daemon stays dumb. Events are
   client-driven, so they need a rate limit like the sampling floor. The RAPL counter itself updates
   about once per millisecond (**unknown**: recalled from the Intel manual, to be verified), so an
   event read can be one update old. The read's own latency is recorded.
2. **`wattch-powerd`: one raw per-cgroup source.** Cumulative CPU time and voluntary context switches
   of the cgroup `wattch`, on the daemon's clock, next to system-wide counters of the *same kind*.
   "Rest of the system" is then total minus `wattch`, and both sides of that subtraction come from
   the same kind of counter. The source must reproduce the lab's wake-up feature, or the evidence
   behind this design does not carry over; that is checked on the lab kernel.
3. **Estimator core.** A pure library: history, layers, fit, level anchor, prediction, self-check,
   uncertainty. It takes samples and events and returns result records. It has no socket and no
   clock of its own, so it runs unchanged on a live stream and on a replayed trace.
4. **Estimator daemon.** An unprivileged `wattch-powerd` client that feeds the core and serves result
   records on its own local socket. Working name `wattch-impactd`.
5. **Launcher.** Starts the program inside the `wattch` cgroup and sends the existing signals.
6. **Validation in wattch-lab**, pre-registered there before any data (see Validation).

### How the baseline is predicted

Per sample: package power `y` from the meter, and rest-of-system features `x`. Only features that
describe the *demand* on the rest of the system are allowed: its wake-up rate first, and arrival
counts such as received packets as candidates. Its CPU time, frequency and idle residency during the
run are excluded, because the program moves them (see Constraints).

- **Calibration (no measurement active).** Everything the meter sees is "rest of the system", so the
  meter is the reference. The estimator keeps a rolling history per layer and fits
  `y = level + w · x` with non-negative weights. It refits a layer when its recent error passes a
  threshold. This is the SmartWatts loop: layers, rolling history, error-triggered refit.
- **Layers follow the rest of the system, not the live machine.** SmartWatts picks its layer from the
  observed package frequency. That is wrong here: the program changes the live state (it may keep the
  package awake), while the baseline must describe the machine without it. The layer is therefore
  chosen from the rest-of-system features. Package state seen during calibration is evidence for
  where the layer boundaries go, not a live input.
- **Level anchor.** In the window before `TARGET_SPAWN` the estimator measures the offset between the
  meter and the model on this background, now. The weights then only have to price the *drift* of
  the background during the run, not its level.
- **During the run.** `baseline = model(rest-of-system features) + anchor`. Impact is meter minus
  baseline, summed between the event reads at launch and exit. Live values are provisional.
- **Self-check after the exit.** Between `TARGET_EXIT` and `RECOVERY_END` the machine is "rest of the
  system" again. The estimator measures the offset a second time. The final result uses both anchors;
  a gap between them above tolerance marks the result unreliable.

### Varied workloads

This is the main risk (**decided** as the main concern). Three protections:

- The level anchor: a wrong weight costs its error times the drift during the run, not times the
  whole background.
- Layers by rest-of-system demand, each with its own non-negative weights, so the price of a wake-up
  can differ between a light and a busy machine. Nothing in the lab data shows yet *what* a busy
  machine's power follows: CPU-time features predicted a heavy background's power worse than wake-up
  features did (4.966 W against 1.896 W), and the rest's CPU time cannot be used during a run anyway.
  The CPU-share formula was the best estimate of the *program's* impact there (1.331 W). The busy
  regime is **unknown**, with a repeat noise of 0.430 W against 0.069 W on light backgrounds.
- No silent extrapolation. If the rest-of-system features leave the range the layer's history
  covers, the result is flagged and falls back to level only, with a wider interval.

A quiet host may never produce varied history on its own. A **calibration sweep** covers that: the
lab's random-mix generator run once per host, across wake-up rates and CPU loads.

### Two estimates, two assumptions (decided)

Every record carries both estimates, each under its own name:

- **Level estimate (A).** Uses nothing observed during the run except the meter. It assumes the rest
  of the system did not change by itself. It respects the existing rule on treatment-period
  predictors.
- **Drift-adjusted estimate (B).** Also uses the rest's demand features during the run. It assumes
  the program did not change that demand. The lab numbers above support this for wake-up and work
  rates on synthetic fixed-work programs, and for nothing else yet.

When the two agree, neither assumption mattered. When they differ, either the background moved or the
program disturbed it, and the record says so. Which one is primary is fixed in the validation
pre-registration, not here.

Consequences for the code: B is a new module beside `DynamicLinearBaseline`, not an extension of it,
and `docs/energy-impact-study.md` gains a section that names the second estimate and its assumption.
Estimator records never receive the offline pipeline's `VALIDATED` status. They carry their own
validity verdict.

### Result record

One schema for all four consumers: impact (J and mean W), measured and baseline energy, uncertainty
interval, validity verdict with reasons (anchor gap, out of range, calibration age, sample gaps),
layer used, the program's own counters and the model terms (the raw material for "why"), measured
boundary and permitted claim wording, estimator version and a digest of the model parameters, and the
estimator's own measured cost. A time series of provisional values and the event marks goes with it,
so a profiler can line functions up with it later.

### Calls I made (proposal, correct any of them)

- The estimator core and daemon start in Python inside `pywattch`, because the model and its
  validation are the risky part and will change most. A Rust port follows once the model passes.
- The estimator samples at 1 s by default, as SmartWatts does. The shortest program it can measure
  is **unknown** and is a validation item.
- The observer budget is "below the light-background repeat noise of the host" (0.069 W on the lab
  machine), measured, and reported in every record.
- The per-cgroup source lives in `wattch-powerd` as raw counters, not in the estimator, so it shares
  the meter's clock and privilege boundary.
- The event read does not busy-wait for the next counter update. It records its latency instead.
- **Event routing.** powerd echoes an event only to the connection that sent it (**proof**,
  `wattch-daemon/src/server.rs`). So the estimator daemon is the only powerd client: the launcher
  asks it to mark each signal, and it records the event on its own capture. The launcher still
  spawns the program, so the program keeps the user's uid, environment and terminal. The extra local
  hop delays a stamp by well under a sample. Fanning events out inside powerd is the alternative if a
  profiler later needs the same marks; it is a protocol change and is not in the base.
- **The cgroup.** The launcher creates the `wattch` cgroup inside the user's own delegated subtree
  (a systemd user scope), with no privileged helper, and passes its path with the start request.
  powerd only reads it. Whether per-cgroup counters are readable that way under the shipped unit's
  hardening is **unknown** and is checked first in part 2. The lab's OS, where runs are root, creates
  it directly.
- **Development data.** The core is built on deterministic `wattch-testd` scenarios with known truth.
  Real traces with the two new sources can only come after parts 1 and 2 run on a Linux RAPL
  machine.

### Left to the builder

- The wire form of the event read and the per-cgroup source, within the protocol's versioning rules.
- Which kernel interface gives exact per-cgroup wake-up or context-switch counts (cgroup-scoped perf
  counters, or summing per-thread counters), checked on the lab kernel.
- The regression routine, history sizes, layer count and thresholds, as named parameters with
  defaults, none tuned on validation data.
- The uncertainty formula, built from the residual scatter before and after, the anchor gap, and the
  distance from calibrated range.
- The daemon's socket and message format, following the existing protocol conventions.

## Validation (plan, needs lab time)

Pre-registered in wattch-lab's `NOTEBOOK.md` before any data, with the bars fixed there. Outline:

- Truth from matched runs: the same replayed background with and without the program.
- Backgrounds that are steady, and backgrounds that move during the run. On steady ones A and B
  should agree. B must beat A on moving ones, or the model is not worth its cost.
- Light and busy backgrounds scored separately, against the lab's noise floor for each.
- The estimator's own cost at idle, and with the per-cgroup source on.
- The self-check: how often it flags a result that was in fact wrong, and how often it flags a good one.

## Decisions settled (user, 2026-12-02)

1. **The rule on treatment-period predictors.** Both estimates are reported side by side, and
   `docs/energy-impact-study.md` is amended to name the second estimate and its assumption. The rule
   stays as it is for the offline model.
2. **Lab time.** wattch-lab is reopened for the next generation of experiments. Parts 1 and 2 get
   their kernel checks and first real traces there, and the validation runs there.

The 864 triples on disk cannot test this design. For a steady background the estimate reduces to
"during minus before", which is how their true impact is defined, so the check would be circular.
