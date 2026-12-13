---
name: wattch-impact
description: Measure counterfactual whole-package energy impact of commands and compare A/B optimizations via the lightweight wattch-impact CLI (zero MCP overhead).
---

# Wattch Energy Impact CLI (`wattch-impact`)

Use `wattch-impact` v0.4.2 (backed by `wattch-powerd` protocol v0.4.0) whenever the user asks to measure, budget-check, or A/B compare the real hardware energy impact of a command, script, or optimization. Prefer this CLI over running a persistent MCP server so there is zero idle observer tax and zero prompt-schema overhead.

## Commands

1. **Check daemon and host calibration model:**
   ```bash
   wattch-impact status --format text
   ```
   (Pass `--socket /path/to/wattch.sock` if not using the default runtime socket.)

2. **Calibrate host counterfactual model (once per machine/boot, cached at `~/.cache/wattch/host_model.json`):**
   ```bash
   wattch-impact calibrate --quick --format text   # ~26 s interactive/laptop sweep
   wattch-impact calibrate --format text           # ~50 s full wakeup x duty sweep
   ```

3. **Measure one command's counterfactual energy impact:**
   ```bash
   wattch-impact run --format text -- <command...>
   wattch-impact run --format json --budget-j 10.0 -- <command...>
   ```
   - Exits `0` on pass, `1` if `--budget-j` is exceeded, `2` if `validity == "INVALID"` or the target command exits non-zero.

4. **Balanced ABBA A/B comparison of two implementations:**
   ```bash
   wattch-impact compare --format text --repeats 2 \
     --cmd-a "python3 baseline.py" \
     --cmd-b "python3 optimized.py"
   ```
   Runs `A, B, B, A` × repeats to cancel linear thermal and background drift.

## Reporting Rules

- Always report **both** Approach A (`level`) and Approach B (`drift_adjusted`) in Watts and Joules alongside `± uncertainty` and the `validity` status (`VALID`, `DEGRADED`, or `INVALID`) plus any `reasons`.
- Never claim a number is a process's "private" or "exclusive" energy; preserve the ADR 0004 claim wording (*whole-package energy impact relative to the estimated rest-of-system counterfactual baseline*).
- If `validity == "INVALID"` (e.g. `wrap_discontinuous`), treat the run as unusable and re-run.
- If `validity == "DEGRADED"` (e.g. `anchor_gap_exceeded`, `out_of_calibrated_range`, `high_switch_rate`, `calibration_high_variance`), surface the reasons transparently and recommend re-running under a quieter background (`cpu_frac <= 0.05`) or using balanced `compare --repeats`.
- Scope limits (validated on Rocket Lake Linux 7.0): active capture overhead is `+0.262 J` one-shot setup + `+0.0281 W` sustained (`<= +0.030 W`); counterfactual estimates are calibrated for stationary idle-to-moderate backgrounds (`cpu_frac <= 0.05`) and abstain (`DEGRADED` anchored, `INVALID` unanchored) on heavy multi-core Turbo Boost cliffs.
