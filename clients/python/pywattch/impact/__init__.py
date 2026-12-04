"""Counterfactual energy-impact estimation library (`wattch-impactd` core, ADR 0004)."""
from .estimator import ESTIMATOR_VERSION, ImpactEstimator
from .model import LocalKnnBackgroundModel, UncalibratedModelError
from .runner import ImpactRunner, ImpactRunResult, SourceMap, calibrate_host
from .schema import (
    BackgroundSlice,
    CalibrationPoint,
    EstimatePair,
    ImpactRecord,
    ModelPrediction,
    RestFeatures,
    RunObservation,
    ValidityStatus,
)

__all__ = [
    "BackgroundSlice",
    "CalibrationPoint",
    "ESTIMATOR_VERSION",
    "EstimatePair",
    "ImpactEstimator",
    "ImpactRecord",
    "ImpactRunResult",
    "ImpactRunner",
    "LocalKnnBackgroundModel",
    "ModelPrediction",
    "RestFeatures",
    "RunObservation",
    "SourceMap",
    "UncalibratedModelError",
    "ValidityStatus",
    "calibrate_host",
]
