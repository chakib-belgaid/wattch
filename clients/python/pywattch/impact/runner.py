"""Live milestone-only runner and host calibrator for `wattch-impact` (ADR 0004).

Talks to `wattch-powerd` v0.4.0 over a Unix socket in milestone-only mode
(`interval_ms=0`, `event_reads=True`) so the steady-state observer tax stays
below the host repeat-noise floor (<= 0.07 W). Zero runtime dependencies beyond
the Python standard library.
"""
from __future__ import annotations

import ctypes
import math
import os
import resource
import select
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from .._messages import RawSample, RawSampleBatch, SourceDescriptor
from ..client import WattchClient
from .estimator import ImpactEstimator
from .model import LocalKnnBackgroundModel
from .schema import (
    BackgroundSlice,
    CalibrationPoint,
    ImpactRecord,
    RestFeatures,
    RunObservation,
)

CGROUP_ROOT = Path("/sys/fs/cgroup")

_ENERGY_UNIT_TO_JOULES: dict[str, float] = {
    "JOULE": 1.0,
    "MILLIJOULE": 1e-3,
    "MICROJOULE": 1e-6,
    "NANOJOULE": 1e-9,
    "JOULE_2_NEG_32": 2.0 ** -32,
}

_POWER_UNIT_TO_WATTS: dict[str, float] = {
    "WATT": 1.0,
    "MILLIWATT": 1e-3,
    "MICROWATT": 1e-6,
}


@dataclass(frozen=True)
class _DarwinOsSnap:
    """Unprivileged macOS Mach CPU ticks + POSIX child rusage snapshot."""

    user: int
    system: int
    idle: int
    nice: int
    child_cpu_s: float
    child_nvcsw: int


def _snapshot_darwin_os() -> _DarwinOsSnap | None:
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")

        class _HostCpuLoadInfo(ctypes.Structure):
            _fields_ = [("cpu_ticks", ctypes.c_uint32 * 4)]

        info = _HostCpuLoadInfo()
        count = ctypes.c_uint32(4)
        rc = lib.host_statistics(
            lib.mach_host_self(), 3, ctypes.byref(info), ctypes.byref(count)
        )
        if rc != 0:
            return None
        ru = resource.getrusage(resource.RUSAGE_CHILDREN)
        return _DarwinOsSnap(
            user=int(info.cpu_ticks[0]),
            system=int(info.cpu_ticks[1]),
            idle=int(info.cpu_ticks[2]),
            nice=int(info.cpu_ticks[3]),
            child_cpu_s=float(ru.ru_utime + ru.ru_stime),
            child_nvcsw=int(ru.ru_nvcsw),
        )
    except Exception:
        return None


def _darwin_cpu_deltas(
    s0: _DarwinOsSnap | None,
    s1: _DarwinOsSnap | None,
    dt_s: float,
    n_cpus: int,
    *,
    subtract_target: bool,
) -> tuple[float | None, float | None, float | None, float]:
    """Return `(sys_cpu_frac, tgt_cpu_frac, rest_cpu_frac, tgt_wake_s)` on macOS."""
    if s0 is None or s1 is None or dt_s <= 0.0:
        return None, None, None, 0.0
    du = (s1.user - s0.user) & 0xFFFFFFFF
    ds = (s1.system - s0.system) & 0xFFFFFFFF
    di = (s1.idle - s0.idle) & 0xFFFFFFFF
    dn = (s1.nice - s0.nice) & 0xFFFFFFFF
    tot = du + ds + di + dn
    sys_frac = (du + ds + dn) / tot if tot > 0 else 0.0
    tgt_cpu_s = max(0.0, s1.child_cpu_s - s0.child_cpu_s)
    tgt_frac = min(1.0, tgt_cpu_s / (dt_s * max(1, n_cpus))) if subtract_target else 0.0
    rest_frac = max(0.0, sys_frac - tgt_frac) if subtract_target else sys_frac
    tgt_wake_s = max(0.0, (s1.child_nvcsw - s0.child_nvcsw) / dt_s) if subtract_target else 0.0
    return sys_frac, (tgt_frac if subtract_target else None), rest_frac, tgt_wake_s


@dataclass(frozen=True)
class SourceMap:
    """Resolved source descriptors for one active capture."""

    pkg_energy: SourceDescriptor
    schedstat_cpu_ns: SourceDescriptor | None
    sys_vol_switches: SourceDescriptor | None
    sys_ctxt_switches: SourceDescriptor | None
    cgroup_cpu_ns: SourceDescriptor | None
    cgroup_vol_switches: SourceDescriptor | None
    high_switch_rate: SourceDescriptor | None
    cstate_usage: tuple[SourceDescriptor, ...]
    n_cpus: int
    is_interval_power: bool = False
    gpu_power: SourceDescriptor | None = None
    ane_power: SourceDescriptor | None = None
    elapsed_ns: SourceDescriptor | None = None
    sys_cpu_usage_ns: SourceDescriptor | None = None

    @classmethod
    def from_sources(
        cls,
        sources: Sequence[SourceDescriptor],
        *,
        package_source_path: str | None = None,
        n_cpus: int | None = None,
    ) -> SourceMap:
        by_path = {s.source_path: s for s in sources}
        pkg: SourceDescriptor | None = None
        if package_source_path is not None:
            pkg = by_path.get(package_source_path)
            if pkg is None:
                raise RuntimeError(
                    f"requested package energy source {package_source_path!r} not found"
                )
        else:
            for s in sources:
                if s.kind == "CPU_PACKAGE_ENERGY":
                    pkg = s
                    break
            if pkg is None:
                pkg = by_path.get("cpu/package/0/energy")
            if pkg is None:
                for s in sources:
                    if s.kind == "CPU_POWER":
                        pkg = s
                        break
            if pkg is None:
                pkg = by_path.get("cpu/package/0/power")
        if pkg is None:
            raise RuntimeError("daemon advertised no CPU_PACKAGE_ENERGY or CPU_POWER source")

        is_interval_power = pkg.temporality != "CUMULATIVE"
        gpu_p = (
            next(
                (
                    s
                    for s in sources
                    if s.kind == "GPU_POWER" and s.temporality == "INTERVAL_AVERAGE"
                ),
                None,
            )
            if is_interval_power
            else None
        )
        ane_p = (
            next(
                (
                    s
                    for s in sources
                    if s.kind == "ANE_POWER" and s.temporality == "INTERVAL_AVERAGE"
                ),
                None,
            )
            if is_interval_power
            else None
        )
        elapsed = next(
            (s for s in sources if s.unit == "NANOSECOND" and "elapsed" in s.source_path),
            None,
        )
        cstate_usage = tuple(
            s
            for s in sources
            if s.source_path.startswith("cpu/")
            and "/cstate/" in s.source_path
            and s.source_path.endswith("/usage")
        )
        return cls(
            pkg_energy=pkg,
            schedstat_cpu_ns=by_path.get("scheduler/schedstat/cpu_time_ns"),
            sys_vol_switches=by_path.get("system/scheduler/voluntary_switches"),
            sys_ctxt_switches=by_path.get("scheduler/context_switches"),
            cgroup_cpu_ns=by_path.get("cgroup/cpu/usage_ns"),
            cgroup_vol_switches=by_path.get("cgroup/scheduler/voluntary_switches"),
            high_switch_rate=by_path.get("cgroup/scheduler/high_switch_rate"),
            cstate_usage=cstate_usage,
            n_cpus=n_cpus if n_cpus is not None else max(1, os.cpu_count() or 1),
            is_interval_power=(pkg.temporality != "CUMULATIVE"),
            gpu_power=gpu_p,
            ane_power=ane_p,
            elapsed_ns=elapsed,
            sys_cpu_usage_ns=by_path.get("system/cpu/usage_ns"),
        )

    def required_static_source_ids(self, *, include_cstate_usage: bool = False) -> list[int]:
        """Minimal static `local_source_id`s needed by `ImpactRunner` / `calibrate_host`.

        Subscribing only to this set lets `wattch-powerd` skip ~210+ unrelated
        OS/sysfs files (`scaling_cur_freq`, `cpuidle`, `thermal_*`, `wakeup_*`)
        on every milestone and `GUARD_CHECK` RPC. Dynamic per-capture cgroup
        sources are automatically added by the daemon when `cgroup_path` is set.
        """
        ids: list[int] = []
        for desc in (
            self.pkg_energy,
            self.schedstat_cpu_ns,
            self.sys_cpu_usage_ns,
            self.sys_ctxt_switches,
            self.gpu_power,
            self.ane_power,
            self.elapsed_ns,
        ):
            if desc is not None and desc.local_source_id not in ids:
                ids.append(desc.local_source_id)
        if include_cstate_usage:
            for desc in self.cstate_usage:
                if desc.local_source_id not in ids:
                    ids.append(desc.local_source_id)
        return ids


def _sample_by_id(batch: RawSampleBatch) -> dict[int, RawSample]:
    return {s.source_id: s for s in batch.samples}


def counter_delta(
    s0: RawSample,
    s1: RawSample,
    desc: SourceDescriptor,
) -> tuple[float, bool]:
    """Wrap-safe cumulative counter delta from `s0` to `s1`.

    Returns `(delta, wrap_discontinuous)`.
    """
    discontinuous = bool(s0.wrap_discontinuous or s1.wrap_discontinuous)
    v0 = s0.numeric_value
    v1 = s1.numeric_value
    if (
        s0.wrap_count is not None
        and s1.wrap_count is not None
        and desc.max_value is not None
    ):
        wraps = s1.wrap_count - s0.wrap_count
        if wraps < 0:
            return (v1 - v0), True
        return (v1 - v0) + wraps * desc.max_value, discontinuous
    if v1 < v0 and desc.max_value is not None:
        return (v1 - v0) + desc.max_value, discontinuous
    return (v1 - v0), discontinuous


@dataclass(frozen=True)
class SliceMetrics:
    """Extracted observables for one interval `[batch_start, batch_end]`."""

    duration_s: float
    pkg_w: float
    sys_cpu_frac: float | None
    tgt_cpu_frac: float | None
    rest_cpu_frac: float | None
    sys_wake_s: float
    tgt_wake_s: float
    rest_wake_s: float
    cstate_usage_s: float | None
    wrap_discontinuous: bool
    high_switch_rate: bool
    gpu_w: float | None = None
    ane_w: float | None = None
    # False when the target's own CPU time and wake-ups could not both be removed from the
    # rest-of-system features (no per-target counters, or the perf guard tripped mid-window).
    target_subtracted: bool = True
    # Fraction of the window covered by `INTERVAL_AVERAGE` power samples (union of their
    # intervals). None for counter sources, whose milestone deltas cover the window by construction.
    power_coverage: float | None = None


def extract_slice_metrics(
    b0: RawSampleBatch,
    b1: RawSampleBatch,
    smap: SourceMap,
    *,
    subtract_target: bool,
    intermediate_batches: Sequence[RawSampleBatch] = (),
) -> SliceMetrics:
    """Compute wrap-safe power & rest-of-system feature deltas between two milestone batches."""
    m0 = _sample_by_id(b0)
    m1 = _sample_by_id(b1)

    pkg0 = m0.get(smap.pkg_energy.local_source_id)
    pkg1 = m1.get(smap.pkg_energy.local_source_id)
    if pkg0 is None or pkg1 is None:
        raise RuntimeError("missing package energy sample at milestone boundary")

    dt_s = (pkg1.monotonic_ns - pkg0.monotonic_ns) / 1e9
    if dt_s <= 0.0:
        raise RuntimeError(f"non-positive milestone duration: {dt_s:.6f}s")

    pkg_delta_raw, wrap_disc = counter_delta(pkg0, pkg1, smap.pkg_energy)
    for mid in intermediate_batches:
        mid_pkg = _sample_by_id(mid).get(smap.pkg_energy.local_source_id)
        if mid_pkg is not None and mid_pkg.wrap_discontinuous:
            wrap_disc = True

    unit_key = smap.pkg_energy.unit.upper()
    if unit_key not in _ENERGY_UNIT_TO_JOULES:
        raise ValueError(f"unsupported package energy unit: {smap.pkg_energy.unit!r}")
    scale = _ENERGY_UNIT_TO_JOULES[unit_key]
    pkg_w = (pkg_delta_raw * scale) / dt_s

    # Check high_switch_rate across start, intermediate, and end batches.
    high_sw = False
    if smap.high_switch_rate is not None:
        hid = smap.high_switch_rate.local_source_id
        for batch in (b0, *intermediate_batches, b1):
            hs = _sample_by_id(batch).get(hid)
            if hs is not None and hs.numeric_value >= 1.0:
                high_sw = True

    # Same-kind voluntary switch rate (perf_filtered pair or /proc fallback).
    sys_sw_desc = smap.sys_vol_switches or smap.sys_ctxt_switches
    comparable_sw = (
        smap.sys_vol_switches is not None
        and smap.sys_vol_switches.labels.get("switch_mode") != "proc"
    )
    sys_wake_s = 0.0
    tgt_wake_s = 0.0
    tgt_wake_seen = False
    if sys_sw_desc is not None and not high_sw:
        sw0 = m0.get(sys_sw_desc.local_source_id)
        sw1 = m1.get(sys_sw_desc.local_source_id)
        if sw0 is not None and sw1 is not None:
            d_sys, _ = counter_delta(sw0, sw1, sys_sw_desc)
            sys_wake_s = max(0.0, d_sys / dt_s)
    elif smap.sys_ctxt_switches is not None:
        # When perf tripped and switched backends mid-window, read /proc/stat ctxt consistently.
        sw0 = m0.get(smap.sys_ctxt_switches.local_source_id)
        sw1 = m1.get(smap.sys_ctxt_switches.local_source_id)
        if sw0 is not None and sw1 is not None:
            d_sys, _ = counter_delta(sw0, sw1, smap.sys_ctxt_switches)
            sys_wake_s = max(0.0, d_sys / dt_s)

    if smap.cgroup_vol_switches is not None and not high_sw:
        csw0 = m0.get(smap.cgroup_vol_switches.local_source_id)
        csw1 = m1.get(smap.cgroup_vol_switches.local_source_id)
        if csw0 is not None and csw1 is not None:
            d_cg, _ = counter_delta(csw0, csw1, smap.cgroup_vol_switches)
            tgt_wake_s = max(0.0, d_cg / dt_s)
            if comparable_sw:
                tgt_wake_seen = True

    rest_wake_s = max(0.0, sys_wake_s - tgt_wake_s) if subtract_target else sys_wake_s

    # Clock-measured CPU time: prefer `/proc/schedstat` (`rq_cpu_time`, nanosecond
    # `sched_clock`, immune to periodic tick-aliasing). Root `/sys/fs/cgroup/cpu.stat`
    # (`system/cpu/usage_ns`) uses `root_cgroup_cputime()` (`kcpustat`, tick-sampled,
    # including IRQ/softirq — verified to alias 6.4x on periodic `wake-3000` in Exp 19),
    # so it is kept strictly as fallback when `/proc/schedstat` is unavailable
    # (note: `schedstat` has known flush lag on non-yielding 100%-busy cores).
    sys_cpu_frac: float | None = None
    for sys_cpu_desc in (smap.schedstat_cpu_ns, smap.sys_cpu_usage_ns):
        if sys_cpu_desc is None:
            continue
        sc0 = m0.get(sys_cpu_desc.local_source_id)
        sc1 = m1.get(sys_cpu_desc.local_source_id)
        if sc0 is not None and sc1 is not None:
            sys_ns, _ = counter_delta(sc0, sc1, sys_cpu_desc)
            sys_cpu_frac = max(0.0, sys_ns / (dt_s * 1e9 * smap.n_cpus))
            break

    tgt_cpu_frac: float | None = None
    rest_cpu_frac: float | None = None
    if smap.cgroup_cpu_ns is not None:
        cg0 = m0.get(smap.cgroup_cpu_ns.local_source_id)
        cg1 = m1.get(smap.cgroup_cpu_ns.local_source_id)
        if cg0 is not None and cg1 is not None:
            cg_ns, _ = counter_delta(cg0, cg1, smap.cgroup_cpu_ns)
            tgt_cpu_frac = max(0.0, cg_ns / (dt_s * 1e9 * smap.n_cpus))

    if sys_cpu_frac is not None:
        if subtract_target and tgt_cpu_frac is not None:
            rest_cpu_frac = max(0.0, sys_cpu_frac - tgt_cpu_frac)
        else:
            rest_cpu_frac = sys_cpu_frac

    target_subtracted = (not subtract_target) or (tgt_cpu_frac is not None and tgt_wake_seen)

    cstate_usage_s: float | None = None
    if smap.cstate_usage:
        total_u = 0.0
        found = 0
        for cdesc in smap.cstate_usage:
            c0 = m0.get(cdesc.local_source_id)
            c1 = m1.get(cdesc.local_source_id)
            if c0 is not None and c1 is not None:
                du, _ = counter_delta(c0, c1, cdesc)
                total_u += max(0.0, du)
                found += 1
        if found > 0:
            cstate_usage_s = total_u / dt_s

    return SliceMetrics(
        duration_s=dt_s,
        pkg_w=pkg_w,
        sys_cpu_frac=sys_cpu_frac,
        tgt_cpu_frac=tgt_cpu_frac,
        rest_cpu_frac=rest_cpu_frac,
        sys_wake_s=sys_wake_s,
        tgt_wake_s=tgt_wake_s,
        rest_wake_s=rest_wake_s,
        cstate_usage_s=cstate_usage_s,
        wrap_discontinuous=wrap_disc,
        high_switch_rate=high_sw,
        target_subtracted=target_subtracted,
    )


# Below this fraction of a window covered by `INTERVAL_AVERAGE` power samples, the window's
# average power is extrapolated over time with no power evidence: the run is marked invalid.
MIN_POWER_COVERAGE = 0.9


def _covered_ns(intervals: Sequence[tuple[int, int]]) -> int:
    """Total length of the union of `[start, end)` intervals."""
    total = 0
    cur_start: int | None = None
    cur_end = 0
    for start, end in sorted(intervals):
        if cur_start is None or start > cur_end:
            if cur_start is not None:
                total += cur_end - cur_start
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    if cur_start is not None:
        total += cur_end - cur_start
    return total


def extract_interval_slice_metrics(
    all_batches: Sequence[RawSampleBatch],
    t0_ns: int,
    t1_ns: int,
    smap: SourceMap,
    *,
    os0: _DarwinOsSnap | None,
    os1: _DarwinOsSnap | None,
    subtract_target: bool,
) -> SliceMetrics:
    """Overlap-weighted average power for `INTERVAL_AVERAGE` sources (e.g. macOS powermetrics)."""
    dt_s = (t1_ns - t0_ns) / 1e9
    if dt_s <= 0.0:
        raise RuntimeError(f"non-positive interval window: {dt_s:.6f}s")

    pkg_unit_key = smap.pkg_energy.unit.upper()
    if pkg_unit_key not in _POWER_UNIT_TO_WATTS:
        raise ValueError(f"unsupported package power unit: {smap.pkg_energy.unit!r}")
    scale = _POWER_UNIT_TO_WATTS[pkg_unit_key]
    default_dur_ns = smap.pkg_energy.nominal_period_ns or 500_000_000
    pkg_id = smap.pkg_energy.local_source_id
    elapsed_id = smap.elapsed_ns.local_source_id if smap.elapsed_ns is not None else None

    weighted_sum = 0.0
    total_ov_ns = 0.0
    covered: list[tuple[int, int]] = []

    for batch in all_batches:
        m = _sample_by_id(batch)
        s = m.get(pkg_id)
        if s is None:
            continue
        p_w = s.numeric_value * scale
        dur_ns = default_dur_ns
        if elapsed_id is not None and elapsed_id in m:
            d_val = int(m[elapsed_id].numeric_value)
            if d_val > 0:
                dur_ns = d_val
        end_ns = s.monotonic_ns
        start_ns = end_ns - dur_ns
        ov = min(end_ns, t1_ns) - max(start_ns, t0_ns)
        if ov > 0:
            weighted_sum += p_w * ov
            total_ov_ns += ov
            covered.append((max(start_ns, t0_ns), min(end_ns, t1_ns)))

    if total_ov_ns <= 0.0:
        raise RuntimeError("no overlapping INTERVAL_AVERAGE power samples received during window")
    pkg_w = weighted_sum / total_ov_ns
    power_coverage = _covered_ns(covered) / (t1_ns - t0_ns)

    def _avg_power_for(desc: SourceDescriptor | None) -> float | None:
        if desc is None:
            return None
        p_unit_key = desc.unit.upper()
        if p_unit_key not in _POWER_UNIT_TO_WATTS:
            raise ValueError(f"unsupported power unit: {desc.unit!r}")
        sc = _POWER_UNIT_TO_WATTS[p_unit_key]
        sid = desc.local_source_id
        wsum = 0.0
        ovsum = 0.0
        for batch in all_batches:
            m = _sample_by_id(batch)
            s = m.get(sid)
            if s is None:
                continue
            dur = default_dur_ns
            if elapsed_id is not None and elapsed_id in m:
                dv = int(m[elapsed_id].numeric_value)
                if dv > 0:
                    dur = dv
            ov = min(s.monotonic_ns, t1_ns) - max(s.monotonic_ns - dur, t0_ns)
            if ov > 0:
                wsum += s.numeric_value * sc * ov
                ovsum += ov
        return (wsum / ovsum) if ovsum > 0.0 else None

    sys_cpu, tgt_cpu, rest_cpu, tgt_wake = _darwin_cpu_deltas(
        os0, os1, dt_s, smap.n_cpus, subtract_target=subtract_target
    )
    return SliceMetrics(
        duration_s=dt_s,
        pkg_w=pkg_w,
        sys_cpu_frac=sys_cpu,
        tgt_cpu_frac=tgt_cpu,
        rest_cpu_frac=rest_cpu,
        sys_wake_s=0.0,
        tgt_wake_s=tgt_wake,
        rest_wake_s=0.0,
        cstate_usage_s=None,
        wrap_discontinuous=False,
        high_switch_rate=False,
        gpu_w=_avg_power_for(smap.gpu_power),
        ane_w=_avg_power_for(smap.ane_power),
        target_subtracted=(not subtract_target) or (tgt_cpu is not None),
        power_coverage=power_coverage,
    )


def _resolve_cgroup_fs_path(cgroup_path: str) -> Path:
    p = Path(cgroup_path)
    if p.exists():
        return p.resolve()
    rel = cgroup_path.lstrip("/")
    candidate = CGROUP_ROOT / rel
    if candidate.exists():
        return candidate.resolve()
    return p


def _try_create_transient_cgroup(run_id: str) -> Path | None:
    """Create a fresh exclusive cgroup v2 leaf directory if permitted on Linux, else None."""
    if not CGROUP_ROOT.is_dir():
        return None
    clean_id = "".join(c if (c.isalnum() or c in "._-") else "-" for c in run_id).strip(".-") or "run"
    safe_name = f"wattch-impact-{clean_id}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    candidates: list[Path] = []
    # 1. Try current process's delegated cgroup parent (supports rootless systemd).
    proc_cg = Path("/proc/self/cgroup")
    if proc_cg.is_file():
        try:
            for line in proc_cg.read_text(encoding="utf-8").splitlines():
                parts = line.split(":", 2)
                if len(parts) == 3 and parts[0] == "0":
                    rel = parts[2].lstrip("/")
                    cur_dir = (CGROUP_ROOT / rel) if rel else CGROUP_ROOT
                    parent = cur_dir.parent if rel else CGROUP_ROOT
                    for base in (parent, cur_dir):
                        cand_path = base / safe_name
                        if cand_path not in candidates:
                            candidates.append(cand_path)
        except OSError:
            pass
    # 2. Try top-level under /sys/fs/cgroup (works when running as root).
    root_cand = CGROUP_ROOT / safe_name
    if root_cand not in candidates:
        candidates.append(root_cand)

    for cand in candidates:
        try:
            cand.mkdir(parents=False, exist_ok=False)
        except OSError:
            continue
        try:
            if (cand / "cpu.stat").is_file() and os.access(cand / "cgroup.procs", os.W_OK):
                return cand
            cand.rmdir()
        except OSError:
            continue
    return None


def _cleanup_transient_cgroup(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.rmdir()
    except OSError:
        pass


def _cgroup_has_live_processes(path: Path | None) -> bool:
    """Return True if `path/cgroup.procs` lists any live PID."""
    if path is None:
        return False
    procs_file = path / "cgroup.procs"
    try:
        raw = procs_file.read_text(encoding="utf-8")
    except OSError:
        return False
    for tok in raw.split():
        try:
            pid = int(tok)
        except ValueError:
            continue
        if pid <= 0:
            continue
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except ProcessLookupError:
            continue
        except OSError:
            continue
    return False


@dataclass(frozen=True)
class ImpactRunResult:
    """Result of executing one target command under `ImpactRunner`."""

    record: ImpactRecord
    exit_code: int
    cgroup_path: str | None
    pre_metrics: SliceMetrics | None
    during_metrics: SliceMetrics
    post_metrics: SliceMetrics | None
    waiter_backend: str | None = None


class _EventProcessWaiter:
    """Event-driven process waiter avoiding CPython's 20 Hz `Popen.wait(timeout)` sleep loop.

    On POSIX, CPython's `subprocess.Popen._wait(timeout)` polls `waitpid(WNOHANG)` at
    20 Hz (`time.sleep(0.05)`), adding +28/s CPU 0 LOC timer interrupts and +0.087-0.106 W
    idle tax on bare-metal Rocket Lake (Exp 19 diagnostic). This waiter uses Linux
    `os.pidfd_open` + `select.poll()` (single kernel wait per deadline) and falls back
    to a blocking waiter thread + futex `threading.Event.wait` where `pidfd_open` is
    unavailable, incurring zero polling wakeups in both paths.
    """

    def __init__(self, proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
        self._proc = proc
        self._pidfd: int | None = None
        self._poller: select.poll | None = None
        self._done: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self.backend: str = "blocking"

        if proc.poll() is not None:
            return

        pidfd_open = getattr(os, "pidfd_open", None)
        poll_ctor = getattr(select, "poll", None)
        if pidfd_open is not None and poll_ctor is not None:
            try:
                fd = int(pidfd_open(proc.pid, 0))
            except OSError:
                fd = None
            if fd is not None:
                try:
                    poller = poll_ctor()
                    poller.register(fd, select.POLLIN)
                except Exception:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    raise
                self._pidfd = fd
                self._poller = poller
                self.backend = "pidfd_poll"
                return

        if proc.poll() is not None:
            return

        self._init_thread_fallback()

    def _init_thread_fallback(self) -> None:
        if self._done is not None:
            return
        done = threading.Event()
        self._done = done

        def _reaper() -> None:
            try:
                self._proc.wait()
            finally:
                done.set()

        t = threading.Thread(target=_reaper, name="wattch-proc-wait", daemon=True)
        t.start()
        self._thread = t
        self.backend = "thread_event"

    def wait_slice(self, timeout_s: float) -> bool:
        """Wait up to `timeout_s` for process exit; return True iff the process has exited."""
        if self._proc.poll() is not None:
            return True
        if self._poller is not None:
            timeout_ms = max(1, int(math.ceil(timeout_s * 1000.0)))
            events = self._poller.poll(timeout_ms)
            if events:
                mask = events[0][1]
                if mask & (select.POLLERR | select.POLLNVAL):
                    # Bad/error pidfd must NOT fall into a blocking proc.wait() that
                    # would silently skip remaining guard checks while the child runs.
                    if self._pidfd is not None:
                        try:
                            os.close(self._pidfd)
                        except OSError:
                            pass
                        self._pidfd = None
                    self._poller = None
                    if self._proc.poll() is not None:
                        return True
                    self._init_thread_fallback()
                    return False
                if mask & (select.POLLIN | select.POLLHUP):
                    self._proc.wait()
                    return True
            return self._proc.poll() is not None
        if self._done is not None:
            exited = self._done.wait(timeout=max(0.0, timeout_s))
            if exited:
                self._proc.wait()
                return True
            return False
        self._proc.wait()
        return True

    def wait_exit(self) -> int:
        """Block cleanly until the process exits and return its exit code."""
        if self._done is not None:
            self._done.wait()
        return int(self._proc.wait() or 0)

    def close(self) -> None:
        if self._pidfd is not None:
            try:
                os.close(self._pidfd)
            except OSError:
                pass
            self._pidfd = None
            self._poller = None
        if self._thread is not None and self._proc.poll() is not None:
            self._thread.join(timeout=1.0)

    def __enter__(self) -> _EventProcessWaiter:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class ImpactRunner:
    """Executes a target command with milestone-only RAPL + cgroup v2 telemetry."""

    def __init__(
        self,
        socket_path: str | None = None,
        estimator: ImpactEstimator | None = None,
        *,
        package_source_path: str | None = None,
        observer_cost_w: float | None = None,
    ) -> None:
        self.socket_path = socket_path
        self.estimator = estimator or ImpactEstimator()
        self.package_source_path = package_source_path
        self.observer_cost_w = observer_cost_w

    def run_command(
        self,
        command: Sequence[str],
        *,
        run_id: str | None = None,
        pre_s: float = 3.0,
        post_s: float = 3.0,
        cgroup_path: str | None = None,
        guard_check_s: float | None = 0.25,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        stdout: int | None = None,
        stderr: int | None = None,
        on_target_boundary: Callable[[str], None] | None = None,
    ) -> ImpactRunResult:
        """Run `command` inside an isolated leaf cgroup and return its `ImpactRecord`.

        The optional callback runs inside the measured interval, after the
        TARGET_SPAWN acknowledgement and before requesting TARGET_EXIT.
        """
        if not command:
            raise ValueError("command must not be empty")
        rid = run_id or f"impact-{uuid.uuid4().hex[:12]}"

        transient_cg: Path | None = None
        resolved_cg: Path | None = None
        if cgroup_path is not None:
            resolved_cg = _resolve_cgroup_fs_path(cgroup_path)
        else:
            transient_cg = _try_create_transient_cgroup(rid)
            resolved_cg = transient_cg

        cg_wire_path = str(resolved_cg) if resolved_cg is not None else None
        batches: dict[int, RawSampleBatch] = {}
        batch_order: list[int] = []

        def on_raw_batch(batch: RawSampleBatch) -> None:
            batches[batch.batch_sequence_no] = batch
            batch_order.append(batch.batch_sequence_no)

        waiter_backend: str | None = None
        target_entered_cgroup = False
        post_contaminated = False
        try:
            with WattchClient(self.socket_path, client_name="wattch-impact") as client:
                static_smap = SourceMap.from_sources(
                    client.sources, package_source_path=self.package_source_path
                )
                if static_smap.is_interval_power:
                    waiter_backend = "blocking"
                    target_entered_cgroup = True
                    cg_wire_path = None
                    resolved_cg = None
                    period_ns = static_smap.pkg_energy.nominal_period_ns or 500_000_000
                    poll_ms = max(100, min(250, int(period_ns // 2_000_000)))
                    tail_s = min(1.5, max(0.3, (period_ns / 1e9) * 1.15))
                    client.start_capture(
                        rid,
                        interval_ms=poll_ms,
                        event_reads=False,
                        cgroup_path=None,
                        on_raw_batch=on_raw_batch,
                    )
                    smap = static_smap

                    def stamp_ns(event_id: str, kind: str) -> tuple[int, _DarwinOsSnap | None]:
                        os_snap = _snapshot_darwin_os()
                        ev_ack = client.record_event(rid, event_id, kind)
                        return ev_ack.event.monotonic_ns, os_snap

                    pre_t0: int | None = None
                    pre_os0: _DarwinOsSnap | None = None
                    if pre_s > 0.0:
                        pre_t0, pre_os0 = stamp_ns("pre-start", "PRE_WINDOW_START")
                        time.sleep(pre_s)

                    spawn_ns, spawn_os = stamp_ns("target-spawn", "TARGET_SPAWN")
                    if on_target_boundary is not None:
                        on_target_boundary("TARGET_SPAWN")
                    proc = subprocess.Popen(
                        list(command),
                        env=env,
                        cwd=cwd,
                        stdout=stdout,
                        stderr=stderr,
                    )
                    proc.wait()
                    exit_code = int(proc.returncode or 0)
                    if on_target_boundary is not None:
                        on_target_boundary("TARGET_EXIT")
                    exit_ns, exit_os = stamp_ns("target-exit", "TARGET_EXIT")

                    post_t1: int | None = None
                    post_os1: _DarwinOsSnap | None = None
                    if post_s > 0.0:
                        time.sleep(post_s)
                        post_t1, post_os1 = stamp_ns("recovery-end", "RECOVERY_END")

                    time.sleep(tail_s)
                    client.stop_capture(rid)

                    ordered = [batches[seq] for seq in batch_order]
                    pre_metrics = (
                        extract_interval_slice_metrics(
                            ordered,
                            pre_t0,
                            spawn_ns,
                            smap,
                            os0=pre_os0,
                            os1=spawn_os,
                            subtract_target=False,
                        )
                        if pre_t0 is not None
                        else None
                    )
                    during_metrics = extract_interval_slice_metrics(
                        ordered,
                        spawn_ns,
                        exit_ns,
                        smap,
                        os0=spawn_os,
                        os1=exit_os,
                        subtract_target=True,
                    )
                    post_metrics = (
                        extract_interval_slice_metrics(
                            ordered,
                            exit_ns,
                            post_t1,
                            smap,
                            os0=exit_os,
                            os1=post_os1,
                            subtract_target=False,
                        )
                        if post_t1 is not None
                        else None
                    )
                else:
                    if resolved_cg is not None:
                        procs_file_check = resolved_cg / "cgroup.procs"
                        if not (procs_file_check.is_file() and os.access(procs_file_check, os.W_OK)):
                            if cgroup_path is not None:
                                raise PermissionError(
                                    f"cgroup {resolved_cg} cannot be entered by target "
                                    f"(missing or unwritable {procs_file_check})"
                                )
                            cg_wire_path = None
                            resolved_cg = None

                    req_source_ids = static_smap.required_static_source_ids()
                    try:
                        ack = client.start_capture(
                            rid,
                            interval_ms=0,
                            source_ids=req_source_ids,
                            event_reads=True,
                            cgroup_path=cg_wire_path,
                            on_raw_batch=on_raw_batch,
                        )
                    except Exception:
                        if cg_wire_path is not None and cgroup_path is None:
                            # Daemon may run with --cgroup-switches=off or without cgroup support;
                            # degrade gracefully to system-only capture.
                            cg_wire_path = None
                            resolved_cg = None
                            ack = client.start_capture(
                                rid,
                                interval_ms=0,
                                source_ids=req_source_ids,
                                event_reads=True,
                                cgroup_path=None,
                                on_raw_batch=on_raw_batch,
                            )
                        else:
                            raise

                    if not ack.event_reads:
                        raise RuntimeError("daemon did not grant milestone event_reads")

                    smap = SourceMap.from_sources(
                        client.sources, package_source_path=self.package_source_path
                    )

                    last_stamp_t = time.monotonic()
                    min_stamp_gap_s = 0.015

                    def stamp(
                        event_id: str,
                        kind: str,
                        *,
                        require_fresh_after: int | None = None,
                    ) -> RawSampleBatch:
                        nonlocal last_stamp_t
                        for attempt in range(5):
                            gap = time.monotonic() - last_stamp_t
                            if gap < min_stamp_gap_s:
                                time.sleep(min_stamp_gap_s - gap)
                            ev_id = event_id if attempt == 0 else f"{event_id}-r{attempt}"
                            ev_ack = client.record_event(rid, ev_id, kind)
                            last_stamp_t = time.monotonic()
                            if ev_ack.event.read is not None:
                                bseq = ev_ack.event.read.batch_sequence_no
                                batch = batches.get(bseq)
                                if batch is None:
                                    raise RuntimeError(
                                        f"missing RawSampleBatch {bseq} for milestone {kind}"
                                    )
                                if require_fresh_after is None or bseq > require_fresh_after:
                                    return batch
                            elif require_fresh_after is None and batch_order:
                                # Non-boundary read (e.g. GUARD_CHECK or suppressed RPC):
                                # return latest batch without retrying.
                                return batches[batch_order[-1]]
                            # Daemon throttled a boundary milestone read (e.g. sub-10ms command
                            # like `/bin/true`): wait past min_interval_ms and retry with a
                            # fresh event_id so start/end never alias to the same batch.
                            time.sleep(0.020)
                        raise RuntimeError(
                            f"daemon did not attach a fresh EventRead to milestone {kind}"
                        )

                    pre_batch: RawSampleBatch | None = None
                    if pre_s > 0.0:
                        pre_batch = stamp("pre-start", "PRE_WINDOW_START")
                        time.sleep(pre_s)

                    spawn_batch = stamp(
                        "target-spawn",
                        "TARGET_SPAWN",
                        require_fresh_after=(
                            pre_batch.batch_sequence_no if pre_batch is not None else None
                        ),
                    )
                    if on_target_boundary is not None:
                        on_target_boundary("TARGET_SPAWN")

                    preexec: Callable[[], None] | None = None
                    if resolved_cg is not None:
                        procs_file = resolved_cg / "cgroup.procs"
                        if procs_file.is_file() and os.access(procs_file, os.W_OK):

                            def _enter_cgroup(path: Path = procs_file) -> None:
                                with open(path, "w", encoding="utf-8") as fh:
                                    fh.write(f"{os.getpid()}\n")

                            preexec = _enter_cgroup

                    proc = subprocess.Popen(
                        list(command),
                        env=env,
                        cwd=cwd,
                        stdout=stdout,
                        stderr=stderr,
                        preexec_fn=preexec,
                    )
                    target_entered_cgroup = preexec is not None

                    mid_batches: list[RawSampleBatch] = []
                    if guard_check_s is not None and guard_check_s > 0.0 and cg_wire_path is not None:
                        wait_s = guard_check_s
                        check_idx = 0
                        hid = (
                            smap.high_switch_rate.local_source_id
                            if smap.high_switch_rate is not None
                            else None
                        )
                        with _EventProcessWaiter(proc) as waiter:
                            waiter_backend = waiter.backend
                            while not waiter.wait_slice(wait_s):
                                check_idx += 1
                                mb = stamp(f"guard-check-{check_idx}", "GUARD_CHECK")
                                mid_batches.append(mb)
                                if hid is not None:
                                    hs = _sample_by_id(mb).get(hid)
                                    if hs is not None and hs.numeric_value >= 1.0:
                                        waiter.wait_exit()
                                        break
                                wait_s = min(2.0, wait_s * 2.0)
                            waiter_backend = waiter.backend
                    else:
                        waiter_backend = "blocking"
                        proc.wait()

                    exit_code = int(proc.returncode or 0)
                    if on_target_boundary is not None:
                        on_target_boundary("TARGET_EXIT")
                    exit_batch = stamp(
                        "target-exit",
                        "TARGET_EXIT",
                        require_fresh_after=spawn_batch.batch_sequence_no,
                    )
                    if _cgroup_has_live_processes(resolved_cg):
                        post_contaminated = True

                    post_batch: RawSampleBatch | None = None
                    if post_s > 0.0:
                        time.sleep(post_s)
                        post_batch = stamp(
                            "recovery-end",
                            "RECOVERY_END",
                            require_fresh_after=exit_batch.batch_sequence_no,
                        )
                        if _cgroup_has_live_processes(resolved_cg):
                            post_contaminated = True

                    client.stop_capture(rid)

                    pre_metrics = (
                        extract_slice_metrics(pre_batch, spawn_batch, smap, subtract_target=False)
                        if pre_batch is not None
                        else None
                    )
                    during_metrics = extract_slice_metrics(
                        spawn_batch,
                        exit_batch,
                        smap,
                        subtract_target=True,
                        intermediate_batches=mid_batches,
                    )
                    post_metrics = (
                        extract_slice_metrics(exit_batch, post_batch, smap, subtract_target=False)
                        if post_batch is not None
                        else None
                    )
                    if post_metrics is not None and (
                        (post_metrics.tgt_cpu_frac is not None and post_metrics.tgt_cpu_frac > 0.0)
                        or post_metrics.tgt_wake_s > 0.0
                    ):
                        post_contaminated = True
                    if post_contaminated:
                        post_metrics = None

            pre_slice = (
                BackgroundSlice(
                    pkg_w=pre_metrics.pkg_w,
                    duration_s=pre_metrics.duration_s,
                    rest=RestFeatures(
                        wake_s=pre_metrics.rest_wake_s,
                        cpu_frac=pre_metrics.rest_cpu_frac,
                    ),
                )
                if pre_metrics is not None
                else None
            )
            post_slice = (
                BackgroundSlice(
                    pkg_w=post_metrics.pkg_w,
                    duration_s=post_metrics.duration_s,
                    rest=RestFeatures(
                        wake_s=post_metrics.rest_wake_s,
                        cpu_frac=post_metrics.rest_cpu_frac,
                    ),
                )
                if post_metrics is not None
                else None
            )

            target_counters: dict[str, float] = {
                "sys_wake_s": during_metrics.sys_wake_s,
                "tgt_wake_s": during_metrics.tgt_wake_s,
                "rest_wake_s": during_metrics.rest_wake_s,
            }
            if during_metrics.sys_cpu_frac is not None:
                target_counters["sys_cpu_frac"] = during_metrics.sys_cpu_frac
            if during_metrics.tgt_cpu_frac is not None:
                target_counters["tgt_cpu_frac"] = during_metrics.tgt_cpu_frac
            if during_metrics.rest_cpu_frac is not None:
                target_counters["rest_cpu_frac"] = during_metrics.rest_cpu_frac
            if during_metrics.cstate_usage_s is not None:
                target_counters["sys_cstate_usage_s"] = during_metrics.cstate_usage_s
            if during_metrics.gpu_w is not None:
                target_counters["gpu_w"] = during_metrics.gpu_w
            if during_metrics.ane_w is not None:
                target_counters["ane_w"] = during_metrics.ane_w
            if pre_metrics is not None and post_metrics is not None:
                # Horizon net energy impact across [TARGET_SPAWN, RECOVERY_END] against
                # the pre-run baseline rate: captures negative energy impact when a target
                # accelerates a finite neighbor into early completion + deeper idle.
                horizon_s = during_metrics.duration_s + post_metrics.duration_s
                horizon_actual_j = (
                    during_metrics.pkg_w * during_metrics.duration_s
                    + post_metrics.pkg_w * post_metrics.duration_s
                )
                target_counters["horizon_duration_s"] = horizon_s
                target_counters["horizon_impact_j"] = (
                    horizon_actual_j - pre_metrics.pkg_w * horizon_s
                )

            wrap_disc = (
                during_metrics.wrap_discontinuous
                or (pre_metrics.wrap_discontinuous if pre_metrics else False)
                or (post_metrics.wrap_discontinuous if post_metrics else False)
            )
            high_sw = (
                during_metrics.high_switch_rate
                or (pre_metrics.high_switch_rate if pre_metrics else False)
                or (post_metrics.high_switch_rate if post_metrics else False)
            )
            power_gap = any(
                m is not None
                and m.power_coverage is not None
                and m.power_coverage < MIN_POWER_COVERAGE
                for m in (pre_metrics, during_metrics, post_metrics)
            )

            obs = RunObservation(
                run_id=rid,
                target_duration_s=during_metrics.duration_s,
                target_pkg_w=during_metrics.pkg_w,
                during_rest=RestFeatures(
                    wake_s=during_metrics.rest_wake_s,
                    cpu_frac=during_metrics.rest_cpu_frac,
                ),
                pre=pre_slice,
                post=post_slice,
                boundary=smap.pkg_energy.source_path,
                target_counters=target_counters,
                wrap_discontinuous=wrap_disc,
                high_switch_rate=high_sw,
                power_coverage_gap=power_gap,
                observer_cost_w=self.observer_cost_w,
                target_isolated=(target_entered_cgroup and during_metrics.target_subtracted),
            )
            record = self.estimator.estimate(obs)
            return ImpactRunResult(
                record=record,
                exit_code=exit_code,
                cgroup_path=cg_wire_path,
                pre_metrics=pre_metrics,
                during_metrics=during_metrics,
                post_metrics=post_metrics,
                waiter_backend=waiter_backend,
            )
        finally:
            _cleanup_transient_cgroup(transient_cg)


def _parse_cpu_list(spec: str) -> set[int]:
    """Parse a Linux sysfs CPU list such as '0-3,8,10-11' into a set of CPU ids."""
    cpus: set[int] = set()
    for part in spec.strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if hi >= lo:
                cpus.update(range(lo, hi + 1))
        else:
            cpus.add(int(part))
    return cpus


_ONLINE_CPUS_PATH = Path("/sys/devices/system/cpu/online")


def _online_cpus(online_path: Path | None = None) -> set[int]:
    path = _ONLINE_CPUS_PATH if online_path is None else online_path
    try:
        parsed = _parse_cpu_list(path.read_text(encoding="utf-8"))
        if parsed:
            return parsed
    except (OSError, ValueError):
        pass
    return set(range(max(1, os.cpu_count() or 1)))


def _release_cpu_pinning() -> None:
    """Let the calling process run on every online CPU the host allows.

    Calibration workers inherit the caller's affinity. A caller pinned to one CPU would
    otherwise stack every worker of the multi-core ramp on that CPU, and the model would
    be calibrated for a single core only.
    """
    if not hasattr(os, "sched_setaffinity"):
        return
    try:
        os.sched_setaffinity(0, _online_cpus())
    except OSError:
        pass


_CAL_WORKER_SCRIPT = r"""
import math, os, select, sys, time

def _parse_cpu_list(spec):
    cpus = set()
    for part in spec.strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = (int(x) for x in part.split("-", 1))
            if hi >= lo:
                cpus.update(range(lo, hi + 1))
        else:
            cpus.add(int(part))
    return cpus

if hasattr(os, "sched_setaffinity"):
    try:
        try:
            with open("/sys/devices/system/cpu/online", encoding="utf-8") as fh:
                cpus = _parse_cpu_list(fh.read())
        except (OSError, ValueError):
            cpus = set()
        if not cpus:
            cpus = set(range(max(1, os.cpu_count() or 1)))
        os.sched_setaffinity(0, cpus)
    except OSError:
        pass

wake_hz = float(sys.argv[1])
duty_frac = float(sys.argv[2])
duration_s = float(sys.argv[3])
parent_pid = int(sys.argv[4]) if len(sys.argv) > 4 else None
if parent_pid is not None:
    # Validation prewarms the interpreter before capture. The parent sends
    # an absolute deadline on the local monotonic clock at the target boundary.
    print("ready", flush=True)
    deadline = sys.stdin.readline()
    if not deadline:
        sys.exit(0)
    delay = float(deadline) - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    print(time.monotonic(), flush=True)
end_t = time.monotonic() + duration_s
if wake_hz <= 0.0 and duty_frac <= 0.0:
    while time.monotonic() < end_t and (parent_pid is None or os.getppid() == parent_pid):
        time.sleep(min(0.2, max(0.0, end_t - time.monotonic())))
elif duty_frac >= 0.999:
    x = 1.0001
    while time.monotonic() < end_t and (parent_pid is None or os.getppid() == parent_pid):
        for _ in range(10_000):
            x = math.sin(x) + 1.5
else:
    period = 1.0 / max(1.0, wake_hz)
    busy_s = period * max(0.0, min(0.99, duty_frac))
    sleep_s = max(0.0, period - busy_s)
    x = 1.0001
    while parent_pid is None or os.getppid() == parent_pid:
        now = time.monotonic()
        if now >= end_t:
            break
        if busy_s > 0.0:
            busy_end = min(end_t, now + busy_s)
            while time.monotonic() < busy_end:
                for _ in range(250):
                    x = (x * 1.000001) % 3.14159
        rem = end_t - time.monotonic()
        if rem <= 0.0:
            break
        if sleep_s > 0.0:
            select.select([], [], [], min(sleep_s, rem))
if parent_pid is not None:
    print(time.monotonic(), flush=True)
"""


def _spawn_calibration_workers(
    n_workers: int, wake_hz: float, duty_frac: float, duration_s: float, *, controlled: bool = False
) -> list[subprocess.Popen[bytes]]:
    """Spawn calibration workers via posix_spawn (no fork() inside multithreaded client)."""
    procs: list[subprocess.Popen[bytes]] = []
    cmd = [
        sys.executable,
        "-B",
        "-c",
        _CAL_WORKER_SCRIPT,
        f"{wake_hz:.6f}",
        f"{duty_frac:.6f}",
        f"{duration_s:.6f}",
    ]
    if controlled:
        cmd.append(str(os.getpid()))
    stream = subprocess.PIPE if controlled else subprocess.DEVNULL
    try:
        for _ in range(n_workers):
            procs.append(
                subprocess.Popen(
                    cmd, stdin=stream, stdout=stream, stderr=subprocess.DEVNULL, close_fds=True
                )
            )
    except BaseException:
        for proc in procs:
            proc.kill()
            proc.communicate()
        raise
    return procs


def _stop_calibration_workers(workers: Sequence[subprocess.Popen[bytes]]) -> None:
    for p in workers:
        try:
            p.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=1.0)


def _calibration_worker(wake_hz: float, duty_frac: float, duration_s: float) -> None:
    """Synthetic background pulse worker: `wake_hz` voluntary sleeps/s at `duty_frac` busy."""
    _release_cpu_pinning()
    end_t = time.monotonic() + duration_s
    if wake_hz <= 0.0 and duty_frac <= 0.0:
        while time.monotonic() < end_t:
            time.sleep(min(0.2, max(0.0, end_t - time.monotonic())))
        return
    if duty_frac >= 0.999:
        x = 1.0001
        while time.monotonic() < end_t:
            for _ in range(10_000):
                x = math.sin(x) + 1.5
        return
    period = 1.0 / max(1.0, wake_hz)
    busy_s = period * max(0.0, min(0.99, duty_frac))
    sleep_s = max(0.0, period - busy_s)
    x = 1.0001
    while True:
        now = time.monotonic()
        if now >= end_t:
            break
        if busy_s > 0.0:
            busy_end = min(end_t, now + busy_s)
            while time.monotonic() < busy_end:
                for _ in range(250):
                    x = (x * 1.000001) % 3.14159
        rem = end_t - time.monotonic()
        if rem <= 0.0:
            break
        if sleep_s > 0.0:
            select.select([], [], [], min(sleep_s, rem))


def default_calibration_schedule(n_cpus: int) -> list[tuple[str, int, float, float]]:
    """Compact ~50 s host calibration sweep covering wakeup cliff and multi-core CPU slope.

    Returns tuples of `(label, n_workers, per_worker_wake_hz, per_worker_duty_frac)`.
    """
    w2 = min(2, max(1, n_cpus))
    w4 = min(4, max(1, n_cpus))
    w_hi = min(max(4, n_cpus // 2), 8)
    return [
        ("idle-1", 0, 0.0, 0.0),
        ("idle-2", 0, 0.0, 0.0),
        # Low-duty wakeup cliff (C-state demotion regime)
        ("wake-10", 1, 10.0, 0.0),
        ("wake-50", 1, 50.0, 0.0),
        ("wake-200", 1, 200.0, 0.0),
        ("wake-600", 1, 600.0, 0.0),
        ("wake-1500", 1, 1500.0, 0.0),
        ("wake-3000", 2, 1500.0, 0.0),
        # Low/medium single-core duty across wakeup regimes
        ("cpu1-d05-w50", 1, 50.0, 0.05),
        ("cpu1-d15-w100", 1, 100.0, 0.15),
        ("cpu1-d30-w100", 1, 100.0, 0.30),
        ("cpu1-d50-w100", 1, 100.0, 0.50),
        ("cpu1-d50-w1000", 1, 1000.0, 0.50),
        ("cpu1-d100", 1, 0.0, 1.0),
        # Multi-core duty ramp (concurrent background / stress regimes)
        (f"cpu{w2}-d25-w200", w2, 200.0, 0.25),
        (f"cpu{w2}-d50-w200", w2, 200.0, 0.50),
        (f"cpu{w2}-d100", w2, 0.0, 1.0),
        (f"cpu{w4}-d25-w200", w4, 200.0, 0.25),
        (f"cpu{w4}-d50-w200", w4, 200.0, 0.50),
        (f"cpu{w4}-d100", w4, 0.0, 1.0),
        (f"cpu{w_hi}-d50-w100", w_hi, 100.0, 0.50),
        ("idle-3", 0, 0.0, 0.0),
    ]


def calibrate_host(
    socket_path: str | None = None,
    *,
    point_duration_s: float = 2.0,
    settle_s: float = 0.25,
    package_source_path: str | None = None,
    cgroup_path: str | None = None,
    schedule: Sequence[tuple[str, int, float, float]] | None = None,
    progress_cb: Callable[[CalibrationPoint], None] | None = None,
) -> LocalKnnBackgroundModel:
    """Run a background-only wakeup x duty sweep and fit a `LocalKnnBackgroundModel`."""
    n_cpus = max(1, os.cpu_count() or 1)
    sched = list(schedule) if schedule is not None else default_calibration_schedule(n_cpus)
    rid = f"calibrate-{uuid.uuid4().hex[:10]}"

    # Pass an empty leaf cgroup so calibration reads the exact same `system/scheduler/voluntary_switches`
    # counter (e.g. perf_filtered) that `ImpactRunner.run_command` reads.
    transient_cg: Path | None = None
    cg_wire_path: str | None = None
    if cgroup_path is not None:
        cg_wire_path = str(_resolve_cgroup_fs_path(cgroup_path))
    else:
        transient_cg = _try_create_transient_cgroup(rid)
        if transient_cg is not None:
            cg_wire_path = str(transient_cg)

    batches: dict[int, RawSampleBatch] = {}
    batch_order: list[int] = []

    def on_raw_batch(batch: RawSampleBatch) -> None:
        batches[batch.batch_sequence_no] = batch
        batch_order.append(batch.batch_sequence_no)

    points: list[CalibrationPoint] = []

    try:
        with WattchClient(socket_path, client_name="wattch-impact-calibrate") as client:
            static_smap = SourceMap.from_sources(
                client.sources, package_source_path=package_source_path, n_cpus=n_cpus
            )
            if static_smap.is_interval_power:
                period_ns = static_smap.pkg_energy.nominal_period_ns or 500_000_000
                poll_ms = max(100, min(250, int(period_ns // 2_000_000)))
                tail_s = min(1.5, max(0.3, (period_ns / 1e9) * 1.15))
                client.start_capture(
                    rid,
                    interval_ms=poll_ms,
                    event_reads=False,
                    cgroup_path=None,
                    on_raw_batch=on_raw_batch,
                )
                smap = static_smap
                intervals: list[tuple[str, int, int, _DarwinOsSnap | None, _DarwinOsSnap | None]] = []
                for idx, (label, n_workers, wake_hz, duty_frac) in enumerate(sched):
                    total_w_s = settle_s + point_duration_s + 0.35
                    workers = _spawn_calibration_workers(n_workers, wake_hz, duty_frac, total_w_s)
                    try:
                        if settle_s > 0.0:
                            time.sleep(settle_s)
                        os0 = _snapshot_darwin_os()
                        t0_ns = client.record_event(rid, f"cal-{idx}-start", "CAL_POINT_START").event.monotonic_ns
                        time.sleep(point_duration_s)
                        os1 = _snapshot_darwin_os()
                        t1_ns = client.record_event(rid, f"cal-{idx}-end", "CAL_POINT_END").event.monotonic_ns
                    finally:
                        _stop_calibration_workers(workers)
                    intervals.append((label, t0_ns, t1_ns, os0, os1))

                time.sleep(tail_s)
                client.stop_capture(rid)
                ordered = [batches[seq] for seq in batch_order]
                for label, t0_ns, t1_ns, os0, os1 in intervals:
                    sl = extract_interval_slice_metrics(
                        ordered, t0_ns, t1_ns, smap, os0=os0, os1=os1, subtract_target=False
                    )
                    pt = CalibrationPoint(
                        wake_s=sl.sys_wake_s,
                        pkg_w=sl.pkg_w,
                        cpu_frac=sl.sys_cpu_frac,
                        label=label,
                    )
                    points.append(pt)
                    if progress_cb is not None:
                        progress_cb(pt)
            else:
                req_source_ids = static_smap.required_static_source_ids()
                try:
                    ack = client.start_capture(
                        rid,
                        interval_ms=0,
                        source_ids=req_source_ids,
                        event_reads=True,
                        cgroup_path=cg_wire_path,
                        on_raw_batch=on_raw_batch,
                    )
                except Exception:
                    if cg_wire_path is not None and cgroup_path is None:
                        cg_wire_path = None
                        ack = client.start_capture(
                            rid,
                            interval_ms=0,
                            source_ids=req_source_ids,
                            event_reads=True,
                            cgroup_path=None,
                            on_raw_batch=on_raw_batch,
                        )
                    else:
                        raise

                if not ack.event_reads:
                    raise RuntimeError("daemon did not grant milestone event_reads")

                smap = SourceMap.from_sources(
                    client.sources, package_source_path=package_source_path, n_cpus=n_cpus
                )

                last_stamp_t = time.monotonic()
                min_stamp_gap_s = 0.015

                def stamp(event_id: str, kind: str) -> RawSampleBatch:
                    nonlocal last_stamp_t
                    gap = time.monotonic() - last_stamp_t
                    if gap < min_stamp_gap_s:
                        time.sleep(min_stamp_gap_s - gap)
                    ev_ack = client.record_event(rid, event_id, kind)
                    last_stamp_t = time.monotonic()
                    if ev_ack.event.read is None:
                        raise RuntimeError(f"missing EventRead on {kind}")
                    return batches[ev_ack.event.read.batch_sequence_no]

                for idx, (label, n_workers, wake_hz, duty_frac) in enumerate(sched):
                    total_w_s = settle_s + point_duration_s + 0.35
                    workers = _spawn_calibration_workers(n_workers, wake_hz, duty_frac, total_w_s)
                    try:
                        if settle_s > 0.0:
                            time.sleep(settle_s)
                        b0 = stamp(f"cal-{idx}-start", "CAL_POINT_START")
                        time.sleep(point_duration_s)
                        b1 = stamp(f"cal-{idx}-end", "CAL_POINT_END")
                    finally:
                        _stop_calibration_workers(workers)

                    sl = extract_slice_metrics(b0, b1, smap, subtract_target=False)
                    if sl.wrap_discontinuous or sl.high_switch_rate:
                        # Skip discontinuous or guard-tripped calibration slices so
                        # total `/proc/stat` `ctxt/s` is never mixed with filtered
                        # voluntary switches under `wake_s`.
                        continue
                    pt = CalibrationPoint(
                        wake_s=sl.sys_wake_s,
                        pkg_w=sl.pkg_w,
                        cpu_frac=sl.sys_cpu_frac,
                        label=label,
                    )
                    points.append(pt)
                    if progress_cb is not None:
                        progress_cb(pt)

                client.stop_capture(rid)
    finally:
        _cleanup_transient_cgroup(transient_cg)

    model = LocalKnnBackgroundModel()
    model.fit(points)
    return model
