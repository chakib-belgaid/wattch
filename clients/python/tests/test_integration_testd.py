"""Integration against the real Rust wattch-testd, when a binary exists."""

import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from pywattch import EnergyMeter, RawSampleBatch, WattchClient

REPO_ROOT = Path(__file__).resolve().parents[3]
TESTD = REPO_ROOT / "target" / "debug" / "wattch-testd"
SCENARIO = REPO_ROOT / "examples" / "scenarios" / "laptop_cpu_gpu_nested.json"

pytestmark = pytest.mark.skipif(
    not TESTD.exists(), reason="build wattch-testd first: cargo build -p wattch-testd"
)


@pytest.fixture
def testd():
    socket_path = f"/tmp/wattch-testd-pytest-{os.getpid()}-{uuid.uuid4().hex[:8]}.sock"
    process = subprocess.Popen(
        [str(TESTD), "--scenario", str(SCENARIO), "--socket", socket_path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        while not os.path.exists(socket_path):
            assert time.monotonic() < deadline, "testd did not bind its socket"
            time.sleep(0.02)
        yield socket_path
    finally:
        process.terminate()
        process.wait(timeout=5)
        if os.path.exists(socket_path):
            os.unlink(socket_path)


def test_python_client_speaks_to_rust_daemon(testd):
    with WattchClient(testd) as client:
        assert client.hello.daemon_name == "wattch-testd"
        assert len(client.sources) == 6
        batches = client.capture(duration_s=0.1, interval_ms=10)
    assert batches
    assert all(len(batch.samples) == 6 for batch in batches)


def test_abandoned_stream_leaves_connection_usable(testd):
    with WattchClient(testd) as client:
        stream = client.stream("run-abandoned", interval_ms=10)
        assert next(stream).samples
        stream.close()  # abandon mid-capture: must stop and drain

        batches = client.capture(duration_s=0.05, interval_ms=10)
    assert batches


def test_energy_meter_against_rust_daemon(testd):
    with EnergyMeter(testd, interval_ms=10) as meter:
        time.sleep(0.08)
    trace = meter.get_trace()
    assert len(trace) == 1
    # The scenario's package counter ramps 0.42 J per tick, so energy is
    # strictly positive over any window.
    assert trace[0].energy["cpu/package/0/energy"] > 0


def test_event_reads_tie_a_batch_to_the_event(testd):
    with WattchClient(testd) as client:
        # A long interval keeps periodic reads away from the event: an event
        # within the daemon's minimum read spacing (10 ms) of the capture's
        # previous read, periodic or event, is stamped without a read.
        ack = client.start_capture("run-event-read", interval_ms=1000, event_reads=True)
        assert ack.event_reads
        opening = client.read_batch()
        assert isinstance(opening, RawSampleBatch)
        time.sleep(0.03)  # past the 10 ms spacing after the opening read
        # The read batch is written before the event's EventBatch, so it is
        # already buffered when record_event returns.
        event = client.record_event("run-event-read", "e1", "TARGET_SPAWN").event
        assert event.read is not None
        assert event.read.read_start_ns <= event.read.read_end_ns
        seen = []
        for _ in range(200):
            seen.append(client.read_batch().batch_sequence_no)
            if seen[-1] == event.read.batch_sequence_no:
                break
        client.stop_capture("run-event-read")
    assert event.read.batch_sequence_no in seen


def test_milestone_only_meter_against_rust_daemon(testd):
    with EnergyMeter(testd, interval_ms=0) as meter:
        time.sleep(0.05)
        meter.record("mid")
        time.sleep(0.05)
    trace = meter.get_trace()
    assert len(trace) == 2
    assert [s.tag for s in trace] == ["start", "mid"]
    assert trace[0].energy["cpu/package/0/energy"] > 0
    assert trace[1].energy["cpu/package/0/energy"] > 0
    assert meter._stop_ack is not None
    assert meter._stop_ack.batches_sent == 3
