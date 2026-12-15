import re
import time

import pytest

from conftest import DRAM_DESCRIPTOR, MICROJOULE_DESCRIPTOR, FakeDaemon
from pywattch.errors import WattchError
from pywattch.profiler import (
    EnergyProfiler,
    FrameEnergy,
    attribute_energy,
    render_frame_tree,
)


def synthetic_tree() -> FrameEnergy:
    return FrameEnergy(
        function="main",
        location="app.py:1",
        time_s=1.0,
        self_time_s=0.0,
        children=[
            FrameEnergy(
                function="hot_loop", location="app.py:10", time_s=0.6, self_time_s=0.6
            ),
            FrameEnergy(
                function="io_wait", location="app.py:20", time_s=0.4, self_time_s=0.4
            ),
        ],
    )


class TestAttribution:
    def test_proportional_to_time_share(self):
        root = synthetic_tree()
        attribute_energy(root, total_joules=10.0)

        assert root.total_joules == pytest.approx(10.0)
        assert root.self_joules == pytest.approx(0.0)
        hot, io = root.children
        assert hot.total_joules == pytest.approx(6.0)
        assert hot.self_joules == pytest.approx(6.0)
        assert io.total_joules == pytest.approx(4.0)
        # Children account for everything the parent did not do itself.
        assert hot.total_joules + io.total_joules == pytest.approx(
            root.total_joules - root.self_joules
        )

    def test_zero_duration_attributes_nothing(self):
        root = FrameEnergy(function="f", location="x:1", time_s=0.0, self_time_s=0.0)
        attribute_energy(root, total_joules=5.0)
        assert root.total_joules == 0.0


class TestRenderTree:
    def test_renders_joules_and_percentages(self):
        root = synthetic_tree()
        attribute_energy(root, total_joules=10.0)
        text = render_frame_tree(root)
        lines = text.splitlines()
        assert "main" in lines[0] and "100.0%" in lines[0]
        # Children sorted by joules: hot_loop first.
        assert "hot_loop" in lines[1] and "60.0%" in lines[1]
        assert "io_wait" in lines[2] and "40.0%" in lines[2]

    def test_prunes_negligible_frames(self):
        root = synthetic_tree()
        root.children.append(
            FrameEnergy(function="noise", location="x:1", time_s=0.0001, self_time_s=0.0001)
        )
        root.time_s = 1.0001
        attribute_energy(root, total_joules=10.0)
        assert "noise" not in render_frame_tree(root, min_fraction=0.01)


def busy_wait(seconds: float) -> None:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        pass


class TestEnergyProfilerIntegration:
    def test_profiles_against_fake_daemon(self, fake_daemon):
        with EnergyProfiler(fake_daemon.socket_path, interval_ms=5) as ep:
            busy_wait(0.08)

        assert ep.total_joules > 0
        assert set(ep.energy_by_domain) == {
            "cpu/package/0/energy",
            "cpu/package/0/dram/energy",
        }
        assert ep.root.total_joules == pytest.approx(ep.total_joules)

        text = ep.render_text()
        assert "busy_wait" in text
        assert "time_share_estimate" in text

        report = ep.to_dict()
        assert report["attribution"] == "time_share_estimate"
        assert report["total_joules"] == pytest.approx(ep.total_joules)
        assert report["root"]["children"], "expected at least one profiled frame"

    def test_render_text_uses_pyinstrument_processing(self, fake_daemon):
        def spin():
            busy_wait(0.002)

        def many_calls():
            for _ in range(40):
                spin()

        with EnergyProfiler(fake_daemon.socket_path, interval_ms=5) as ep:
            many_calls()

        text = ep.render_text()
        # The raw tree has one `spin` row per sampled call; pyinstrument's
        # processors merge repeated calls into a single row.
        assert sum(" spin " in line for line in text.splitlines()) == 1
        # The banner names the caller, not pywattch's own module. (The tree
        # itself may show EnergyProfiler.__exit__ if a sample lands in it.)
        banner = next(line for line in text.splitlines() if "Profile at" in line)
        assert "test_profiler.py" in banner
        assert "pywattch" not in banner
        assert f"Energy: {ep.total_joules:.4f} J" in text

    def test_render_text_passes_console_options(self, fake_daemon):
        with EnergyProfiler(fake_daemon.socket_path, interval_ms=5) as ep:
            busy_wait(0.05)
        text = ep.render_text(time="percent_of_total")
        assert re.search(r"\d+\.\d% .*busy_wait", text)

    def test_render_text_before_a_run_raises(self, fake_daemon):
        ep = EnergyProfiler(fake_daemon.socket_path, interval_ms=5)
        with pytest.raises(WattchError, match="not finished a run"):
            ep.render_text()

    def test_nested_rapl_children_are_not_double_counted(self):
        # Package with core and DRAM children: the children's energy is
        # already inside the package counter.
        core = {
            **MICROJOULE_DESCRIPTOR,
            "local_source_id": 3,
            "source_uid": "fake://fake-node/cpu/package/0/core/energy",
            "kind": "CPU_CORE_ENERGY",
            "source_path": "cpu/package/0/core/energy",
            "parent_source_uid": MICROJOULE_DESCRIPTOR["source_uid"],
        }

        def value_fn(tick: int):
            return [
                (1, {"type": "i64", "value": 10_000 + 1_000 * tick}),
                (2, {"type": "i64", "value": 5_000 + 200 * tick}),
                (3, {"type": "i64", "value": 7_000 + 600 * tick}),
            ]

        daemon = FakeDaemon(
            descriptors=[MICROJOULE_DESCRIPTOR, DRAM_DESCRIPTOR, core],
            value_fn=value_fn,
        )
        try:
            with EnergyProfiler(daemon.socket_path, interval_ms=5) as ep:
                busy_wait(0.08)
        finally:
            daemon.close()

        by_domain = ep.energy_by_domain
        # Raw per-domain information keeps every domain.
        assert set(by_domain) == {
            "cpu/package/0/energy",
            "cpu/package/0/core/energy",
            "cpu/package/0/dram/energy",
        }
        package = by_domain["cpu/package/0/energy"]
        assert package > 0
        assert by_domain["cpu/package/0/core/energy"] > 0
        assert by_domain["cpu/package/0/dram/energy"] > 0

        # The total follows the meter's top-level-domain rule.
        assert ep.total_joules == pytest.approx(ep._meter.get_trace().total_joules)
        assert ep.total_joules == pytest.approx(package)
        assert ep.total_joules < sum(by_domain.values())
        assert ep.root.total_joules == pytest.approx(package)
        assert ep.to_dict()["total_joules"] == pytest.approx(package)
