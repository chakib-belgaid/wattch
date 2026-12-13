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

ESTIMATOR_VERSION = "0.4.2"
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
        divergence_sigma: float = 2.0,
        max_local_std_w: float | None = 5.0,
    ) -> None:
        self.model = model
        self.anchor_gap_tol_w = None if anchor_gap_tol_w is None else float(anchor_gap_tol_w)
        self.divergence_tol_w = float(divergence_tol_w)
        self.repeat_noise_floor_w = float(repeat_noise_floor_w)
        self.divergence_sigma = float(divergence_sigma)
        self.max_local_std_w = None if max_local_std_w is None else float(max_local_std_w)

    def _has_required_features(self, obs: RunObservation) -> bool:
        if self.model is None:
            return False
        rests = [obs.during_rest]
        if obs.pre is not None:
            rests.append(obs.pre.rest)
        if obs.post is not None:
            rests.append(obs.post.rest)
        for rest in rests:
            if self.model.use_cpu_frac and rest.cpu_frac is None:
                return False
            if self.model.use_active_cpus and rest.active_cpus is None:
                return False
        return True

    def estimate(self, obs: RunObservation) -> ImpactRecord:
        reasons: list[str] = []
        invalid = False

        if obs.target_duration_s <= 0.0 or not math.isfinite(obs.target_pkg_w):
            reasons.append("invalid_measurement_window")
            invalid = True
        if obs.wrap_discontinuous:
            reasons.append("wrap_discontinuous")
            invalid = True
        if obs.power_coverage_gap:
            reasons.append("power_coverage_gap")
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
        model_unc_w = 0.0
        anchors_in_range = True

        if self.model is None or not self.model.is_fitted:
            reasons.append("model_uncalibrated")
            drift_pair = level_pair
        elif not self._has_required_features(obs):
            reasons.append("missing_model_features")
            if not obs.target_isolated:
                reasons.append("target_not_isolated")
            drift_pair = level_pair
        else:
            pred_during = self.model.predict(obs.during_rest)
            ood_distance = pred_during.nearest_dist
            ood_threshold = pred_during.ood_threshold
            in_range = pred_during.in_range

            model_unc_w = pred_during.local_std_w
            local_spread_w = max(pred_during.local_std_w, pred_during.local_tail_w)

            anchors: list[float] = []
            for anchor_slice in (obs.pre, obs.post):
                if anchor_slice is None:
                    continue
                p_anchor = self.model.predict(anchor_slice.rest)
                anchors.append(anchor_slice.pkg_w - p_anchor.predicted_w)
                model_unc_w = max(model_unc_w, p_anchor.local_std_w)
                local_spread_w = max(local_spread_w, p_anchor.local_std_w, p_anchor.local_tail_w)
                anchors_in_range = anchors_in_range and p_anchor.in_range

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
            if not anchors_in_range:
                # The anchor residual would itself be an extrapolation.
                reasons.append("anchor_out_of_calibrated_range")
            if not obs.target_isolated:
                # `during_rest` still contains the target, so the model would explain the
                # target's own power away as background.
                reasons.append("target_not_isolated")

            high_var = (self.max_local_std_w is not None) and (
                local_spread_w > self.max_local_std_w
            )
            if high_var:
                # Local calibration neighborhood has high residual spread or a multimodal
                # close-neighbor split (e.g., HWP frequency multistability / 2D `(wake_s, cpu_frac)`
                # degeneracy); abstain rather than emit an ungrounded counterfactual estimate.
                reasons.append("calibration_high_variance")

            if not (in_range and anchors_in_range and obs.target_isolated) or high_var:
                # Fallback to level-only baseline when available, never silently extrapolate
                if level_base_w is not None:
                    fb_imp_w = obs.target_pkg_w - level_base_w
                    fb_unc_w = math.hypot(
                        level_pair.uncertainty_w or self.repeat_noise_floor_w,
                        model_unc_w,
                    )
                    drift_pair = EstimatePair(
                        baseline_w=level_base_w,
                        impact_w=fb_imp_w,
                        impact_j=fb_imp_w * obs.target_duration_s,
                        uncertainty_w=fb_unc_w,
                    )
                elif (not obs.target_isolated) or high_var:
                    # Without an anchor AND without target isolation or local calibration support,
                    # abstain rather than returning an ungrounded model prediction.
                    drift_pair = EstimatePair(None, None, None, None)
                else:
                    # No anchor available: still surface model output with OOD flag & wide uncertainty
                    base_w = pred_during.predicted_w
                    imp_w = obs.target_pkg_w - base_w
                    drift_pair = EstimatePair(
                        baseline_w=base_w,
                        impact_w=imp_w,
                        impact_j=imp_w * obs.target_duration_s,
                        uncertainty_w=2.0 * model_unc_w,
                    )
            else:
                drift_base_w = max(0.0, pred_during.predicted_w + (anchor_w or 0.0))
                drift_imp_w = obs.target_pkg_w - drift_base_w
                # When anchored on pre/post, error scales with drift + anchor gap rather than full level error
                gap_term = 0.5 * model_anchor_gap_w if model_anchor_gap_w is not None else 0.0
                model_term = (
                    model_unc_w
                    if (obs.pre is None and obs.post is None)
                    else min(
                        model_unc_w,
                        abs(drift_base_w - (level_base_w or drift_base_w)) + self.repeat_noise_floor_w,
                    )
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
            # With an intact two-sided anchor the divergence *is* the model's predicted
            # rest-of-system shift, so "the model explains it" is true by construction and
            # proves nothing. Only keep the record VALID when we have a verified two-sided
            # anchor AND the shift clearly exceeds the model's own local uncertainty.
            anchor_ok = (
                model_anchor_gap_w is not None and model_anchor_gap_w <= eff_anchor_tol_w
            )
            resolved = div_w >= self.divergence_sigma * model_unc_w
            if not (in_range and anchor_ok and resolved):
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
