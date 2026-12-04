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
MODEL_ALGORITHM = "loess-ridge-huber-irls-3"
_HUBER_DELTA_FLOOR_W = 0.75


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
) -> list[float]:
    feats = [math.log1p(max(0.0, float(wake_s)))]
    if use_cpu:
        feats.append(max(0.0, float(cpu_frac if cpu_frac is not None else 0.0)))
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
        bandwidth: float = 0.75,
        local_ridge: float = 0.15,
        ood_quantile_mult: float = 2.5,
        min_ood_threshold: float = 1.25,
    ) -> None:
        if k < 1:
            raise ValueError("k must be >= 1")
        if bandwidth <= 0.0:
            raise ValueError("bandwidth must be > 0")
        self.k = int(k)
        self.use_cpu_frac = bool(use_cpu_frac)
        self.use_active_cpus = bool(use_active_cpus)
        self.cpu_weight = float(cpu_weight)
        self.bandwidth = float(bandwidth)
        self.local_ridge = float(local_ridge)
        self.ood_quantile_mult = float(ood_quantile_mult)
        self.min_ood_threshold = float(min_ood_threshold)

        self._points: list[CalibrationPoint] = []
        self._means: list[float] = []
        self._stds: list[float] = []
        self._x_std: list[list[float]] = []
        self._y: list[float] = []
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

    @staticmethod
    def _dist(a: Sequence[float], b: Sequence[float]) -> float:
        return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(len(a))))

    def fit(self, points: Sequence[CalibrationPoint]) -> LocalKnnBackgroundModel:
        if len(points) < 2:
            raise ValueError("Need at least 2 calibration points to fit background model")
        self.use_cpu_frac = self.use_cpu_frac and any(p.cpu_frac is not None for p in points)
        self.use_active_cpus = self.use_active_cpus and any(p.active_cpus is not None for p in points)
        self._points = list(points)

        raw_x = [
            _transform_raw(p.wake_s, p.cpu_frac, p.active_cpus, self.use_cpu_frac, self.use_active_cpus)
            for p in self._points
        ]
        dim = len(raw_x[0])
        self._means = [statistics.mean(row[j] for row in raw_x) for j in range(dim)]
        self._stds = [max(statistics.pstdev(row[j] for row in raw_x), 1e-6) for j in range(dim)]
        self._x_std = [self._standardize(row) for row in raw_x]
        self._y = [float(p.pkg_w) for p in self._points]

        # Pass 1 fixes the Huber threshold from the leave-one-out error at the floor threshold;
        # pass 2 reports the leave-one-out error of the predictor that `predict()` then uses.
        # Starting both from a clean state keeps `fit()` idempotent.
        self.loo_mae_w = self.loo_med_ae_w = self.loo_rmse_w = None
        self._huber_delta_w = _HUBER_DELTA_FLOOR_W
        first_abs_err, _ = self._leave_one_out()
        self._huber_delta_w = max(_HUBER_DELTA_FLOOR_W, 1.5 * statistics.median(first_abs_err))
        loo_abs_err, nn_dists = self._leave_one_out()

        self.loo_mae_w = statistics.mean(loo_abs_err)
        self.loo_med_ae_w = statistics.median(loo_abs_err)
        self.loo_rmse_w = math.sqrt(statistics.mean(e * e for e in loo_abs_err))

        nn_sorted = sorted(nn_dists)
        p95 = nn_sorted[min(len(nn_sorted) - 1, int(0.95 * len(nn_sorted)))]
        self.ood_threshold = max(self.min_ood_threshold, self.ood_quantile_mult * p95)
        self.model_digest = self._compute_digest()
        return self

    def _leave_one_out(self) -> tuple[list[float], list[float]]:
        """Absolute leave-one-out errors and nearest-neighbour distances of every point."""
        abs_err: list[float] = []
        nn_dists: list[float] = []
        for idx in range(len(self._points)):
            pred, _std, ndist, _used = self._predict_std(self._x_std[idx], exclude_idx=idx)
            abs_err.append(abs(self._y[idx] - pred))
            nn_dists.append(ndist)
        return abs_err, nn_dists

    def _predict_std(
        self, x: Sequence[float], exclude_idx: int | None = None
    ) -> tuple[float, float, float, int]:
        neighbors: list[tuple[float, int]] = []
        for i, xi in enumerate(self._x_std):
            if i == exclude_idx:
                continue
            neighbors.append((self._dist(x, xi), i))
        neighbors.sort(key=lambda t: t[0])
        k_eff = min(self.k, len(neighbors))
        top = neighbors[:k_eff]
        nearest_dist = top[0][0]

        scale = max(self.bandwidth, top[min(3, k_eff - 1)][0] + 1e-6)
        weights = [math.exp(-0.5 * (d / scale) ** 2) + 1e-9 for d, _ in top]
        w_sum = sum(weights)

        # Locally weighted Huber-IRLS Ridge centered at query x:
        # y_i ≈ beta_0 + beta^T (x_i - x) => prediction at x is simply beta_0!
        # 3 Huber-IRLS passes damp transient desktop calibration outliers while
        # preserving exact local slope fidelity on clean lab data.
        dim = len(x)
        p = dim + 1
        rows = [[1.0] + [self._x_std[idx][j] - x[j] for j in range(dim)] for _, idx in top]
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

        ew_sum = sum(eff_weights) if sum(eff_weights) > 0.0 else w_sum
        if beta is not None and math.isfinite(beta[0]):
            pred = beta[0]
            var = 0.0
            for w, row, yi in zip(eff_weights, rows, ys):
                yhat = beta[0] + sum(beta[j + 1] * row[j + 1] for j in range(dim))
                diff = yi - yhat
                var += w * diff * diff
            var /= ew_sum
        else:
            pred = sum(w * yi for w, yi in zip(weights, ys)) / w_sum
            var = sum(w * (yi - pred) ** 2 for w, yi in zip(weights, ys)) / w_sum

        # Clamp physically impossible negative package power
        pred = max(0.0, pred)
        base_err = self.loo_med_ae_w if self.loo_med_ae_w is not None else 0.0
        local_std = math.sqrt(var + base_err * base_err)
        return pred, local_std, nearest_dist, k_eff

    def predict(self, rest: RestFeatures) -> ModelPrediction:
        if not self.is_fitted:
            raise UncalibratedModelError("LocalKnnBackgroundModel is not fitted")
        raw = _transform_raw(
            rest.wake_s, rest.cpu_frac, rest.active_cpus, self.use_cpu_frac, self.use_active_cpus
        )
        x_std = self._standardize(raw)
        pred, local_std, ndist, used = self._predict_std(x_std)
        return ModelPrediction(
            predicted_w=pred,
            local_std_w=local_std,
            nearest_dist=ndist,
            ood_threshold=self.ood_threshold,
            in_range=(ndist <= self.ood_threshold),
            neighbors_used=used,
        )

    def _compute_digest(self) -> str:
        payload = {
            "algorithm": MODEL_ALGORITHM,
            "ood_quantile_mult": self.ood_quantile_mult,
            "min_ood_threshold": self.min_ood_threshold,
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
        return {
            "kind": "LocalKnnBackgroundModel",
            "version": "0.4.0",
            "algorithm": MODEL_ALGORITHM,
            "k": self.k,
            "use_cpu_frac": self.use_cpu_frac,
            "use_active_cpus": self.use_active_cpus,
            "cpu_weight": self.cpu_weight,
            "bandwidth": self.bandwidth,
            "local_ridge": self.local_ridge,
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
        model = cls(
            k=int(data.get("k", 12)),
            use_cpu_frac=bool(data.get("use_cpu_frac", True)),
            use_active_cpus=bool(data.get("use_active_cpus", True)),
            cpu_weight=float(data.get("cpu_weight", 2.0)),
            bandwidth=float(data.get("bandwidth", 0.75)),
            local_ridge=float(data.get("local_ridge", 0.15)),
            ood_quantile_mult=float(data.get("ood_quantile_mult", 2.5)),
            min_ood_threshold=float(data.get("min_ood_threshold", 1.25)),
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
