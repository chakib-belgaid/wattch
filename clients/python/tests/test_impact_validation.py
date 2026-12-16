"""Tests for the null-target validation harness (pywattch.impact.validation)."""
from __future__ import annotations

import json
import sys
import time

import pytest

from pywattch.impact import ImpactEstimator
from pywattch.impact import validation as v

PACKAGE_ENERGY = {
    "local_source_id": 1,
    "source_uid": "fake://n/cpu/package/0/energy",
    "node_id": "fake-node",
    "backend": "fake",
    "kind": "CPU_PACKAGE_ENERGY",
    "unit": "MICROJOULE",
    "temporality": "CUMULATIVE",
    "evidence_class": "RAW_HARDWARE_COUNTER",
    "source_path": "cpu/package/0/energy",
    "clock_domain": "monotonic",
    "sampling_mode": "POLLING",
    "max_value": 1e12,
    "labels": {},
}


def _null_line(condition, impact_w, uncertainty_w, validity="VALID", reasons=(), exit_code=0):
    pair = {"baseline_w": 10.0, "impact_w": impact_w, "impact_j": impact_w, "uncertainty_w": uncertainty_w}
    return {
        "kind": "null",
        "condition": condition,
        "truth_impact_w": 0.0,
        "exit_code": exit_code,
        "record": {
            "validity": validity,
            "reasons": list(reasons),
            "level": pair,
            "drift_adjusted": pair,
        },
    }


def test_plan_is_seeded_and_covers_every_trial():
    cfg = v.CampaignConfig(seed=7, conditions=("idle", "steady", "pulse"), null_repeats=3, aa_trials=2)
    plan = v.plan_trials(cfg)
    assert plan == v.plan_trials(cfg)
    assert plan != v.plan_trials(v.CampaignConfig(**{**cfg.__dict__, "seed": 8}))
    assert sum(t.kind == "null" for t in plan) == 9
    # A/A trials are not planned for conditions timed against a single run.
    assert sorted({t.condition for t in plan if t.kind == "aa"}) == ["idle", "steady"]
    assert sum(t.kind == "aa" for t in plan) == 4


def test_background_phases_are_timed_against_the_run_windows():
    assert v.background_phases("idle", pre_s=3.0, target_s=4.0) == []
    assert v.background_phases("steady", pre_s=3.0, target_s=4.0) == [v.BackgroundPhase(None, None)]
    # A step starts inside the target window and never ends.
    assert v.background_phases("step", pre_s=3.0, target_s=4.0) == [v.BackgroundPhase(5.0, None)]
    # A pulse starts and ends inside the target window (3.0 s to 7.0 s).
    (pulse,) = v.background_phases("pulse", pre_s=3.0, target_s=4.0)
    assert 3.0 < pulse.start_s and pulse.start_s + pulse.duration_s < 7.0
    with pytest.raises(ValueError):
        v.background_phases("bogus", pre_s=3.0, target_s=4.0)


def test_background_starts_timed_workers_and_stops_them_all():
    cfg = v.CampaignConfig(bg_workers=2, bg_wake_hz=50.0, bg_duty=0.0)
    phases = [v.BackgroundPhase(None, None), v.BackgroundPhase(0.1, None), v.BackgroundPhase(60.0, None)]
    with v._Background(phases, cfg, lifetime_s=30.0) as background:
        background.arm()
        time.sleep(0.3)
        procs = list(background._procs)
        assert len(procs) == 4 and all(p.poll() is None for p in procs)
        log = background.log()
    assert all(p.poll() is not None for p in procs)
    assert log[0]["started_at_s"] <= 0.0  # ambient: already running when the run starts
    assert 0.1 <= log[1]["started_at_s"] < 0.3
    assert log[2]["started_at_s"] is None  # never reached


def test_summary_scores_coverage_and_overconfident_valid_records():
    lines = [
        {"kind": "campaign", "config": {"seed": 3}, "estimator_version": "x", "model_digest": "m"},
        _null_line("idle", 0.05, 0.10),  # inside 1u
        _null_line("idle", -0.15, 0.10),  # inside 2u only
        _null_line("idle", 0.50, 0.10),  # VALID and outside 2u: overconfident
        _null_line("idle", 0.50, 0.10, validity="DEGRADED", reasons=["anchor_gap_exceeded"]),
        _null_line("idle", 9.0, 0.10, validity="INVALID", reasons=["wrap_discontinuous"]),
        _null_line("idle", 9.0, 0.10, exit_code=1),
    ]
    idle = v.summarize(lines)["null"]["idle"]
    assert (idle["n"], idle["n_usable"]) == (6, 4)
    assert idle["validity"] == {"VALID": 4, "DEGRADED": 1, "INVALID": 1}
    assert idle["reasons"] == {"anchor_gap_exceeded": 1, "wrap_discontinuous": 1}
    level = idle["level"]
    assert level["n_estimates"] == 4
    assert level["coverage_1u"] == 0.25 and level["coverage_2u"] == 0.5
    assert level["valid_miss_2u"] == 1
    assert level["p95_abs_error_w"] == 0.5
    assert "cover 1u 25% 2u 50%" in v.format_summary(v.summarize(lines))


def test_campaign_logs_replayable_observations(tmp_path, capsys):
    from conftest import FakeDaemon

    # A constant 10 W package: every true impact and every true delta is zero.
    state = {"e_uj": 0.0, "last_t": time.monotonic()}

    def value_fn(tick: int):
        now = time.monotonic()
        state["e_uj"] += 10.0 * (now - state["last_t"]) * 1e6
        state["last_t"] = now
        return [(1, {"type": "f64", "value": state["e_uj"]})]

    cfg = v.CampaignConfig(
        seed=1,
        conditions=("idle", "steady"),
        null_repeats=2,
        aa_trials=1,
        aa_blocks=1,
        target_s=0.1,
        pre_s=0.05,
        post_s=0.05,
        settle_s=0.0,
        cooldown_s=0.0,
        bg_wake_hz=20.0,
        bg_duty=0.0,
        aa_cmd=f"{sys.executable} -c 'import time; time.sleep(0.05)'",
    )
    daemon = FakeDaemon(descriptors=[PACKAGE_ENERGY], value_fn=value_fn)
    try:
        summary = v.run_campaign(cfg, tmp_path, socket_path=daemon.socket_path)
    finally:
        daemon.close()

    lines = v.read_log(tmp_path / "trials.jsonl")
    assert lines[0]["kind"] == "campaign" and lines[0]["config"]["seed"] == 1
    assert [(t["kind"], t["condition"], t["repeat"]) for t in lines[1:]] == [
        (t.kind, t.condition, t.repeat) for t in v.plan_trials(cfg)
    ]
    assert json.loads((tmp_path / "summary.json").read_text()) == summary

    for condition in ("idle", "steady"):
        null = summary["null"][condition]
        assert null["n"] == 2 and null["n_usable"] == 2
        assert abs(null["level"]["median_error_w"]) < 1.0
        aa = summary["aa"][condition]
        assert aa["n"] == 1 and aa["n_valid_comparisons"] == 1 and aa["runs_total"] == 4
        assert abs(aa["median_delta_w"]) < 1.0
    steady = [t for t in lines if t["kind"] == "null" and t["condition"] == "steady"]
    assert all(t["background"][0]["started_at_s"] <= 0.0 for t in steady)

    # Replaying the logged observations with the same estimator reproduces every record.
    replayed = v.replay(lines, ImpactEstimator(model=None, anchor_gap_tol_w=None))
    originals = [t for t in lines if t["kind"] == "null"]
    assert [t["record"] for t in replayed if t["kind"] == "null"] == [t["record"] for t in originals]
    # A different estimator is scored on the same measurements, with no daemon running.
    wider = v.summarize(v.replay(lines, ImpactEstimator(model=None, repeat_noise_floor_w=5.0)))
    assert wider["replayed"] and wider["aa"] == {}
    assert wider["null"]["idle"]["level"]["median_uncertainty_w"] >= 5.0

    log_path = str(tmp_path / "trials.jsonl")
    assert v.main(["summary", log_path, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == summary
    assert v.main(["replay", log_path, "--no-model", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["null"]["idle"]["n"] == 2
