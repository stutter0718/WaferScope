"""独立点级统计模块：严格仅接受原始有效测量记录，严禁从插值网格反算。"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from .models import DiagnosticIssue, MeasurementPoint, PointStats, PointStatus

DEFAULT_STATS_FORMULA_VERSION = "phase01_point_stats_v1"


def compute_point_stats(
    points: Sequence[MeasurementPoint],
    *,
    ddof: int = 1,
    formula_version: str = DEFAULT_STATS_FORMULA_VERSION,
) -> PointStats:
    """基于有效点集计算点级统计，显式保护空集、单点、零均值与负均值。"""
    if ddof not in (0, 1):
        raise ValueError(f"ddof 仅支持 0 或 1，收到 {ddof}")

    included_ids: list[str] = []
    values: list[float] = []
    excluded_reasons: dict[str, str] = {}
    diagnostics: list[DiagnosticIssue] = []

    for pt in points:
        if pt.status != PointStatus.VALID:
            excluded_reasons[pt.point_id] = pt.reason or pt.status.value
            continue
        if pt.value is None or not math.isfinite(pt.value):
            excluded_reasons[pt.point_id] = "non_finite_or_missing_value"
            diagnostics.append(
                DiagnosticIssue(
                    code="NON_FINITE_VALUE",
                    point_id=pt.point_id,
                    message="测点值缺失或非有限，已从统计中排除",
                )
            )
            continue
        included_ids.append(pt.point_id)
        values.append(float(pt.value))

    n = len(values)
    if n == 0:
        diagnostics.append(DiagnosticIssue(code="NO_VALID_SAMPLES", message="无有效测点，无法计算点级统计"))
        return PointStats(
            n=0,
            mean=None,
            vmin=None,
            vmax=None,
            range_val=None,
            sd_sample=None,
            sigma3=None,
            sigma3_pct=None,
            range_pct=None,
            ddof=ddof,
            formula_version=formula_version,
            included_ids=(),
            excluded_reasons=excluded_reasons,
            diagnostics=tuple(diagnostics),
        )

    arr = np.asarray(values, dtype=np.float64)
    mean_val = float(np.mean(arr))
    vmin = float(np.min(arr))
    vmax = float(np.max(arr))
    range_val = vmax - vmin

    if n <= ddof:
        sd_val = None
        sigma3 = None
        diagnostics.append(
            DiagnosticIssue(
                code="INSUFFICIENT_SAMPLES_FOR_SD",
                message=f"有效点数 n={n} 不足以计算 ddof={ddof} 的标准差",
            )
        )
    else:
        sd_val = float(np.std(arr, ddof=ddof))
        sigma3 = 3.0 * sd_val

    if abs(mean_val) <= 1e-15:
        sigma3_pct = None
        range_pct = None
        diagnostics.append(
            DiagnosticIssue(
                code="ZERO_MEAN_DENOMINATOR",
                message="均值为零，百分数指标 (3σ%、Range%) 不可计算",
            )
        )
    else:
        if mean_val < 0.0:
            diagnostics.append(
                DiagnosticIssue(
                    code="NEGATIVE_MEAN",
                    message="均值为负，百分数指标按带符号分母计算，需结合业务口径解读",
                )
            )
        sigma3_pct = (100.0 * sigma3 / mean_val) if sigma3 is not None else None
        range_pct = 100.0 * range_val / (2.0 * mean_val)

    return PointStats(
        n=n,
        mean=mean_val,
        vmin=vmin,
        vmax=vmax,
        range_val=range_val,
        sd_sample=sd_val,
        sigma3=sigma3,
        sigma3_pct=sigma3_pct,
        range_pct=range_pct,
        ddof=ddof,
        formula_version=formula_version,
        included_ids=tuple(included_ids),
        excluded_reasons=excluded_reasons,
        diagnostics=tuple(diagnostics),
    )
