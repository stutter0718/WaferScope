"""晶圆二维连续场插值、可选有界外推及固定物理坐标查询引擎。"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
from scipy.interpolate import (
    CloughTocher2DInterpolator,
    LinearNDInterpolator,
    NearestNDInterpolator,
    RBFInterpolator,
)
from scipy.spatial import cKDTree

from .geometry import BOUNDARY_TOL, build_grid_axes, build_triangulation, classify_domain, validate_point_set
from .models import (
    DiagnosticIssue,
    DomainCode,
    GridResult,
    MeasurementPoint,
    QueryResult,
    SupportCode,
    ValidationError,
    WaferGeometry,
)
from .stats import compute_point_stats

ALGORITHM_VERSION = "0.1.0-phase01"
SUPPORTED_METHODS = ("linear", "nearest", "cubic", "rbf_tps")
SUPPORTED_EXTRAPOLATION_METHODS = ("nearest", "idw_positive")


def _positive_idw_eval(
    train_xy: np.ndarray,
    train_z: np.ndarray,
    query_xy: np.ndarray,
    *,
    power: float = 2.0,
    k: int | None = None,
) -> np.ndarray:
    """正权归一化距离倒数加权（凸组合，数值严格受观测极值约束，无过冲）。"""
    n_pts = len(train_xy)
    k_eff = min(n_pts, k if k is not None else n_pts)
    tree = cKDTree(train_xy)
    dists, idxs = tree.query(query_xy, k=k_eff)
    if k_eff == 1:
        dists = dists[:, None]
        idxs = idxs[:, None]
    out = np.empty(len(query_xy), dtype=np.float64)
    exact_mask = dists[:, 0] <= 1e-12
    if np.any(exact_mask):
        out[exact_mask] = train_z[idxs[exact_mask, 0]]
    non_exact = ~exact_mask
    if np.any(non_exact):
        d = dists[non_exact]
        w = 1.0 / np.power(d, power)
        z_sel = train_z[idxs[non_exact]]
        out[non_exact] = np.sum(w * z_sel, axis=1) / np.sum(w, axis=1)
    return out


class WaferInterpolator:
    """单片晶圆科学计算引擎：物理域、支持域、插值与独立点级统计严格分流。"""

    def __init__(
        self,
        geometry: WaferGeometry,
        points: Sequence[MeasurementPoint],
        *,
        method: str = "linear",
        extrapolate: bool = False,
        max_extrapolation_mm: float | None = None,
        extrapolation_method: str = "nearest",
        idw_power: float = 2.0,
        rbf_smoothing: float = 0.0,
        allow_out_of_wafer: bool = False,
    ) -> None:
        if method not in SUPPORTED_METHODS:
            raise ValidationError(
                [DiagnosticIssue(code="UNSUPPORTED_METHOD", message=f"不支持的插值方法 '{method}'，允许：{SUPPORTED_METHODS}")]
            )
        if extrapolation_method not in SUPPORTED_EXTRAPOLATION_METHODS:
            raise ValidationError(
                [
                    DiagnosticIssue(
                        code="UNSUPPORTED_EXTRAPOLATION_METHOD",
                        message=f"不支持的外推方法 '{extrapolation_method}'，允许：{SUPPORTED_EXTRAPOLATION_METHODS}",
                    )
                ]
            )
        if max_extrapolation_mm is not None and (not math.isfinite(max_extrapolation_mm) or max_extrapolation_mm < 0.0):
            raise ValidationError(
                [DiagnosticIssue(code="INVALID_MAX_EXTRAPOLATION", message="max_extrapolation_mm 必须为非负有限值")]
            )

        self.geometry = geometry
        self.raw_points = tuple(points)
        self.method = method
        self.extrapolate = bool(extrapolate)
        self.max_extrapolation_mm = max_extrapolation_mm
        self.extrapolation_method = extrapolation_method if self.extrapolate else None
        self.idw_power = float(idw_power)
        self.rbf_smoothing = float(rbf_smoothing)

        # 点级统计始终来自原始有效点，不受网格/方法/外推影响
        self.point_stats = compute_point_stats(self.raw_points)
        self.xy, self.z, self.valid_points, self.diagnostics = validate_point_set(
            geometry,
            self.raw_points,
            allow_out_of_wafer=allow_out_of_wafer,
        )
        self.tri = build_triangulation(self.xy)
        self.kd_tree = cKDTree(self.xy)

        if method == "linear":
            self._interior_eval = LinearNDInterpolator(self.tri, self.z, fill_value=np.nan)
        elif method == "nearest":
            self._interior_eval = NearestNDInterpolator(self.xy, self.z)
        elif method == "cubic":
            self._interior_eval = CloughTocher2DInterpolator(self.tri, self.z, fill_value=np.nan, tol=1e-10)
        elif method == "rbf_tps":
            self._interior_eval = RBFInterpolator(
                self.xy,
                self.z,
                kernel="thin_plate_spline",
                degree=1,
                smoothing=self.rbf_smoothing,
            )

    def _eval_flat_canonical(self, query_xy: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """对规范坐标系下 (M, 2) 查询点批量求值，返回 (z, domain, support, nearest_dist)。"""
        m = len(query_xy)
        domain = classify_domain(self.geometry, query_xy[:, 0], query_xy[:, 1])
        support = np.full(m, SupportCode.NONE, dtype=np.uint8)
        values = np.full(m, np.nan, dtype=np.float64)
        nearest_dist, _ = self.kd_tree.query(query_xy, k=1)

        usable_idx = np.flatnonzero(domain == DomainCode.USABLE_WAFER)
        if len(usable_idx) == 0:
            return values, domain, support, nearest_dist

        usable_xy = query_xy[usable_idx]
        in_hull_local = self.tri.find_simplex(usable_xy, tol=BOUNDARY_TOL) >= 0

        in_idx = usable_idx[in_hull_local]
        out_idx = usable_idx[~in_hull_local]

        if len(in_idx) > 0:
            values[in_idx] = np.asarray(self._interior_eval(query_xy[in_idx]), dtype=np.float64)
            support[in_idx] = SupportCode.INSIDE_HULL

        if len(out_idx) > 0:
            if not self.extrapolate:
                support[out_idx] = SupportCode.NO_COVERAGE
            else:
                if self.max_extrapolation_mm is not None:
                    within = nearest_dist[out_idx] <= (self.max_extrapolation_mm + BOUNDARY_TOL)
                    ext_idx = out_idx[within]
                    uncovered_idx = out_idx[~within]
                else:
                    ext_idx = out_idx
                    uncovered_idx = np.empty(0, dtype=np.intp)

                if len(uncovered_idx) > 0:
                    support[uncovered_idx] = SupportCode.NO_COVERAGE

                if len(ext_idx) > 0:
                    if self.extrapolation_method == "nearest":
                        _, nn_idx = self.kd_tree.query(query_xy[ext_idx], k=1)
                        values[ext_idx] = self.z[nn_idx]
                    elif self.extrapolation_method == "idw_positive":
                        values[ext_idx] = _positive_idw_eval(
                            self.xy, self.z, query_xy[ext_idx], power=self.idw_power
                        )
                    support[ext_idx] = SupportCode.EXTRAPOLATED

        return values, domain, support, nearest_dist

    def evaluate_grid(self, grid_size: int = 401) -> GridResult:
        """在指定分辨率规则网格上评估数值场与掩膜。"""
        x_axis, y_axis = build_grid_axes(self.geometry, grid_size=grid_size)
        xx, yy = np.meshgrid(x_axis, y_axis)
        flat_xy = np.column_stack((xx.ravel(), yy.ravel()))
        vals, dom, sup, _ = self._eval_flat_canonical(flat_xy)

        shape = (grid_size, grid_size)
        params: dict[str, Any] = {
            "grid_size": grid_size,
            "idw_power": self.idw_power,
            "rbf_smoothing": self.rbf_smoothing,
        }
        return GridResult(
            x_axis=x_axis,
            y_axis=y_axis,
            z=vals.reshape(shape),
            domain_mask=dom.reshape(shape),
            support_mask=sup.reshape(shape),
            method=self.method,
            params=params,
            algorithm_version=ALGORITHM_VERSION,
            extrapolation_enabled=self.extrapolate,
            max_extrapolation_mm=self.max_extrapolation_mm,
            extrapolation_method=self.extrapolation_method,
            geometry=self.geometry,
            point_stats=self.point_stats,
            diagnostics=tuple(self.diagnostics),
        )

    def query_points(
        self,
        coords_mm: Sequence[tuple[float, float]],
        *,
        already_canonical: bool = False,
    ) -> list[QueryResult]:
        """直接按物理坐标查询估计值，结果完全不随显示网格分辨率变化。"""
        if len(coords_mm) == 0:
            return []
        if already_canonical:
            canon = np.asarray(coords_mm, dtype=np.float64)
        else:
            canon = np.asarray([self.geometry.to_canonical_xy(x, y) for x, y in coords_mm], dtype=np.float64)

        vals, dom, sup, nearest_dist = self._eval_flat_canonical(canon)
        results: list[QueryResult] = []
        for i in range(len(canon)):
            d_code = DomainCode(int(dom[i]))
            s_code = SupportCode(int(sup[i]))
            val = None if not math.isfinite(vals[i]) else float(vals[i])
            dist = float(nearest_dist[i])
            if d_code == DomainCode.OUTSIDE_WAFER:
                source = "outside"
            elif d_code == DomainCode.EDGE_EXCLUSION:
                source = "excluded"
            elif s_code == SupportCode.NO_COVERAGE:
                source = "no_coverage"
            elif s_code == SupportCode.EXTRAPOLATED:
                source = "extrapolated"
            elif dist <= 1e-12:
                source = "measured"
            else:
                source = "interpolated"
            results.append(
                QueryResult(
                    x_mm=float(canon[i, 0]),
                    y_mm=float(canon[i, 1]),
                    value=val,
                    domain_code=d_code,
                    support_code=s_code,
                    source=source,
                    nearest_distance_mm=dist,
                )
            )
        return results
