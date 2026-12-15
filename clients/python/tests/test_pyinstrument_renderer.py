import os
import re
import subprocess
import sys
import textwrap
import time

import pytest

pyinstrument = pytest.importorskip("pyinstrument")

from pywattch.errors import WattchError
from pywattch.pyinstrument_renderer import EnergyRenderer


def busy_wait(seconds: float) -> None:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        pass


def joules_by_function(text: str) -> dict[str, float]:
    """Map each rendered function name to its joules (first occurrence)."""
    found: dict[str, float] = {}
    for match in re.finditer(r"(\d+\.\d+) J\s+(?:\S+\s+)*?(\w+)\s+\S+:\d+", text):
        found.setdefault(match.group(2), float(match.group(1)))
    return found


class TestProfilerOutput:
    def test_prices_profile_in_joules(self, fake_daemon):
        renderer = EnergyRenderer(socket_path=fake_daemon.socket_path, interval_ms=5)
        with pyinstrument.Profiler(interval=0.001) as profiler:
            busy_wait(0.08)
        text = profiler.output(renderer)

        assert renderer.total_joules > 0
        assert set(renderer.energy_by_domain) == {
            "cpu/package/0/energy",
            "cpu/package/0/dram/energy",
        }
        assert "time_share_estimate" in text
        assert f"Energy: {renderer.total_joules:.4f} J" in text

        # The frame that ran the whole time carries close to all the energy,
        # and no frame is priced above the measured total.
        joules = joules_by_function(text)
        assert "busy_wait" in joules
        assert joules["busy_wait"] == pytest.approx(renderer.total_joules, rel=0.1)
        assert max(joules.values()) <= renderer.total_joules + 1e-4

    def test_percent_mode_keeps_pyinstrument_percentages(self, fake_daemon):
        renderer = EnergyRenderer(
            socket_path=fake_daemon.socket_path,
            interval_ms=5,
            time="percent_of_total",
        )
        with pyinstrument.Profiler(interval=0.001) as profiler:
            busy_wait(0.05)
        text = profiler.output(renderer)
        assert re.search(r"\d+\.\d% .*busy_wait", text)

    def test_refuses_session_older_than_the_meter(self, fake_daemon):
        with pyinstrument.Profiler(interval=0.001) as profiler:
            busy_wait(0.02)
        renderer = EnergyRenderer(socket_path=fake_daemon.socket_path, interval_ms=5)
        with pytest.raises(WattchError, match="started before the energy meter"):
            profiler.output(renderer)

    def test_unreachable_daemon_is_a_renderer_option_error(self, tmp_path):
        with pytest.raises(EnergyRenderer.MisconfigurationError, match="energy meter"):
            EnergyRenderer(socket_path=str(tmp_path / "missing.sock"))


class TestPyinstrumentCommandLine:
    def test_renderer_import_path_works_with_pyinstrument_cli(
        self, fake_daemon, tmp_path
    ):
        script = tmp_path / "app.py"
        script.write_text(
            textwrap.dedent(
                """
                import time

                def hot_loop():
                    deadline = time.perf_counter() + 0.08
                    while time.perf_counter() < deadline:
                        pass

                hot_loop()
                """
            )
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pyinstrument",
                "-r",
                "pywattch.pyinstrument_renderer.EnergyRenderer",
                "-p",
                f"socket_path={fake_daemon.socket_path}",
                "-p",
                "interval_ms=5",
                str(script),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )

        assert result.returncode == 0, result.stderr
        assert "time_share_estimate" in result.stdout
        total = float(re.search(r"Energy: (\d+\.\d+) J", result.stdout).group(1))
        assert total > 0
        assert "hot_loop" in joules_by_function(result.stdout)
