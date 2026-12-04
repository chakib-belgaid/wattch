"""Pure, clock-free counterfactual impact estimator (Approach A + Approach B, ADR 0004)."""
from __future__ import annotations

import math

from .model import LocalKnnBackgroundModel
from .schema import (
    BackgroundSlice,
    EstimatePair,
    ImpactRecord,
    ModelPrediction,
    RunObservation,
    ValidityStatus,
)

ESTIMATOR_VERSION = "0.4.2-alpha"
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
    ) -> None:
        self.model = model
        self.anchor_gap_tol_w = None if anchor_gap_tol_w is None else float(anchor_gap_tol_w)
        self.divergence_tol_w = float(divergence_tol_w)
        self.repeat_noise_floor_w = float(repeat_noise_floor_w)
        self.divergence_sigma = float(divergence_sigma)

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

    def _predict_regime_aware(
        self, obs: RunObservation
    ) -> tuple[ModelPrediction, list[tuple[BackgroundSlice, str, ModelPrediction]]]:
        """Resolve `pre`, `post`, and `during_rest` predictions cleanly across P-state branches.

        When the host model has a single smooth regime (`has_regimes=False`), delegates
        directly to `model.predict()`. When a bimodal low-clock vs. Turbo Boost cliff is
        present, uses target-absent RAPL power on `pre`/`post` anchors to pin the active
        branch without ever reading target-perturbed live frequency during execution, and
        explicitly flags `regime_ambiguous=True` when an unanchored or transient heavy
        state lands in the bimodal overlap region.
        """
        assert self.model is not None
        anchor_slices = [s for s in (obs.pre, obs.post) if s is not None]
        if not self.model.has_regimes:
            anchor_preds = [(s, "single", self.model.predict(s.rest)) for s in anchor_slices]
            return self.model.predict(obs.during_rest), anchor_preds

        anchor_preds = [
            (s, *self.model.select_anchor_branch(s.rest, s.pkg_w)) for s in anchor_slices
        ]

        p_lo = self.model.predict_branch(obs.during_rest, "lo")
        p_hi = self.model.predict_branch(obs.during_rest, "hi")
        if p_lo.in_range and not p_hi.in_range:
            return p_lo, anchor_preds
        if p_hi.in_range and not p_lo.in_range:
            return p_hi, anchor_preds

        rel_lo = p_lo.nearest_dist / max(p_lo.ood_threshold, 1e-6)
        rel_hi = p_hi.nearest_dist / max(p_hi.ood_threshold, 1e-6)
        closer = p_lo if rel_lo <= rel_hi else p_hi
        if not (p_lo.in_range and p_hi.in_range):
            return closer, anchor_preds

        gap = abs(p_hi.predicted_w - p_lo.predicted_w)
        agree_tol = max(3.0, 2.0 * max(p_lo.local_std_w, p_hi.local_std_w))
        if gap <= agree_tol:
            return closer, anchor_preds

        # Both branches are in-range and disagree strongly: pin to an anchor whose
        # rest-of-system demand matches `during_rest` (steady background or step-stay).
        # Also allow heavy-regime CPU-fraction matching so target-induced kernel wakeups
        # (e.g. rcu_preempt ~250 Hz during page alloc/free) do not falsely break matching
        # when background CPU demand is unchanged.
        match_thresh = min(0.85, 0.5 * self.model.ood_threshold)
        hi_floor_cf = 0.5 * (self.model.hi_min_cpu_frac or 0.04)
        dur_cf = obs.during_rest.cpu_frac
        matches: list[tuple[float, str]] = []
        for sl, br, _pred in anchor_preds:
            d = self.model.feature_distance(obs.during_rest, sl.rest)
            if d <= match_thresh:
                matches.append((d, br))
                continue
            anc_cf = sl.rest.cpu_frac
            if (
                dur_cf is not None
                and anc_cf is not None
                and dur_cf >= hi_floor_cf
                and anc_cf >= hi_floor_cf
            ):
                rel_cf = abs(dur_cf - anc_cf) / max(anc_cf, 0.01)
                if rel_cf <= 0.35:
                    matches.append((rel_cf, br))

        if matches:
            matches.sort(key=lambda t: t[0])
            branches = {br for _, br in matches}
            if len(branches) == 1:
                br = matches[0][1]
                return (p_lo if br == "lo" else p_hi), anchor_preds
            if len(matches) >= 2 and matches[0][0] < 0.5 * matches[1][0]:
                br = matches[0][1]
                return (p_lo if br == "lo" else p_hi), anchor_preds

        # Neither anchor observed this bimodal state (e.g. unanchored or transient heavy spike):
        # report honest uncertainty spanning both branches and degrade explicitly.
        ambiguous_pred = ModelPrediction(
            predicted_w=closer.predicted_w,
            local_std_w=math.hypot(closer.local_std_w, 0.5 * gap),
            nearest_dist=closer.nearest_dist,
            ood_threshold=closer.ood_threshold,
            in_range=True,
            neighbors_used=closer.neighbors_used,
            regime=closer.regime,
            regime_ambiguous=True,
            regime_gap_w=gap,
        )
        return ambiguous_pred, anchor_preds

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
            pred_during, anchor_preds = self._predict_regime_aware(obs)
            ood_distance = pred_during.nearest_dist
            ood_threshold = pred_during.ood_threshold
            in_range = pred_during.in_range

            model_unc_w = pred_during.local_std_w

            anchors: list[float] = []
            same_branch_anchors: list[float] = []
            for anchor_slice, br, p_anchor in anchor_preds:
                res_w = anchor_slice.pkg_w - p_anchor.predicted_w
                anchors.append(res_w)
                if br == pred_during.regime:
                    same_branch_anchors.append(res_w)
                model_unc_w = max(model_unc_w, p_anchor.local_std_w)
                anchors_in_range = anchors_in_range and p_anchor.in_range

            if len(anchors) == 2:
                model_anchor_gap_w = abs(anchors[1] - anchors[0])
            eff_anchors = same_branch_anchors if same_branch_anchors else anchors
            if len(eff_anchors) == 2:
                anchor_w = 0.5 * (eff_anchors[0] + eff_anchors[1])
            elif len(eff_anchors) == 1:
                anchor_w = eff_anchors[0]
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
            if pred_during.regime_ambiguous:
                reasons.append("turbo_regime_ambiguous")
            if not obs.target_isolated:
                # `during_rest` still contains the target, so the model would explain the
                # target's own power away as background.
                reasons.append("target_not_isolated")

            if not (in_range and anchors_in_range and obs.target_isolated):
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
                elif not obs.target_isolated:
                    # Without an anchor AND without target isolation, there is no valid baseline:
                    # predicting on contaminated `during_rest` would explain the target away.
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
                # When anchored on pre/post, error scales with drift + anchor gap rather than
                # full level error, except when the active P-state regime is ambiguous.
                gap_term = 0.5 * model_anchor_gap_w if model_anchor_gap_w is not None else 0.0
                model_term = (
                    model_unc_w
                    if (
                        (obs.pre is None and obs.post is None)
                        or pred_during.regime_ambiguous
                    )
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
