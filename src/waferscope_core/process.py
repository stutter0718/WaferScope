"""Phase 04 工艺派生计算、单位换算与多口径点级统计（R03 / R04）。

核心约束：
- 内部统一使用 nm（厚度/去除量）与 s（时间），先换算再做差与求速率，切换单位物理结果恒等。
- Pre / Post 严格按同点 point_id 配对（并核对坐标一致），缺失点显式跳过不填 0。
- 工艺时长必须有限且严格大于 0；负去除量保留并显式标记提示。
- 点级统计（Mean、SD、3σ、3σ%、NU% 多定义、Center-Edge）仅接收原始/同点派生有效点，绝不从网格反算。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

import numpy as np

from .models import (
    DiagnosticIssue,
    MeasurementPoint,
    PointStatus,
    ValidationError,
    WaferGeometry,
)

# 厚度单位到 nm 的精确换算因子
THICKNESS_TO_NM: dict[str, float] = {
    "A": 0.1,      # 1 Å = 0.1 nm
    "Å": 0.1,
    "nm": 1.0,
    "um": 1000.0,  # 1 μm = 1000 nm
    "μm": 1000.0,
}

# 时间单位到 s 的精确换算因子
TIME_TO_SEC: dict[str, float] = {
    "s": 1.0,
    "sec": 1.0,
    "min": 60.0,
}

# 速率输出单位相对 nm/s 的缩放系数（即 1 nm/s = factor * out_unit）
RATE_FROM_NM_PER_S: dict[str, float] = {
    "A/s": 10.0,
    "Å/s": 10.0,
    "A/min": 600.0,
    "Å/min": 600.0,
    "nm/s": 1.0,
    "nm/min": 60.0,
    "um/min": 0.06,
    "μm/min": 0.06,
}


def convert_thickness(value: float, from_unit: str, to_unit: str) -> float:
    if from_unit not in THICKNESS_TO_NM:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_UNIT", message=f"不支持的厚度单位: {from_unit}")])
    if to_unit not in THICKNESS_TO_NM:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_UNIT", message=f"不支持的目标厚度单位: {to_unit}")])
    nm_val = value * THICKNESS_TO_NM[from_unit]
    return nm_val / THICKNESS_TO_NM[to_unit]


def convert_rate_from_nm_per_s(nm_per_s: float, to_rate_unit: str) -> float:
    if to_rate_unit not in RATE_FROM_NM_PER_S:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_RATE_UNIT", message=f"不支持的速率单位: {to_rate_unit}")])
    return nm_per_s * RATE_FROM_NM_PER_S[to_rate_unit]


@dataclass(frozen=True)
class ProcessDerivationResult:
    """工艺派生点集结果（保留来源追溯与负去除量/缺失诊断）。"""

    mode: str  # "direct" | "removal" | "etch_rate" | "diff"
    output_unit: str
    points: tuple[MeasurementPoint, ...]
    negative_removal_ids: tuple[str, ...]
    unmatched_ids: tuple[str, ...]
    diagnostics: tuple[DiagnosticIssue, ...]


def derive_removal_or_etch_rate(
    pre_points: Sequence[MeasurementPoint],
    post_points: Sequence[MeasurementPoint],
    *,
    mode: str,  # "removal" | "etch_rate"
    pre_unit: str = "nm",
    post_unit: str = "nm",
    output_unit: str = "nm",
    process_time: float | None = None,
    time_unit: str = "s",
    coord_tol_mm: float = 1e-6,
) -> ProcessDerivationResult:
    """同点配对计算 Removal = Pre - Post 或 Etch Rate = Removal / Process Time。"""
    if mode not in ("removal", "etch_rate"):
        raise ValidationError([DiagnosticIssue(code="INVALID_PROCESS_MODE", message=f"不支持的工艺模式: {mode}")])
    if pre_unit not in THICKNESS_TO_NM or post_unit not in THICKNESS_TO_NM:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_UNIT", message="Pre/Post 单位必须为 Å、nm 或 μm")])

    time_sec: float | None = None
    if mode == "etch_rate":
        if time_unit not in TIME_TO_SEC:
            raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_TIME_UNIT", message=f"不支持的时间单位: {time_unit}")])
        if process_time is None or not math.isfinite(process_time) or process_time <= 0.0:
            raise ValidationError(
                [DiagnosticIssue(code="INVALID_PROCESS_TIME", message=f"刻蚀速率计算要求工艺时长有限且大于 0，收到 {process_time}")]
            )
        time_sec = float(process_time) * TIME_TO_SEC[time_unit]
        if output_unit not in RATE_FROM_NM_PER_S:
            raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_RATE_UNIT", message=f"速率输出单位无效: {output_unit}")])
    else:
        if output_unit not in THICKNESS_TO_NM:
            raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_UNIT", message=f"去除量输出单位无效: {output_unit}")])

    post_by_id = {p.point_id: p for p in post_points}
    derived: list[MeasurementPoint] = []
    neg_ids: list[str] = []
    unmatched: list[str] = []
    diagnostics: list[DiagnosticIssue] = []

    for pre in pre_points:
        post = post_by_id.get(pre.point_id)
        if post is None:
            unmatched.append(pre.point_id)
            diagnostics.append(DiagnosticIssue(code="UNMATCHED_POINT", point_id=pre.point_id, message="Post 中缺少对应点号"))
            continue

        if math.hypot(pre.x_mm - post.x_mm, pre.y_mm - post.y_mm) > coord_tol_mm:
            raise ValidationError(
                [
                    DiagnosticIssue(
                        code="COORD_MISMATCH",
                        point_id=pre.point_id,
                        message=f"同点号 {pre.point_id} 坐标不一致：Pre({pre.x_mm},{pre.y_mm}) vs Post({post.x_mm},{post.y_mm})",
                    )
                ]
            )

        pre_ok = pre.status == PointStatus.VALID and pre.value is not None and math.isfinite(pre.value)
        post_ok = post.status == PointStatus.VALID and post.value is not None and math.isfinite(post.value)
        if not (pre_ok and post_ok):
            derived.append(
                MeasurementPoint(
                    point_id=pre.point_id,
                    order=pre.order,
                    x_mm=pre.x_mm,
                    y_mm=pre.y_mm,
                    value=None,
                    unit=output_unit,
                    status=PointStatus.MISSING,
                    reason="missing_pre_or_post",
                )
            )
            continue

        pre_nm = float(pre.value) * THICKNESS_TO_NM[pre_unit]
        post_nm = float(post.value) * THICKNESS_TO_NM[post_unit]
        rem_nm = pre_nm - post_nm

        if rem_nm < -1e-12:
            neg_ids.append(pre.point_id)
            diagnostics.append(
                DiagnosticIssue(
                    code="NEGATIVE_REMOVAL",
                    point_id=pre.point_id,
                    message=f"去除量为负 ({rem_nm:.4f} nm)，已保留并提示",
                )
            )

        if mode == "removal":
            out_val = rem_nm / THICKNESS_TO_NM[output_unit]
        else:
            assert time_sec is not None
            out_val = convert_rate_from_nm_per_s(rem_nm / time_sec, output_unit)

        derived.append(
            MeasurementPoint(
                point_id=pre.point_id,
                order=pre.order,
                x_mm=pre.x_mm,
                y_mm=pre.y_mm,
                value=out_val,
                unit=output_unit,
                status=PointStatus.VALID,
            )
        )

    return ProcessDerivationResult(
        mode=mode,
        output_unit=output_unit,
        points=tuple(derived),
        negative_removal_ids=tuple(neg_ids),
        unmatched_ids=tuple(unmatched),
        diagnostics=tuple(diagnostics),
    )


def derive_wafer_difference(
    left_points: Sequence[MeasurementPoint],
    right_points: Sequence[MeasurementPoint],
    *,
    unit: str = "nm",
    coord_tol_mm: float = 1e-6,
) -> ProcessDerivationResult:
    """计算双片点级差值 A - B（严格按相同 point_id 取有效交集并核对坐标一致）。"""
    right_by_id = {p.point_id: p for p in right_points}
    diff_pts: list[MeasurementPoint] = []
    unmatched: list[str] = []
    diagnostics: list[DiagnosticIssue] = []

    for lp in left_points:
        rp = right_by_id.get(lp.point_id)
        if rp is None:
            unmatched.append(lp.point_id)
            continue
        if math.hypot(lp.x_mm - rp.x_mm, lp.y_mm - rp.y_mm) > coord_tol_mm:
            raise ValidationError(
                [
                    DiagnosticIssue(
                        code="DIFF_COORD_MISMATCH",
                        point_id=lp.point_id,
                        message=f"差值对齐失败：点 {lp.point_id} 坐标不一致，拒绝自动对齐",
                    )
                ]
            )
        l_ok = lp.status == PointStatus.VALID and lp.value is not None and math.isfinite(lp.value)
        r_ok = rp.status == PointStatus.VALID and rp.value is not None and math.isfinite(rp.value)
        if not (l_ok and r_ok):
            diff_pts.append(
                MeasurementPoint(
                    point_id=lp.point_id,
                    order=lp.order,
                    x_mm=lp.x_mm,
                    y_mm=lp.y_mm,
                    value=None,
                    unit=unit,
                    status=PointStatus.MISSING,
                    reason="missing_in_A_or_B",
                )
            )
            continue
        diff_pts.append(
            MeasurementPoint(
                point_id=lp.point_id,
                order=lp.order,
                x_mm=lp.x_mm,
                y_mm=lp.y_mm,
                value=float(lp.value) - float(rp.value),
                unit=unit,
                status=PointStatus.VALID,
            )
        )

    if unmatched:
        diagnostics.append(
            DiagnosticIssue(code="DIFF_PARTIAL_INTERSECTION", message=f"共有 {len(unmatched)} 个点未在 B 中匹配，已排除")
        )

    return ProcessDerivationResult(
        mode="diff",
        output_unit=unit,
        points=tuple(diff_pts),
        negative_removal_ids=(),
        unmatched_ids=tuple(unmatched),
        diagnostics=tuple(diagnostics),
    )


@dataclass(frozen=True)
class ProcessExtendedStats:
    """扩展工艺统计口径（含多定义 NU% 与 Center-Edge 径向分区）。"""

    n: int
    mean: float | None
    vmin: float | None
    vmax: float | None
    range_val: float | None
    sd_sample: float | None
    sd_pop: float | None
    sigma3: float | None
    nu_half_range_mean_pct: float | None   # 100 * Range / (2 * Mean)  [半极差比均值口径]
    nu_minmax_sum_pct: float | None        # 100 * (Max - Min) / (Max + Min)
    nu_3sigma_mean_pct: float | None       # 100 * 3s / Mean           [3σ 比均值口径]
    center_mean: float | None              # r <= center_ratio * R
    edge_mean: float | None                # r >= edge_ratio * R
    center_minus_edge: float | None        # Center Mean - Edge Mean（缺区返回 None）
    center_n: int
    edge_n: int
    ddof: int
    formula_versions: dict[str, str]
    diagnostics: tuple[DiagnosticIssue, ...]


def compute_extended_process_stats(
    geometry: WaferGeometry,
    points: Sequence[MeasurementPoint],
    *,
    ddof: int = 1,
    apply_edge_exclusion: bool = False,
    center_ratio: float = 0.35,
    edge_ratio: float = 0.70,
) -> ProcessExtendedStats:
    """计算完整多口径工艺统计，明确处理零分母、负均值、排除带与缺区。"""
    vals: list[float] = []
    center_vals: list[float] = []
    edge_vals: list[float] = []
    diagnostics: list[DiagnosticIssue] = []
    r_wafer = geometry.radius_mm
    r_usable = geometry.usable_radius_mm

    for pt in points:
        if pt.status != PointStatus.VALID or pt.value is None or not math.isfinite(pt.value):
            continue
        cx, cy = geometry.to_canonical_xy(pt.x_mm, pt.y_mm)
        dist = math.hypot(cx - geometry.center_x_mm, cy - geometry.center_y_mm)
        if apply_edge_exclusion and dist > r_usable + 1e-12:
            continue
        v = float(pt.value)
        vals.append(v)
        r_norm = dist / r_wafer if r_wafer > 0 else 0.0
        if r_norm <= center_ratio + 1e-12:
            center_vals.append(v)
        if r_norm >= edge_ratio - 1e-12:
            edge_vals.append(v)

    formulas = {
        "nu_half_range_mean_pct": "NU_F1: 100*(Max-Min)/(2*Mean)",
        "nu_minmax_sum_pct": "NU_F2: 100*(Max-Min)/(Max+Min)",
        "nu_3sigma_mean_pct": f"NU_F3: 100*3*sd(ddof={ddof})/Mean",
        "center_minus_edge": f"CE_V1: Mean(r<={center_ratio}R) - Mean(r>={edge_ratio}R)",
    }

    n = len(vals)
    if n == 0:
        diagnostics.append(DiagnosticIssue(code="NO_VALID_SAMPLES", message="无有效测点"))
        return ProcessExtendedStats(
            n=0, mean=None, vmin=None, vmax=None, range_val=None,
            sd_sample=None, sd_pop=None, sigma3=None,
            nu_half_range_mean_pct=None, nu_minmax_sum_pct=None, nu_3sigma_mean_pct=None,
            center_mean=None, edge_mean=None, center_minus_edge=None,
            center_n=0, edge_n=0, ddof=ddof, formula_versions=formulas, diagnostics=tuple(diagnostics),
        )

    arr = np.asarray(vals, dtype=np.float64)
    mean_v = float(np.mean(arr))
    vmin = float(np.min(arr))
    vmax = float(np.max(arr))
    span = vmax - vmin
    sd_pop = float(np.std(arr, ddof=0))
    sd_sample = float(np.std(arr, ddof=1)) if n >= 2 else None
    sd_use = sd_sample if ddof == 1 else sd_pop
    sigma3 = 3.0 * sd_use if sd_use is not None else None

    if abs(mean_v) <= 1e-15:
        nu_f1 = None
        nu_f3 = None
        diagnostics.append(DiagnosticIssue(code="ZERO_MEAN_DENOMINATOR", message="均值为零，NU_F1 与 NU_F3 不可计算"))
    else:
        nu_f1 = 100.0 * span / (2.0 * mean_v)
        nu_f3 = (100.0 * sigma3 / mean_v) if sigma3 is not None else None

    denom_sum = vmax + vmin
    if abs(denom_sum) <= 1e-15:
        nu_f2 = None
        diagnostics.append(DiagnosticIssue(code="ZERO_MINMAX_SUM", message="Max+Min 为零，NU_F2 不可计算"))
    else:
        nu_f2 = 100.0 * span / denom_sum

    c_mean = float(np.mean(center_vals)) if center_vals else None
    e_mean = float(np.mean(edge_vals)) if edge_vals else None
    if c_mean is None or e_mean is None:
        c_minus_e = None
        diagnostics.append(DiagnosticIssue(code="INCOMPLETE_CENTER_EDGE_ZONE", message="中心区或外环区缺样本，Center-Edge 不给数值"))
    else:
        c_minus_e = c_mean - e_mean

    return ProcessExtendedStats(
        n=n,
        mean=mean_v,
        vmin=vmin,
        vmax=vmax,
        range_val=span,
        sd_sample=sd_sample,
        sd_pop=sd_pop,
        sigma3=sigma3,
        nu_half_range_mean_pct=nu_f1,
        nu_minmax_sum_pct=nu_f2,
        nu_3sigma_mean_pct=nu_f3,
        center_mean=c_mean,
        edge_mean=e_mean,
        center_minus_edge=c_minus_e,
        center_n=len(center_vals),
        edge_n=len(edge_vals),
        ddof=ddof,
        formula_versions=formulas,
        diagnostics=tuple(diagnostics),
    )
