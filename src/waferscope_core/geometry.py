"""晶圆物理域校验、网格构建、坐标变换与凸包/三角剖分工具。"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np
from scipy.spatial import Delaunay, QhullError

from .models import (
    DiagnosticIssue,
    DomainCode,
    MeasurementPoint,
    PointStatus,
    ValidationError,
    WaferGeometry,
)

BOUNDARY_TOL = 1e-12


def estimate_nominal_edge_distance_mm(
    geometry: WaferGeometry,
    points: Sequence[MeasurementPoint],
) -> float | None:
    """估算最外圈测点标称距边距离 (mm)，自动过滤 wafer flat / notch 附近向内缩进的少数点。"""
    r = geometry.radius_mm
    dists: list[float] = []
    for pt in points:
        if pt.status != PointStatus.VALID or pt.value is None or not math.isfinite(pt.value):
            continue
        cx, cy = geometry.to_canonical_xy(pt.x_mm, pt.y_mm)
        d = r - math.hypot(cx - geometry.center_x_mm, cy - geometry.center_y_mm)
        if -1e-3 <= d <= r:
            dists.append(max(0.0, d))
    if not dists:
        return None
    dists.sort()
    d_min = dists[0]
    band = [d for d in dists if d <= d_min + 2.5]
    clusters: list[list[float]] = []
    for d in band:
        if not clusters or d - clusters[-1][0] > 0.35:
            clusters.append([d])
        else:
            clusters[-1].append(d)
    if not clusters:
        return round(d_min, 3)
    chosen = clusters[0]
    if len(chosen) <= 1 and len(clusters) > 1:
        dominant = max(clusters, key=len)
        if len(dominant) >= 4:
            chosen = dominant
    return round(sum(chosen) / len(chosen), 3)


def validate_geometry(geometry: WaferGeometry) -> None:
    """校验晶圆直径、圆心、边缘排除与坐标方向契约。"""
    issues: list[DiagnosticIssue] = []
    for field_name, val in (
        ("diameter_mm", geometry.diameter_mm),
        ("center_x_mm", geometry.center_x_mm),
        ("center_y_mm", geometry.center_y_mm),
        ("edge_exclusion_mm", geometry.edge_exclusion_mm),
        ("notch_deg", geometry.notch_deg),
        ("rotation_deg", geometry.rotation_deg),
    ):
        if not math.isfinite(val):
            issues.append(DiagnosticIssue(code="NON_FINITE_GEOMETRY", message=f"{field_name} 必须为有限数值"))

    if math.isfinite(geometry.diameter_mm) and geometry.diameter_mm <= 0.0:
        issues.append(DiagnosticIssue(code="INVALID_DIAMETER", message=f"晶圆直径必须为正，收到 {geometry.diameter_mm}"))

    if math.isfinite(geometry.diameter_mm) and math.isfinite(geometry.edge_exclusion_mm):
        if geometry.edge_exclusion_mm < 0.0:
            issues.append(
                DiagnosticIssue(code="NEGATIVE_EDGE_EXCLUSION", message=f"边缘排除宽度不可为负，收到 {geometry.edge_exclusion_mm}")
            )
        elif geometry.diameter_mm > 0.0 and geometry.edge_exclusion_mm >= geometry.radius_mm:
            issues.append(
                DiagnosticIssue(
                    code="EDGE_EXCLUSION_EXCEEDS_RADIUS",
                    message=f"边缘排除宽度 ({geometry.edge_exclusion_mm}) 必须严格小于半径 ({geometry.radius_mm})",
                )
            )

    if geometry.x_direction not in (-1, 1):
        issues.append(DiagnosticIssue(code="INVALID_AXIS_DIR", message="x_direction 仅允许 1 或 -1"))
    if geometry.y_direction not in (-1, 1):
        issues.append(DiagnosticIssue(code="INVALID_AXIS_DIR", message="y_direction 仅允许 1 或 -1"))

    if issues:
        raise ValidationError(issues)


def validate_point_set(
    geometry: WaferGeometry,
    points: Sequence[MeasurementPoint],
    *,
    allow_out_of_wafer: bool = False,
    duplicate_tol_mm: float = 1e-12,
    collinear_ratio_tol: float = 1e-8,
) -> tuple[np.ndarray, np.ndarray, list[MeasurementPoint], list[DiagnosticIssue]]:
    """校验测点集合并返回规范化后的 (xy, z, valid_points, diagnostics)。

    绝不静默填零、静默平均重复点或静默忽略非有限/片外/退化输入。
    """
    validate_geometry(geometry)
    issues: list[DiagnosticIssue] = []
    diagnostics: list[DiagnosticIssue] = []

    if len(points) == 0:
        raise ValidationError([DiagnosticIssue(code="EMPTY_POINT_SET", message="输入点集为空")])

    seen_ids: set[str] = set()
    valid_pts: list[MeasurementPoint] = []
    canonical_xy: list[tuple[float, float]] = []
    valid_vals: list[float] = []

    for pt in points:
        if pt.point_id in seen_ids:
            issues.append(
                DiagnosticIssue(code="DUPLICATE_POINT_ID", point_id=pt.point_id, message="测点编号重复")
            )
        seen_ids.add(pt.point_id)

        if pt.status in (PointStatus.MISSING, PointStatus.EXCLUDED):
            diagnostics.append(
                DiagnosticIssue(
                    code="POINT_SKIPPED_BY_STATUS",
                    point_id=pt.point_id,
                    message=f"测点状态为 {pt.status.value}，不参与拟合与统计",
                )
            )
            continue

        if not (math.isfinite(pt.x_mm) and math.isfinite(pt.y_mm)):
            issues.append(
                DiagnosticIssue(code="NON_FINITE_COORD", point_id=pt.point_id, message="测点坐标包含 NaN 或 Inf")
            )
            continue

        if pt.value is None or not math.isfinite(pt.value):
            issues.append(
                DiagnosticIssue(code="NON_FINITE_VALUE", point_id=pt.point_id, message="有效状态测点的数值为 None、NaN 或 Inf")
            )
            continue

        cx, cy = geometry.to_canonical_xy(pt.x_mm, pt.y_mm)
        dist = math.hypot(cx - geometry.center_x_mm, cy - geometry.center_y_mm)
        if not allow_out_of_wafer and dist > geometry.radius_mm + BOUNDARY_TOL:
            issues.append(
                DiagnosticIssue(
                    code="OUT_OF_WAFER_POINT",
                    point_id=pt.point_id,
                    message=f"测点物理半径 {dist:.6f} mm 超出晶圆半径 {geometry.radius_mm:.6f} mm",
                )
            )
            continue

        valid_pts.append(pt)
        canonical_xy.append((cx, cy))
        valid_vals.append(float(pt.value))

    # 检查重合坐标（包含冲突值与精确重复）
    n_valid = len(valid_pts)
    for i in range(n_valid):
        for j in range(i + 1, n_valid):
            d = math.hypot(canonical_xy[i][0] - canonical_xy[j][0], canonical_xy[i][1] - canonical_xy[j][1])
            if d <= duplicate_tol_mm:
                conflict = abs(valid_vals[i] - valid_vals[j]) > 1e-12
                code = "DUPLICATE_COORD_CONFLICT" if conflict else "DUPLICATE_COORD"
                issues.append(
                    DiagnosticIssue(
                        code=code,
                        point_id=f"{valid_pts[i].point_id},{valid_pts[j].point_id}",
                        message=(
                            f"测点 {valid_pts[i].point_id} 与 {valid_pts[j].point_id} 坐标重合"
                            f"（值分别为 {valid_vals[i]} 与 {valid_vals[j]}），禁止静默覆盖或平均"
                        ),
                    )
                )

    if n_valid == 0:
        issues.append(DiagnosticIssue(code="ALL_POINTS_MISSING_OR_INVALID", message="无任何有效测点可用于二维插值"))
    elif n_valid < 3:
        issues.append(
            DiagnosticIssue(
                code="INSUFFICIENT_POINTS",
                message=f"有效测点仅 {n_valid} 个，二维三角剖分至少需要 3 个非共线点",
            )
        )

    if issues:
        raise ValidationError(issues)

    # 按规范坐标排序以确保输入行序打乱后剖分与查询具有确定性（仍完整保留原 point_id 与 order）
    order_idx = sorted(
        range(n_valid),
        key=lambda k: (round(canonical_xy[k][0], 12), round(canonical_xy[k][1], 12), valid_pts[k].point_id),
    )
    xy = np.asarray([canonical_xy[k] for k in order_idx], dtype=np.float64)
    z = np.asarray([valid_vals[k] for k in order_idx], dtype=np.float64)
    ordered_pts = [valid_pts[k] for k in order_idx]

    # 检查共线或近共线退化
    centered = xy - np.mean(xy, axis=0)
    singular_vals = np.linalg.svd(centered, compute_uv=False)
    if singular_vals[0] <= 1e-12 or (singular_vals[1] / singular_vals[0]) <= collinear_ratio_tol:
        raise ValidationError(
            [
                DiagnosticIssue(
                    code="COLLINEAR_OR_DEGENERATE",
                    message=(
                        f"有效点集共线或近共线退化（奇异值比 σ2/σ1 = "
                        f"{(singular_vals[1] / singular_vals[0]) if singular_vals[0] > 0 else 0.0:.3e}）"
                    ),
                )
            ]
        )

    return xy, z, ordered_pts, diagnostics


def build_grid_axes(geometry: WaferGeometry, grid_size: int = 401) -> tuple[np.ndarray, np.ndarray]:
    """构建覆盖 [center ± R] 闭区间的规则双精度坐标轴。"""
    validate_geometry(geometry)
    if grid_size < 3:
        raise ValidationError([DiagnosticIssue(code="INVALID_GRID_SIZE", message=f"grid_size 必须 ≥ 3，收到 {grid_size}")])
    r = geometry.radius_mm
    x_axis = np.linspace(geometry.center_x_mm - r, geometry.center_x_mm + r, grid_size, dtype=np.float64)
    y_axis = np.linspace(geometry.center_y_mm - r, geometry.center_y_mm + r, grid_size, dtype=np.float64)
    return x_axis, y_axis


def classify_domain(geometry: WaferGeometry, x_coords: np.ndarray, y_coords: np.ndarray) -> np.ndarray:
    """对任意形状坐标数组做物理域分类（半径等号归入内侧）。"""
    validate_geometry(geometry)
    dx = np.asarray(x_coords, dtype=np.float64) - geometry.center_x_mm
    dy = np.asarray(y_coords, dtype=np.float64) - geometry.center_y_mm
    dist = np.hypot(dx, dy)

    domain = np.full(dist.shape, DomainCode.OUTSIDE_WAFER, dtype=np.uint8)
    inside_wafer = dist <= (geometry.radius_mm + BOUNDARY_TOL)
    usable = dist <= (geometry.usable_radius_mm + BOUNDARY_TOL)

    domain[inside_wafer] = DomainCode.EDGE_EXCLUSION
    domain[usable] = DomainCode.USABLE_WAFER
    return domain


def build_triangulation(xy: np.ndarray) -> Delaunay:
    """构建二维 Delaunay 三角剖分并在几何退化时返回结构化诊断。"""
    try:
        return Delaunay(xy)
    except QhullError as exc:
        raise ValidationError(
            [DiagnosticIssue(code="TRIANGULATION_FAILED", message=f"Delaunay 三角剖分失败：{exc}")]
        ) from exc
