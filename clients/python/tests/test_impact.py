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
    state = {"e_uj": 0.0, "last_t": t0, "phase": 0}

    def value_fn(tick: int):
        now = time.monotonic()
        dt = max(0.0, now - state["last_t"])
        # tick 0=start, 1=PRE_WINDOW_START, 2=TARGET_SPAWN, 3=TARGET_EXIT, 4=RECOVERY_END
        power_w = 14.0 if tick == 3 else 10.0
        state["e_uj"] += power_w * dt * 1e6
        state["last_t"] = now
        elapsed_ns = int((now - t0) * 1e9)
        cg_ns = int(0.5 * elapsed_ns) if tick >= 3 else 0
        cg_sw = 500 if tick >= 3 else 0
        sys_sw = int(100 * (now - t0)) + cg_sw
        return [
            (1, {"type": "f64", "value": state["e_uj"]}),
            (2, {"type": "i64", "value": int(0.2 * elapsed_ns) + cg_ns}),
            (10, {"type": "i64", "value": cg_ns}),
            (11, {"type": "i64", "value": cg_sw}),
            (12, {"type": "i64", "value": sys_sw}),
            (13, {"type": "i64", "value": 0}),
        ]

    model_path = tmp_path / "model.json"
    LocalKnnBackgroundModel(k=5).fit(_calibration_bank()).save(model_path)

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
            cgroup_path="/wattch-test/leaf",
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
                "/wattch-test/leaf",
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
    wider = LocalKnnBackgroundModel(k=5, min_ood_threshold=3.0).fit(pts)
    assert wider.model_digest != base.model_digest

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


def test_two_branch_turbo_split_and_anchor_resolution(tmp_path):
    # Smooth single-regime calibration bank must NOT split into two regimes.
    smooth = LocalKnnBackgroundModel(k=5).fit(_calibration_bank())
    assert not smooth.has_regimes

    # Bimodal Rocket Lake calibration bank (low-clock 800 MHz vs 4.7 GHz Turbo Boost).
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
        CalibrationPoint(876.8, 17.17, 0.2500, label="cpu8-d50-w100"),
        CalibrationPoint(61.2, 3.42, 0.0006, label="idle-3"),
    ]
    model = LocalKnnBackgroundModel().fit(pts)
    assert model.has_regimes
    assert model.single_loo_mae_w is not None and model.single_loo_mae_w > 8.0
    assert model.loo_mae_w is not None and model.loo_mae_w < 3.0

    # Serialization round-trip and fit() idempotency preserve regimes and digest.
    saved = tmp_path / "turbo_model.json"
    model.save(saved)
    reloaded = LocalKnnBackgroundModel.load(saved)
    assert reloaded.has_regimes
    assert reloaded.model_digest == model.model_digest
    assert reloaded.loo_mae_w == model.loo_mae_w

    est = ImpactEstimator(model=reloaded)

    # 1. Steady low-clock multi-core (cpu8-d50-w100 = 12.3 W) + 1-core Turbo target
    #    pulling shared package clock up to 107.4 W (+95.1 W true impact).
    #    Anchors pin the low-clock branch without ever using target-perturbed frequency.
    rec_lo = est.estimate(
        RunObservation(
            run_id="steady-low-clock",
            target_duration_s=5.0,
            target_pkg_w=107.41,
            during_rest=RestFeatures(wake_s=880.0, cpu_frac=0.254),
            pre=BackgroundSlice(pkg_w=12.32, duration_s=3.0, rest=RestFeatures(wake_s=880.0, cpu_frac=0.269)),
            post=BackgroundSlice(pkg_w=12.32, duration_s=3.0, rest=RestFeatures(wake_s=880.0, cpu_frac=0.269)),
        )
    )
    assert rec_lo.validity == ValidityStatus.VALID
    assert abs(rec_lo.drift_adjusted.impact_w - 95.09) < 1.5

    # 2. Identical cpu_frac (~0.064) on Turbo branch (cpu2-d50 = 40.5 W) vs low-clock (cpu4-d25 = 11.7 W).
    rec_hi = est.estimate(
        RunObservation(
            run_id="steady-turbo-pulsed",
            target_duration_s=5.0,
            target_pkg_w=55.48,
            during_rest=RestFeatures(wake_s=450.0, cpu_frac=0.0658),
            pre=BackgroundSlice(pkg_w=40.53, duration_s=3.0, rest=RestFeatures(wake_s=450.0, cpu_frac=0.0649)),
            post=BackgroundSlice(pkg_w=40.53, duration_s=3.0, rest=RestFeatures(wake_s=450.0, cpu_frac=0.0649)),
        )
    )
    assert rec_hi.validity == ValidityStatus.VALID
    assert abs(rec_hi.drift_adjusted.impact_w - 14.95) < 1.5

    # 2b. Steady 100%-busy Turbo (cpu2-d100) where a co-located target triggers +280/s
    #     kernel rcu_preempt wakeups in the root cgroup while rest_cpu_frac is unchanged:
    #     must stay anchored on `hi` without falsely degrading or shifting by -8 W.
    rec_rcu = est.estimate(
        RunObservation(
            run_id="steady-turbo-rcu-wakeups",
            target_duration_s=6.0,
            target_pkg_w=79.57,
            during_rest=RestFeatures(wake_s=337.5, cpu_frac=0.1256),
            pre=BackgroundSlice(pkg_w=66.47, duration_s=3.0, rest=RestFeatures(wake_s=56.0, cpu_frac=0.1251)),
            post=BackgroundSlice(pkg_w=66.47, duration_s=3.0, rest=RestFeatures(wake_s=56.0, cpu_frac=0.1251)),
        )
    )
    assert rec_rcu.validity == ValidityStatus.VALID
    assert "turbo_regime_ambiguous" not in rec_rcu.reasons
    assert abs(rec_rcu.drift_adjusted.impact_w - 13.10) < 0.6

    # 3. Cross-regime step-up-stay drift: cpu4-d25 (lo, 9.3 W) -> cpu4-d100 (hi, 97.5 W).
    rec_step = est.estimate(
        RunObservation(
            run_id="cross-regime-step",
            target_duration_s=5.0,
            target_pkg_w=112.6,
            during_rest=RestFeatures(wake_s=68.0, cpu_frac=0.251),
            pre=BackgroundSlice(pkg_w=9.3, duration_s=3.0, rest=RestFeatures(wake_s=823.0, cpu_frac=0.0657)),
            post=BackgroundSlice(pkg_w=97.5, duration_s=3.0, rest=RestFeatures(wake_s=68.0, cpu_frac=0.251)),
        )
    )
    assert rec_step.drift_adjusted.impact_w is not None
    assert abs(rec_step.drift_adjusted.impact_w - 15.1) < 3.0

    # 4. Transient jump into bimodal overlap (pre=post=idle, during=wake 600 & cpu_frac 0.07):
    #    neither anchor observed the transient workload, so estimator must degrade honestly.
    rec_amb = est.estimate(
        RunObservation(
            run_id="transient-bimodal-ambiguous",
            target_duration_s=5.0,
            target_pkg_w=45.0,
            during_rest=RestFeatures(wake_s=600.0, cpu_frac=0.070),
            pre=BackgroundSlice(pkg_w=3.45, duration_s=3.0, rest=RestFeatures(wake_s=60.0, cpu_frac=0.0006)),
            post=BackgroundSlice(pkg_w=3.45, duration_s=3.0, rest=RestFeatures(wake_s=60.0, cpu_frac=0.0006)),
        )
    )
    assert rec_amb.validity == ValidityStatus.DEGRADED
    assert "turbo_regime_ambiguous" in rec_amb.reasons
    assert rec_amb.drift_adjusted.uncertainty_w is not None and rec_amb.drift_adjusted.uncertainty_w >= 10.0

    # 5. Uncalibrated 2x heavy CPU load must still be flagged out_of_calibrated_range.
    rec_ood = est.estimate(
        RunObservation(
            run_id="uncalibrated-heavy",
            target_duration_s=5.0,
            target_pkg_w=180.0,
            during_rest=RestFeatures(wake_s=60.0, cpu_frac=0.50),
            pre=BackgroundSlice(pkg_w=3.45, duration_s=3.0, rest=RestFeatures(wake_s=60.0, cpu_frac=0.0006)),
            post=BackgroundSlice(pkg_w=3.45, duration_s=3.0, rest=RestFeatures(wake_s=60.0, cpu_frac=0.0006)),
        )
    )
    assert "out_of_calibrated_range" in rec_ood.reasons


def test_extract_slice_metrics_prefers_root_cgroup_cpu_usage_ns():
    from pywattch._messages import RawSample, RawSampleBatch
    from pywattch.impact.runner import SourceMap, extract_slice_metrics

    pkg = _cumulative_desc(1, "cpu/package/0/energy", "MICROJOULE", "CPU_PACKAGE_ENERGY")
    sched = _cumulative_desc(2, "scheduler/schedstat/cpu_time_ns", "NANOSECOND")
    sys_cg = _cumulative_desc(3, "system/cpu/usage_ns", "NANOSECOND")
    tgt_cg = _cumulative_desc(4, "cgroup/cpu/usage_ns", "NANOSECOND")
    smap = SourceMap.from_sources([pkg, sched, sys_cg, tgt_cg], n_cpus=16)

    # Simulate stale schedstat (2.0 cores) alongside live-flushed root cgroup cpu.stat (5.0 cores)
    # and target cgroup (1.0 core) over a 1.0 s window -> true rest = 4.0 / 16 = 0.25.
    b0 = RawSampleBatch(
        "r",
        "n",
        0,
        (
            RawSample(1, 0, 0, 1_000_000),
            RawSample(2, 0, 0, 10_000_000_000),
            RawSample(3, 0, 0, 10_000_000_000),
            RawSample(4, 0, 0, 1_000_000_000),
        ),
    )
    b1 = RawSampleBatch(
        "r",
        "n",
        1,
        (
            RawSample(1, 1, 1_000_000_000, 101_000_000),
            RawSample(2, 1, 1_000_000_000, 12_000_000_000),
            RawSample(3, 1, 1_000_000_000, 15_000_000_000),
            RawSample(4, 1, 1_000_000_000, 2_000_000_000),
        ),
    )
    sl = extract_slice_metrics(b0, b1, smap, subtract_target=True)
    assert sl.sys_cpu_frac is not None and abs(sl.sys_cpu_frac - 5.0 / 16.0) < 1e-6
    assert sl.rest_cpu_frac is not None and abs(sl.rest_cpu_frac - 4.0 / 16.0) < 1e-6

    # On high-frequency periodic sub-4 ms bursts (mean burst < 5 ms per switch, e.g. 1000 Hz
    # sqlite1k where 250 Hz tick-sampled root cpu.stat can phase-lock/alias), must prefer
    # exact clock-measured /proc/schedstat instead of aliased root cpu.stat.
    sys_sw = _cumulative_desc(5, "system/scheduler/voluntary_switches")
    smap_sw = SourceMap.from_sources([pkg, sched, sys_cg, tgt_cg, sys_sw], n_cpus=16)
    b0_sq = RawSampleBatch(
        "r",
        "n",
        0,
        (
            RawSample(1, 0, 0, 1_000_000),
            RawSample(2, 0, 0, 10_000_000_000),
            RawSample(3, 0, 0, 10_000_000_000),
            RawSample(4, 0, 0, 1_000_000_000),
            RawSample(5, 0, 0, 500),
        ),
    )
    b1_sq = RawSampleBatch(
        "r",
        "n",
        1,
        (
            RawSample(1, 1, 1_000_000_000, 10_000_000),
            # Exact schedstat = 0.104 cores (0.0065 frac); tick-aliased root cpu.stat = 0.67 cores (0.0419)
            RawSample(2, 1, 1_000_000_000, 10_104_000_000),
            RawSample(3, 1, 1_000_000_000, 10_670_000_000),
            RawSample(4, 1, 1_000_000_000, 1_000_000_000),
            RawSample(5, 1, 1_000_000_000, 1550),  # 1050 switches/s -> burst = 0.64 ms < 5 ms
        ),
    )
    sl_sq = extract_slice_metrics(b0_sq, b1_sq, smap_sw, subtract_target=False)
    assert sl_sq.sys_cpu_frac is not None and abs(sl_sq.sys_cpu_frac - 0.104 / 16.0) < 1e-6
