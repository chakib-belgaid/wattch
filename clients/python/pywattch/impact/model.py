"""Non-linear locally weighted Ridge counterfactual background model (pure Python, zero dependencies).

Combines a k-nearest neighborhood in standardized `(log1p(wake_s), cpu_frac[, active_cpus])`
space with a locally weighted linear Ridge fit (LOESS-Ridge) inside the neighborhood.
This captures both the concave C-state wakeup saturation curve and the steep linear compute
slope on heavy backgrounds without boundary shrinkage, while providing exact leave-one-out
uncertainty and an explicit out-of-distribution (OOD) distance threshold.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from pathlib import Path
from typing import Any, Sequence

from .schema import CalibrationPoint, ModelPrediction, RestFeatures


# Identifies the predictor itself. Part of `model_digest`, so two records only share a digest
# when the same algorithm ran on the same calibration points with the same parameters.
# Change it whenever a change to this module can move a prediction.
MODEL_ALGORITHM = "loess-ridge-huber-irls-3-logdist-mad-regime2"
_HUBER_DELTA_FLOOR_W = 0.75
_DEFAULT_CPU_LOG_SCALE = 0.01
_REGIME_SINGLE_MAE_TRIGGER_W = 3.0
_REGIME_SPLIT_IMPROVEMENT_RATIO = 0.55
_REGIME_SLOPE_GAP_RATIO = 1.35
_REGIME_MEDIAN_SLOPE_RATIO = 2.0
_REGIME_SLOPE_GAP_ABS = 80.0
_REGIME_AGREE_FLOOR_W = 3.0


def _weighted_median(pairs: Sequence[tuple[float, float]]) -> float:
    """Weighted median of `(value, weight)` pairs."""
    if not pairs:
        return 0.0
    ordered = sorted(pairs, key=lambda t: t[0])
    total = sum(w for _, w in ordered)
    if total <= 0.0:
        return 0.0
    half = 0.5 * total
    acc = 0.0
    for val, w in ordered:
        acc += w
        if acc >= half:
            return val
    return ordered[-1][0]


class UncalibratedModelError(RuntimeError):
    """Raised when predicting with a model that has not been fitted."""


def _solve_linear(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Small dense Gaussian elimination with partial pivoting; returns None if singular."""
    n = len(b)
    m = [list(a[r]) + [b[r]] for r in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        diag = m[col][col]
        for r in range(col + 1, n):
            fac = m[r][col] / diag
            if fac:
                for c in range(col, n + 1):
                    m[r][c] -= fac * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


def _transform_raw(
    wake_s: float,
    cpu_frac: float | None,
    active_cpus: float | None,
    use_cpu: bool,
    use_active_cpus: bool,
    cpu_log_scale: float | None = None,
    use_wake_s: bool = True,
) -> list[float]:
    feats: list[float] = []
    if use_wake_s:
        feats.append(math.log1p(max(0.0, float(wake_s))))
    if use_cpu:
        c = max(0.0, float(cpu_frac if cpu_frac is not None else 0.0))
        if cpu_log_scale is not None and cpu_log_scale > 0.0:
            c = math.log1p(c / cpu_log_scale)
        feats.append(c)
    if use_active_cpus:
        feats.append(max(0.0, float(active_cpus if active_cpus is not None else 0.0)))
    return feats


class LocalKnnBackgroundModel:
    """Locally weighted Ridge (LOESS-Ridge) counterfactual predictor for rest-of-system power."""

    def __init__(
        self,
        k: int = 12,
        use_cpu_frac: bool = True,
        use_active_cpus: bool = True,
        cpu_weight: float = 2.0,
        bandwidth: float = 0.55,
        local_ridge: float = 0.15,
        ood_quantile_mult: float = 2.5,
        min_ood_threshold: float = 1.25,
        cpu_log_scale: float | None = _DEFAULT_CPU_LOG_SCALE,
        ood_quantile: float = 0.90,
        detect_regimes: bool = True,
        use_wake_s: bool = True,
    ) -> None:
        if k < 1:
            raise ValueError("k must be >= 1")
        if bandwidth <= 0.0:
            raise ValueError("bandwidth must be > 0")
        if cpu_log_scale is not None and cpu_log_scale <= 0.0:
            raise ValueError("cpu_log_scale must be > 0 or None")
        if not (0.0 < ood_quantile <= 1.0):
            raise ValueError("ood_quantile must be in (0, 1]")
        if not use_wake_s and not use_cpu_frac:
            raise ValueError("At least one of use_wake_s or use_cpu_frac must be True")
        self.k = int(k)
        self._requested_use_cpu_frac = bool(use_cpu_frac)
        self._requested_use_active_cpus = bool(use_active_cpus)
        self.use_wake_s = bool(use_wake_s)
        self.use_cpu_frac = bool(use_cpu_frac)
        self.use_active_cpus = bool(use_active_cpus)
        self.cpu_weight = float(cpu_weight)
        self.bandwidth = float(bandwidth)
        self.local_ridge = float(local_ridge)
        self.ood_quantile_mult = float(ood_quantile_mult)
        self.min_ood_threshold = float(min_ood_threshold)
        self.cpu_log_scale = None if cpu_log_scale is None else float(cpu_log_scale)
        self.ood_quantile = float(ood_quantile)
        self.detect_regimes = bool(detect_regimes)

        self._points: list[CalibrationPoint] = []
        self._means: list[float] = []
        self._stds: list[float] = []
        self._x_std: list[list[float]] = []
        self._dist_means: list[float] = []
        self._dist_stds: list[float] = []
        self._x_dist_std: list[list[float]] = []
        self._y: list[float] = []
        self._loo_abs_errs: list[float] = []
        self._huber_delta_w: float = _HUBER_DELTA_FLOOR_W
        self.ood_threshold: float = min_ood_threshold
        self.loo_mae_w: float | None = None
        self.loo_med_ae_w: float | None = None
        self.loo_rmse_w: float | None = None
        self.single_loo_mae_w: float | None = None
        self.lo_loo_mae_w: float | None = None
        self.hi_loo_mae_w: float | None = None
        self._lo_model: LocalKnnBackgroundModel | None = None
        self._hi_model: LocalKnnBackgroundModel | None = None
        self._lo_max_cpu_frac: float | None = None
        self._hi_min_cpu_frac: float | None = None
        self._hi_max_cpu_frac: float | None = None
        self.model_digest: str = "uncalibrated"

    @property
    def is_fitted(self) -> bool:
        return len(self._points) >= 2

    @property
    def has_regimes(self) -> bool:
        return self._lo_model is not None and self._hi_model is not None

    @property
    def hi_min_cpu_frac(self) -> float | None:
        return self._hi_min_cpu_frac

    @property
    def n_samples(self) -> int:
        return len(self._points)

    @property
    def points(self) -> tuple[CalibrationPoint, ...]:
        return tuple(self._points)

    def _standardize(self, raw: Sequence[float]) -> list[float]:
        out = [(raw[i] - self._means[i]) / self._stds[i] for i in range(len(raw))]
        if self.use_wake_s and self.use_cpu_frac and len(out) >= 2:
            out[1] *= self.cpu_weight
        return out

    def _standardize_dist(self, raw: Sequence[float]) -> list[float]:
        out = [(raw[i] - self._dist_means[i]) / self._dist_stds[i] for i in range(len(raw))]
        if self.use_wake_s and self.use_cpu_frac and len(out) >= 2:
            out[1] *= self.cpu_weight
        return out

    @staticmethod
    def _dist(a: Sequence[float], b: Sequence[float]) -> float:
        return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(len(a))))

    def fit(self, points: Sequence[CalibrationPoint]) -> LocalKnnBackgroundModel:
        if len(points) < 2:
            raise ValueError("Need at least 2 calibration points to fit background model")
        self.use_cpu_frac = self._requested_use_cpu_frac and all(
            p.cpu_frac is not None for p in points
        )
        self.use_active_cpus = self._requested_use_active_cpus and all(
            p.active_cpus is not None for p in points
        )
        self._points = list(points)

        raw_x = [
            _transform_raw(
                p.wake_s,
                p.cpu_frac,
                p.active_cpus,
                self.use_cpu_frac,
                self.use_active_cpus,
                use_wake_s=self.use_wake_s,
            )
            for p in self._points
        ]
        dist_x = [
            _transform_raw(
                p.wake_s,
                p.cpu_frac,
                p.active_cpus,
                self.use_cpu_frac,
                self.use_active_cpus,
                cpu_log_scale=self.cpu_log_scale,
                use_wake_s=self.use_wake_s,
            )
            for p in self._points
        ]
        dim = len(raw_x[0])
        self._means = [statistics.mean(row[j] for row in raw_x) for j in range(dim)]
        self._stds = [max(statistics.pstdev(row[j] for row in raw_x), 1e-6) for j in range(dim)]
        self._x_std = [self._standardize(row) for row in raw_x]

        self._dist_means = [statistics.mean(row[j] for row in dist_x) for j in range(dim)]
        self._dist_stds = [max(statistics.pstdev(row[j] for row in dist_x), 1e-6) for j in range(dim)]
        self._x_dist_std = [self._standardize_dist(row) for row in dist_x]
        self._y = [float(p.pkg_w) for p in self._points]

        # Pass 1 fixes the Huber threshold from the leave-one-out error at the floor threshold;
        # pass 2 reports the leave-one-out error of the predictor that `predict()` then uses.
        # Starting both from a clean state keeps `fit()` idempotent.
        self.loo_mae_w = self.loo_med_ae_w = self.loo_rmse_w = None
        self.single_loo_mae_w = self.lo_loo_mae_w = self.hi_loo_mae_w = None
        self._lo_model = self._hi_model = None
        self._lo_max_cpu_frac = self._hi_min_cpu_frac = self._hi_max_cpu_frac = None
        self._loo_abs_errs = []
        self._huber_delta_w = _HUBER_DELTA_FLOOR_W
        first_abs_err, _ = self._leave_one_out()
        self._huber_delta_w = max(_HUBER_DELTA_FLOOR_W, 1.5 * statistics.median(first_abs_err))
        loo_abs_err, nn_dists = self._leave_one_out()
        self._loo_abs_errs = loo_abs_err

        self.loo_mae_w = statistics.mean(loo_abs_err)
        self.loo_med_ae_w = statistics.median(loo_abs_err)
        self.loo_rmse_w = math.sqrt(statistics.mean(e * e for e in loo_abs_err))
        self.single_loo_mae_w = self.loo_mae_w

        nn_sorted = sorted(nn_dists)
        q_idx = min(len(nn_sorted) - 1, int(self.ood_quantile * len(nn_sorted)))
        self.ood_threshold = max(self.min_ood_threshold, self.ood_quantile_mult * nn_sorted[q_idx])

        if self.detect_regimes:
            self._try_split_regimes()

        self.model_digest = self._compute_digest()
        return self

    def _try_split_regimes(self) -> None:
        """Detect a bimodal low-clock vs. Turbo Boost cliff and fit two branch sub-models.

        Triggers only when a single smooth surface has high LOO error (>= 3 W) and
        partitioning active-compute points by power-per-CPU slope cuts combined LOO MAE
        by nearly half across a clean slope chasm. Single-regime hosts (fixed-clock,
        no-Turbo, Apple Silicon) stay untouched as one unified model.
        """
        single_mae = self.single_loo_mae_w or 0.0
        if (
            not self.use_cpu_frac
            or len(self._points) < 8
            or single_mae < _REGIME_SINGLE_MAE_TRIGGER_W
        ):
            return

        cfs = [float(p.cpu_frac) for p in self._points if p.cpu_frac is not None]
        if len(cfs) != len(self._points):
            return
        max_cf = max(cfs)
        if max_cf <= 0.02:
            return

        low_cpu_pts = [p for p in self._points if float(p.cpu_frac or 0.0) <= max(0.01, 0.04 * max_cf)]
        if len(low_cpu_pts) < 2:
            low_cpu_pts = sorted(self._points, key=lambda p: float(p.cpu_frac or 0.0))[:3]

        def wake_base(w: float) -> float:
            lw = math.log1p(max(0.0, w))
            nb = sorted(low_cpu_pts, key=lambda p: abs(math.log1p(max(0.0, p.wake_s)) - lw))[:3]
            return statistics.median(p.pkg_w for p in nb)

        cf_active_min = min(0.02, 0.15 * max_cf)
        scored: list[tuple[float, int]] = []
        for idx, pt in enumerate(self._points):
            cf = float(pt.cpu_frac or 0.0)
            if cf >= cf_active_min:
                slope = max(0.0, float(pt.pkg_w) - wake_base(pt.wake_s)) / cf
                scored.append((slope, idx))
        if len(scored) < 5:
            return

        scored.sort(key=lambda t: t[0])
        best: tuple[LocalKnnBackgroundModel, LocalKnnBackgroundModel, list[float]] | None = None
        best_mae = float("inf")

        for cut in range(2, len(scored) - 2):
            lo_max_s = scored[cut - 1][0]
            hi_min_s = scored[cut][0]
            lo_med_s = statistics.median(s for s, _ in scored[:cut])
            hi_med_s = statistics.median(s for s, _ in scored[cut:])
            if hi_med_s < _REGIME_MEDIAN_SLOPE_RATIO * max(lo_med_s, 1.0):
                continue
            if hi_min_s < max(
                _REGIME_SLOPE_GAP_RATIO * max(lo_max_s, 1.0),
                lo_max_s + _REGIME_SLOPE_GAP_ABS,
            ):
                continue
            hi_indices = {idx for _, idx in scored[cut:]}
            lo_pts = [p for i, p in enumerate(self._points) if i not in hi_indices]
            hi_pts = [p for i, p in enumerate(self._points) if i in hi_indices]
            if len(lo_pts) < 4 or len(hi_pts) < 3:
                continue

            lo_model = LocalKnnBackgroundModel(
                k=min(self.k, len(lo_pts)),
                use_cpu_frac=self.use_cpu_frac,
                use_active_cpus=self.use_active_cpus,
                cpu_weight=self.cpu_weight,
                bandwidth=self.bandwidth,
                local_ridge=self.local_ridge,
                ood_quantile_mult=self.ood_quantile_mult,
                min_ood_threshold=self.min_ood_threshold,
                cpu_log_scale=self.cpu_log_scale,
                ood_quantile=self.ood_quantile,
                detect_regimes=False,
            ).fit(lo_pts)
            # On the active Turbo branch, package C-states are already defeated, and
            # target-induced kernel threads (e.g. rcu_preempt at ~250 Hz during mmap/munmap)
            # can bump rest_wake_s without changing background CPU load. Fit the Turbo
            # branch on cpu_frac alone so it stays invariant to target-induced kernel wakeups.
            hi_model = LocalKnnBackgroundModel(
                k=min(8, len(hi_pts)),
                use_cpu_frac=self.use_cpu_frac,
                use_active_cpus=self.use_active_cpus,
                cpu_weight=self.cpu_weight,
                bandwidth=max(self.bandwidth, 0.85),
                local_ridge=min(self.local_ridge, 0.05),
                ood_quantile_mult=self.ood_quantile_mult,
                min_ood_threshold=self.min_ood_threshold,
                cpu_log_scale=self.cpu_log_scale,
                ood_quantile=0.75 if len(hi_pts) < 8 else self.ood_quantile,
                detect_regimes=False,
                use_wake_s=False,
            ).fit(hi_pts)

            comb_errs = list(lo_model._loo_abs_errs) + list(hi_model._loo_abs_errs)
            comb_mae = statistics.mean(comb_errs)
            if comb_mae < best_mae:
                best_mae = comb_mae
                best = (lo_model, hi_model, comb_errs)

        if best is None or best_mae > _REGIME_SPLIT_IMPROVEMENT_RATIO * single_mae:
            return

        lo_model, hi_model, comb_errs = best
        self._lo_model = lo_model
        self._hi_model = hi_model
        self._lo_max_cpu_frac = max(float(p.cpu_frac or 0.0) for p in lo_model.points)
        self._hi_min_cpu_frac = min(float(p.cpu_frac or 0.0) for p in hi_model.points)
        self._hi_max_cpu_frac = max(float(p.cpu_frac or 0.0) for p in hi_model.points)
        self.lo_loo_mae_w = lo_model.loo_mae_w
        self.hi_loo_mae_w = hi_model.loo_mae_w
        self.loo_mae_w = statistics.mean(comb_errs)
        self.loo_med_ae_w = statistics.median(comb_errs)
        self.loo_rmse_w = math.sqrt(statistics.mean(e * e for e in comb_errs))

    def _leave_one_out(self) -> tuple[list[float], list[float]]:
        """Absolute leave-one-out errors and nearest-neighbour distances of every point."""
        abs_err: list[float] = []
        nn_dists: list[float] = []
        for idx in range(len(self._points)):
            pred, _std, ndist, _used = self._predict_std(
                self._x_std[idx], self._x_dist_std[idx], exclude_idx=idx
            )
            abs_err.append(abs(self._y[idx] - pred))
            nn_dists.append(ndist)
        return abs_err, nn_dists

    def _predict_std(
        self,
        x_reg: Sequence[float],
        x_dist: Sequence[float] | None = None,
        exclude_idx: int | None = None,
    ) -> tuple[float, float, float, int]:
        q_dist = x_reg if x_dist is None else x_dist
        neighbors: list[tuple[float, int]] = []
        for i, xi in enumerate(self._x_dist_std):
            if i == exclude_idx:
                continue
            neighbors.append((self._dist(q_dist, xi), i))
        neighbors.sort(key=lambda t: t[0])
        k_eff = min(self.k, len(neighbors))
        top = neighbors[:k_eff]
        nearest_dist = top[0][0]

        scale = max(self.bandwidth, nearest_dist + 1e-6)
        weights = [math.exp(-0.5 * (d / scale) ** 2) + 1e-9 for d, _ in top]
        w_sum = sum(weights)

        # Locally weighted Huber-IRLS Ridge centered at query x_reg (linear cpu_frac basis):
        # y_i ≈ beta_0 + beta^T (x_i - x_reg) => prediction at x_reg is beta_0.
        # Decoupling log-scaled cpu_frac distance from the linear Ridge basis preserves
        # multi-decade resolution in light regimes without introducing concave bias on heavy loads.
        dim = len(x_reg)
        p = dim + 1
        rows = [[1.0] + [self._x_std[idx][j] - x_reg[j] for j in range(dim)] for _, idx in top]
        ys = [self._y[idx] for _, idx in top]
        huber_delta = self._huber_delta_w

        eff_weights = list(weights)
        beta: list[float] | None = None
        if k_eff >= p:
            for _iter in range(3):
                ew_sum = sum(eff_weights)
                if ew_sum <= 0.0:
                    break
                ata = [[0.0] * p for _ in range(p)]
                atb = [0.0] * p
                for w, row, yi in zip(eff_weights, rows, ys):
                    for r in range(p):
                        wr = w * row[r]
                        atb[r] += wr * yi
                        for c in range(p):
                            ata[r][c] += wr * row[c]
                lam = self.local_ridge * ew_sum
                for j in range(1, p):
                    ata[j][j] += lam
                cand = _solve_linear(ata, atb)
                if cand is None or not math.isfinite(cand[0]):
                    break
                beta = cand
                new_w: list[float] = []
                for base_w, row, yi in zip(weights, rows, ys):
                    yhat = beta[0] + sum(beta[j + 1] * row[j + 1] for j in range(dim))
                    r_abs = abs(yi - yhat)
                    h_fac = 1.0 if r_abs <= huber_delta else (huber_delta / r_abs)
                    new_w.append(base_w * h_fac)
                eff_weights = new_w

        if beta is not None and math.isfinite(beta[0]):
            pred = beta[0]
            res_pairs = [
                (abs(yi - (beta[0] + sum(beta[j + 1] * row[j + 1] for j in range(dim)))), w)
                for w, row, yi in zip(weights, rows, ys)
            ]
        else:
            pred = sum(w * yi for w, yi in zip(weights, ys)) / w_sum
            res_pairs = [(abs(yi - pred), w) for w, yi in zip(weights, ys)]

        # Clamp physically impossible negative package power
        pred = max(0.0, pred)
        # Robust local spread (weighted MAD) + local neighbor LOO error floor so a distant
        # high-power Turbo cliff does not inflate uncertainty in the light regime.
        robust_sigma = 1.4826 * _weighted_median(res_pairs)
        local_loo = (
            _weighted_median([(self._loo_abs_errs[idx], w) for w, (_, idx) in zip(weights, top)])
            if self._loo_abs_errs
            else 0.0
        )
        local_std = math.hypot(robust_sigma, local_loo)
        return pred, local_std, nearest_dist, k_eff

    def _validate_rest(self, rest: RestFeatures) -> None:
        if not self.is_fitted:
            raise UncalibratedModelError("LocalKnnBackgroundModel is not fitted")
        if self.use_cpu_frac and rest.cpu_frac is None:
            raise ValueError("LocalKnnBackgroundModel requires rest.cpu_frac, got None")
        if self.use_active_cpus and rest.active_cpus is None:
            raise ValueError("LocalKnnBackgroundModel requires rest.active_cpus, got None")

    def feature_distance(self, a: RestFeatures, b: RestFeatures) -> float:
        """Standardized distance between two rest-of-system states in kNN distance space."""
        self._validate_rest(a)
        self._validate_rest(b)
        za = self._standardize_dist(
            _transform_raw(
                a.wake_s,
                a.cpu_frac,
                a.active_cpus,
                self.use_cpu_frac,
                self.use_active_cpus,
                cpu_log_scale=self.cpu_log_scale,
            )
        )
        zb = self._standardize_dist(
            _transform_raw(
                b.wake_s,
                b.cpu_frac,
                b.active_cpus,
                self.use_cpu_frac,
                self.use_active_cpus,
                cpu_log_scale=self.cpu_log_scale,
            )
        )
        return self._dist(za, zb)

    def _predict_single(self, rest: RestFeatures) -> ModelPrediction:
        raw_reg = _transform_raw(
            rest.wake_s,
            rest.cpu_frac,
            rest.active_cpus,
            self.use_cpu_frac,
            self.use_active_cpus,
            use_wake_s=self.use_wake_s,
        )
        raw_dist = _transform_raw(
            rest.wake_s,
            rest.cpu_frac,
            rest.active_cpus,
            self.use_cpu_frac,
            self.use_active_cpus,
            cpu_log_scale=self.cpu_log_scale,
            use_wake_s=self.use_wake_s,
        )
        x_reg = self._standardize(raw_reg)
        x_dist = self._standardize_dist(raw_dist)
        pred, local_std, ndist, used = self._predict_std(x_reg, x_dist)
        return ModelPrediction(
            predicted_w=pred,
            local_std_w=local_std,
            nearest_dist=ndist,
            ood_threshold=self.ood_threshold,
            in_range=(ndist <= self.ood_threshold),
            neighbors_used=used,
            regime="single",
        )

    def predict_branch(self, rest: RestFeatures, branch: str) -> ModelPrediction:
        """Predict on one specific P-state branch (`'lo'`, `'hi'`, or `'single'`)."""
        self._validate_rest(rest)
        if not self.has_regimes or branch == "single":
            return self._predict_single(rest)
        if branch == "lo":
            assert self._lo_model is not None
            p = self._lo_model._predict_single(rest)
            out_of_support = (
                rest.cpu_frac is not None
                and self._lo_max_cpu_frac is not None
                and rest.cpu_frac > self._lo_max_cpu_frac * 1.35 + 0.01
            )
            in_range = p.in_range and not out_of_support
            ndist = max(p.nearest_dist, p.ood_threshold + 1e-3) if out_of_support else p.nearest_dist
            return ModelPrediction(
                predicted_w=p.predicted_w,
                local_std_w=p.local_std_w,
                nearest_dist=ndist,
                ood_threshold=p.ood_threshold,
                in_range=in_range,
                neighbors_used=p.neighbors_used,
                regime="lo",
            )
        if branch == "hi":
            assert self._hi_model is not None
            p = self._hi_model._predict_single(rest)
            out_of_support = rest.cpu_frac is not None and (
                (self._hi_min_cpu_frac is not None and rest.cpu_frac < 0.70 * self._hi_min_cpu_frac)
                or (
                    self._hi_max_cpu_frac is not None
                    and rest.cpu_frac > self._hi_max_cpu_frac * 1.35 + 0.01
                )
            )
            in_range = p.in_range and not out_of_support
            ndist = max(p.nearest_dist, p.ood_threshold + 1e-3) if out_of_support else p.nearest_dist
            return ModelPrediction(
                predicted_w=p.predicted_w,
                local_std_w=p.local_std_w,
                nearest_dist=ndist,
                ood_threshold=p.ood_threshold,
                in_range=in_range,
                neighbors_used=p.neighbors_used,
                regime="hi",
            )
        raise ValueError(f"Unknown regime branch: {branch!r}")

    def select_anchor_branch(
        self, rest: RestFeatures, observed_pkg_w: float
    ) -> tuple[str, ModelPrediction]:
        """Resolve the active P-state branch on a target-absent anchor slice using RAPL power."""
        self._validate_rest(rest)
        if not self.has_regimes:
            return "single", self._predict_single(rest)
        p_lo = self.predict_branch(rest, "lo")
        p_hi = self.predict_branch(rest, "hi")
        if p_lo.in_range and not p_hi.in_range:
            return "lo", p_lo
        if p_hi.in_range and not p_lo.in_range:
            return "hi", p_hi
        if abs(observed_pkg_w - p_lo.predicted_w) <= abs(observed_pkg_w - p_hi.predicted_w):
            return "lo", p_lo
        return "hi", p_hi

    def predict(self, rest: RestFeatures) -> ModelPrediction:
        self._validate_rest(rest)
        if not self.has_regimes:
            return self._predict_single(rest)
        p_lo = self.predict_branch(rest, "lo")
        p_hi = self.predict_branch(rest, "hi")
        if p_lo.in_range and not p_hi.in_range:
            return p_lo
        if p_hi.in_range and not p_lo.in_range:
            return p_hi
        rel_lo = p_lo.nearest_dist / max(p_lo.ood_threshold, 1e-6)
        rel_hi = p_hi.nearest_dist / max(p_hi.ood_threshold, 1e-6)
        chosen = p_lo if rel_lo <= rel_hi else p_hi
        if not (p_lo.in_range and p_hi.in_range):
            return chosen
        gap = abs(p_hi.predicted_w - p_lo.predicted_w)
        agree_tol = max(_REGIME_AGREE_FLOOR_W, 2.0 * max(p_lo.local_std_w, p_hi.local_std_w))
        if gap <= agree_tol:
            return chosen
        return ModelPrediction(
            predicted_w=chosen.predicted_w,
            local_std_w=math.hypot(chosen.local_std_w, 0.5 * gap),
            nearest_dist=chosen.nearest_dist,
            ood_threshold=chosen.ood_threshold,
            in_range=True,
            neighbors_used=chosen.neighbors_used,
            regime=chosen.regime,
            regime_ambiguous=True,
            regime_gap_w=gap,
        )

    def _compute_digest(self) -> str:
        payload = {
            "algorithm": MODEL_ALGORITHM,
            "detect_regimes": self.detect_regimes,
            "use_wake_s": self.use_wake_s,
            "ood_quantile": self.ood_quantile,
            "ood_quantile_mult": self.ood_quantile_mult,
            "min_ood_threshold": self.min_ood_threshold,
            "cpu_log_scale": self.cpu_log_scale,
            "k": self.k,
            "use_cpu_frac": self.use_cpu_frac,
            "use_active_cpus": self.use_active_cpus,
            "cpu_weight": self.cpu_weight,
            "bandwidth": self.bandwidth,
            "local_ridge": self.local_ridge,
            "points": sorted(
                (
                    round(p.wake_s, 6),
                    None if p.cpu_frac is None else round(p.cpu_frac, 6),
                    None if p.active_cpus is None else round(p.active_cpus, 6),
                    round(p.pkg_w, 6),
                )
                for p in self._points
            ),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": "LocalKnnBackgroundModel",
            "version": "0.4.2",
            "algorithm": MODEL_ALGORITHM,
            "k": self.k,
            "use_cpu_frac": self.use_cpu_frac,
            "use_active_cpus": self.use_active_cpus,
            "cpu_weight": self.cpu_weight,
            "cpu_log_scale": self.cpu_log_scale,
            "bandwidth": self.bandwidth,
            "local_ridge": self.local_ridge,
            "ood_quantile": self.ood_quantile,
            "ood_quantile_mult": self.ood_quantile_mult,
            "min_ood_threshold": self.min_ood_threshold,
            "ood_threshold": self.ood_threshold,
            "detect_regimes": self.detect_regimes,
            "use_wake_s": self.use_wake_s,
            "has_regimes": self.has_regimes,
            "loo_mae_w": self.loo_mae_w,
            "loo_med_ae_w": self.loo_med_ae_w,
            "loo_rmse_w": self.loo_rmse_w,
            "model_digest": self.model_digest,
            "points": [p.to_dict() for p in self._points],
        }
        if self.has_regimes and self._lo_model is not None and self._hi_model is not None:
            out["single_loo_mae_w"] = self.single_loo_mae_w
            out["lo_loo_mae_w"] = self.lo_loo_mae_w
            out["hi_loo_mae_w"] = self.hi_loo_mae_w
            out["n_lo_points"] = self._lo_model.n_samples
            out["n_hi_points"] = self._hi_model.n_samples
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LocalKnnBackgroundModel:
        raw_log_scale = data.get("cpu_log_scale", _DEFAULT_CPU_LOG_SCALE)
        model = cls(
            k=int(data.get("k", 12)),
            use_cpu_frac=bool(data.get("use_cpu_frac", True)),
            use_active_cpus=bool(data.get("use_active_cpus", True)),
            cpu_weight=float(data.get("cpu_weight", 2.0)),
            bandwidth=float(data.get("bandwidth", 0.55)),
            local_ridge=float(data.get("local_ridge", 0.15)),
            ood_quantile_mult=float(data.get("ood_quantile_mult", 2.5)),
            min_ood_threshold=float(data.get("min_ood_threshold", 1.25)),
            cpu_log_scale=None if raw_log_scale is None else float(raw_log_scale),
            ood_quantile=float(data.get("ood_quantile", 0.90)),
            detect_regimes=bool(data.get("detect_regimes", True)),
            use_wake_s=bool(data.get("use_wake_s", True)),
        )
        pts = [CalibrationPoint.from_dict(p) for p in data.get("points", [])]
        if len(pts) >= 2:
            model.fit(pts)
        return model

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> LocalKnnBackgroundModel:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
