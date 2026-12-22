"""Null-target validation harness for the impact estimator (ADR 0004).

Every trial here has a known true answer:

- a *null* trial launches ``sleep`` under a controlled background load, so the true
  impact is zero whatever the background does;
- an *A/A* trial runs ``wattch-impact compare`` with the same command in both arms, so
  the true delta is zero.

Each null trial logs the raw ``RunObservation`` next to its record. ``replay`` scores a
different estimator or model on those same measurements, without measuring again.

This is interpretation-layer code. It is a client of the daemon and never runs inside it.

    python -m pywattch.impact.validation run --out runs/null-baseline
    python -m pywattch.impact.validation summary runs/null-baseline/trials.jsonl
    python -m pywattch.impact.validation replay runs/null-baseline/trials.jsonl
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import platform
import random
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence, TextIO

from . import cli as impact_cli
from .estimator import ESTIMATOR_VERSION, ImpactEstimator
from .model import LocalKnnBackgroundModel
from .runner import ImpactRunner, _spawn_calibration_workers
from .schema import BackgroundSlice, ImpactRecord, RestFeatures, RunObservation

LOG_SCHEMA_VERSION = 2
CONDITIONS = ("idle", "steady", "step", "pulse")
# A/A trials span several runs, so a background change timed against one run has no meaning.
AA_CONDITIONS = ("idle", "steady")
ESTIMATES = ("level", "drift_adjusted")


@dataclass(frozen=True)
class CampaignConfig:
    seed: int = 0
    conditions: tuple[str, ...] = ("idle", "steady")
    null_repeats: int = 30
    aa_trials: int = 5
    aa_blocks: int = 2
    target_s: float = 5.0
    aa_target_s: float = 2.0
    pre_s: float = 3.0
    post_s: float = 3.0
    settle_s: float = 1.0
    cooldown_s: float = 1.0
    bg_workers: int = 1
    bg_wake_hz: float = 100.0
    bg_duty: float = 0.30
    aa_cmd: str | None = None


@dataclass(frozen=True)
class BackgroundPhase:
    """One block of background workers.

    `start_s` is seconds after the target starts. `None` means the workers are
    already running before capture. A missing duration means until teardown.
    """

    start_s: float | None
    duration_s: float | None

    def matches_window(
        self, start: float | None, stop: float | None, target_end: float | None, running: bool
    ) -> bool:
        """Check worker times relative to the beginning of the target or comparison."""
        if start is None or target_end is None:
            return False
        if self.start_s is None:
            return start <= 0 and running
        if not 0 <= start < target_end:
            return False
        if self.duration_s is None:
            return running
        return stop is not None and start < stop <= target_end


@dataclass(frozen=True)
class Trial:
    kind: str  # "null" or "aa"
    condition: str
    repeat: int


def background_phases(condition: str, *, target_s: float) -> list[BackgroundPhase]:
    """Offsets from the target start, independent of setup time and pre-window length."""
    if condition == "idle":
        return []
    if condition == "steady":
        return [BackgroundPhase(start_s=None, duration_s=None)]
    if condition == "step":
        # Starts mid-target and stays: the post window sees it, the pre window does not.
        return [BackgroundPhase(start_s=0.5 * target_s, duration_s=None)]
    if condition == "pulse":
        # Starts and ends inside the target window: pre and post both miss it.
        return [BackgroundPhase(start_s=0.25 * target_s, duration_s=0.5 * target_s)]
    raise ValueError(f"unknown condition {condition!r} (expected one of {CONDITIONS})")


def plan_trials(cfg: CampaignConfig) -> list[Trial]:
    """All trials of the campaign in a seeded random order, so time does not track condition."""
    trials = [
        Trial("null", condition, repeat)
        for condition in cfg.conditions
        for repeat in range(cfg.null_repeats)
    ]
    trials += [
        Trial("aa", condition, repeat)
        for condition in cfg.conditions
        if condition in AA_CONDITIONS
        for repeat in range(cfg.aa_trials)
    ]
    random.Random(cfg.seed).shuffle(trials)
    return trials


@dataclass
class _Worker:
    phase: BackgroundPhase
    proc: subprocess.Popen[bytes]
    started: float | None = None

    def release(self, deadline: float) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write(f"{deadline!r}\n".encode())
            self.proc.stdin.flush()
        except BrokenPipeError:
            pass  # The missing start is recorded at teardown.


class _Background:
    """Prewarm workers, release them at measured milestones and verify their activity."""

    def __init__(self, phases: Sequence[BackgroundPhase], cfg: CampaignConfig):
        self._phases = phases
        self._cfg = cfg
        self._workers: list[_Worker] = []
        self._t0: float | None = None
        self._target_end: float | None = None
        self.log: list[dict[str, Any]] = []

    def __enter__(self) -> _Background:
        try:
            for phase in self._phases:
                procs = _spawn_calibration_workers(
                    self._cfg.bg_workers, self._cfg.bg_wake_hz, self._cfg.bg_duty,
                    math.inf if phase.duration_s is None else phase.duration_s,
                    controlled=True,
                )
                self._workers.extend(_Worker(phase, proc) for proc in procs)
            for worker in self._workers:
                stream = worker.proc.stdout
                assert stream is not None
                if stream.readline() != b"ready\n":
                    continue
                if worker.phase.start_s is None:
                    worker.release(0.0)
                    started = stream.readline()
                    if started:
                        worker.started = float(started)
        except BaseException:
            self.__exit__()
            raise
        return self

    def boundary(self, kind: str) -> None:
        if kind == "TARGET_EXIT":
            self._target_end = time.monotonic()
            return
        self._t0 = time.monotonic()
        for worker in self._workers:
            if worker.phase.start_s is not None:
                worker.release(self._t0 + worker.phase.start_s)

    def __exit__(self, *_: object) -> None:
        # Keep steady and step loads alive through the post window, regardless
        # of command length. Check for early exits before stopping any worker.
        alive = [worker.proc.poll() is None for worker in self._workers]
        for worker in self._workers:
            worker.proc.terminate()

        def offset(stamp: float | None) -> float | None:
            return None if stamp is None or self._t0 is None else stamp - self._t0

        end = offset(self._target_end)
        for worker, running in zip(self._workers, alive):
            try:
                output, _ = worker.proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                worker.proc.kill()
                output, _ = worker.proc.communicate()
            phase = worker.phase
            stamps = output.splitlines()
            if phase.start_s is not None and stamps:
                worker.started = float(stamps.pop(0))
            start = offset(worker.started)
            stop = offset(float(stamps[0])) if stamps else None
            self.log.append({
                "start_s": phase.start_s,
                "duration_s": phase.duration_s,
                "started_at_s": start,
                "stopped_at_s": stop,
                "target_end_s": end,
                "running_at_teardown": running,
                "valid": phase.matches_window(start, stop, end, running),
            })


def _background_ok(trial: dict[str, Any]) -> bool:
    if trial["condition"] == "idle":
        return True
    workers = trial.get("background")
    return bool(workers) and all(w.get("valid", False) for w in workers)


class _ObservationRecorder:
    """Keeps the raw observation the runner hands to the estimator."""

    def __init__(self, inner: ImpactEstimator) -> None:
        self.inner = inner
        self.last: RunObservation | None = None

    def estimate(self, obs: RunObservation) -> ImpactRecord:
        self.last = obs
        return self.inner.estimate(obs)


def observation_from_dict(data: dict[str, Any]) -> RunObservation:
    def rest(d: dict[str, Any]) -> RestFeatures:
        return RestFeatures(
            wake_s=d["wake_s"], cpu_frac=d.get("cpu_frac"), active_cpus=d.get("active_cpus")
        )

    def anchor(d: dict[str, Any] | None) -> BackgroundSlice | None:
        if d is None:
            return None
        return BackgroundSlice(pkg_w=d["pkg_w"], duration_s=d["duration_s"], rest=rest(d["rest"]))

    return RunObservation(
        run_id=data["run_id"],
        target_duration_s=data["target_duration_s"],
        target_pkg_w=data["target_pkg_w"],
        during_rest=rest(data["during_rest"]),
        pre=anchor(data.get("pre")),
        post=anchor(data.get("post")),
        boundary=data["boundary"],
        target_counters=dict(data.get("target_counters") or {}),
        wrap_discontinuous=data["wrap_discontinuous"],
        high_switch_rate=data["high_switch_rate"],
        power_coverage_gap=data["power_coverage_gap"],
        observer_cost_w=data.get("observer_cost_w"),
        target_isolated=data["target_isolated"],
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _null_command(target_s: float) -> list[str]:
    sleep = shutil.which("sleep")
    if sleep is not None:
        return [sleep, f"{target_s:g}"]
    return [sys.executable, "-c", f"import time; time.sleep({target_s!r})"]


def _busy_command(target_s: float) -> str:
    code = f"import time; e = time.monotonic() + {target_s!r}\nwhile time.monotonic() < e: pass"
    return shlex.join([sys.executable, "-c", code])


def _run_null_trial(
    runner: ImpactRunner, recorder: _ObservationRecorder, trial: Trial, cfg: CampaignConfig, index: int
) -> dict[str, Any]:
    command = _null_command(cfg.target_s)
    phases = background_phases(trial.condition, target_s=cfg.target_s)
    started = _utc_now()
    recorder.last = None
    with _Background(phases, cfg) as background:
        time.sleep(cfg.settle_s)
        result = runner.run_command(
            command,
            run_id=f"null-{index:04d}-{trial.condition}",
            pre_s=cfg.pre_s,
            post_s=cfg.post_s,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            on_target_boundary=background.boundary if phases else None,
        )
    return {
        "kind": "null",
        "index": index,
        "condition": trial.condition,
        "repeat": trial.repeat,
        "truth_impact_w": 0.0,
        "started_utc": started,
        "command": command,
        "background": background.log,
        "exit_code": result.exit_code,
        "cgroup_path": result.cgroup_path,
        "record": result.record.to_dict(),
        "observation": None if recorder.last is None else asdict(recorder.last),
    }


def _run_aa_trial(
    trial: Trial, cfg: CampaignConfig, index: int, socket_path: str | None, model_path: Path | None
) -> dict[str, Any]:
    command = cfg.aa_cmd or _busy_command(cfg.aa_target_s)
    argv = ["--socket", socket_path] if socket_path else []
    argv += ["compare", "--repeats", str(cfg.aa_blocks), "--quiet-target"]
    argv += ["--pre-s", str(cfg.pre_s), "--post-s", str(cfg.post_s)]
    argv += ["--cmd-a", command, "--cmd-b", command]
    argv += ["--model", str(model_path)] if model_path is not None else ["--no-model"]

    phases = background_phases(trial.condition, target_s=cfg.aa_target_s)
    started = _utc_now()
    captured = io.StringIO()
    with _Background(phases, cfg) as background:
        time.sleep(cfg.settle_s)
        background.boundary("TARGET_SPAWN")
        # `compare` is run through its CLI entry point so the shipped statistics are tested.
        with contextlib.redirect_stdout(captured):
            exit_code = impact_cli.main(argv)
        background.boundary("TARGET_EXIT")
    return {
        "kind": "aa",
        "index": index,
        "condition": trial.condition,
        "repeat": trial.repeat,
        "truth_delta_w": 0.0,
        "started_utc": started,
        "command": command,
        "background": background.log,
        "exit_code": exit_code,
        "report": json.loads(captured.getvalue()),
    }


def estimated_duration_s(cfg: CampaignConfig) -> float:
    overhead_s = cfg.settle_s + cfg.cooldown_s
    null_s = overhead_s + cfg.pre_s + cfg.target_s + cfg.post_s
    aa_s = overhead_s + 4 * cfg.aa_blocks * (cfg.pre_s + cfg.aa_target_s + cfg.post_s)
    return sum(null_s if t.kind == "null" else aa_s for t in plan_trials(cfg))


def run_campaign(
    cfg: CampaignConfig,
    out_dir: Path,
    *,
    socket_path: str | None = None,
    model: LocalKnnBackgroundModel | None = None,
    model_path: Path | None = None,
    progress: TextIO | None = None,
) -> dict[str, Any]:
    """Create a fresh trial log and summary without replacing previous evidence."""
    for condition in cfg.conditions:
        if condition not in CONDITIONS:
            raise ValueError(f"unknown condition {condition!r} (expected one of {CONDITIONS})")

    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "trials.jsonl"
    summary_path = out_dir / "summary.json"
    # Check both before starting and create exclusively to guard concurrent runs.
    for path in (log_path, summary_path):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"campaign output already exists at {path}")

    # Same construction as `wattch-impact run`, so the harness scores what users get.
    estimator = ImpactEstimator(model=model, anchor_gap_tol_w=None)
    recorder = _ObservationRecorder(estimator)
    runner = ImpactRunner(socket_path=socket_path, estimator=recorder)  # type: ignore[arg-type]

    header = {
        "kind": "campaign",
        "schema_version": LOG_SCHEMA_VERSION,
        "started_utc": _utc_now(),
        "config": asdict(cfg),
        "estimator_version": ESTIMATOR_VERSION,
        "model_digest": model.model_digest if model is not None else "uncalibrated",
        "model_path": None if model_path is None else str(model_path),
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
        },
    }
    trials = plan_trials(cfg)
    lines: list[dict[str, Any]] = [header]
    with log_path.open("x", encoding="utf-8") as log:

        def emit(line: dict[str, Any]) -> None:
            log.write(json.dumps(line) + "\n")
            log.flush()

        emit(header)
        for index, trial in enumerate(trials):
            if trial.kind == "null":
                line = _run_null_trial(runner, recorder, trial, cfg, index)
            else:
                line = _run_aa_trial(trial, cfg, index, socket_path, model_path)
            lines.append(line)
            emit(line)
            if progress is not None:
                print(
                    f"[{index + 1}/{len(trials)}] {trial.kind} {trial.condition} #{trial.repeat}",
                    file=progress,
                    flush=True,
                )
            time.sleep(cfg.cooldown_s)

    summary = summarize(lines)
    with summary_path.open("x", encoding="utf-8") as output:
        output.write(json.dumps(summary, indent=2) + "\n")
    return summary


def replay(lines: Iterable[dict[str, Any]], estimator: ImpactEstimator) -> list[dict[str, Any]]:
    """Re-estimate every logged null trial from its raw observation.

    A/A trials are left out: `compare` logs its report, not the observations behind it.
    """
    out: list[dict[str, Any]] = []
    for line in lines:
        if line.get("kind") == "campaign":
            out.append(
                {
                    **line,
                    "replayed": True,
                    "estimator_version": ESTIMATOR_VERSION,
                    "model_digest": (
                        estimator.model.model_digest
                        if estimator.model is not None
                        else "uncalibrated"
                    ),
                }
            )
        elif line.get("kind") == "null" and line.get("observation") is not None:
            record = estimator.estimate(observation_from_dict(line["observation"]))
            out.append({**line, "record": record.to_dict()})
    return out


def _quantile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]


def _score_estimate(usable: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Score one estimate against the truth, in watts. `usable` trials are not INVALID."""
    errors: list[float] = []
    uncertainties: list[float] = []
    covered_1u = covered_2u = valid_miss_2u = 0
    for line in usable:
        pair = line["record"][name]
        if pair["impact_w"] is None or pair["uncertainty_w"] is None:
            continue
        error = pair["impact_w"] - line["truth_impact_w"]
        errors.append(error)
        uncertainties.append(pair["uncertainty_w"])
        covered_1u += abs(error) <= pair["uncertainty_w"]
        covered_2u += abs(error) <= 2.0 * pair["uncertainty_w"]
        if line["record"]["validity"] == "VALID" and abs(error) > 2.0 * pair["uncertainty_w"]:
            valid_miss_2u += 1
    n = len(errors)
    return {
        "n_estimates": n,
        "median_error_w": statistics.median(errors) if errors else None,
        "p95_abs_error_w": _quantile([abs(e) for e in errors], 0.95),
        "median_uncertainty_w": statistics.median(uncertainties) if uncertainties else None,
        "coverage_1u": covered_1u / n if n else None,
        "coverage_2u": covered_2u / n if n else None,
        # The dangerous outcome: a VALID record whose stated uncertainty misses the truth.
        "valid_miss_2u": valid_miss_2u,
    }


def _summarize_null(trials: list[dict[str, Any]]) -> dict[str, Any]:
    usable = [
        t for t in trials
        if t["exit_code"] == 0 and t["record"]["validity"] != "INVALID" and _background_ok(t)
    ]
    reasons: Counter[str] = Counter()
    for trial in trials:
        reasons.update(trial["record"]["reasons"])
    return {
        "n": len(trials),
        "n_usable": len(usable),
        "n_background_invalid": sum(not _background_ok(t) for t in trials),
        "validity": dict(Counter(t["record"]["validity"] for t in trials)),
        "reasons": dict(reasons),
        **{name: _score_estimate(usable, name) for name in ESTIMATES},
    }


def _unanimous_pairs(report: dict[str, Any]) -> bool:
    """Compare strictly in joules, skipping incomplete blocks as compare does."""
    # b_lower_pairs == 0 cannot distinguish A wins from ties. Reconstruct the
    # two B - A differences in each balanced block from the logged runs.
    runs = report["runs"]
    differences = []
    for i in range(0, len(runs), 4):
        block = runs[i:i + 4]
        if len(block) != 4 or any(
            r["exit_code"] != 0 or r["validity"] == "INVALID"
            or r["drift_adjusted"]["impact_j"] is None
            for r in block
        ):
            continue
        a = [r["drift_adjusted"]["impact_j"] for r in block if r["arm"] == "a"]
        b = [r["drift_adjusted"]["impact_j"] for r in block if r["arm"] == "b"]
        differences.extend(bj - aj for aj, bj in zip(a, b))
    return (
        0 < len(differences) == report["delta"]["total_pairs"]
        and (all(d > 0 for d in differences) or all(d < 0 for d in differences))
    )


def _summarize_aa(trials: list[dict[str, Any]]) -> dict[str, Any]:
    arms = [t["report"]["summary"][arm] for t in trials for arm in ("a", "b")]
    valid = [
        t["report"]
        for t in trials
        if _background_ok(t) and t["report"]["comparison_valid"]
        and t["report"]["delta"]["impact_w"] is not None
    ]
    deltas_w = [r["delta"]["impact_w"] for r in valid]
    deltas_j = [r["delta"]["impact_j"] for r in valid]
    return {
        "n": len(trials),
        "n_valid_comparisons": len(valid),
        "n_background_invalid": sum(not _background_ok(t) for t in trials),
        "median_delta_w": statistics.median(deltas_w) if deltas_w else None,
        "max_abs_delta_w": max((abs(d) for d in deltas_w), default=None),
        "median_delta_j": statistics.median(deltas_j) if deltas_j else None,
        "max_abs_delta_j": max((abs(d) for d in deltas_j), default=None),
        "unanimous_pair_trials": sum(_unanimous_pairs(r) for r in valid),
        "runs_valid": sum(arm["valid_count"] for arm in arms),
        "runs_total": sum(arm["count"] for arm in arms),
    }


def summarize(lines: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Score logged trials against their known truth, per condition."""
    header: dict[str, Any] = {}
    null: dict[str, list[dict[str, Any]]] = {}
    aa: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if line.get("kind") == "campaign":
            header = line
        elif line.get("kind") == "null":
            null.setdefault(line["condition"], []).append(line)
        elif line.get("kind") == "aa":
            aa.setdefault(line["condition"], []).append(line)
    return {
        "schema_version": LOG_SCHEMA_VERSION,
        "seed": header.get("config", {}).get("seed"),
        "estimator_version": header.get("estimator_version"),
        "model_digest": header.get("model_digest"),
        "replayed": bool(header.get("replayed", False)),
        "null": {c: _summarize_null(null[c]) for c in sorted(null, key=CONDITIONS.index)},
        "aa": {c: _summarize_aa(aa[c]) for c in sorted(aa, key=CONDITIONS.index)},
    }


def _fmt(value: float | None, spec: str = "+.3f") -> str:
    return "n/a" if value is None else format(value, spec)


def format_summary(summary: dict[str, Any]) -> str:
    out = [
        f"wattch-impact validation  seed={summary['seed']}  "
        f"estimator={summary['estimator_version']}  model={summary['model_digest']}"
        + ("  (replayed)" if summary["replayed"] else "")
    ]
    if summary["null"]:
        out.append("null target (true impact = 0 W)")
    for condition, s in summary["null"].items():
        validity = "  ".join(f"{k}={v}" for k, v in sorted(s["validity"].items()))
        out.append(
            f"  {condition:<7} n={s['n']} usable={s['n_usable']}"
            f" background_invalid={s['n_background_invalid']}  {validity}"
        )
        for name in ESTIMATES:
            e = s[name]
            out.append(
                f"    {name:<15} median {_fmt(e['median_error_w'])} W"
                f"  p95|err| {_fmt(e['p95_abs_error_w'], '.3f')} W"
                f"  median unc {_fmt(e['median_uncertainty_w'], '.3f')} W"
                f"  cover 1u {_fmt(e['coverage_1u'], '.0%')} 2u {_fmt(e['coverage_2u'], '.0%')}"
                f"  VALID miss>2u {e['valid_miss_2u']}"
            )
        if s["reasons"]:
            reasons = "  ".join(f"{k}={v}" for k, v in sorted(s["reasons"].items()))
            out.append(f"    reasons: {reasons}")
    if summary["aa"]:
        out.append("A/A compare (true delta = 0)")
    for condition, s in summary["aa"].items():
        out.append(
            f"  {condition:<7} n={s['n']} valid={s['n_valid_comparisons']}"
            f" background_invalid={s['n_background_invalid']}"
            f"  median delta {_fmt(s['median_delta_w'])} W ({_fmt(s['median_delta_j'])} J)"
            f"  max|delta| {_fmt(s['max_abs_delta_w'], '.3f')} W"
            f"  unanimous pairs {s['unanimous_pair_trials']}/{s['n_valid_comparisons']}"
            f"  VALID runs {s['runs_valid']}/{s['runs_total']}"
        )
    return "\n".join(out)


def read_log(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(raw) for raw in fh if raw.strip()]


def _build_parser() -> argparse.ArgumentParser:
    defaults = CampaignConfig()
    parser = argparse.ArgumentParser(
        prog="python -m pywattch.impact.validation",
        description="Score the impact estimator on trials whose true answer is zero.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_model_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--model", type=Path, default=None, help="Host model (default: cached model).")
        p.add_argument("--no-model", action="store_true", help="Run without a background model.")
        p.add_argument("--format", choices=("text", "json"), default="text")

    run = sub.add_parser("run", help="Measure null and A/A trials and log them.")
    run.add_argument("--socket", default=None, help="Daemon socket (default: auto-detect).")
    run.add_argument("--out", type=Path, default=None, help="Directory without existing campaign files.")
    run.add_argument("--seed", type=int, default=defaults.seed)
    run.add_argument(
        "--conditions",
        default=",".join(defaults.conditions),
        help=f"Comma-separated background conditions from: {', '.join(CONDITIONS)}.",
    )
    run.add_argument("--null-repeats", type=int, default=defaults.null_repeats)
    run.add_argument("--aa-trials", type=int, default=defaults.aa_trials)
    run.add_argument("--aa-blocks", type=int, default=defaults.aa_blocks, help="ABBA blocks per A/A trial.")
    run.add_argument("--target-s", type=float, default=defaults.target_s, help="Null target duration.")
    run.add_argument("--aa-target-s", type=float, default=defaults.aa_target_s)
    run.add_argument("--aa-cmd", default=None, help="A/A command (default: a busy loop).")
    run.add_argument("--pre-s", type=float, default=defaults.pre_s)
    run.add_argument("--post-s", type=float, default=defaults.post_s)
    run.add_argument("--settle-s", type=float, default=defaults.settle_s)
    run.add_argument("--cooldown-s", type=float, default=defaults.cooldown_s)
    run.add_argument("--bg-workers", type=int, default=defaults.bg_workers)
    run.add_argument("--bg-wake-hz", type=float, default=defaults.bg_wake_hz)
    run.add_argument("--bg-duty", type=float, default=defaults.bg_duty)
    add_model_args(run)

    summary = sub.add_parser("summary", help="Score a log as it was recorded.")
    summary.add_argument("log", type=Path, help="A trials.jsonl written by `run`.")
    summary.add_argument("--format", choices=("text", "json"), default="text")

    rep = sub.add_parser("replay", help="Re-score logged null trials with the current estimator.")
    rep.add_argument("log", type=Path, help="A trials.jsonl written by `run`.")
    add_model_args(rep)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "summary":
        summary = summarize(read_log(args.log))
        print(json.dumps(summary, indent=2) if args.format == "json" else format_summary(summary))
        return 0

    model, model_path = impact_cli._resolve_model(args.model, args.no_model)
    if args.command == "replay":
        estimator = ImpactEstimator(model=model, anchor_gap_tol_w=None)
        summary = summarize(replay(read_log(args.log), estimator))
    else:
        cfg = CampaignConfig(
            seed=args.seed,
            conditions=tuple(c.strip() for c in args.conditions.split(",") if c.strip()),
            null_repeats=args.null_repeats,
            aa_trials=args.aa_trials,
            aa_blocks=args.aa_blocks,
            target_s=args.target_s,
            aa_target_s=args.aa_target_s,
            pre_s=args.pre_s,
            post_s=args.post_s,
            settle_s=args.settle_s,
            cooldown_s=args.cooldown_s,
            bg_workers=args.bg_workers,
            bg_wake_hz=args.bg_wake_hz,
            bg_duty=args.bg_duty,
            aa_cmd=args.aa_cmd,
        )
        out_dir = args.out or Path(
            f"wattch-impact-validation-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        )
        if model is None:
            print(
                "no host model: drift_adjusted will equal level."
                " Run `wattch-impact calibrate` first to score both.",
                file=sys.stderr,
            )
        print(
            f"{len(plan_trials(cfg))} trials, about {estimated_duration_s(cfg) / 60.0:.0f} min,"
            f" writing {out_dir}",
            file=sys.stderr,
        )
        try:
            summary = run_campaign(
                cfg,
                out_dir,
                socket_path=args.socket,
                model=model,
                model_path=model_path,
                progress=sys.stderr,
            )
        except FileExistsError as exc:
            print(f"{exc}. Choose a new --out directory.", file=sys.stderr)
            return 2

    print(json.dumps(summary, indent=2) if args.format == "json" else format_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
