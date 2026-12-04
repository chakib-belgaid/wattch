"""Pure, clock-free counterfactual impact estimator (Approach A + Approach B, ADR 0004)."""
from __future__ import annotations

import math

from .model import LocalKnnBackgroundModel
from .schema import (
    EstimatePair,
    ImpactRecord,
    RunObservation,
    ValidityStatus,
)

ESTIMATOR_VERSION = "0.4.0-alpha"
DEFAULT_CLAIM_WORDING = (
    "Measured whole-package energy impact (measured boundary minus estimated "
    "rest-of-system counterfactual baseline); not the target's private energy."
)


class ImpactEstimator:
    """Computes both Approach A (`level`) and Approach B (`drift_adjusted`) impact estimates.

    Runs identically on live `wattch-powerd` milestone streams and replayed `wattch-lab` traces.
    """

    def __init__(
        self,
        model: LocalKnnBackgroundModel | None = None,
        anchor_gap_tol_w: float | None = 0.50,
        divergence_tol_w: float = 0.75,
        repeat_noise_floor_w: float = 0.07,
    ) -> None:
        self.model = model
        self.anchor_gap_tol_w = None if anchor_gap_tol_w is None else float(anchor_gap_tol_w)
        self.divergence_tol_w = float(divergence_tol_w)
        self.repeat_noise_floor_w = float(repeat_noise_floor_w)

    def estimate(self, obs: RunObservation) -> ImpactRecord:
        reasons: list[str] = []
        invalid = False

        if obs.target_duration_s <= 0.0 or not math.isfinite(obs.target_pkg_w):
            reasons.append("invalid_measurement_window")
            invalid = True
        if obs.wrap_discontinuous:
            reasons.append("wrap_discontinuous")
            invalid = True
        if obs.high_switch_rate:
            reasons.append("high_switch_rate")

        # --- Approach A: Level-only baseline (zero treatment-period predictor assumptions) ---
        level_base_w: float | None = None
        raw_anchor_gap_w: float | None = None
        if obs.pre is not None and obs.post is not None:
            level_base_w = 0.5 * (obs.pre.pkg_w + obs.post.pkg_w)
            raw_anchor_gap_w = abs(obs.post.pkg_w - obs.pre.pkg_w)
        elif obs.pre is not None:
            level_base_w = obs.pre.pkg_w
        elif obs.post is not None:
            level_base_w = obs.post.pkg_w

        if level_base_w is not None:
            level_imp_w = obs.target_pkg_w - level_base_w
            level_unc_w = math.hypot(
                self.repeat_noise_floor_w,
                0.5 * raw_anchor_gap_w if raw_anchor_gap_w is not None else 0.0,
            )
            level_pair = EstimatePair(
                baseline_w=level_base_w,
                impact_w=level_imp_w,
                impact_j=level_imp_w * obs.target_duration_s,
                uncertainty_w=level_unc_w,
            )
        else:
            level_pair = EstimatePair(None, None, None, None)

        # --- Approach B: Drift-adjusted counterfactual baseline (model + pre/post anchor) ---
        anchor_w: float | None = None
        model_anchor_gap_w: float | None = None
        ood_distance: float | None = None
        ood_threshold: float | None = None
        in_range = False
        model_digest = self.model.model_digest if (self.model and self.model.is_fitted) else "uncalibrated"

        eff_anchor_tol_w = (
            self.anchor_gap_tol_w
            if self.anchor_gap_tol_w is not None
            else max(
                0.50,
                1.0 * (self.model.loo_med_ae_w or 0.50) if self.model is not None else 0.50,
            )
        )
        explained_shift_w = 0.0

        if self.model is None or not self.model.is_fitted:
            reasons.append("model_uncalibrated")
            drift_pair = level_pair
        else:
            pred_during = self.model.predict(obs.during_rest)
            ood_distance = pred_during.nearest_dist
            ood_threshold = pred_during.ood_threshold
            in_range = pred_during.in_range

            anchors: list[float] = []
            anchor_preds: list[float] = []
            if obs.pre is not None:
                p_pre = self.model.predict(obs.pre.rest)
                anchors.append(obs.pre.pkg_w - p_pre.predicted_w)
                anchor_preds.append(p_pre.predicted_w)
            if obs.post is not None:
                p_post = self.model.predict(obs.post.rest)
                anchors.append(obs.post.pkg_w - p_post.predicted_w)
                anchor_preds.append(p_post.predicted_w)

            if anchor_preds:
                mean_anchor_pred = sum(anchor_preds) / len(anchor_preds)
                explained_shift_w = abs(pred_during.predicted_w - mean_anchor_pred)

            if len(anchors) == 2:
                anchor_w = 0.5 * (anchors[0] + anchors[1])
                model_anchor_gap_w = abs(anchors[1] - anchors[0])
            elif len(anchors) == 1:
                anchor_w = anchors[0]
            else:
                # Pure model-only counterfactual (no immediate pre/post anchor)
                anchor_w = 0.0
                reasons.append("unanchored_model_only")

            if model_anchor_gap_w is not None and model_anchor_gap_w > eff_anchor_tol_w:
                reasons.append("anchor_gap_exceeded")

            if not in_range:
                reasons.append("out_of_calibrated_range")
                # Fallback to level-only baseline when available, never silently extrapolate
                if level_base_w is not None:
                    fb_imp_w = obs.target_pkg_w - level_base_w
                    fb_unc_w = math.hypot(
                        level_pair.uncertainty_w or self.repeat_noise_floor_w,
                        pred_during.local_std_w,
                    )
                    drift_pair = EstimatePair(
                        baseline_w=level_base_w,
                        impact_w=fb_imp_w,
                        impact_j=fb_imp_w * obs.target_duration_s,
                        uncertainty_w=fb_unc_w,
                    )
                else:
                    # No anchor available: still surface model output with OOD flag & wide uncertainty
                    base_w = pred_during.predicted_w
                    imp_w = obs.target_pkg_w - base_w
                    drift_pair = EstimatePair(
                        baseline_w=base_w,
                        impact_w=imp_w,
                        impact_j=imp_w * obs.target_duration_s,
                        uncertainty_w=2.0 * pred_during.local_std_w,
                    )
            else:
                drift_base_w = max(0.0, pred_during.predicted_w + (anchor_w or 0.0))
                drift_imp_w = obs.target_pkg_w - drift_base_w
                # When anchored on pre/post, error scales with drift + anchor gap rather than full level error
                gap_term = 0.5 * model_anchor_gap_w if model_anchor_gap_w is not None else 0.0
                model_term = (
                    pred_during.local_std_w
                    if (obs.pre is None and obs.post is None)
                    else min(pred_during.local_std_w, abs(drift_base_w - (level_base_w or drift_base_w)) + self.repeat_noise_floor_w)
                )
                drift_unc_w = math.hypot(self.repeat_noise_floor_w, math.hypot(gap_term, model_term))
                drift_pair = EstimatePair(
                    baseline_w=drift_base_w,
                    impact_w=drift_imp_w,
                    impact_j=drift_imp_w * obs.target_duration_s,
                    uncertainty_w=drift_unc_w,
                )

        if (
            level_pair.impact_w is not None
            and drift_pair.impact_w is not None
            and abs(drift_pair.impact_w - level_pair.impact_w) > self.divergence_tol_w
        ):
            div_w = abs(drift_pair.impact_w - level_pair.impact_w)
            # Only degrade when the divergence is NOT explained by a commensurate modeled
            # rest-of-system shift with an intact pre/post anchor.
            anchor_ok = (
                model_anchor_gap_w is None or model_anchor_gap_w <= eff_anchor_tol_w
            )
            if not (in_range and anchor_ok and explained_shift_w >= 0.5 * div_w):
                reasons.append("level_drift_divergence")

        if level_pair.impact_w is None and drift_pair.impact_w is None:
            invalid = True
            if "no_baseline_available" not in reasons:
                reasons.append("no_baseline_available")

        if invalid:
            status = ValidityStatus.INVALID
        elif reasons:
            status = ValidityStatus.DEGRADED
        else:
            status = ValidityStatus.VALID

        return ImpactRecord(
            run_id=obs.run_id,
            boundary=obs.boundary,
            claim_wording=DEFAULT_CLAIM_WORDING,
            duration_s=obs.target_duration_s,
            measured_pkg_w=obs.target_pkg_w,
            measured_pkg_j=obs.target_pkg_j,
            level=level_pair,
            drift_adjusted=drift_pair,
            validity=status,
            reasons=tuple(reasons),
            anchor_w=anchor_w,
            raw_anchor_gap_w=raw_anchor_gap_w,
            model_anchor_gap_w=model_anchor_gap_w,
            ood_distance=ood_distance,
            ood_threshold=ood_threshold,
            in_calibrated_range=in_range,
            estimator_version=ESTIMATOR_VERSION,
            model_digest=model_digest,
            observer_cost_w=obs.observer_cost_w,
            target_counters=dict(obs.target_counters),
        )
