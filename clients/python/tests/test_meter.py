import time

import pytest

from pywattch import EnergyContext, EnergyMeter, WattchError, measure_energy
from pywattch.meter import cumulative_delta, trapezoidal_joules


class TestCumulativeDelta:
    def test_plain_delta(self):
        assert cumulative_delta(100.0, 350.0, max_value=1000.0) == 250.0

    def test_wrap_correction(self):
        # Counter wrapped: 950 -> 50 with max 1000 means 100 consumed.
        assert cumulative_delta(950.0, 50.0, max_value=1000.0) == pytest.approx(100.0)

    def test_backwards_without_max_value_raises(self):
        with pytest.raises(WattchError, match="wrap"):
            cumulative_delta(950.0, 50.0, max_value=None)


class TestTrapezoidalJoules:
    def test_constant_power(self):
        # 10 W for 1 second = 10 J.
        points = [(0, 10.0), (500_000_000, 10.0), (1_000_000_000, 10.0)]
        assert trapezoidal_joules(points) == pytest.approx(10.0)

    def test_ramp(self):
        # 0 -> 10 W over 1 s = 5 J.
        points = [(0, 0.0), (1_000_000_000, 10.0)]
        assert trapezoidal_joules(points) == pytest.approx(5.0)

    def test_too_few_points(self):
        assert trapezoidal_joules([(0, 10.0)]) == 0.0


class TestEnergyMeter:
    def test_multi_tag_trace(self, fake_daemon):
        meter = EnergyMeter(fake_daemon.socket_path, interval_ms=5)
        meter.start(tag="phase1")
        time.sleep(0.05)
        meter.record(tag="phase2")
        time.sleep(0.05)
        meter.stop()

        trace = meter.get_trace()
        assert [s.tag for s in trace] == ["phase1", "phase2"]
        for sample in trace:
            assert sample.duration_s > 0.02
            # The fake package counter advances 1000 uJ per 5ms tick, so each
            # ~50ms phase must see energy in the right ballpark.
            assert sample.energy["cpu/package/0/energy"] > 0
            assert sample.energy["cpu/package/0/dram/energy"] > 0
            # GPU instant power (10 W constant) integrates to roughly
            # 10 W x duration.
            gpu = sample.estimated_energy.get("gpu/0/power")
            assert gpu is not None and gpu > 0

        # Total equals the sum over phases (no double counting).
        assert trace.total_joules == pytest.approx(
            sum(s.total_joules for s in trace)
        )

    def test_meter_domains(self, fake_daemon):
        meter = EnergyMeter(fake_daemon.socket_path, interval_ms=5)
        meter.start()
        meter.stop()
        assert set(meter.domains) == {
            "cpu/package/0/energy",
            "cpu/package/0/dram/energy",
        }

    def test_trace_requires_stop(self, fake_daemon):
        meter = EnergyMeter(fake_daemon.socket_path, interval_ms=5)
        meter.start()
        try:
            with pytest.raises(WattchError, match="stop"):
                meter.get_trace()
        finally:
            meter.stop()

    def test_trace_to_dict_shape(self, fake_daemon):
        with EnergyMeter(fake_daemon.socket_path, interval_ms=5) as meter:
            time.sleep(0.03)
        data = meter.get_trace().to_dict()
        assert "total_joules" in data
        assert data["samples"][0].keys() == {
            "tag",
            "duration_s",
            "energy_joules",
            "estimated_energy_joules",
            "total_joules",
        }

    def test_instant_power_state_stays_constant_size(self, fake_daemon):
        meter = EnergyMeter(fake_daemon.socket_path, interval_ms=2)
        meter.start()
        time.sleep(0.1)
        with meter._lock:
            assert set(meter._instant_last) == {3}
            assert set(meter._instant_joules) == {3}
            assert meter._instant_joules[3] > 0
        meter.stop()

    def test_total_joules_excludes_nested_child_domains(self, fake_daemon):
        with EnergyMeter(fake_daemon.socket_path, interval_ms=5) as meter:
            time.sleep(0.04)
        sample = meter.get_trace()[0]
        assert sample.energy["cpu/package/0/energy"] > 0
        assert sample.energy["cpu/package/0/dram/energy"] > 0
        # DRAM is a child of package-0 and must not be double-counted in total_joules.
        assert sample.total_joules == pytest.approx(
            sample.energy["cpu/package/0/energy"]
        )

    def test_top_level_selection_avoids_duplicate_rapl_namespaces_and_psys(self):
        from pywattch._messages import SourceDescriptor
        from pywattch.meter import _select_top_level_cumulative_domains

        def desc(uid, path, kind, parent=None, namespace="intel-rapl"):
            return SourceDescriptor(
                local_source_id=1,
                source_uid=uid,
                node_id="n",
                backend="linux-rapl",
                kind=kind,
                unit="MICROJOULE",
                temporality="CUMULATIVE",
                evidence_class="RAW_HARDWARE_COUNTER",
                source_path=path,
                parent_source_uid=parent,
                clock_domain="monotonic",
                sampling_mode="POLLED",
                nominal_period_ns=None,
                max_value=262_143_328_850.0,
                resolution=1.0,
                labels={"driver_namespace": namespace},
            )

        selected = _select_top_level_cumulative_domains(
            [
                desc("rapl://n/intel-rapl:0", "powercap/intel-rapl/0/energy", "CPU_PACKAGE_ENERGY"),
                desc(
                    "rapl://n/intel-rapl:0:0",
                    "powercap/intel-rapl/0/0/energy",
                    "CPU_CORE_ENERGY",
                    parent="rapl://n/intel-rapl:0",
                ),
                desc("rapl://n/intel-rapl:1", "powercap/intel-rapl/1/energy", "PLATFORM_ENERGY"),
                desc(
                    "rapl://n/intel-rapl-mmio:0",
                    "powercap/intel-rapl-mmio/0/energy",
                    "CPU_PACKAGE_ENERGY",
                    namespace="intel-rapl-mmio",
                ),
            ]
        )
        assert selected == ("powercap/intel-rapl/0/energy",)


def test_child_only_capture_counts_the_child(fake_daemon):
    # Capturing only DRAM must not pick the (uncaptured) package as the
    # top-level domain and report 0 J.
    from conftest import DRAM_DESCRIPTOR

    meter = EnergyMeter(
        socket_path=fake_daemon.socket_path,
        interval_ms=5,
        source_ids=[DRAM_DESCRIPTOR["local_source_id"]],
    )
    meter.start(tag="dram-only")
    time.sleep(0.05)
    meter.stop()
    sample = meter.get_trace()[0]
    assert set(sample.energy) == {"cpu/package/0/dram/energy"}
    assert sample.energy["cpu/package/0/dram/energy"] > 0
    assert sample.total_joules == pytest.approx(
        sample.energy["cpu/package/0/dram/energy"]
    )


def test_empty_source_list_captures_and_totals_every_source(fake_daemon):
    # source_ids=[] means "all sources" for the daemon; the total must
    # still follow the top-level-domain rule instead of reporting 0 J.
    meter = EnergyMeter(
        socket_path=fake_daemon.socket_path, interval_ms=5, source_ids=[]
    )
    meter.start(tag="all")
    time.sleep(0.05)
    meter.stop()
    sample = meter.get_trace()[0]
    package = sample.energy["cpu/package/0/energy"]
    assert package > 0
    assert sample.total_joules == pytest.approx(package)


class TestDecoratorAndContext:
    def test_measure_energy_decorator_invokes_handler(self, fake_daemon):
        traces = []

        @measure_energy(handler=traces.append, socket_path=fake_daemon.socket_path, interval_ms=5)
        def busy():
            time.sleep(0.04)
            return 42

        assert busy() == 42
        assert len(traces) == 1
        sample = traces[0][0]
        assert sample.tag == "busy"
        assert sample.energy["cpu/package/0/energy"] > 0

    def test_energy_context_records_tags(self, fake_daemon):
        traces = []
        with EnergyContext(
            handler=traces.append,
            tag="setup",
            socket_path=fake_daemon.socket_path,
            interval_ms=5,
        ) as ctx:
            time.sleep(0.04)
            ctx.record(tag="work")
            time.sleep(0.04)

        assert [s.tag for s in traces[0]] == ["setup", "work"]


def test_cumulative_delta_uses_authoritative_multi_wrap_count():
    # 3 wraps across a 1_000_000 uJ counter: 3 * 1_000_000 + (200 - 900) = 2_999_300
    assert (
        cumulative_delta(
            900.0,
            200.0,
            1_000_000.0,
            wrap_count_start=1,
            wrap_count_end=4,
        )
        == 2_999_300.0
    )
    # Multiple wraps where end >= start still adds full wrap multiples.
    assert (
        cumulative_delta(
            100.0,
            500.0,
            1_000_000.0,
            wrap_count_start=0,
            wrap_count_end=2,
        )
        == 2_000_400.0
    )
    # Discontinuous wrap guard refuses to guess.
    with pytest.raises(WattchError, match="discontinuity"):
        cumulative_delta(
            100.0,
            500.0,
            1_000_000.0,
            wrap_count_start=0,
            wrap_count_end=0,
            wrap_discontinuous=True,
        )
    # Regression with unchanged wrap_count raises.
    with pytest.raises(WattchError, match="unchanged wrap_count"):
        cumulative_delta(
            500.0,
            100.0,
            1_000_000.0,
            wrap_count_start=2,
            wrap_count_end=2,
        )


def test_milestone_only_meter_captures_exact_boundaries_and_multi_wraps():
    from conftest import FakeDaemon, MICROJOULE_DESCRIPTOR

    # Three batches total: start (tick 0), record("phase2") (tick 1), stop (tick 2).
    # Simulate 2 hardware wraps between tick 0 and tick 1, and 0 wraps between tick 1 and tick 2.
    readings = [
        [(1, {"type": "i64", "value": 900_000}, {"wrap_count": 0})],
        [(1, {"type": "i64", "value": 100_000}, {"wrap_count": 2})],
        [(1, {"type": "i64", "value": 350_000}, {"wrap_count": 2})],
    ]

    def value_fn(tick: int):
        return readings[min(tick, len(readings) - 1)]

    daemon = FakeDaemon(descriptors=[MICROJOULE_DESCRIPTOR], value_fn=value_fn)
    try:
        meter = EnergyMeter(socket_path=daemon.socket_path, interval_ms=0)
        meter.start(tag="phase1")
        time.sleep(0.05)
        meter.record(tag="phase2")
        time.sleep(0.05)
        meter.stop()
        trace = meter.get_trace()
        assert len(trace) == 2
        # phase1: (2 - 0) * 1_000_000 + (100_000 - 900_000) = 1_200_000 uJ = 1.2 J
        assert trace[0].tag == "phase1"
        assert trace[0].total_joules == pytest.approx(1.2)
        # phase2: (2 - 2) * 1_000_000 + (350_000 - 100_000) = 250_000 uJ = 0.25 J
        assert trace[1].tag == "phase2"
        assert trace[1].total_joules == pytest.approx(0.25)
    finally:
        daemon.close()
