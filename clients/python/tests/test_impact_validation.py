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


def test_background_phases_are_relative_to_target_start():
    assert v.background_phases("idle", target_s=4.0) == []
    assert v.background_phases("steady", target_s=4.0) == [v.BackgroundPhase(None, None)]
    assert v.background_phases("step", target_s=4.0) == [v.BackgroundPhase(2.0, None)]
    assert v.background_phases("pulse", target_s=4.0) == [v.BackgroundPhase(1.0, 2.0)]
    with pytest.raises(ValueError):
        v.background_phases("bogus", target_s=4.0)


@pytest.mark.parametrize("interval", [False, True])
def test_timed_loads_wait_for_capture_and_log_actual_activity(tmp_path, monkeypatch, interval):
    from conftest import FakeDaemon
    from pywattch.impact.runner import WattchClient

    # Setup takes longer than the requested target. A pre-capture timer
    # would put both phases in the pre-window or earlier.
    original = WattchClient.start_capture

    def slow_capture(*args, **kwargs):
        time.sleep(0.25)
        return original(*args, **kwargs)

    monkeypatch.setattr(WattchClient, "start_capture", slow_capture)
    cfg = v.CampaignConfig(
        conditions=("step", "pulse"), null_repeats=1, aa_trials=0, bg_workers=2,
        pre_s=0.03, target_s=0.2, post_s=0.03, settle_s=0, cooldown_s=0,
    )
    source = PACKAGE_ENERGY
    if interval:
        source = {
            **PACKAGE_ENERGY, "kind": "CPU_POWER", "temporality": "INTERVAL_AVERAGE",
            "unit": "MILLIWATT", "source_path": "cpu/package/0/power",
            "nominal_period_ns": 200_000_000,
        }
    daemon = FakeDaemon(descriptors=[source])
    try:
        summary = v.run_campaign(cfg, tmp_path, socket_path=daemon.socket_path)
    finally:
        daemon.close()

    for trial in v.read_log(tmp_path / "trials.jsonl")[1:]:
        assert summary["null"][trial["condition"]]["n_usable"] == 1
        assert len(trial["background"]) == cfg.bg_workers
        for worker in trial["background"]:
            assert worker["valid"]
            assert worker["start_s"] <= worker["started_at_s"] < worker["target_end_s"]
            assert worker["target_end_s"] <= trial["observation"]["target_duration_s"]
            if trial["condition"] == "pulse":
                assert worker["started_at_s"] < worker["stopped_at_s"] <= worker["target_end_s"]
            else:
                assert worker["stopped_at_s"] is None

    # Keep raw observations available for replay without scoring a missed phase.
    lines = v.read_log(tmp_path / "trials.jsonl")
    lines[1]["background"][0]["valid"] = False
    replayed = v.summarize(v.replay(lines, ImpactEstimator()))
    assert replayed["null"][lines[1]["condition"]]["n_usable"] == 0


def test_background_rejects_missing_late_and_overrunning_workers():
    cfg = v.CampaignConfig(bg_workers=1, bg_duty=0.0)
    phases = [
        v.BackgroundPhase(60.0, None),  # never starts
        v.BackgroundPhase(0.1, None),  # starts in post
        v.BackgroundPhase(0.0, 0.1),   # ends in post
        v.BackgroundPhase(0.0, 60.0),  # still running at teardown
    ]
    with v._Background(phases, cfg) as background:
        procs = [w.proc for w in background._workers]
        background.boundary("TARGET_SPAWN")
        time.sleep(0.04)
        background.boundary("TARGET_EXIT")
        time.sleep(0.16)
    assert all(p.poll() is not None for p in procs)
    missing, late, overrun, unfinished = background.log
    assert missing["started_at_s"] is None
    assert late["started_at_s"] > late["target_end_s"]
    assert overrun["stopped_at_s"] > overrun["target_end_s"]
    assert unfinished["stopped_at_s"] is None
    for worker in background.log:
        line = {**_null_line("pulse", 2, 1), "background": [worker]}
        counts = v.summarize([line])["null"]["pulse"]
        assert counts["n_background_invalid"] == 1
        assert counts["n_usable"] == counts["level"]["n_estimates"] == 0


def test_steady_workers_are_stopped_when_capture_fails():
    with pytest.raises(RuntimeError, match="failed capture"):
        with v._Background([v.BackgroundPhase(None, None)], v.CampaignConfig()) as background:
            proc = background._workers[0].proc
            assert proc.poll() is None
            raise RuntimeError("failed capture")
    assert proc.poll() is not None


def test_old_logs_without_worker_evidence_are_not_scored():
    old = {**_null_line("pulse", 5, 1), "background": [{"started_at_s": None}]}
    null = v.summarize([old])["null"]["pulse"]
    assert null["n_usable"] == 0 and null["n_background_invalid"] == 1


def test_custom_aa_steady_load_lasts_until_teardown_and_flags_early_exit(monkeypatch):
    cfg = v.CampaignConfig(aa_cmd="sleep 30", settle_s=0.0, bg_workers=2)
    spawn = v._spawn_calibration_workers
    procs = []

    def track(n, hz, duty, duration, **kwargs):
        assert duration == float("inf")
        procs.extend(spawn(n, hz, duty, duration, **kwargs))
        return procs

    def compare(argv):
        assert argv.count(cfg.aa_cmd) == 2
        assert all(p.poll() is None for p in procs)
        procs[1].kill()
        procs[1].wait()
        print(json.dumps({"comparison_valid": True, "delta": {"impact_w": 1.0},
                          "summary": {k: {"count": 4, "valid_count": 4} for k in "ab"}}))
        return 0

    monkeypatch.setattr(v, "_spawn_calibration_workers", track)
    monkeypatch.setattr(v.impact_cli, "main", compare)
    line = v._run_aa_trial(v.Trial("aa", "steady", 0), cfg, 0, None, None)
    assert all(p.poll() is not None for p in procs)
    assert [w["valid"] for w in line["background"]] == [True, False]
    summary = v.summarize([line])["aa"]["steady"]
    assert summary["n_background_invalid"] == 1
    assert summary["n_valid_comparisons"] == 0
    assert summary["median_delta_w"] is None
    assert (summary["runs_valid"], summary["runs_total"]) == (8, 8)


def _aa_line(*blocks):
    """ABBA joules in capture order. None marks an INVALID run."""
    runs = [
        {"arm": arm, "exit_code": 0, "validity": "INVALID" if j is None else "VALID",
         "drift_adjusted": {"impact_j": j}}
        for block in blocks for arm, j in zip("abba", block)
    ]
    pairs = [
        diff for a1, b1, b2, a2 in blocks if None not in (a1, b1, b2, a2)
        for diff in (b1 - a1, b2 - a2)
    ]
    summary = {}
    for arm in "ab":
        cohort = [r for r in runs if r["arm"] == arm]
        summary[arm] = {
            "count": len(cohort),
            "valid_count": sum(r["validity"] == "VALID" for r in cohort),
        }
    return {
        "kind": "aa", "condition": "idle",
        "report": {
            "comparison_valid": bool(pairs), "runs": runs, "summary": summary,
            "delta": {
                "impact_w": 1.0 if pairs else None, "impact_j": 2.0 if pairs else None,
                "total_pairs": len(pairs), "b_lower_pairs": sum(d < 0 for d in pairs),
            },
        },
    }


@pytest.mark.parametrize(("blocks", "expected"), [
    ([(2, 2, 2, 2)], 0),  # two ties
    ([(1, 2, 1, 1)], 0),  # A lower and a tie
    ([(2, 1, 1, 1)], 0),  # B lower and a tie
    ([(1, 2, 2, 3)], 0),  # opposite directions
    ([(1, 2, 3, 2)], 1),  # A lower in both pairs, including the reversed pair
    ([(2, 1, 2, 3)], 1),
    ([(1, 2, 3, 2), (2, 2, 2, 2)], 0),
    ([(1, 2, 3, 2), (None, 2, 2, 2)], 1),  # exclude the entire invalid block
])
def test_aa_unanimity_requires_strict_agreement_in_every_usable_pair(blocks, expected):
    counts = v.summarize([_aa_line(*blocks)])["aa"]["idle"]
    assert counts["unanimous_pair_trials"] == expected


def test_aa_counts_all_runs_but_only_scores_valid_comparisons():
    good = _aa_line((1, 2, 3, 2))
    bad = _aa_line((1, 2, None, 2))
    summary = v.summarize([good, bad])
    counts = summary["aa"]["idle"]
    assert (counts["n"], counts["n_valid_comparisons"]) == (2, 1)
    assert (counts["runs_valid"], counts["runs_total"]) == (7, 8)
    assert counts["median_delta_w"] == 1.0
    assert "VALID runs 7/8" in v.format_summary(summary)
    invalid = v.summarize([bad])["aa"]["idle"]
    assert (invalid["runs_valid"], invalid["runs_total"]) == (3, 4)
    assert invalid["median_delta_w"] is None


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


@pytest.mark.parametrize("names", [
    ("trials.jsonl",), ("summary.json",), ("trials.jsonl", "summary.json"),
])
def test_campaign_rejects_existing_output_before_capture(tmp_path, names):
    previous = {name: b"original " + name.encode() for name in names}
    for name, data in previous.items():
        (tmp_path / name).write_bytes(data)
    cfg = v.CampaignConfig(conditions=("idle",), null_repeats=1, aa_trials=0, settle_s=0)
    with pytest.raises(FileExistsError):
        v.run_campaign(cfg, tmp_path, socket_path=str(tmp_path / "missing.sock"))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == previous


def test_campaign_never_replaces_summary_created_during_run(tmp_path, monkeypatch):
    path = tmp_path / "summary.json"

    def competing_writer(*args):
        path.write_text("other campaign")
        return _null_line("idle", 0.1, 0.1)

    monkeypatch.setattr(v, "_run_null_trial", competing_writer)
    cfg = v.CampaignConfig(conditions=("idle",), null_repeats=1, aa_trials=0, cooldown_s=0)
    with pytest.raises(FileExistsError):
        v.run_campaign(cfg, tmp_path)
    assert path.read_text() == "other campaign"
    assert len(v.read_log(tmp_path / "trials.jsonl")) == 2


def test_cli_suggests_new_output_directory(tmp_path, capsys):
    (tmp_path / "trials.jsonl").write_text("previous")
    rc = v.main(["run", "--out", str(tmp_path), "--no-model", "--null-repeats", "0",
                 "--aa-trials", "0"])
    assert rc != 0
    assert "--out" in capsys.readouterr().err
    assert (tmp_path / "trials.jsonl").read_text() == "previous"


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
