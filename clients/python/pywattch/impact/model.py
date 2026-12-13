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
MODEL_ALGORITHM = "loess-ridge-huber-irls-3-logdist-mad-canon"
_HUBER_DELTA_FLOOR_W = 0.75
_DEFAULT_CPU_LOG_SCALE = 0.01


def _point_order_key(
    wake_s: float, cpu_frac: float | None, active_cpus: float | None, pkg_w: float
) -> tuple[float, bool, float, bool, float, float]:
    """Total order on calibration points; a missing optional feature sorts after any value."""
    return (
        wake_s,
        cpu_frac is None,
        0.0 if cpu_frac is None else cpu_frac,
        active_cpus is None,
        0.0 if active_cpus is None else active_cpus,
        pkg_w,
    )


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
) -> list[float]:
    feats = [math.log1p(max(0.0, float(wake_s)))]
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
    ) -> None:
        if k < 1:
            raise ValueError("k must be >= 1")
        if bandwidth <= 0.0:
            raise ValueError("bandwidth must be > 0")
        if cpu_log_scale is not None and cpu_log_scale <= 0.0:
            raise ValueError("cpu_log_scale must be > 0 or None")
        if not (0.0 < ood_quantile <= 1.0):
            raise ValueError("ood_quantile must be in (0, 1]")
        self.k = int(k)
        self._requested_use_cpu_frac = bool(use_cpu_frac)
        self._requested_use_active_cpus = bool(use_active_cpus)
        self.use_cpu_frac = bool(use_cpu_frac)
        self.use_active_cpus = bool(use_active_cpus)
        self.cpu_weight = float(cpu_weight)
        self.bandwidth = float(bandwidth)
        self.local_ridge = float(local_ridge)
        self.ood_quantile_mult = float(ood_quantile_mult)
        self.min_ood_threshold = float(min_ood_threshold)
        self.cpu_log_scale = None if cpu_log_scale is None else float(cpu_log_scale)
        self.ood_quantile = float(ood_quantile)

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
        self.model_digest: str = "uncalibrated"

    @property
    def is_fitted(self) -> bool:
        return len(self._points) >= 2

    @property
    def n_samples(self) -> int:
        return len(self._points)

    @property
    def points(self) -> tuple[CalibrationPoint, ...]:
        return tuple(self._points)

    def _standardize(self, raw: Sequence[float]) -> list[float]:
        out = [(raw[i] - self._means[i]) / self._stds[i] for i in range(len(raw))]
        if self.use_cpu_frac and len(out) >= 2:
            out[1] *= self.cpu_weight
        return out

    def _standardize_dist(self, raw: Sequence[float]) -> list[float]:
        out = [(raw[i] - self._dist_means[i]) / self._dist_stds[i] for i in range(len(raw))]
        if self.use_cpu_frac and len(out) >= 2:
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
        # Canonical order: neighbour ties then break the same way whatever order the points
        # came in, so the predictor depends only on the point set that `model_digest` hashes.
        self._points = sorted(
            points, key=lambda p: _point_order_key(p.wake_s, p.cpu_frac, p.active_cpus, p.pkg_w)
        )

        raw_x = [
            _transform_raw(p.wake_s, p.cpu_frac, p.active_cpus, self.use_cpu_frac, self.use_active_cpus)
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
        self._loo_abs_errs = []
        self._huber_delta_w = _HUBER_DELTA_FLOOR_W
        first_abs_err, _ = self._leave_one_out()
        self._huber_delta_w = max(_HUBER_DELTA_FLOOR_W, 1.5 * statistics.median(first_abs_err))
        loo_abs_err, nn_dists = self._leave_one_out()
        self._loo_abs_errs = loo_abs_err

        self.loo_mae_w = statistics.mean(loo_abs_err)
        self.loo_med_ae_w = statistics.median(loo_abs_err)
        self.loo_rmse_w = math.sqrt(statistics.mean(e * e for e in loo_abs_err))

        nn_sorted = sorted(nn_dists)
        q_idx = min(len(nn_sorted) - 1, int(self.ood_quantile * len(nn_sorted)))
        self.ood_threshold = max(self.min_ood_threshold, self.ood_quantile_mult * nn_sorted[q_idx])
        self.model_digest = self._compute_digest()
        return self

    def _leave_one_out(self) -> tuple[list[float], list[float]]:
        """Absolute leave-one-out errors and nearest-neighbour distances of every point."""
        abs_err: list[float] = []
        nn_dists: list[float] = []
        for idx in range(len(self._points)):
            pred, _std, _tail, ndist, _used = self._predict_std(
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
    ) -> tuple[float, float, float, float, int]:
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
        # Worst-case residual among all close calibration points (`d <= max(bandwidth, 1.15 * nearest_dist)`),
        # including ties beyond the `k` regression neighbors so >k duplicate-feature points cannot hide a mode.
        close_rad = max(self.bandwidth, nearest_dist * 1.15 + 1e-6)
        close_res: list[float] = []
        for d, idx in neighbors:
            if d > close_rad:
                break
            if beta is not None and math.isfinite(beta[0]):
                yhat = beta[0] + sum(
                    beta[j + 1] * (self._x_std[idx][j] - x_reg[j]) for j in range(dim)
                )
            else:
                yhat = pred
            close_res.append(abs(self._y[idx] - yhat))
        local_tail = max(close_res) if close_res else 0.0
        return pred, local_std, local_tail, nearest_dist, k_eff

    def predict(self, rest: RestFeatures) -> ModelPrediction:
        if not self.is_fitted:
            raise UncalibratedModelError("LocalKnnBackgroundModel is not fitted")
        if self.use_cpu_frac and rest.cpu_frac is None:
            raise ValueError("LocalKnnBackgroundModel requires rest.cpu_frac, got None")
        if self.use_active_cpus and rest.active_cpus is None:
            raise ValueError("LocalKnnBackgroundModel requires rest.active_cpus, got None")
        raw_reg = _transform_raw(
            rest.wake_s, rest.cpu_frac, rest.active_cpus, self.use_cpu_frac, self.use_active_cpus
        )
        raw_dist = _transform_raw(
            rest.wake_s,
            rest.cpu_frac,
            rest.active_cpus,
            self.use_cpu_frac,
            self.use_active_cpus,
            cpu_log_scale=self.cpu_log_scale,
        )
        x_reg = self._standardize(raw_reg)
        x_dist = self._standardize_dist(raw_dist)
        pred, local_std, local_tail, ndist, used = self._predict_std(x_reg, x_dist)
        return ModelPrediction(
            predicted_w=pred,
            local_std_w=local_std,
            nearest_dist=ndist,
            ood_threshold=self.ood_threshold,
            in_range=(ndist <= self.ood_threshold),
            neighbors_used=used,
            local_tail_w=local_tail,
        )

    def band_coverage(
        self,
        max_local_std_w: float = 5.0,
        bands: Sequence[tuple[str, float, float]] = (
            ("idle_light", 0.0, 0.01),
            ("moderate", 0.01, 0.05),
            ("heavy_1c_2c", 0.05, 0.15),
            ("multi_core", 0.15, math.inf),
        ),
    ) -> list[dict[str, Any]]:
        """Report leave-one-out calibration support coverage per `cpu_frac` band.

        Uses leave-one-out (`exclude_idx=i`) and checks `max(local_std_w, local_tail_w,
        loo_err) <= max_local_std_w` (strict LOO counterpart of `ImpactEstimator`'s abstention
        gate) so neither self-neighbor optimism nor `< 50%` multimodal splits inflate reported
        coverage. Points with `cpu_frac is None` are excluded rather than coerced to `0.0`.
        """
        if not self.is_fitted:
            raise UncalibratedModelError("LocalKnnBackgroundModel is not fitted")
        loo_spreads: list[tuple[int, float, float]] = []
        for idx, pt in enumerate(self._points):
            if pt.cpu_frac is None:
                continue
            pred_loo, l_std, l_tail, _ndist, _used = self._predict_std(
                self._x_std[idx], self._x_dist_std[idx], exclude_idx=idx
            )
            loo_err = abs(float(pt.pkg_w) - pred_loo)
            loo_spreads.append((idx, float(pt.cpu_frac), max(l_std, l_tail, loo_err)))

        out: list[dict[str, Any]] = []
        for name, lo, hi in bands:
            in_band = [spread for _, c, spread in loo_spreads if lo <= c < hi]
            range_pair = [
                None if math.isinf(lo) else lo,
                None if math.isinf(hi) else hi,
            ]
            if not in_band:
                out.append(
                    {
                        "band": name,
                        "cpu_frac_range": range_pair,
                        "n_points": 0,
                        "n_supported": 0,
                        "coverage": None,
                        "max_local_spread_w": None,
                    }
                )
                continue
            supported = sum(1 for s in in_band if s <= max_local_std_w)
            out.append(
                {
                    "band": name,
                    "cpu_frac_range": range_pair,
                    "n_points": len(in_band),
                    "n_supported": supported,
                    "coverage": supported / len(in_band),
                    "max_local_spread_w": max(in_band),
                }
            )
        return out

    def _compute_digest(self) -> str:
        payload = {
            "algorithm": MODEL_ALGORITHM,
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
                    (
                        round(p.wake_s, 6),
                        None if p.cpu_frac is None else round(p.cpu_frac, 6),
                        None if p.active_cpus is None else round(p.active_cpus, 6),
                        round(p.pkg_w, 6),
                    )
                    for p in self._points
                ),
                key=lambda t: _point_order_key(*t),
            ),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "LocalKnnBackgroundModel",
            "version": "0.4.1",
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
            "loo_mae_w": self.loo_mae_w,
            "loo_med_ae_w": self.loo_med_ae_w,
            "loo_rmse_w": self.loo_rmse_w,
            "model_digest": self.model_digest,
            "points": [p.to_dict() for p in self._points],
        }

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
