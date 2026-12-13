"""Typed data structures for Wattch counterfactual energy-impact estimation (ADR 0004)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ValidityStatus(str, Enum):
    VALID = "VALID"
    DEGRADED = "DEGRADED"
    INVALID = "INVALID"


@dataclass(frozen=True)
class CalibrationPoint:
    """One background-only calibration observation on this host."""

    wake_s: float
    pkg_w: float
    cpu_frac: float | None = None
    active_cpus: float | None = None
    label: str = ""
    cstate_pc2: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CalibrationPoint:
        return cls(
            wake_s=float(data["wake_s"]),
            pkg_w=float(data["pkg_w"]),
            cpu_frac=None if data.get("cpu_frac") is None else float(data["cpu_frac"]),
            active_cpus=None if data.get("active_cpus") is None else float(data["active_cpus"]),
            label=str(data.get("label", "")),
            cstate_pc2=None if data.get("cstate_pc2") is None else float(data["cstate_pc2"]),
        )


@dataclass(frozen=True)
class RestFeatures:
    """Observable rest-of-system demand features (no target-perturbed live package state)."""

    wake_s: float
    cpu_frac: float | None = None
    active_cpus: float | None = None


@dataclass(frozen=True)
class BackgroundSlice:
    """Measured meter power and rest-of-system features when target is absent (pre/post anchor)."""

    pkg_w: float
    duration_s: float
    rest: RestFeatures


@dataclass(frozen=True)
class RunObservation:
    """Complete raw observation of one target execution window for impact estimation."""

    run_id: str
    target_duration_s: float
    target_pkg_w: float
    during_rest: RestFeatures
    pre: BackgroundSlice | None = None
    post: BackgroundSlice | None = None
    boundary: str = "package-0"
    target_counters: dict[str, float] = field(default_factory=dict)
    wrap_discontinuous: bool = False
    high_switch_rate: bool = False
    # True when interval power samples left part of a measured window uncovered, so its
    # average power was extrapolated over time with no power evidence.
    power_coverage_gap: bool = False
    observer_cost_w: float | None = None
    # False when `during_rest` could not have the target's own activity removed (no per-target
    # counters), i.e. the "rest" features still describe the whole system, target included.
    target_isolated: bool = True

    @property
    def target_pkg_j(self) -> float:
        return self.target_pkg_w * self.target_duration_s


@dataclass(frozen=True)
class ModelPrediction:
    """Output of a counterfactual background model at a single rest-of-system state."""

    predicted_w: float
    local_std_w: float
    nearest_dist: float
    ood_threshold: float
    in_range: bool
    neighbors_used: int
    local_tail_w: float = 0.0


@dataclass(frozen=True)
class EstimatePair:
    """One named energy-impact estimate (in W and J) plus its baseline power."""

    baseline_w: float | None
    impact_w: float | None
    impact_j: float | None
    uncertainty_w: float | None


@dataclass(frozen=True)
class ImpactRecord:
    """Canonical result record consumed by CLI, VS Code, MCP, and audit workflows (ADR 0004)."""

    run_id: str
    boundary: str
    claim_wording: str
    duration_s: float
    measured_pkg_w: float
    measured_pkg_j: float
    level: EstimatePair
    drift_adjusted: EstimatePair
    validity: ValidityStatus
    reasons: tuple[str, ...]
    anchor_w: float | None
    raw_anchor_gap_w: float | None
    model_anchor_gap_w: float | None
    ood_distance: float | None
    ood_threshold: float | None
    in_calibrated_range: bool
    estimator_version: str
    model_digest: str
    observer_cost_w: float | None
    target_counters: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["validity"] = self.validity.value
        d["reasons"] = list(self.reasons)
        return d
