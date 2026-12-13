"""Unit tests for pywattch.impact (ADR 0004 counterfactual impact estimator)."""
from __future__ import annotations

import math

import pytest

from pywattch.impact import (
    BackgroundSlice,
    CalibrationPoint,
    ImpactEstimator,
    LocalKnnBackgroundModel,
    RestFeatures,
    RunObservation,
    UncalibratedModelError,
    ValidityStatus,
)


def _synthetic_host_curve(wake_s: float, cpu_frac: float) -> float:
    """Concave C-state wakeup curve + linear compute slope mimicking Rocket Lake."""
    return 3.2 + 1.05 * math.log1p(wake_s) + 18.0 * cpu_frac


def _calibration_bank() -> list[CalibrationPoint]:
    pts: list[CalibrationPoint] = []
    for wake in (0.0, 10.0, 50.0, 100.0, 300.0, 1000.0, 2000.0):
        for cpu in (0.0, 0.05, 0.15, 0.35, 0.6):
            pts.append(
                CalibrationPoint(
                    wake_s=wake,
                    cpu_frac=cpu,
                    pkg_w=_synthetic_host_curve(wake, cpu),
                    label=f"w{int(wake)}_c{cpu:.2f}",
                )
            )
    return pts


def test_model_fit_predict_save_load(tmp_path):
    model = LocalKnnBackgroundModel(k=5)
    assert not model.is_fitted
    with pytest.raises(UncalibratedModelError):
        model.predict(RestFeatures(wake_s=100.0, cpu_frac=0.1))

    model.fit(_calibration_bank())
    assert model.is_fitted
    assert model.n_samples == 35
    assert model.loo_mae_w is not None and model.loo_mae_w < 1.5
    assert model.model_digest != "uncalibrated"

    pred = model.predict(RestFeatures(wake_s=100.0, cpu_frac=0.15))
    assert pred.in_range
    assert abs(pred.predicted_w - _synthetic_host_curve(100.0, 0.15)) < 1.0

    # Extreme out-of-distribution point must be flagged out of range
    ood = model.predict(RestFeatures(wake_s=100.0, cpu_frac=8.0))
    assert not ood.in_range
    assert ood.nearest_dist > ood.ood_threshold

    p = tmp_path / "host_model.json"
    model.save(p)
    reloaded = LocalKnnBackgroundModel.load(p)
    assert reloaded.model_digest == model.model_digest
    pred2 = reloaded.predict(RestFeatures(wake_s=100.0, cpu_frac=0.15))
    assert abs(pred2.predicted_w - pred.predicted_w) < 1e-9


def test_estimator_stationary_and_drifting_background():
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model, anchor_gap_tol_w=0.5, divergence_tol_w=0.75)

    # 1. Stationary background: pre == during == post, target adds +2.5 W
    bg_rest = RestFeatures(wake_s=100.0, cpu_frac=0.10)
    bg_w = _synthetic_host_curve(100.0, 0.10) + 0.4  # +0.4 W boot offset absorbed by anchor!
    obs = RunObservation(
        run_id="stationary-1",
        target_duration_s=10.0,
        target_pkg_w=bg_w + 2.5,
        during_rest=bg_rest,
        pre=BackgroundSlice(pkg_w=bg_w, duration_s=5.0, rest=bg_rest),
        post=BackgroundSlice(pkg_w=bg_w, duration_s=5.0, rest=bg_rest),
        observer_cost_w=-0.011,
        target_counters={"usage_usec": 500_000.0, "voluntary_switches": 1000.0},
    )
    rec = est.estimate(obs)
    assert rec.validity == ValidityStatus.VALID
    assert rec.reasons == ()
    assert abs(rec.level.impact_w - 2.5) < 1e-6
    assert abs(rec.drift_adjusted.impact_w - 2.5) < 1e-6
    assert abs(rec.drift_adjusted.impact_j - 25.0) < 1e-5
    assert rec.to_dict()["validity"] == "VALID"

    # 2. Drifting background: rest shifts from (100 Hz, 0.10) -> (1000 Hz, 0.10) during run,
    #    target adds +1.0 W on top of the shifted background.
    #    Level-only over-estimates by the background jump; drift-adjusted tracks it!
    bg_during_rest = RestFeatures(wake_s=1000.0, cpu_frac=0.10)
    bg_pre_w = _synthetic_host_curve(100.0, 0.10)
    bg_during_w = _synthetic_host_curve(1000.0, 0.10)
    obs_drift = RunObservation(
        run_id="drift-1",
        target_duration_s=10.0,
        target_pkg_w=bg_during_w + 1.0,
        during_rest=bg_during_rest,
        pre=BackgroundSlice(pkg_w=bg_pre_w, duration_s=5.0, rest=bg_rest),
        post=BackgroundSlice(pkg_w=bg_during_w, duration_s=5.0, rest=bg_during_rest),
    )
    rec_d = est.estimate(obs_drift)
    assert abs(rec_d.drift_adjusted.impact_w - 1.0) < abs(rec_d.level.impact_w - 1.0)
    assert abs(rec_d.drift_adjusted.impact_w - 1.0) < 0.7


def test_estimator_validity_guards_ood_wrap_high_switch():
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model)

    # Wrap discontinuity -> INVALID
    bad_wrap = RunObservation(
        run_id="wrap-bad",
        target_duration_s=10.0,
        target_pkg_w=12.0,
        during_rest=RestFeatures(wake_s=100.0, cpu_frac=0.1),
        pre=BackgroundSlice(pkg_w=8.0, duration_s=5.0, rest=RestFeatures(wake_s=100.0, cpu_frac=0.1)),
        wrap_discontinuous=True,
    )
    rec_w = est.estimate(bad_wrap)
    assert rec_w.validity == ValidityStatus.INVALID
    assert "wrap_discontinuous" in rec_w.reasons

    # OOD rest state -> DEGRADED, falls back to level-only baseline (never silent extrapolation!)
    ood_obs = RunObservation(
        run_id="ood-1",
        target_duration_s=10.0,
        target_pkg_w=55.0,
        during_rest=RestFeatures(wake_s=500.0, cpu_frac=9.0),
        pre=BackgroundSlice(pkg_w=40.0, duration_s=5.0, rest=RestFeatures(wake_s=100.0, cpu_frac=0.1)),
        high_switch_rate=True,
    )
    rec_o = est.estimate(ood_obs)
    assert rec_o.validity == ValidityStatus.DEGRADED
    assert "out_of_calibrated_range" in rec_o.reasons
    assert "high_switch_rate" in rec_o.reasons
    assert rec_o.drift_adjusted.baseline_w == rec_o.level.baseline_w
    assert rec_o.drift_adjusted.uncertainty_w > rec_o.level.uncertainty_w


def test_counter_delta_wrap_safe_and_discontinuous():
    from pywattch._messages import RawSample, SourceDescriptor
    from pywattch.impact.runner import counter_delta

    desc = SourceDescriptor(
        local_source_id=1,
        source_uid="linux-rapl://n/cpu/package/0/energy",
        node_id="n",
        backend="linux-rapl",
        kind="CPU_PACKAGE_ENERGY",
        unit="MICROJOULE",
        temporality="CUMULATIVE",
        evidence_class="RAW_HARDWARE_COUNTER",
        source_path="cpu/package/0/energy",
        clock_domain="monotonic",
        sampling_mode="POLLING",
        max_value=1_000_000.0,
    )
    s0 = RawSample(1, 0, 0, 900_000.0, wrap_count=2, wrap_discontinuous=False)
    s1 = RawSample(1, 1, 1_000_000_000, 200_000.0, wrap_count=4, wrap_discontinuous=False)
    delta, disc = counter_delta(s0, s1, desc)
    assert not disc
    assert abs(delta - 1_300_000.0) < 1e-6

    s2 = RawSample(1, 2, 2_000_000_000, 300_000.0, wrap_count=4, wrap_discontinuous=True)
    _, disc2 = counter_delta(s1, s2, desc)
    assert disc2


def test_impact_runner_and_cli_end_to_end(tmp_path, capsys):
    import json
    import sys
    import time

    from conftest import FakeDaemon
    from pywattch.impact import ImpactRunner
    from pywattch.impact import cli as impact_cli

    descriptors = [
        {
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
        },
        {
            "local_source_id": 2,
            "source_uid": "fake://n/scheduler/schedstat/cpu_time_ns",
            "node_id": "fake-node",
            "backend": "fake",
            "kind": "OTHER",
            "unit": "NANOSECOND",
            "temporality": "CUMULATIVE",
            "evidence_class": "OS_TELEMETRY",
            "source_path": "scheduler/schedstat/cpu_time_ns",
            "clock_domain": "monotonic",
            "sampling_mode": "POLLING",
            "labels": {},
        },
    ]
    dynamic_descriptors = [
        {
            "local_source_id": 10,
            "source_uid": "fake://n/cgroup/cpu/usage_ns",
            "node_id": "fake-node",
            "backend": "linux-cgroup",
            "kind": "OTHER",
            "unit": "NANOSECOND",
            "temporality": "CUMULATIVE",
            "evidence_class": "OS_TELEMETRY",
            "source_path": "cgroup/cpu/usage_ns",
            "clock_domain": "monotonic",
            "sampling_mode": "POLLING",
            "labels": {},
        },
        {
            "local_source_id": 11,
            "source_uid": "fake://n/cgroup/scheduler/voluntary_switches",
            "node_id": "fake-node",
            "backend": "linux-cgroup",
            "kind": "CONTEXT_SWITCH_COUNTER",
            "unit": "COUNTER",
            "temporality": "CUMULATIVE",
            "evidence_class": "OS_TELEMETRY",
            "source_path": "cgroup/scheduler/voluntary_switches",
            "clock_domain": "monotonic",
            "sampling_mode": "POLLING",
            "labels": {},
        },
        {
            "local_source_id": 12,
            "source_uid": "fake://n/system/scheduler/voluntary_switches",
            "node_id": "fake-node",
            "backend": "linux-cgroup",
            "kind": "CONTEXT_SWITCH_COUNTER",
            "unit": "COUNTER",
            "temporality": "CUMULATIVE",
            "evidence_class": "OS_TELEMETRY",
            "source_path": "system/scheduler/voluntary_switches",
            "clock_domain": "monotonic",
            "sampling_mode": "POLLING",
            "labels": {},
        },
        {
            "local_source_id": 13,
            "source_uid": "fake://n/cgroup/scheduler/high_switch_rate",
            "node_id": "fake-node",
            "backend": "linux-cgroup",
            "kind": "OTHER",
            "unit": "COUNTER",
            "temporality": "GAUGE",
            "evidence_class": "OS_TELEMETRY",
            "source_path": "cgroup/scheduler/high_switch_rate",
            "clock_domain": "monotonic",
            "sampling_mode": "POLLING",
            "labels": {},
        },
    ]

    # Constant 10 W background + 4 W target during window (monotonically integrated over real time).
    t0 = time.monotonic()
    state = {"e_uj": 0.0, "bg_ns": 0, "cg_ns": 0, "last_t": t0}

    def value_fn(tick: int):
        now = time.monotonic()
        dt = max(0.0, now - state["last_t"])
        # tick 0=start, 1=PRE_WINDOW_START, 2=TARGET_SPAWN, 3=TARGET_EXIT, 4=RECOVERY_END
        power_w = 14.0 if tick == 3 else 10.0
        state["e_uj"] += power_w * dt * 1e6
        state["bg_ns"] += int(0.2 * dt * 1e9)
        if tick == 3:
            state["cg_ns"] += int(0.5 * dt * 1e9)
        state["last_t"] = now
        cg_sw = 500 if tick >= 3 else 0
        sys_sw = int(100 * (now - t0)) + cg_sw
        return [
            (1, {"type": "f64", "value": state["e_uj"]}),
            (2, {"type": "i64", "value": state["bg_ns"] + state["cg_ns"]}),
            (10, {"type": "i64", "value": state["cg_ns"]}),
            (11, {"type": "i64", "value": cg_sw}),
            (12, {"type": "i64", "value": sys_sw}),
            (13, {"type": "i64", "value": 0}),
        ]

    model_path = tmp_path / "model.json"
    LocalKnnBackgroundModel(k=5).fit(_calibration_bank()).save(model_path)

    fake_cg = tmp_path / "leaf"
    fake_cg.mkdir()
    (fake_cg / "cgroup.procs").write_text("", encoding="utf-8")

    daemon = FakeDaemon(descriptors=descriptors, value_fn=value_fn)
    daemon.dynamic_descriptors = dynamic_descriptors
    try:
        runner = ImpactRunner(
            socket_path=daemon.socket_path,
            estimator=ImpactEstimator(model=LocalKnnBackgroundModel.load(model_path)),
        )
        res = runner.run_command(
            [sys.executable, "-c", "import time; time.sleep(0.15)"],
            pre_s=0.10,
            post_s=0.10,
            cgroup_path=str(fake_cg),
            guard_check_s=None,
        )
        assert res.exit_code == 0
        assert res.record.validity == ValidityStatus.VALID
        assert abs(res.record.level.impact_w - 4.0) < 0.5
        assert abs(res.record.drift_adjusted.impact_w - 4.0) < 0.8
        assert res.record.target_counters["tgt_wake_s"] > 0.0

        # Also exercise CLI entrypoint JSON output.
        out_json = tmp_path / "record.json"
        rc = impact_cli.main(
            [
                "--socket",
                daemon.socket_path,
                "run",
                "--model",
                str(model_path),
                "--pre-s",
                "0.08",
                "--post-s",
                "0.08",
                "--cgroup-path",
                str(fake_cg),
                "--guard-check-s",
                "0",
                "--output",
                str(out_json),
                "--",
                sys.executable,
                "-c",
                "import time; time.sleep(0.08)",
            ]
        )
        assert rc == 0
        parsed = json.loads(capsys.readouterr().out)
        assert parsed["validity"] == "VALID"
        assert parsed["exit_code"] == 0
        assert out_json.is_file()
    finally:
        daemon.close()


def test_huber_irls_resists_calibration_spike_and_explained_drift_stays_valid():
    pts = _calibration_bank()
    # Inject a corrupted +25 W transient desktop spike near (100 Hz, 0.15)
    pts.append(CalibrationPoint(wake_s=110.0, cpu_frac=0.14, pkg_w=35.0, label="spike"))
    model = LocalKnnBackgroundModel(k=6).fit(pts)
    truth = _synthetic_host_curve(100.0, 0.15)
    pred = model.predict(RestFeatures(wake_s=100.0, cpu_frac=0.15))
    assert abs(pred.predicted_w - truth) < 1.2

    # Explained background shift with intact pre/post anchor should stay VALID (no false divergence)
    est = ImpactEstimator(model=model, anchor_gap_tol_w=0.8, divergence_tol_w=0.75)
    bg_pre = RestFeatures(wake_s=50.0, cpu_frac=0.05)
    bg_during = RestFeatures(wake_s=1000.0, cpu_frac=0.35)
    obs = RunObservation(
        run_id="explained-drift",
        target_duration_s=5.0,
        target_pkg_w=_synthetic_host_curve(1000.0, 0.35) + 2.0,
        during_rest=bg_during,
        pre=BackgroundSlice(pkg_w=_synthetic_host_curve(50.0, 0.05), duration_s=3.0, rest=bg_pre),
        post=BackgroundSlice(pkg_w=_synthetic_host_curve(50.0, 0.05), duration_s=3.0, rest=bg_pre),
    )
    rec = est.estimate(obs)
    assert rec.validity == ValidityStatus.VALID
    assert "level_drift_divergence" not in rec.reasons
    assert abs(rec.drift_adjusted.impact_w - 2.0) < 1.0


def test_interval_average_overlap_integration():
    from pywattch._messages import RawSample, RawSampleBatch, SourceDescriptor
    from pywattch.impact.runner import SourceMap, extract_interval_slice_metrics

    cpu = SourceDescriptor(
        local_source_id=1,
        source_uid="apple-powermetrics://local/cpu/package/0/power",
        node_id="local",
        backend="apple-powermetrics",
        kind="CPU_POWER",
        unit="MILLIWATT",
        temporality="INTERVAL_AVERAGE",
        evidence_class="TOOL_DERIVED_ESTIMATE",
        source_path="cpu/package/0/power",
        clock_domain="monotonic",
        sampling_mode="POLLING",
        nominal_period_ns=500_000_000,
    )
    gpu = SourceDescriptor(
        local_source_id=2,
        source_uid="apple-powermetrics://local/gpu/0/power",
        node_id="local",
        backend="apple-powermetrics",
        kind="GPU_POWER",
        unit="MILLIWATT",
        temporality="INTERVAL_AVERAGE",
        evidence_class="TOOL_DERIVED_ESTIMATE",
        source_path="gpu/0/power",
        clock_domain="monotonic",
        sampling_mode="POLLING",
        nominal_period_ns=500_000_000,
    )
    el = SourceDescriptor(
        local_source_id=3,
        source_uid="apple-powermetrics://local/collector/powermetrics/frame/elapsed_ns",
        node_id="local",
        backend="apple-powermetrics",
        kind="SAMPLE_INTERVAL_DURATION",
        unit="NANOSECOND",
        temporality="DELTA",
        evidence_class="OS_TELEMETRY",
        source_path="collector/powermetrics/frame/elapsed_ns",
        clock_domain="monotonic",
        sampling_mode="POLLING",
    )
    smap = SourceMap.from_sources([cpu, gpu, el])
    assert smap.is_interval_power

    # Two 500 ms frames: [0.5s, 1.0s] at 6000 mW, [1.0s, 1.5s] at 10000 mW -> overlap [0.75s, 1.25s] = 8.0 W
    b1 = RawSampleBatch(
        "r", "local", 1,
        (RawSample(1, 0, 1_000_000_000, 6000.0), RawSample(2, 0, 1_000_000_000, 500.0), RawSample(3, 0, 1_000_000_000, 500_000_000)),
    )
    b2 = RawSampleBatch(
        "r", "local", 2,
        (RawSample(1, 1, 1_500_000_000, 10000.0), RawSample(2, 1, 1_500_000_000, 1500.0), RawSample(3, 1, 1_500_000_000, 500_000_000)),
    )
    sl = extract_interval_slice_metrics(
        [b1, b2], 750_000_000, 1_250_000_000, smap, os0=None, os1=None, subtract_target=False
    )
    assert abs(sl.pkg_w - 8.0) < 1e-6
    assert sl.gpu_w is not None and abs(sl.gpu_w - 1.0) < 1e-6


def test_cli_status_budget_and_abba_compare(tmp_path, capsys):
    import json
    import sys
    import time

    from conftest import FakeDaemon
    from pywattch.impact import cli as impact_cli

    descriptors = [
        {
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
        },
    ]
    t0 = time.monotonic()
    state = {"e_uj": 0.0, "last_t": t0}

    def value_fn(tick: int):
        now = time.monotonic()
        dt = max(0.0, now - state["last_t"])
        # During window (every 4th tick in each capture), add +5 W over 10 W baseline
        phase = tick % 5
        power_w = 15.0 if phase == 3 else 10.0
        state["e_uj"] += power_w * dt * 1e6
        state["last_t"] = now
        return [(1, {"type": "f64", "value": state["e_uj"]})]

    model_path = tmp_path / "host_model.json"
    LocalKnnBackgroundModel(k=5).fit(_calibration_bank()).save(model_path)

    daemon = FakeDaemon(descriptors=descriptors, value_fn=value_fn)
    try:
        # 1. status subcommand (JSON)
        rc = impact_cli.main(["--socket", daemon.socket_path, "status", "--model", str(model_path)])
        assert rc == 0
        st = json.loads(capsys.readouterr().out)
        assert st["schema_version"] == 1
        assert st["daemon"]["connected"] is True
        assert st["model"]["exists"] is True

        # 2. run with --budget-j (exceeded -> exit 1) & --format text
        rc_over = impact_cli.main(
            [
                "--socket",
                daemon.socket_path,
                "run",
                "--no-model",
                "--pre-s",
                "0.05",
                "--post-s",
                "0.05",
                "--guard-check-s",
                "0",
                "--budget-j",
                "0.01",
                "--format",
                "text",
                "--",
                sys.executable,
                "-c",
                "import time; time.sleep(0.08)",
            ]
        )
        assert rc_over == 1
        txt = capsys.readouterr().out
        assert "OVER BUDGET" in txt
        assert "level (A):" in txt

        # 3. compare ABBA subcommand (4 runs: a, b, b, a)
        rc_cmp = impact_cli.main(
            [
                "--socket",
                daemon.socket_path,
                "compare",
                "--no-model",
                "--repeats",
                "1",
                "--pre-s",
                "0.04",
                "--post-s",
                "0.04",
                "--cmd-a",
                f"{sys.executable} -c 'import time; time.sleep(0.05)'",
                "--cmd-b",
                f"{sys.executable} -c 'import time; time.sleep(0.05)'",
            ]
        )
        assert rc_cmp == 0
        cmp_out = json.loads(capsys.readouterr().out)
        assert cmp_out["schema_version"] == 1
        assert cmp_out["design"] == "ABBA"
        assert [r["arm"] for r in cmp_out["runs"]] == ["a", "b", "b", "a"]
        assert cmp_out["summary"]["a"]["count"] == 2
        assert cmp_out["summary"]["b"]["count"] == 2
    finally:
        daemon.close()


def _noisy_calibration_bank(noise_w: float = 1.5) -> list[CalibrationPoint]:
    """Calibration bank whose points alternate +/- `noise_w` around the host curve."""
    return [
        CalibrationPoint(
            wake_s=p.wake_s,
            cpu_frac=p.cpu_frac,
            pkg_w=p.pkg_w + (noise_w if i % 2 == 0 else -noise_w),
            label=p.label,
        )
        for i, p in enumerate(_calibration_bank())
    ]


def test_divergence_within_model_uncertainty_is_degraded():
    # A model-driven correction that is not clearly larger than the model's own local
    # uncertainty must not pass as VALID just because the model produced it.
    model = LocalKnnBackgroundModel(k=6).fit(_noisy_calibration_bank())
    est = ImpactEstimator(model=model, anchor_gap_tol_w=0.8, divergence_tol_w=0.75)
    bg_pre = RestFeatures(wake_s=50.0, cpu_frac=0.05)
    obs = RunObservation(
        run_id="weakly-explained-drift",
        target_duration_s=5.0,
        target_pkg_w=_synthetic_host_curve(100.0, 0.15) + 2.0,
        during_rest=RestFeatures(wake_s=100.0, cpu_frac=0.15),
        pre=BackgroundSlice(pkg_w=_synthetic_host_curve(50.0, 0.05), duration_s=3.0, rest=bg_pre),
        post=BackgroundSlice(pkg_w=_synthetic_host_curve(50.0, 0.05), duration_s=3.0, rest=bg_pre),
    )
    rec = est.estimate(obs)
    div_w = abs(rec.drift_adjusted.impact_w - rec.level.impact_w)
    local_std_w = model.predict(obs.during_rest).local_std_w
    assert rec.in_calibrated_range
    assert div_w > 0.75  # the two estimates disagree by more than the tolerance
    assert div_w < 2.0 * local_std_w  # ... by less than twice the model's local uncertainty
    assert "level_drift_divergence" in rec.reasons
    assert rec.validity == ValidityStatus.DEGRADED


def test_anchor_outside_calibrated_range_falls_back_to_level():
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model)
    obs = RunObservation(
        run_id="ood-anchor",
        target_duration_s=10.0,
        target_pkg_w=12.0,
        during_rest=RestFeatures(wake_s=100.0, cpu_frac=0.10),
        pre=BackgroundSlice(pkg_w=40.0, duration_s=5.0, rest=RestFeatures(wake_s=100.0, cpu_frac=9.0)),
    )
    rec = est.estimate(obs)
    assert rec.in_calibrated_range  # the during-window state itself is calibrated
    assert "anchor_out_of_calibrated_range" in rec.reasons
    assert rec.validity == ValidityStatus.DEGRADED
    assert rec.drift_adjusted.baseline_w == rec.level.baseline_w


def test_target_not_isolated_falls_back_to_level():
    # Without per-target counters the "rest" features still contain the target itself, so the
    # model would explain the target's own power away as background.
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model)
    bg = RestFeatures(wake_s=100.0, cpu_frac=0.10)
    bg_w = _synthetic_host_curve(100.0, 0.10)
    obs = RunObservation(
        run_id="no-cgroup",
        target_duration_s=10.0,
        target_pkg_w=_synthetic_host_curve(300.0, 0.35),
        during_rest=RestFeatures(wake_s=300.0, cpu_frac=0.35),  # system-wide, target included
        pre=BackgroundSlice(pkg_w=bg_w, duration_s=5.0, rest=bg),
        post=BackgroundSlice(pkg_w=bg_w, duration_s=5.0, rest=bg),
        target_isolated=False,
    )
    rec = est.estimate(obs)
    assert "target_not_isolated" in rec.reasons
    assert rec.validity == ValidityStatus.DEGRADED
    assert rec.drift_adjusted.baseline_w == rec.level.baseline_w
    assert abs(rec.drift_adjusted.impact_w - rec.level.impact_w) < 1e-9


def _cumulative_desc(sid: int, path: str, unit: str = "COUNTER", kind: str = "OTHER"):
    from pywattch._messages import SourceDescriptor

    return SourceDescriptor(
        local_source_id=sid,
        source_uid=f"fake://n/{path}",
        node_id="n",
        backend="fake",
        kind=kind,
        unit=unit,
        temporality="CUMULATIVE",
        evidence_class="OS_TELEMETRY",
        source_path=path,
        clock_domain="monotonic",
        sampling_mode="POLLING",
    )


def test_slice_metrics_report_whether_target_was_subtracted():
    from pywattch._messages import RawSample, RawSampleBatch
    from pywattch.impact.runner import SourceMap, extract_slice_metrics

    pkg = _cumulative_desc(1, "cpu/package/0/energy", "MICROJOULE", "CPU_PACKAGE_ENERGY")
    sched = _cumulative_desc(2, "scheduler/schedstat/cpu_time_ns", "NANOSECOND")
    sys_sw = _cumulative_desc(3, "system/scheduler/voluntary_switches")
    cg_cpu = _cumulative_desc(10, "cgroup/cpu/usage_ns", "NANOSECOND")
    cg_sw = _cumulative_desc(11, "cgroup/scheduler/voluntary_switches")

    def batch(seq: int, t_ns: int, e_uj: float, cpu_ns: int, sw: int, with_cgroup: bool):
        samples = [
            RawSample(1, seq, t_ns, e_uj),
            RawSample(2, seq, t_ns, cpu_ns),
            RawSample(3, seq, t_ns, sw),
        ]
        if with_cgroup:
            samples += [RawSample(10, seq, t_ns, cpu_ns // 2), RawSample(11, seq, t_ns, sw // 2)]
        return RawSampleBatch("r", "n", seq, tuple(samples))

    # No per-target counters (no cgroup): "rest" is the whole system, target included.
    smap = SourceMap.from_sources([pkg, sched, sys_sw], n_cpus=4)
    sl = extract_slice_metrics(
        batch(0, 0, 0.0, 0, 0, False),
        batch(1, 1_000_000_000, 10e6, 400_000_000, 1000, False),
        smap,
        subtract_target=True,
    )
    assert sl.target_subtracted is False
    assert sl.rest_wake_s == sl.sys_wake_s

    # Per-target counters present: target removed from the rest features.
    smap_cg = SourceMap.from_sources([pkg, sched, sys_sw, cg_cpu, cg_sw], n_cpus=4)
    sl_cg = extract_slice_metrics(
        batch(0, 0, 0.0, 0, 0, True),
        batch(1, 1_000_000_000, 10e6, 400_000_000, 1000, True),
        smap_cg,
        subtract_target=True,
    )
    assert sl_cg.target_subtracted is True
    assert abs(sl_cg.rest_wake_s - 500.0) < 1e-6

    # Background-only slices have nothing to subtract.
    sl_bg = extract_slice_metrics(
        batch(0, 0, 0.0, 0, 0, False),
        batch(1, 1_000_000_000, 10e6, 400_000_000, 1000, False),
        smap,
        subtract_target=False,
    )
    assert sl_bg.target_subtracted is True


def test_model_fit_is_idempotent_on_noisy_calibration():
    pts = _noisy_calibration_bank()
    model = LocalKnnBackgroundModel(k=6).fit(pts)
    first = (model.loo_mae_w, model.loo_med_ae_w, model.loo_rmse_w)
    assert model.loo_med_ae_w > 0.5  # regime where the Huber threshold depends on the LOO error
    model.fit(pts)
    assert (model.loo_mae_w, model.loo_med_ae_w, model.loo_rmse_w) == first


def test_model_digest_covers_ood_parameters_and_algorithm(monkeypatch):
    from pywattch.impact import model as model_mod

    pts = _calibration_bank()
    base = LocalKnnBackgroundModel(k=5).fit(pts)
    for kwargs in (
        {"k": 7},
        {"cpu_weight": 3.0},
        {"bandwidth": 0.75},
        {"local_ridge": 0.30},
        {"cpu_log_scale": 0.02},
        {"ood_quantile": 0.95},
        {"ood_quantile_mult": 3.0},
        {"min_ood_threshold": 3.0},
    ):
        alt = LocalKnnBackgroundModel(**({"k": 5} | kwargs)).fit(pts)
        assert alt.model_digest != base.model_digest, f"digest unchanged for {kwargs}"

    assert base.to_dict()["algorithm"] == model_mod.MODEL_ALGORITHM
    monkeypatch.setattr(model_mod, "MODEL_ALGORITHM", "some-other-predictor")
    assert LocalKnnBackgroundModel(k=5).fit(pts).model_digest != base.model_digest


def test_calibration_workers_release_inherited_cpu_pinning(monkeypatch, tmp_path):
    # A caller pinned to one CPU (as wattch-lab experiments are) must not stack every
    # calibration worker on that CPU.
    import os

    from pywattch.impact import runner as runner_mod

    calls: list[tuple[int, set[int]]] = []
    monkeypatch.setattr(runner_mod, "_ONLINE_CPUS_PATH", tmp_path / "missing-online")
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(
        os, "sched_setaffinity", lambda pid, cpus: calls.append((pid, set(cpus))), raising=False
    )
    runner_mod._release_cpu_pinning()
    assert calls == [(0, {0, 1, 2, 3})]

    # Non-contiguous online CPU sets (e.g. SMT disabled or cpuset) must be parsed accurately.
    online_file = tmp_path / "online"
    online_file.write_text("0-1,4,6-7\n", encoding="utf-8")
    monkeypatch.setattr(runner_mod, "_ONLINE_CPUS_PATH", online_file)
    runner_mod._release_cpu_pinning()
    assert calls[-1] == (0, {0, 1, 4, 6, 7})


def test_predict_rejects_missing_required_feature_and_estimator_degrades():
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    assert model.use_cpu_frac is True
    with pytest.raises(ValueError, match="cpu_frac"):
        model.predict(RestFeatures(wake_s=100.0, cpu_frac=None))

    est = ImpactEstimator(model=model)
    bg_w = _synthetic_host_curve(100.0, 0.10)
    obs = RunObservation(
        run_id="missing-cpu-frac",
        target_duration_s=5.0,
        target_pkg_w=bg_w + 3.0,
        during_rest=RestFeatures(wake_s=100.0, cpu_frac=None),
        pre=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=RestFeatures(wake_s=100.0, cpu_frac=0.10)),
        post=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=RestFeatures(wake_s=100.0, cpu_frac=0.10)),
    )
    rec = est.estimate(obs)
    assert rec.validity == ValidityStatus.DEGRADED
    assert "missing_model_features" in rec.reasons
    assert rec.drift_adjusted.baseline_w == rec.level.baseline_w


def test_unisolated_without_anchor_is_invalid():
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model)
    obs = RunObservation(
        run_id="unisolated-unanchored",
        target_duration_s=5.0,
        target_pkg_w=_synthetic_host_curve(300.0, 0.35),
        during_rest=RestFeatures(wake_s=300.0, cpu_frac=0.35),
        pre=None,
        post=None,
        target_isolated=False,
    )
    rec = est.estimate(obs)
    assert rec.validity == ValidityStatus.INVALID
    assert "target_not_isolated" in rec.reasons
    assert "no_baseline_available" in rec.reasons
    assert rec.drift_adjusted.impact_w is None


def test_single_sided_anchor_divergence_is_degraded():
    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model, anchor_gap_tol_w=0.8, divergence_tol_w=0.75)
    bg_pre = RestFeatures(wake_s=50.0, cpu_frac=0.05)
    bg_during = RestFeatures(wake_s=1000.0, cpu_frac=0.35)
    obs = RunObservation(
        run_id="single-sided-drift",
        target_duration_s=5.0,
        target_pkg_w=_synthetic_host_curve(1000.0, 0.35) + 2.0,
        during_rest=bg_during,
        pre=BackgroundSlice(pkg_w=_synthetic_host_curve(50.0, 0.05), duration_s=3.0, rest=bg_pre),
        post=None,
    )
    rec = est.estimate(obs)
    assert "level_drift_divergence" in rec.reasons
    assert rec.validity == ValidityStatus.DEGRADED


def test_proc_mode_switch_counters_mark_target_not_isolated():
    from pywattch._messages import RawSample, RawSampleBatch, SourceDescriptor
    from pywattch.impact.runner import SourceMap, extract_slice_metrics

    pkg = _cumulative_desc(1, "cpu/package/0/energy", "MICROJOULE", "CPU_PACKAGE_ENERGY")
    sched = _cumulative_desc(2, "scheduler/schedstat/cpu_time_ns", "NANOSECOND")
    sys_sw = SourceDescriptor(
        local_source_id=3,
        source_uid="linux-cgroup://n/system/scheduler/voluntary_switches",
        node_id="n",
        backend="linux-cgroup",
        kind="CONTEXT_SWITCH_COUNTER",
        unit="COUNTER",
        temporality="CUMULATIVE",
        evidence_class="OS_TELEMETRY",
        source_path="system/scheduler/voluntary_switches",
        clock_domain="monotonic",
        sampling_mode="POLLING",
        labels={"scope": "system", "switch_mode": "proc"},
    )
    cg_cpu = _cumulative_desc(10, "cgroup/cpu/usage_ns", "NANOSECOND")
    cg_sw = _cumulative_desc(11, "cgroup/scheduler/voluntary_switches")
    smap = SourceMap.from_sources([pkg, sched, sys_sw, cg_cpu, cg_sw], n_cpus=4)

    b0 = RawSampleBatch(
        "r",
        "n",
        0,
        (
            RawSample(1, 0, 0, 0.0),
            RawSample(2, 0, 0, 0),
            RawSample(3, 0, 0, 0),
            RawSample(10, 0, 0, 0),
            RawSample(11, 0, 0, 0),
        ),
    )
    b1 = RawSampleBatch(
        "r",
        "n",
        1,
        (
            RawSample(1, 1, 1_000_000_000, 10e6),
            RawSample(2, 1, 1_000_000_000, 400_000_000),
            RawSample(3, 1, 1_000_000_000, 1000),
            RawSample(10, 1, 1_000_000_000, 200_000_000),
            RawSample(11, 1, 1_000_000_000, 400),
        ),
    )
    sl = extract_slice_metrics(b0, b1, smap, subtract_target=True)
    assert sl.target_subtracted is False


def test_cli_summarize_arm_excludes_invalid_and_failed_exits():
    from pywattch.impact import cli as impact_cli

    model = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    est = ImpactEstimator(model=model)
    bg = RestFeatures(wake_s=100.0, cpu_frac=0.10)
    bg_w = _synthetic_host_curve(100.0, 0.10)
    good = est.estimate(
        RunObservation(
            run_id="good",
            target_duration_s=5.0,
            target_pkg_w=bg_w + 4.0,
            during_rest=bg,
            pre=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=bg),
            post=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=bg),
        )
    )
    invalid = est.estimate(
        RunObservation(
            run_id="bad-wrap",
            target_duration_s=5.0,
            target_pkg_w=bg_w + 50.0,
            during_rest=bg,
            pre=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=bg),
            post=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=bg),
            wrap_discontinuous=True,
        )
    )
    crashed = est.estimate(
        RunObservation(
            run_id="crashed",
            target_duration_s=5.0,
            target_pkg_w=bg_w + 99.0,
            during_rest=bg,
            pre=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=bg),
            post=BackgroundSlice(pkg_w=bg_w, duration_s=3.0, rest=bg),
        )
    )
    summary = impact_cli._summarize_arm([(good, 0), (invalid, 0), (crashed, 1)])
    assert summary["count"] == 3
    assert summary["usable_count"] == 1
    assert summary["invalid_count"] == 1
    assert summary["failed_exit_count"] == 1
    assert abs(summary["impact_w"] - 4.0) < 1e-3


def test_light_regime_isolated_from_multicore_turbo_cliff():
    # Mirrors real unpinned Rocket Lake calibration where multi-core 100%-duty Turbo
    # points (cpu4-d100 = 97.5 W) and low-duty multi-core points (cpu8-d50 = 25.7 W)
    # coexist at high cpu_frac alongside quiet 3.4 W idle and 9.8 W wake-up regimes.
    pts = [
        CalibrationPoint(59.2, 3.46, 0.0006, label="idle-1"),
        CalibrationPoint(61.2, 3.42, 0.0006, label="idle-2"),
        CalibrationPoint(69.1, 3.44, 0.0007, label="wake-10"),
        CalibrationPoint(109.1, 3.54, 0.0008, label="wake-50"),
        CalibrationPoint(256.1, 4.18, 0.0019, label="wake-200"),
        CalibrationPoint(601.6, 9.33, 0.0037, label="wake-600"),
        CalibrationPoint(1423.0, 9.80, 0.0018, label="wake-1500"),
        CalibrationPoint(2769.1, 9.78, 0.0038, label="wake-3000"),
        CalibrationPoint(100.6, 4.00, 0.0040, label="cpu1-d05-w50"),
        CalibrationPoint(157.2, 4.91, 0.0104, label="cpu1-d15-w100"),
        CalibrationPoint(157.4, 5.97, 0.0196, label="cpu1-d30-w100"),
        CalibrationPoint(198.1, 7.32, 0.0318, label="cpu1-d50-w100"),
        CalibrationPoint(991.2, 12.01, 0.0308, label="cpu1-d50-w1000"),
        CalibrationPoint(56.4, 42.42, 0.0578, label="cpu1-d100"),
        CalibrationPoint(431.3, 7.60, 0.0335, label="cpu2-d25-w200"),
        CalibrationPoint(452.4, 37.29, 0.0624, label="cpu2-d50-w200"),
        CalibrationPoint(56.9, 66.28, 0.1221, label="cpu2-d100"),
        CalibrationPoint(823.3, 9.27, 0.0657, label="cpu4-d25-w200"),
        CalibrationPoint(850.5, 54.31, 0.1246, label="cpu4-d50-w200"),
        CalibrationPoint(68.4, 97.53, 0.2510, label="cpu4-d100"),
        CalibrationPoint(876.8, 25.74, 0.2500, label="cpu8-d50-w100"),
        CalibrationPoint(61.2, 3.42, 0.0006, label="idle-3"),
    ]
    model = LocalKnnBackgroundModel().fit(pts)

    # Light idle state must not be biased or uncertainty-inflated by 42-97 W Turbo points.
    idle_pred = model.predict(RestFeatures(wake_s=60.0, cpu_frac=0.0006))
    assert abs(idle_pred.predicted_w - 3.44) < 0.25
    assert idle_pred.local_std_w < 0.50

    # Extreme 1M/s pipe workload must be flagged OOD rather than absorbed by an inflated threshold.
    pipe_pred = model.predict(RestFeatures(wake_s=1_000_000.0, cpu_frac=0.0002))
    assert not pipe_pred.in_range

    # Step-up background shift (idle -> sqlite1k -> sqlite1k) must resolve cleanly as VALID.
    est = ImpactEstimator(model=model)
    obs = RunObservation(
        run_id="step-up-stay",
        target_duration_s=12.0,
        target_pkg_w=9.52,
        during_rest=RestFeatures(wake_s=1128.0, cpu_frac=0.0056),
        pre=BackgroundSlice(pkg_w=3.25, duration_s=4.0, rest=RestFeatures(wake_s=60.0, cpu_frac=0.0006)),
        post=BackgroundSlice(pkg_w=9.36, duration_s=4.0, rest=RestFeatures(wake_s=1128.0, cpu_frac=0.0056)),
    )
    rec = est.estimate(obs)
    assert rec.validity == ValidityStatus.VALID
    assert abs(rec.drift_adjusted.impact_w - 0.10) < 0.40


def test_extract_slice_metrics_prefers_schedstat_and_falls_back_to_sys_cpu_usage_ns():
    from pywattch._messages import RawSample, RawSampleBatch
    from pywattch.impact.runner import SourceMap, extract_slice_metrics

    pkg = _cumulative_desc(1, "cpu/package/0/energy", "MICROJOULE", "CPU_PACKAGE_ENERGY")
    sched = _cumulative_desc(2, "scheduler/schedstat/cpu_time_ns", "NANOSECOND")
    sys_cg = _cumulative_desc(3, "system/cpu/usage_ns", "NANOSECOND")
    tgt_cg = _cumulative_desc(4, "cgroup/cpu/usage_ns", "NANOSECOND")
    sys_sw = _cumulative_desc(5, "system/scheduler/voluntary_switches")

    # 1. When both `/proc/schedstat` and root `cpu.stat` (`system/cpu/usage_ns`) are present,
    #    prefer clock-measured `/proc/schedstat` (immune to periodic tick-aliasing in root
    #    `kcpustat`), falling back to `system/cpu/usage_ns` only when schedstat is unavailable.
    smap_both = SourceMap.from_sources([pkg, sched, sys_cg, tgt_cg, sys_sw], n_cpus=16)
    b0 = RawSampleBatch(
        "r",
        "n",
        0,
        (
            RawSample(1, 0, 0, 1_000_000),
            RawSample(2, 0, 0, 10_000_000_000),
            RawSample(3, 0, 0, 10_000_000_000),
            RawSample(4, 0, 0, 1_000_000_000),
            RawSample(5, 0, 0, 100),
        ),
    )
    b1 = RawSampleBatch(
        "r",
        "n",
        1,
        (
            RawSample(1, 1, 1_000_000_000, 101_000_000),
            RawSample(2, 1, 1_000_000_000, 12_500_000_000),  # 2.5 cores via schedstat
            RawSample(3, 1, 1_000_000_000, 15_000_000_000),  # 5.0 cores via root cpu.stat
            RawSample(4, 1, 1_000_000_000, 2_000_000_000),   # 1.0 core target
            RawSample(5, 1, 1_000_000_000, 200),
        ),
    )
    sl_both = extract_slice_metrics(b0, b1, smap_both, subtract_target=True)
    assert sl_both.sys_cpu_frac is not None and abs(sl_both.sys_cpu_frac - 2.5 / 16.0) < 1e-6
    assert sl_both.rest_cpu_frac is not None and abs(sl_both.rest_cpu_frac - 1.5 / 16.0) < 1e-6

    # 2. When `/proc/schedstat` is unavailable, fall back cleanly to `system/cpu/usage_ns`.
    smap_fallback = SourceMap.from_sources([pkg, sys_cg, tgt_cg], n_cpus=16)
    b0_fb = RawSampleBatch(
        "r",
        "n",
        0,
        (
            RawSample(1, 0, 0, 1_000_000),
            RawSample(3, 0, 0, 10_000_000_000),
            RawSample(4, 0, 0, 1_000_000_000),
        ),
    )
    b1_fb = RawSampleBatch(
        "r",
        "n",
        1,
        (
            RawSample(1, 1, 1_000_000_000, 101_000_000),
            RawSample(3, 1, 1_000_000_000, 15_000_000_000),
            RawSample(4, 1, 1_000_000_000, 2_000_000_000),
        ),
    )
    sl_fb = extract_slice_metrics(b0_fb, b1_fb, smap_fallback, subtract_target=True)
    assert sl_fb.sys_cpu_frac is not None and abs(sl_fb.sys_cpu_frac - 5.0 / 16.0) < 1e-6
    assert sl_fb.rest_cpu_frac is not None and abs(sl_fb.rest_cpu_frac - 4.0 / 16.0) < 1e-6


def test_event_process_waiter_slices_and_reaps_cleanly():
    import select
    import subprocess
    import sys
    from pywattch.impact.runner import _EventProcessWaiter

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.18)"])
    with _EventProcessWaiter(proc) as waiter:
        assert waiter.wait_slice(0.03) is False
        assert waiter.wait_exit() == 0
    assert proc.returncode == 0

    # Verify POLLNVAL / POLLERR on pidfd falls back to thread_event without blocking proc.wait()
    class _FakePoller:
        def poll(self, _ms):
            return [(99, select.POLLNVAL)]

    proc2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.12)"])
    try:
        waiter2 = _EventProcessWaiter(proc2)
        waiter2._poller = _FakePoller()
        waiter2._pidfd = None
        assert waiter2.wait_slice(0.02) is False  # did NOT block until exit
        assert waiter2.backend == "thread_event"
        assert waiter2.wait_exit() == 0
        waiter2.close()
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait()


def test_multimodal_duplicate_feature_split_triggers_abstention_and_loo_coverage():
    import json

    # 3-vs-1 30 W split at identical (wake_s=1000, cpu_frac=0.25): weighted-median MAD alone
    # stays < 5 W, so local_tail_w must catch the minority mode in both estimator & LOO coverage.
    pts = [
        CalibrationPoint(wake_s=60.0, cpu_frac=0.0005, pkg_w=3.4, label="idle-1"),
        CalibrationPoint(wake_s=65.0, cpu_frac=0.0006, pkg_w=3.45, label="idle-2"),
        CalibrationPoint(wake_s=100.0, cpu_frac=0.001, pkg_w=3.6, label="wake-50"),
        CalibrationPoint(wake_s=200.0, cpu_frac=0.010, pkg_w=4.8, label="cpu1-d15"),
        CalibrationPoint(wake_s=200.0, cpu_frac=0.020, pkg_w=5.8, label="cpu1-d30"),
        CalibrationPoint(wake_s=1000.0, cpu_frac=0.25, pkg_w=89.0, label="hi-1"),
        CalibrationPoint(wake_s=1000.0, cpu_frac=0.25, pkg_w=89.1, label="hi-2"),
        CalibrationPoint(wake_s=1000.0, cpu_frac=0.25, pkg_w=89.2, label="hi-3"),
        CalibrationPoint(wake_s=1000.0, cpu_frac=0.25, pkg_w=59.0, label="hi-split"),
    ]
    model = LocalKnnBackgroundModel(k=6).fit(pts)
    pr = model.predict(RestFeatures(wake_s=1000.0, cpu_frac=0.25))
    assert pr.local_tail_w > 20.0

    cov_list = model.band_coverage(max_local_std_w=5.0)
    # Must serialize as strict RFC 8259 JSON (no Infinity/NaN)
    json.dumps(cov_list, allow_nan=False)
    cov = {row["band"]: row for row in cov_list}
    assert cov["idle_light"]["coverage"] == 1.0
    assert cov["multi_core"]["coverage"] == 0.0

    est = ImpactEstimator(model=model, max_local_std_w=5.0)
    obs_unanchored = RunObservation(
        run_id="split-unanchored",
        target_duration_s=2.0,
        target_pkg_w=95.0,
        during_rest=RestFeatures(wake_s=1000.0, cpu_frac=0.25),
    )
    rec_u = est.estimate(obs_unanchored)
    assert rec_u.validity == ValidityStatus.INVALID
    assert "calibration_high_variance" in rec_u.reasons
    assert rec_u.drift_adjusted.impact_w is None

    obs_anchored = RunObservation(
        run_id="split-anchored",
        target_duration_s=2.0,
        target_pkg_w=95.0,
        during_rest=RestFeatures(wake_s=1000.0, cpu_frac=0.25),
        pre=BackgroundSlice(pkg_w=89.0, duration_s=2.0, rest=RestFeatures(wake_s=1000.0, cpu_frac=0.25)),
        post=BackgroundSlice(pkg_w=89.0, duration_s=2.0, rest=RestFeatures(wake_s=1000.0, cpu_frac=0.25)),
    )
    rec_a = est.estimate(obs_anchored)
    assert rec_a.validity == ValidityStatus.DEGRADED
    assert "calibration_high_variance" in rec_a.reasons
    assert rec_a.drift_adjusted.baseline_w == rec_a.level.baseline_w


def test_required_static_source_ids_excludes_unused_sysfs_sources():
    from pywattch.impact.runner import SourceMap

    pkg = _cumulative_desc(1, "cpu/package/0/energy", "MICROJOULE", "CPU_PACKAGE_ENERGY")
    sched = _cumulative_desc(2, "scheduler/schedstat/cpu_time_ns", "NANOSECOND")
    sys_cpu = _cumulative_desc(3, "system/cpu/usage_ns", "NANOSECOND")
    ctxt = _cumulative_desc(4, "scheduler/context_switches", "COUNTER")
    freq = _cumulative_desc(5, "cpu/0/frequency", "HERTZ", "P_STATE_FREQUENCY")
    cstate = _cumulative_desc(6, "cpu/0/cstate/0/usage", "COUNTER", "WAKEUP_COUNTER")
    thermal = _cumulative_desc(7, "thermal/thermal_zone0/temperature", "CELSIUS", "OTHER")

    smap = SourceMap.from_sources([pkg, sched, sys_cpu, ctxt, freq, cstate, thermal], n_cpus=4)
    minimal = smap.required_static_source_ids()
    assert minimal == [1, 2, 3, 4]
    assert 5 not in minimal
    assert 6 not in minimal
    assert 7 not in minimal
    assert smap.required_static_source_ids(include_cstate_usage=True) == [1, 2, 3, 4, 6]


def test_short_command_retries_throttled_exit_event_read(monkeypatch):
    import sys
    from types import SimpleNamespace
    from pywattch._messages import Event, EventRead, RawSample, RawSampleBatch, RecordEventAck
    from pywattch.impact import runner as runner_mod
    from pywattch.impact.runner import ImpactRunner

    pkg = _cumulative_desc(1, "cpu/package/0/energy", "MICROJOULE", "CPU_PACKAGE_ENERGY")
    sched = _cumulative_desc(2, "scheduler/schedstat/cpu_time_ns", "NANOSECOND")
    ctxt = _cumulative_desc(3, "scheduler/context_switches", "COUNTER")

    events_seen: list[tuple[str, str]] = []
    source_ids_passed: list[object] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs):
            self.sources = [pkg, sched, ctxt]
            self._on_raw = None
            self._seq = 0
            self._t_ns = 1_000_000_000

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def start_capture(self, run_id, *, source_ids=None, on_raw_batch=None, **_kwargs):
            source_ids_passed.append(source_ids)
            self._on_raw = on_raw_batch
            self._emit()
            return SimpleNamespace(event_reads=True, dynamic_sources=())

        def _emit(self):
            self._seq += 1
            self._t_ns += 50_000_000
            b = RawSampleBatch(
                "r",
                "n",
                self._seq,
                (
                    RawSample(1, self._seq, self._t_ns, float(self._seq * 1_000_000)),
                    RawSample(2, self._seq, self._t_ns, self._seq * 1_000_000),
                    RawSample(3, self._seq, self._t_ns, self._seq * 100),
                ),
            )
            self._on_raw(b)
            return self._seq

        def record_event(self, run_id, event_id, kind, *_a, **_kw):
            events_seen.append((event_id, kind))
            # Throttle the first TARGET_EXIT read (simulating sub-10ms `/bin/true`)
            if event_id == "target-exit":
                return RecordEventAck(Event(event_id, run_id, "n", self._t_ns, kind, {}, read=None))
            seq = self._emit()
            return RecordEventAck(
                Event(
                    event_id,
                    run_id,
                    "n",
                    self._t_ns,
                    kind,
                    {},
                    read=EventRead(seq, self._t_ns, self._t_ns + 1000),
                )
            )

        def stop_capture(self, _run_id):
            return SimpleNamespace(), []

    monkeypatch.setattr(runner_mod, "WattchClient", FakeClient)
    monkeypatch.setattr(runner_mod, "_try_create_transient_cgroup", lambda _rid: None)
    runner = ImpactRunner(socket_path="/tmp/fake.sock", estimator=ImpactEstimator())
    res = runner.run_command([sys.executable, "-c", "pass"], pre_s=0.0, post_s=0.0, guard_check_s=None)
    assert res.exit_code == 0
    assert res.during_metrics.duration_s > 0.0
    assert source_ids_passed == [[1, 2, 3]]
    assert ("target-exit", "TARGET_EXIT") in events_seen
    assert ("target-exit-r1", "TARGET_EXIT") in events_seen


def test_cli_compare_rejects_failed_workloads_and_excludes_invalid(monkeypatch, capsys):
    import json
    from types import SimpleNamespace
    from pywattch.impact import cli as cli_mod
    from pywattch.impact.schema import EstimatePair, ImpactRecord, ValidityStatus

    def _mk_rec(rid, imp_j, validity=ValidityStatus.VALID):
        pair = EstimatePair(baseline_w=3.0, impact_w=imp_j / 2.0, impact_j=imp_j, uncertainty_w=0.1)
        return ImpactRecord(
            run_id=rid,
            boundary="pkg",
            claim_wording="ok",
            duration_s=2.0,
            measured_pkg_w=3.0 + imp_j / 2.0,
            measured_pkg_j=6.0 + imp_j,
            level=pair,
            drift_adjusted=pair,
            validity=validity,
            reasons=[] if validity == ValidityStatus.VALID else ["wrap_discontinuous"],
            anchor_w=0.0,
            raw_anchor_gap_w=0.0,
            model_anchor_gap_w=0.0,
            ood_distance=0.1,
            ood_threshold=3.0,
            in_calibrated_range=True,
            estimator_version="0.4.2",
            model_digest="abc",
            observer_cost_w=0.0,
            target_counters={},
        )

    # Case 1: Candidate B exits non-zero -> comparison_valid=False, delta suppressed, rc=2
    seq_fail = iter([
        SimpleNamespace(record=_mk_rec("a1", 10.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("b1", 1.0), exit_code=1),
        SimpleNamespace(record=_mk_rec("b2", 1.0), exit_code=1),
        SimpleNamespace(record=_mk_rec("a2", 10.0), exit_code=0),
    ])

    class FakeRunner:
        def __init__(self, **_kw):
            pass

        def run_command(self, *_a, **_kw):
            return next(seq_fail)

    monkeypatch.setattr(cli_mod, "ImpactRunner", FakeRunner)
    rc = cli_mod.main(["compare", "--cmd-a", "true", "--cmd-b", "false", "--no-model", "--format", "json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["comparison_valid"] is False
    assert "workload_failed_exit" in out["comparison_reasons"]
    assert out["delta"]["impact_j"] is None
    assert out["summary"]["b"]["failed_exit_count"] == 2

    # Case 2: 2 ABBA blocks where block 2 has one INVALID run -> entire incomplete block 2
    # is excluded so temporal drift in block 2 (100 J) cannot skew the balanced delta (-2 J).
    seq_inv = iter([
        SimpleNamespace(record=_mk_rec("a1", 10.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("b1", 8.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("b2", 8.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("a2", 10.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("a3", 100.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("b3", 98.0), exit_code=0),
        SimpleNamespace(record=_mk_rec("b4", 999.0, ValidityStatus.INVALID), exit_code=0),
        SimpleNamespace(record=_mk_rec("a4", 100.0), exit_code=0),
    ])

    class FakeRunnerInv:
        def __init__(self, **_kw):
            pass

        def run_command(self, *_a, **_kw):
            return next(seq_inv)

    monkeypatch.setattr(cli_mod, "ImpactRunner", FakeRunnerInv)
    rc2 = cli_mod.main(
        ["compare", "--repeats", "2", "--cmd-a", "true", "--cmd-b", "true", "--no-model", "--format", "json"]
    )
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert out2["comparison_valid"] is True
    assert "invalid_measurements_excluded" in out2["comparison_reasons"]
    assert "incomplete_abba_blocks_excluded" in out2["comparison_reasons"]
    assert out2["summary"]["a"]["impact_j"] == 10.0
    assert out2["summary"]["b"]["impact_j"] == 8.0
    assert out2["delta"]["impact_j"] == -2.0
    assert out2["delta"]["total_pairs"] == 2
    assert out2["delta"]["b_lower_pairs"] == 2

    # Case 3: Single ABBA block with one INVALID run under strong drift (A=[10,100], B=[8,INVALID])
    # leaves 0 complete balanced blocks -> comparison_valid=False, delta suppressed, rc=2.
    seq_unbal = iter([
        SimpleNamespace(record=_mk_rec("a1", 10.0, ValidityStatus.VALID), exit_code=0),
        SimpleNamespace(record=_mk_rec("b1", 8.0, ValidityStatus.VALID), exit_code=0),
        SimpleNamespace(record=_mk_rec("b2", 999.0, ValidityStatus.INVALID), exit_code=0),
        SimpleNamespace(record=_mk_rec("a2", 100.0, ValidityStatus.VALID), exit_code=0),
    ])

    class FakeRunnerUnbal:
        def __init__(self, **_kw):
            pass

        def run_command(self, *_a, **_kw):
            return next(seq_unbal)

    monkeypatch.setattr(cli_mod, "ImpactRunner", FakeRunnerUnbal)
    rc3 = cli_mod.main(["compare", "--cmd-a", "true", "--cmd-b", "true", "--no-model", "--format", "json"])
    out3 = json.loads(capsys.readouterr().out)
    assert rc3 == 2
    assert out3["comparison_valid"] is False
    assert "invalid_measurements_excluded" in out3["comparison_reasons"]
    assert "insufficient_balanced_blocks" in out3["comparison_reasons"]
    assert out3["delta"]["total_pairs"] == 0
    assert out3["delta"]["impact_j"] is None
    assert out3["delta"]["impact_w"] is None
    assert out3["delta"]["pct_change_j"] is None


def test_runner_rejects_unenterable_explicit_cgroup(tmp_path, monkeypatch):
    import os
    import sys
    from pywattch.impact import runner as runner_mod
    from pywattch._messages import SourceDescriptor

    ro_cg = tmp_path / "ro-leaf"
    ro_cg.mkdir()
    procs = ro_cg / "cgroup.procs"
    procs.write_text("", encoding="utf-8")
    procs.chmod(0o444)
    procs_resolved = str(procs.resolve())
    monkeypatch.setattr(os, "access", lambda p, mode: False if str(p) == procs_resolved else True)

    class FakeClient:
        def __init__(self, *_a, **_kw):
            self.sources = [
                SourceDescriptor(
                    local_source_id=1,
                    source_uid="f://pkg",
                    node_id="n",
                    backend="linux-rapl",
                    kind="CPU_PACKAGE_ENERGY",
                    unit="MICROJOULE",
                    temporality="CUMULATIVE",
                    evidence_class="DIRECT_MEASUREMENT",
                    source_path="cpu/package/0/energy",
                    clock_domain="monotonic",
                    sampling_mode="POLLING",
                )
            ]

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def start_capture(self, *_a, **_kw):
            raise AssertionError("start_capture must not be called for an unenterable explicit cgroup")

    monkeypatch.setattr(runner_mod, "WattchClient", FakeClient)
    runner = runner_mod.ImpactRunner(socket_path="/tmp/fake.sock", estimator=ImpactEstimator())
    try:
        with pytest.raises(PermissionError, match="cannot be entered"):
            runner.run_command(
                [sys.executable, "-c", "pass"],
                pre_s=0.0,
                post_s=0.0,
                cgroup_path=str(ro_cg),
                guard_check_s=None,
            )
    finally:
        procs.chmod(0o644)


def test_cli_run_budget_rejects_failed_workload(monkeypatch, capsys):
    import json
    from types import SimpleNamespace
    from pywattch.impact import cli as cli_mod
    from pywattch.impact.schema import EstimatePair, ImpactRecord, ValidityStatus

    def _mk_rec(imp_j, validity=ValidityStatus.VALID):
        pair = EstimatePair(baseline_w=3.0, impact_w=imp_j / 2.0, impact_j=imp_j, uncertainty_w=0.1)
        return ImpactRecord(
            run_id="r-budget",
            boundary="pkg",
            claim_wording="ok",
            duration_s=2.0,
            measured_pkg_w=3.0 + imp_j / 2.0,
            measured_pkg_j=6.0 + imp_j,
            level=pair,
            drift_adjusted=pair,
            validity=validity,
            reasons=[] if validity == ValidityStatus.VALID else ["wrap_discontinuous"],
            anchor_w=0.0,
            raw_anchor_gap_w=0.0,
            model_anchor_gap_w=0.0,
            ood_distance=0.1,
            ood_threshold=3.0,
            in_calibrated_range=True,
            estimator_version="0.4.2",
            model_digest="abc",
            observer_cost_w=0.0,
            target_counters={},
        )

    # Non-zero target exit under budget must NOT pass the budget gate
    class FakeRunnerFail:
        def __init__(self, **_kw):
            pass

        def run_command(self, *_a, **_kw):
            return SimpleNamespace(record=_mk_rec(1.0), exit_code=1, cgroup_path=None)

    monkeypatch.setattr(cli_mod, "ImpactRunner", FakeRunnerFail)
    rc_fail = cli_mod.main(["run", "--no-model", "--budget-j", "10.0", "--format", "json", "--", "false"])
    out_fail = json.loads(capsys.readouterr().out)
    assert rc_fail == 2
    assert out_fail["budget_passed"] is False
    assert out_fail["budget_reason"] == "workload_failed_exit"
    assert out_fail["exit_code"] == 1

    # Successful exit under budget passes
    class FakeRunnerOk:
        def __init__(self, **_kw):
            pass

        def run_command(self, *_a, **_kw):
            return SimpleNamespace(record=_mk_rec(4.0), exit_code=0, cgroup_path=None)

    monkeypatch.setattr(cli_mod, "ImpactRunner", FakeRunnerOk)
    rc_ok = cli_mod.main(["run", "--no-model", "--budget-j", "10.0", "--format", "json", "--", "true"])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert out_ok["budget_passed"] is True
    assert "budget_reason" not in out_ok

    # Text formatting prints FAIL reason instead of OVER BUDGET on failed exit
    monkeypatch.setattr(cli_mod, "ImpactRunner", FakeRunnerFail)
    rc_txt = cli_mod.main(["run", "--no-model", "--budget-j", "10.0", "--format", "text", "--", "false"])
    txt = capsys.readouterr().out
    assert rc_txt == 2
    assert "FAIL (workload_failed_exit)" in txt


def test_extract_slice_metrics_joule_2_neg_32_and_unknown_unit():
    from pywattch._messages import RawSample, RawSampleBatch, SourceDescriptor
    from pywattch.impact.runner import SourceMap, extract_slice_metrics

    perf_pkg = SourceDescriptor(
        local_source_id=1,
        source_uid="perf://pkg0",
        node_id="n",
        backend="linux-perf-rapl",
        kind="CPU_PACKAGE_ENERGY",
        unit="JOULE_2_NEG_32",
        temporality="CUMULATIVE",
        evidence_class="DIRECT_MEASUREMENT",
        source_path="cpu/package/0/energy",
        clock_domain="monotonic",
        sampling_mode="POLLING",
    )
    smap = SourceMap.from_sources([perf_pkg], n_cpus=4)
    b0 = RawSampleBatch("r", "n", 1, (RawSample(1, 1, 0, 0),))
    # Exactly 2^32 fixed-point counts over 1.0 s == 1.0 W (not 4,294,967,296 W)
    b1 = RawSampleBatch("r", "n", 2, (RawSample(1, 2, 1_000_000_000, 1 << 32),))
    sl = extract_slice_metrics(b0, b1, smap, subtract_target=False)
    assert abs(sl.pkg_w - 1.0) < 1e-9

    bad_pkg = SourceDescriptor(
        local_source_id=1,
        source_uid="bad://pkg0",
        node_id="n",
        backend="fake",
        kind="CPU_PACKAGE_ENERGY",
        unit="FOOT_POUND",
        temporality="CUMULATIVE",
        evidence_class="DIRECT_MEASUREMENT",
        source_path="cpu/package/0/energy",
        clock_domain="monotonic",
        sampling_mode="POLLING",
    )
    bad_smap = SourceMap.from_sources([bad_pkg], n_cpus=4)
    with pytest.raises(ValueError, match="unsupported package energy unit"):
        extract_slice_metrics(b0, b1, bad_smap, subtract_target=False)


def test_transient_cgroup_is_exclusive_and_unique(tmp_path, monkeypatch):
    from pathlib import Path
    from pywattch.impact import runner as runner_mod

    monkeypatch.setattr(runner_mod, "CGROUP_ROOT", tmp_path)
    orig_mkdir = Path.mkdir

    def _fake_cgroup_mkdir(self, mode=0o777, parents=False, exist_ok=False):
        orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)
        if self.parent == tmp_path:
            (self / "cpu.stat").write_text("usage_usec 0\n", encoding="utf-8")
            (self / "cgroup.procs").write_text("", encoding="utf-8")

    monkeypatch.setattr(Path, "mkdir", _fake_cgroup_mkdir)
    # Concurrent calls with identical run_id ("cmp-01-a") must allocate distinct directories.
    cg1 = runner_mod._try_create_transient_cgroup("cmp-01-a")
    cg2 = runner_mod._try_create_transient_cgroup("cmp-01-a")
    assert cg1 is not None and cg2 is not None
    assert cg1 != cg2
    assert cg1.is_dir() and cg2.is_dir()

    # Pre-existing directory with colliding name must never be adopted (exist_ok=False).
    fixed_uuid = type("U", (), {"hex": "deadbeef0000"})()
    monkeypatch.setattr(runner_mod.uuid, "uuid4", lambda: fixed_uuid)
    cg3 = runner_mod._try_create_transient_cgroup("cmp-01-a")
    assert cg3 is not None
    cg4 = runner_mod._try_create_transient_cgroup("cmp-01-a")
    assert cg4 is None


def test_interval_slice_rejects_non_overlapping_stale_samples():
    from pywattch._messages import RawSample, RawSampleBatch, SourceDescriptor
    from pywattch.impact.runner import SourceMap, extract_interval_slice_metrics

    cpu = SourceDescriptor(
        local_source_id=1,
        source_uid="apple-powermetrics://local/cpu/package/0/power",
        node_id="local",
        backend="apple-powermetrics",
        kind="CPU_POWER",
        unit="MILLIWATT",
        temporality="INTERVAL_AVERAGE",
        evidence_class="DIRECT_MEASUREMENT",
        source_path="cpu/package/0/power",
        clock_domain="monotonic",
        sampling_mode="POLLING",
        nominal_period_ns=500_000_000,
    )
    elapsed = SourceDescriptor(
        local_source_id=2,
        source_uid="apple-powermetrics://local/elapsed",
        node_id="local",
        backend="apple-powermetrics",
        kind="OTHER",
        unit="NANOSECOND",
        temporality="INTERVAL_AVERAGE",
        evidence_class="DIRECT_MEASUREMENT",
        source_path="system/elapsed_ns",
        clock_domain="monotonic",
        sampling_mode="POLLING",
    )
    smap = SourceMap.from_sources([cpu, elapsed], n_cpus=4)
    # Single stale sample ending at t=1.0 s does not overlap window [100 s, 101 s].
    stale = RawSampleBatch(
        "r",
        "local",
        1,
        (RawSample(1, 1, 1_000_000_000, 5000.0), RawSample(2, 1, 1_000_000_000, 500_000_000)),
    )
    with pytest.raises(RuntimeError, match="no overlapping INTERVAL_AVERAGE"):
        extract_interval_slice_metrics(
            [stale],
            100_000_000_000,
            101_000_000_000,
            smap,
            os0=None,
            os1=None,
            subtract_target=False,
        )


def test_post_anchor_omitted_when_target_descendants_remain_active(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from pywattch._messages import Event, EventRead, RawSample, RawSampleBatch, RecordEventAck, SourceDescriptor
    from pywattch.impact import runner as runner_mod

    fake_cg = tmp_path / "leaf-desc"
    fake_cg.mkdir()
    (fake_cg / "cgroup.procs").write_text("", encoding="utf-8")

    # Simulate a surviving descendant in the cgroup burning CPU + power during the post window.
    descs = [
        SourceDescriptor(1, "f://pkg", "n", "linux-rapl", "CPU_PACKAGE_ENERGY", "MICROJOULE", "CUMULATIVE", "DIRECT_MEASUREMENT", "cpu/package/0/energy", "monotonic", "POLLING"),
        SourceDescriptor(2, "f://sched", "n", "linux-os", "OTHER", "NANOSECOND", "CUMULATIVE", "OS_TELEMETRY", "scheduler/schedstat/cpu_time_ns", "monotonic", "POLLING"),
        SourceDescriptor(10, "f://cgcpu", "n", "linux-cgroup", "OTHER", "NANOSECOND", "CUMULATIVE", "OS_TELEMETRY", "cgroup/cpu/usage_ns", "monotonic", "POLLING"),
        SourceDescriptor(11, "f://cgsw", "n", "linux-cgroup", "OTHER", "COUNTER", "CUMULATIVE", "OS_TELEMETRY", "cgroup/scheduler/voluntary_switches", "monotonic", "POLLING"),
        SourceDescriptor(12, "f://syssw", "n", "linux-cgroup", "OTHER", "COUNTER", "CUMULATIVE", "OS_TELEMETRY", "system/scheduler/voluntary_switches", "monotonic", "POLLING"),
    ]

    class FakeClient:
        def __init__(self, *_a, **_kw):
            self.sources = list(descs)
            self._seq = 0
            self._on_raw = None

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def start_capture(self, *_a, on_raw_batch=None, **_kw):
            self._on_raw = on_raw_batch
            return SimpleNamespace(event_reads=True)

        def record_event(self, run_id, event_id, kind, *_a, **_kw):
            self._seq += 1
            # 1=PRE_START (0s), 2=SPAWN (1s, 10W), 3=EXIT (2s, 14W), 4=RECOVERY_END (3s, 14W with surviving cg activity!)
            t_ns = self._seq * 1_000_000_000
            pkg_uj = {1: 0.0, 2: 10e6, 3: 24e6, 4: 38e6}[self._seq]
            cg_ns = {1: 0, 2: 0, 3: 500_000_000, 4: 1_000_000_000}[self._seq]
            sched_ns = {1: 0, 2: 100_000_000, 3: 700_000_000, 4: 1_300_000_000}[self._seq]
            cg_sw = {1: 0, 2: 0, 3: 200, 4: 400}[self._seq]
            sys_sw = {1: 0, 2: 50, 3: 300, 4: 550}[self._seq]
            b = RawSampleBatch(
                run_id,
                "n",
                self._seq,
                (
                    RawSample(1, self._seq, t_ns, pkg_uj),
                    RawSample(2, self._seq, t_ns, sched_ns),
                    RawSample(10, self._seq, t_ns, cg_ns),
                    RawSample(11, self._seq, t_ns, cg_sw),
                    RawSample(12, self._seq, t_ns, sys_sw),
                ),
            )
            self._on_raw(b)
            return RecordEventAck(Event(event_id, run_id, "n", t_ns, kind, {}, read=EventRead(self._seq, t_ns, t_ns + 1000)))

        def stop_capture(self, _rid):
            return SimpleNamespace(), []

    monkeypatch.setattr(runner_mod, "WattchClient", FakeClient)
    runner = runner_mod.ImpactRunner(socket_path="/tmp/fake.sock", estimator=ImpactEstimator())
    res = runner.run_command(
        [sys.executable, "-c", "pass"],
        pre_s=0.02,
        post_s=0.02,
        cgroup_path=str(fake_cg),
        guard_check_s=None,
    )
    # Contaminated post anchor (14 W from surviving child) must be excluded, keeping clean pre baseline (10 W) -> impact ~4 W.
    assert res.post_metrics is None
    assert abs(res.record.level.baseline_w - 10.0) < 1e-6
    assert abs(res.record.level.impact_w - 4.0) < 1e-6


def test_multimodal_spread_checks_ties_beyond_k():
    # 12 idle points (5 W) + 12 identical-feature points at 15 W + 12 at 35 W (total 24 ties > k=10).
    pts = [CalibrationPoint(wake_s=5.0, pkg_w=5.0, cpu_frac=0.001, label=f"idle-{i}") for i in range(12)]
    pts += [CalibrationPoint(wake_s=500.0, pkg_w=15.0, cpu_frac=0.25, label=f"lo-{i}") for i in range(12)]
    pts += [CalibrationPoint(wake_s=500.0, pkg_w=35.0, cpu_frac=0.25, label=f"hi-{i}") for i in range(12)]
    model = LocalKnnBackgroundModel(k=10).fit(pts)
    pred = model.predict(RestFeatures(wake_s=500.0, cpu_frac=0.25))
    assert pred.local_tail_w >= 10.0

    est = ImpactEstimator(model=model, max_local_std_w=5.0)
    obs = RunObservation(
        run_id="tie-multimodal",
        target_duration_s=1.0,
        target_pkg_w=40.0,
        during_rest=RestFeatures(wake_s=500.0, cpu_frac=0.25),
        pre=BackgroundSlice(pkg_w=5.0, duration_s=1.0, rest=RestFeatures(wake_s=5.0, cpu_frac=0.001)),
        post=BackgroundSlice(pkg_w=5.0, duration_s=1.0, rest=RestFeatures(wake_s=5.0, cpu_frac=0.001)),
    )
    rec = est.estimate(obs)
    assert rec.validity == ValidityStatus.DEGRADED
    assert "calibration_high_variance" in rec.reasons


def test_transient_cgroup_falls_back_to_delegated_current_cgroup(tmp_path, monkeypatch):
    from pathlib import Path
    from pywattch.impact import runner as runner_mod

    # Parent (/sys/fs/cgroup/user.slice) is unwritable, but current delegated cgroup
    # (/sys/fs/cgroup/user.slice/delegated) IS writable.
    parent_dir = tmp_path / "user.slice"
    delegated_dir = parent_dir / "delegated"
    delegated_dir.mkdir(parents=True)
    fake_proc_cg = tmp_path / "self_cgroup"
    fake_proc_cg.write_text("0::/user.slice/delegated\n", encoding="utf-8")

    monkeypatch.setattr(runner_mod, "CGROUP_ROOT", tmp_path)
    orig_path_cls = Path
    orig_mkdir = Path.mkdir

    def _fake_mkdir(self, mode=0o777, parents=False, exist_ok=False):
        if self.parent in (parent_dir, tmp_path):
            raise PermissionError("admin-owned parent")
        orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)
        if self.parent == delegated_dir:
            (self / "cpu.stat").write_text("usage_usec 0\n", encoding="utf-8")
            (self / "cgroup.procs").write_text("", encoding="utf-8")

    monkeypatch.setattr(Path, "mkdir", _fake_mkdir)
    monkeypatch.setattr(
        runner_mod,
        "Path",
        lambda p: fake_proc_cg if str(p) == "/proc/self/cgroup" else orig_path_cls(p),
    )
    cg = runner_mod._try_create_transient_cgroup("deleg-run")
    assert cg is not None
    assert cg.parent == delegated_dir


def test_source_map_skips_nvidia_instant_gpu_power_on_cumulative_cpu_host():
    from pywattch._messages import SourceDescriptor
    from pywattch.impact.runner import SourceMap

    cpu = SourceDescriptor(
        local_source_id=1,
        source_uid="linux-rapl://rig/powercap/intel-rapl/0/energy",
        node_id="rig",
        backend="linux-rapl",
        kind="CPU_PACKAGE_ENERGY",
        unit="MICROJOULE",
        temporality="CUMULATIVE",
        evidence_class="RAW_HARDWARE_COUNTER",
        source_path="powercap/intel-rapl/0/energy",
        clock_domain="monotonic",
        sampling_mode="POLLED",
    )
    gpu_energy = SourceDescriptor(
        local_source_id=2,
        source_uid="nvidia-nvml://rig/gpu/0/energy",
        node_id="rig",
        backend="nvidia-nvml",
        kind="GPU_ENERGY",
        unit="MILLIJOULE",
        temporality="CUMULATIVE",
        evidence_class="RAW_SENSOR_READING",
        source_path="gpu/0/energy",
        clock_domain="monotonic",
        sampling_mode="POLLED",
    )
    gpu_power = SourceDescriptor(
        local_source_id=3,
        source_uid="nvidia-nvml://rig/gpu/0/power",
        node_id="rig",
        backend="nvidia-nvml",
        kind="GPU_POWER",
        unit="MILLIWATT",
        temporality="INSTANT",
        evidence_class="RAW_SENSOR_READING",
        source_path="gpu/0/power",
        clock_domain="monotonic",
        sampling_mode="POLLED",
    )
    smap = SourceMap.from_sources([cpu, gpu_energy, gpu_power])
    assert not smap.is_interval_power
    assert smap.gpu_power is None
    assert smap.required_static_source_ids() == [1]


def _interval_power_smap():
    from pywattch._messages import SourceDescriptor
    from pywattch.impact.runner import SourceMap

    cpu = SourceDescriptor(
        local_source_id=1,
        source_uid="apple-powermetrics://local/cpu/package/0/power",
        node_id="local",
        backend="apple-powermetrics",
        kind="CPU_POWER",
        unit="MILLIWATT",
        temporality="INTERVAL_AVERAGE",
        evidence_class="TOOL_DERIVED_ESTIMATE",
        source_path="cpu/package/0/power",
        clock_domain="monotonic",
        sampling_mode="POLLING",
        nominal_period_ns=500_000_000,
    )
    return SourceMap.from_sources([cpu])


def test_interval_slice_reports_power_coverage_and_estimator_rejects_gaps():
    from pywattch._messages import RawSample, RawSampleBatch
    from pywattch.impact.runner import MIN_POWER_COVERAGE, extract_interval_slice_metrics

    smap = _interval_power_smap()
    frames = [
        RawSampleBatch("r", "local", i, (RawSample(1, i, end_ns, 5000.0),))
        for i, end_ns in enumerate(range(1_000_000_000, 11_500_000_000, 500_000_000))
    ]

    # Contiguous 500 ms frames cover [0.5 s, 10.5 s] completely.
    full = extract_interval_slice_metrics(
        frames, 500_000_000, 10_500_000_000, smap, os0=None, os1=None, subtract_target=False
    )
    assert full.power_coverage == pytest.approx(1.0)

    # One 500 ms frame inside a 10 s window: 5 W is still its average, but 95 % of the
    # window has no power evidence, so the slice reports it instead of hiding it.
    partial = extract_interval_slice_metrics(
        frames[:1], 500_000_000, 10_500_000_000, smap, os0=None, os1=None, subtract_target=False
    )
    assert partial.pkg_w == pytest.approx(5.0)
    assert partial.power_coverage == pytest.approx(0.05)
    assert partial.power_coverage < MIN_POWER_COVERAGE

    est = ImpactEstimator(model=LocalKnnBackgroundModel(k=5).fit(_calibration_bank()))
    rec = est.estimate(
        RunObservation(
            run_id="power-gap",
            target_duration_s=10.0,
            target_pkg_w=5.0,
            during_rest=RestFeatures(wake_s=100.0, cpu_frac=0.1),
            pre=BackgroundSlice(pkg_w=4.0, duration_s=5.0, rest=RestFeatures(wake_s=100.0, cpu_frac=0.1)),
            power_coverage_gap=True,
        )
    )
    assert rec.validity == ValidityStatus.INVALID
    assert "power_coverage_gap" in rec.reasons


def test_model_digest_tolerates_missing_optional_features():
    # Same wake rate, one point without cpu_frac: sorting must not compare None with a number.
    model = LocalKnnBackgroundModel().fit(
        [CalibrationPoint(0.0, 5.0), CalibrationPoint(0.0, 6.0, cpu_frac=0.0)]
    )
    assert model.model_digest
    assert model.use_cpu_frac is False


def test_model_predictions_and_digest_ignore_calibration_point_order():
    a = CalibrationPoint(wake_s=10.0, pkg_w=5.0, cpu_frac=0.1)
    b = CalibrationPoint(wake_s=10.0, pkg_w=6.0, cpu_frac=0.1)
    c = CalibrationPoint(wake_s=100.0, pkg_w=20.0, cpu_frac=0.5)
    forward = LocalKnnBackgroundModel(k=1).fit([a, b, c])
    backward = LocalKnnBackgroundModel(k=1).fit([c, b, a])

    assert forward.model_digest == backward.model_digest
    query = RestFeatures(wake_s=10.0, cpu_frac=0.1)
    assert forward.predict(query).predicted_w == backward.predict(query).predicted_w
