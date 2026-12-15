"""Updated pyJoules-style energy measurement API.

Same concepts as pyJoules (meter, decorator, context manager, handlers) but
energy comes from a Wattch daemon socket instead of direct RAPL file reads,
so no elevated privileges are needed in the Python process.

Semantics: the meter snapshots the most recent daemon sample at each marker
(`start`/`record`/`stop`), so tag boundaries are quantized to the sampling
interval (`interval_ms`, default 10 ms). Cumulative energy counters become
wrap-corrected joule deltas; legacy point-in-time `INSTANT` power sources are
integrated with the trapezoidal rule and reported as estimates. Native
`INTERVAL_AVERAGE` sources require the offline boundary-aware analysis API,
which consumes their linked raw duration evidence.
"""

from __future__ import annotations

import functools
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from ._messages import RawSampleBatch, SourceDescriptor, StopCaptureAck
from .client import WattchClient
from .errors import WattchError
from .record import EnergyKind, EnergyRecord

# Reason carried by records whose joules were integrated from instant power samples.
INTEGRATED_FROM_INSTANT_POWER = "integrated_from_instant_power"

_ENERGY_UNIT_TO_JOULES = {
    "JOULE": 1.0,
    "MILLIJOULE": 1e-3,
    "MICROJOULE": 1e-6,
    "JOULE_2_NEG_32": 2.0 ** -32,
}
_POWER_UNIT_TO_WATTS = {"WATT": 1.0, "MILLIWATT": 1e-3}


def cumulative_delta(
    start: float,
    end: float,
    max_value: float | None,
    *,
    wrap_count_start: int | None = None,
    wrap_count_end: int | None = None,
    wrap_discontinuous: bool = False,
) -> float:
    """Wrap-corrected delta of a cumulative counter.

    When daemon-reported ``wrap_count`` values are present on both endpoints,
    they are authoritative for multi-wrap intervals:
    ``delta = (wrap_count_end - wrap_count_start) * max_value + (end - start)``.
    Any reported ``wrap_discontinuous`` condition (e.g. suspend/overrun) raises
    ``WattchError`` instead of guessing.
    """
    if wrap_discontinuous:
        raise WattchError(
            "cumulative counter wrap tracking reported a discontinuity "
            "(suspend or wrap-guard overrun); energy delta cannot be trusted"
        )
    if wrap_count_start is not None and wrap_count_end is not None:
        if wrap_count_end < wrap_count_start:
            raise WattchError(
                f"wrap_count regressed ({wrap_count_start} -> {wrap_count_end})"
            )
        wraps = wrap_count_end - wrap_count_start
        if wraps > 0:
            if max_value is None or max_value <= 0:
                raise WattchError(
                    f"cumulative counter wrapped {wraps} time(s) "
                    "and the source declares no max_value for wrap correction"
                )
            return wraps * max_value + (end - start)
        delta = end - start
        if delta < 0:
            raise WattchError(
                f"cumulative counter went backwards ({start} -> {end}) "
                f"with unchanged wrap_count ({wrap_count_start})"
            )
        return delta

    delta = end - start
    if delta < 0:
        if max_value is None or max_value <= 0:
            raise WattchError(
                f"cumulative counter went backwards ({start} -> {end}) "
                "and the source declares no max_value for wrap correction"
            )
        delta += max_value
    return delta


def trapezoidal_joules(points: list[tuple[int, float]]) -> float:
    """Integrate (monotonic_ns, watts) points into joules."""
    total = 0.0
    for (t0, w0), (t1, w1) in zip(points, points[1:]):
        total += (w0 + w1) / 2.0 * (t1 - t0) / 1e9
    return total


def _has_declared_disjoint_group(descriptors: list[SourceDescriptor]) -> bool:
    """True only when every descriptor shares one disjoint group with unique members."""
    if not descriptors:
        return False
    groups = {d.labels.get("wattch.disjoint_group", "").strip() for d in descriptors}
    if len(groups) != 1 or "" in groups:
        return False
    members = [d.labels.get("wattch.disjoint_member", "").strip() for d in descriptors]
    return all(members) and len(set(members)) == len(members)


def _select_top_level_cumulative_domains(
    descriptors: list[SourceDescriptor],
) -> tuple[str, ...]:
    """Select non-overlapping top-level cumulative energy source paths.

    Excludes child zones whose ``parent_source_uid`` is also present in the
    capture (e.g., RAPL ``core``/``dram`` under ``package``), avoids summing
    duplicate MSR + MMIO RAPL driver namespaces for the same hardware, avoids
    summing a platform-wide ``PLATFORM_ENERGY`` (``psys``) zone on top of
    ``CPU_PACKAGE_ENERGY`` zones, and keeps ``GPU_ENERGY`` separate from CPU
    domains in ``total_joules`` unless all top-level domains explicitly declare
    a shared ``wattch.disjoint_group`` with unique ``wattch.disjoint_member``
    labels (per ``docs/powerd.md``).
    """
    cumulative = [
        d
        for d in descriptors
        if d.temporality == "CUMULATIVE" and d.unit in _ENERGY_UNIT_TO_JOULES
    ]
    if not cumulative:
        return ()

    cumulative_uids = {d.source_uid for d in cumulative}
    roots = [
        d
        for d in cumulative
        if d.parent_source_uid is None or d.parent_source_uid not in cumulative_uids
    ]
    if not roots:
        roots = cumulative

    namespaces = {d.labels.get("driver_namespace") for d in roots}
    if "intel-rapl" in namespaces and "intel-rapl-mmio" in namespaces:
        roots = [
            d for d in roots if d.labels.get("driver_namespace") != "intel-rapl-mmio"
        ]

    kinds = {d.kind for d in roots}
    if "CPU_PACKAGE_ENERGY" in kinds and "PLATFORM_ENERGY" in kinds:
        roots = [d for d in roots if d.kind != "PLATFORM_ENERGY"]

    kinds = {d.kind for d in roots}
    has_cpu_or_platform = bool(
        kinds
        & {
            "CPU_PACKAGE_ENERGY",
            "PLATFORM_ENERGY",
            "CPU_CORE_ENERGY",
            "DRAM_ENERGY",
        }
    )
    if has_cpu_or_platform and "GPU_ENERGY" in kinds and not _has_declared_disjoint_group(roots):
        roots = [d for d in roots if d.kind != "GPU_ENERGY"]

    return tuple(dict.fromkeys(d.source_path for d in roots))


@dataclass(frozen=True)
class EnergySample:
    """Energy attributed to one tagged phase."""

    tag: str
    duration_s: float
    energy: dict[str, float]
    """Joules per energy domain (source_path) from cumulative counters."""
    estimated_energy: dict[str, float] = field(default_factory=dict)
    """Joules per domain integrated from instant power sources (estimates)."""
    top_level_domains: tuple[str, ...] | None = None
    """Non-overlapping cumulative domains summed by ``total_joules``."""

    @property
    def total_joules(self) -> float:
        # Convenience total for the pyJoules-compatible API. Nested child
        # domains (such as RAPL core/dram under package) are excluded when
        # topology metadata is known so they are never double counted.
        # A meter exposing only legacy point-in-time instant power reports
        # its integrated estimates here instead of a misleading zero.
        # Interval-average sources (such as apple-powermetrics) require the
        # offline interval-integration path and are not summed here.
        if self.energy:
            if self.top_level_domains is not None:
                return sum(
                    self.energy[domain]
                    for domain in self.top_level_domains
                    if domain in self.energy
                )
            return sum(self.energy.values())
        return sum(self.estimated_energy.values())

    def records(self, run_id: str | None = None) -> tuple[EnergyRecord, ...]:
        """One energy record per domain of this phase (ADR 0006).

        Each domain is its own boundary, so a CPU package and a GPU give two
        records and nothing is summed. Nested domains (such as RAPL core under
        package) get their own record too; adding records together is the
        caller's decision and needs a declared disjoint group. Joules
        integrated from instant power are marked ``ESTIMATED``.
        """
        measured = [
            EnergyRecord(joules=joules, boundary=domain, run_id=run_id)
            for domain, joules in self.energy.items()
        ]
        estimated = [
            EnergyRecord(
                joules=joules,
                boundary=domain,
                kind=EnergyKind.ESTIMATED,
                reasons=(INTEGRATED_FROM_INSTANT_POWER,),
                run_id=run_id,
            )
            for domain, joules in self.estimated_energy.items()
        ]
        return (*measured, *estimated)


@dataclass(frozen=True)
class EnergyTrace:
    samples: tuple[EnergySample, ...]

    def __iter__(self):
        return iter(self.samples)

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, index):
        return self.samples[index]

    @property
    def total_joules(self) -> float:
        return sum(sample.total_joules for sample in self.samples)

    def to_dict(self) -> dict[str, Any]:
        return {
            "samples": [
                {
                    "tag": s.tag,
                    "duration_s": s.duration_s,
                    "energy_joules": s.energy,
                    "estimated_energy_joules": s.estimated_energy,
                    "total_joules": s.total_joules,
                }
                for s in self.samples
            ],
            "total_joules": self.total_joules,
        }


@dataclass
class _Marker:
    tag: str
    wall_s: float
    cumulative: dict[int, float]
    monotonic_ns: int
    instant_joules: dict[int, float]
    wrap_counts: dict[int, int] = field(default_factory=dict)
    discontinuity_counts: dict[int, int] = field(default_factory=dict)
    wrap_discontinuous: set[int] = field(default_factory=set)


class EnergyMeter:
    """Measure energy of tagged code phases through a Wattch daemon.

    Usage::

        meter = EnergyMeter()  # auto-detects the daemon socket
        meter.start(tag="setup")
        ...
        meter.record(tag="compute")
        ...
        meter.stop()
        trace = meter.get_trace()

    Pass ``interval_ms=0`` for milestone-only capture (ADR 0003): the daemon
    reads hardware counters only at ``start()``, each ``record()``, and
    ``stop()`` with zero periodic wake-ups in between.
    """

    def __init__(
        self,
        socket_path: str | None = None,
        interval_ms: int = 10,
        source_ids: list[int] | None = None,
        first_sample_timeout_s: float = 5.0,
    ):
        self.socket_path = socket_path
        self.interval_ms = interval_ms
        self.source_ids = source_ids
        self.first_sample_timeout_s = first_sample_timeout_s

        self._client: WattchClient | None = None
        self._reader: threading.Thread | None = None
        self._stop_requested = threading.Event()
        self._first_batch = threading.Event()
        self._lock = threading.Lock()
        self._reader_error: Exception | None = None
        self._stop_ack: StopCaptureAck | None = None
        self._milestone_only = False
        self._milestone_seq = 0

        self._sources: dict[int, SourceDescriptor] = {}
        self._latest: dict[int, float] = {}
        self._latest_wraps: dict[int, int] = {}
        self._discontinuity_counts: dict[int, int] = {}
        self._latest_discontinuous: set[int] = set()
        self._latest_ns: int = 0
        self._instant_last: dict[int, tuple[int, float]] = {}
        self._instant_joules: dict[int, float] = {}
        self._markers: list[_Marker] = []
        self._trace: EnergyTrace | None = None
        self._run_id = ""

    # -- lifecycle ----------------------------------------------------------

    def start(self, tag: str = "start") -> None:
        if self._client is not None:
            raise WattchError("meter already started")
        self._trace = None
        self._markers = []
        self._stop_requested.clear()
        self._first_batch.clear()
        self._reader_error = None
        self._stop_ack = None
        self._milestone_only = self.interval_ms == 0
        self._milestone_seq = 0
        self._latest = {}
        self._latest_wraps = {}
        self._discontinuity_counts = {}
        self._latest_discontinuous = set()
        self._latest_ns = 0
        self._run_id = f"pywattch-meter-{time.time_ns()}"

        self._client = WattchClient(self.socket_path, client_name="pywattch-meter")
        try:
            self._sources = {s.local_source_id: s for s in self._client.sources}
            self._instant_last = {}
            self._instant_joules = {
                sid: 0.0
                for sid, s in self._sources.items()
                if s.temporality == "INSTANT" and s.unit in _POWER_UNIT_TO_WATTS
            }
            if self._milestone_only:
                self._client.start_capture(
                    self._run_id,
                    0,
                    self.source_ids,
                    on_raw_batch=self._on_callback_batch,
                    event_reads=True,
                )
            else:
                self._client.start_capture(
                    self._run_id, self.interval_ms, self.source_ids
                )
        except BaseException:
            self._client.close()
            self._client = None
            raise
        if not self._milestone_only:
            self._reader = threading.Thread(target=self._read_loop, daemon=True)
            self._reader.start()

        if not self._first_batch.wait(self.first_sample_timeout_s):
            self.stop()
            raise WattchError(
                f"no samples from daemon within {self.first_sample_timeout_s}s"
            )
        if self._reader_error is not None:
            error = self._reader_error
            self._reader_error = None
            self._client.close()
            self._client = None
            raise WattchError(f"capture reader failed: {error}") from error
        self._mark(tag)

    def record(self, tag: str) -> None:
        if self._client is None:
            raise WattchError("meter is not running")
        if self._milestone_only:
            self._milestone_seq += 1
            self._client.record_event(
                self._run_id,
                f"milestone-{self._milestone_seq}",
                "MILESTONE",
                {"tag": tag},
            )
        self._mark(tag)

    def stop(self) -> None:
        if self._client is None:
            return
        if self._milestone_only:
            try:
                ack, _ = self._client.stop_capture(self._run_id)
                self._stop_ack = ack
            finally:
                self._client.close()
                self._client = None
                self._reader = None
            if self._reader_error is not None:
                error = self._reader_error
                self._reader_error = None
                raise WattchError(f"capture reader failed: {error}") from error
            self._mark("__stop__")
            return
        # Wait for one sample taken after this instant so the final marker
        # covers all work done before stop(). Without this, phases shorter
        # than the sampling interval would report 0 J; with it they may
        # include up to one extra interval of idle energy instead.
        self._wait_for_fresh_sample()
        self._mark("__stop__")
        self._stop_requested.set()
        if self._reader is not None:
            self._reader.join(timeout=10)
            if self._reader.is_alive():
                self._client.close()
                self._reader.join(timeout=1)
                if self._reader_error is None:
                    self._reader_error = WattchError(
                        "capture reader did not stop before the deadline"
                    )
        self._client.close()
        self._client = None
        self._reader = None
        if self._reader_error is not None:
            error = self._reader_error
            self._reader_error = None
            raise WattchError(f"capture reader failed: {error}") from error

    def __enter__(self) -> "EnergyMeter":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()

    # -- results -------------------------------------------------------------

    def get_trace(self) -> EnergyTrace:
        if self._client is not None:
            raise WattchError("stop the meter before reading the trace")
        if self._trace is None:
            self._trace = self._build_trace()
        return self._trace

    @property
    def domains(self) -> list[str]:
        return [
            s.source_path
            for s in self._sources.values()
            if s.temporality == "CUMULATIVE" and s.unit in _ENERGY_UNIT_TO_JOULES
        ]

    # -- internals -----------------------------------------------------------

    def _wait_for_fresh_sample(self) -> None:
        with self._lock:
            seen_ns = self._latest_ns
        deadline = time.monotonic() + max(3 * self.interval_ms / 1000.0, 0.1)
        while time.monotonic() < deadline:
            with self._lock:
                if self._latest_ns > seen_ns:
                    return
            time.sleep(self.interval_ms / 2000.0)

    def _on_callback_batch(self, batch: RawSampleBatch) -> None:
        try:
            self._ingest(batch)
        except Exception as exc:
            self._reader_error = exc
        finally:
            self._first_batch.set()

    def _mark(self, tag: str) -> None:
        with self._lock:
            self._markers.append(
                _Marker(
                    tag=tag,
                    wall_s=time.perf_counter(),
                    cumulative=dict(self._latest),
                    monotonic_ns=self._latest_ns,
                    instant_joules=dict(self._instant_joules),
                    wrap_counts=dict(self._latest_wraps),
                    discontinuity_counts=dict(self._discontinuity_counts),
                    wrap_discontinuous=set(self._latest_discontinuous),
                )
            )

    def _read_loop(self) -> None:
        assert self._client is not None
        client = self._client
        try:
            stop_sent = False
            while True:
                if self._stop_requested.is_set() and not stop_sent:
                    ack, drained = client.stop_capture(self._run_id)
                    for batch in drained:
                        self._ingest(batch)
                    self._stop_ack = ack
                    return
                message = client.read_batch()
                if isinstance(message, StopCaptureAck):
                    self._stop_ack = message
                    return
                self._ingest(message)
                self._first_batch.set()
        except Exception as exc:  # surfaced on stop()
            self._reader_error = exc
            self._first_batch.set()

    def _ingest(self, batch: RawSampleBatch) -> None:
        with self._lock:
            for sample in batch.samples:
                if sample.source_id not in self._sources:
                    raise WattchError(
                        f"daemon sent sample for unknown source id {sample.source_id}"
                    )
                value = sample.numeric_value
                self._latest[sample.source_id] = value
                if sample.wrap_count is not None:
                    self._latest_wraps[sample.source_id] = sample.wrap_count
                if sample.wrap_discontinuous:
                    self._latest_discontinuous.add(sample.source_id)
                    self._discontinuity_counts[sample.source_id] = (
                        self._discontinuity_counts.get(sample.source_id, 0) + 1
                    )
                else:
                    self._latest_discontinuous.discard(sample.source_id)
                self._latest_ns = max(self._latest_ns, sample.monotonic_ns)
                if sample.source_id in self._instant_joules:
                    watts = value * _POWER_UNIT_TO_WATTS[
                        self._sources[sample.source_id].unit
                    ]
                    previous = self._instant_last.get(sample.source_id)
                    if previous is not None:
                        previous_ns, previous_watts = previous
                        self._instant_joules[sample.source_id] += (
                            (previous_watts + watts)
                            / 2.0
                            * (sample.monotonic_ns - previous_ns)
                            / 1e9
                        )
                    self._instant_last[sample.source_id] = (
                        sample.monotonic_ns,
                        watts,
                    )

    def _build_trace(self) -> EnergyTrace:
        # Pick top-level domains among the captured sources only: a parent
        # the caller did not request must not hide its captured children.
        # An empty or missing source list captures every source.
        captured = [
            descriptor
            for source_id, descriptor in self._sources.items()
            if not self.source_ids or source_id in self.source_ids
        ]
        top_level_domains = _select_top_level_cumulative_domains(captured)
        samples: list[EnergySample] = []
        for begin, end in zip(self._markers, self._markers[1:]):
            energy: dict[str, float] = {}
            for source_id, descriptor in self._sources.items():
                if descriptor.temporality != "CUMULATIVE":
                    continue
                scale = _ENERGY_UNIT_TO_JOULES.get(descriptor.unit)
                if scale is None:
                    continue
                start_value = begin.cumulative.get(source_id)
                end_value = end.cumulative.get(source_id)
                if start_value is None or end_value is None:
                    continue
                discontinuous = (
                    source_id in end.wrap_discontinuous
                    or end.discontinuity_counts.get(source_id, 0)
                    > begin.discontinuity_counts.get(source_id, 0)
                )
                delta = cumulative_delta(
                    start_value,
                    end_value,
                    descriptor.max_value,
                    wrap_count_start=begin.wrap_counts.get(source_id),
                    wrap_count_end=end.wrap_counts.get(source_id),
                    wrap_discontinuous=discontinuous,
                )
                energy[descriptor.source_path] = delta * scale

            estimated: dict[str, float] = {}
            for source_id in self._instant_joules:
                descriptor = self._sources[source_id]
                begin_joules = begin.instant_joules.get(source_id, 0.0)
                end_joules = end.instant_joules.get(source_id, begin_joules)
                if end_joules > begin_joules:
                    estimated[descriptor.source_path] = end_joules - begin_joules

            samples.append(
                EnergySample(
                    tag=begin.tag,
                    duration_s=end.wall_s - begin.wall_s,
                    energy=energy,
                    estimated_energy=estimated,
                    top_level_domains=top_level_domains,
                )
            )
        return EnergyTrace(samples=tuple(samples))


class EnergyContext:
    """Context manager mirroring pyJoules' EnergyContext.

    Usage::

        with EnergyContext(handler=PrintHandler(), tag="phase1") as ctx:
            work_one()
            ctx.record(tag="phase2")
            work_two()
    """

    def __init__(
        self,
        handler: Callable[[EnergyTrace], None] | Any = None,
        tag: str = "start",
        socket_path: str | None = None,
        interval_ms: int = 10,
    ):
        self.handler = handler
        self.tag = tag
        self.meter = EnergyMeter(socket_path=socket_path, interval_ms=interval_ms)

    def record(self, tag: str) -> None:
        self.meter.record(tag)

    def __enter__(self) -> "EnergyContext":
        self.meter.start(tag=self.tag)
        return self

    def __exit__(self, *exc_info) -> None:
        self.meter.stop()
        if self.handler is not None:
            trace = self.meter.get_trace()
            process = getattr(self.handler, "process", self.handler)
            process(trace)


def measure_energy(
    func: Callable | None = None,
    *,
    handler: Any = None,
    socket_path: str | None = None,
    interval_ms: int = 10,
    tag: str | None = None,
) -> Callable:
    """Decorator mirroring pyJoules' measure_energy.

    Usage::

        @measure_energy
        def work(): ...

        @measure_energy(handler=CSVHandler("energy.csv"))
        def work(): ...
    """

    def decorate(target: Callable) -> Callable:
        @functools.wraps(target)
        def wrapper(*args, **kwargs):
            meter = EnergyMeter(socket_path=socket_path, interval_ms=interval_ms)
            meter.start(tag=tag or target.__name__)
            try:
                return target(*args, **kwargs)
            finally:
                meter.stop()
                trace = meter.get_trace()
                if handler is not None:
                    process = getattr(handler, "process", handler)
                    process(trace)
                else:
                    from .handlers import PrintHandler

                    PrintHandler().process(trace)

        return wrapper

    if func is not None:
        return decorate(func)
    return decorate


def domains_of(sources: Iterable[SourceDescriptor]) -> list[str]:
    """Energy domains (cumulative energy sources) of a daemon."""
    return [
        s.source_path
        for s in sources
        if s.temporality == "CUMULATIVE" and s.unit in _ENERGY_UNIT_TO_JOULES
    ]
