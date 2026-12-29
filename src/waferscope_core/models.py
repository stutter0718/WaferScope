"""WaferScope Phase 01 核心数据契约与域编码定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
import math
from typing import Any

import numpy as np


class DomainCode(IntEnum):
    """物理域分类编码。"""

    OUTSIDE_WAFER = 0
    EDGE_EXCLUSION = 1
    USABLE_WAFER = 2


class SupportCode(IntEnum):
    """测量支持域与估计类型编码。"""

    NONE = 0          # 片外或边缘排除带（不求值）
    NO_COVERAGE = 1   # 可用片内但凸包外且未启用外推（留空 NaN）
    INSIDE_HULL = 2   # 有效测点凸包内（含边界）
    EXTRAPOLATED = 3  # 显式开启有界外推后的凸包外估计


class PointStatus(str, Enum):
    """单测点有效性状态。"""

    VALID = "valid"
    MISSING = "missing"
    INVALID = "invalid"
    EXCLUDED = "excluded"


@dataclass(frozen=True)
class DiagnosticIssue:
    """结构化校验与诊断记录。"""

    code: str
    message: str
    point_id: str | None = None


class ValidationError(ValueError):
    """输入几何或点集校验失败时抛出的结构化异常。"""

    def __init__(self, issues: list[DiagnosticIssue]) -> None:
        self.issues = issues
        summary = "; ".join(
            f"[{it.code}]{f'({it.point_id})' if it.point_id else ''} {it.message}"
            for it in issues
        )
        super().__init__(summary)


@dataclass(frozen=True)
class WaferGeometry:
    """晶圆物理几何与坐标系定义（内部统一使用 mm 与右手平面 +X右/+Y上）。"""

    diameter_mm: float
    center_x_mm: float = 0.0
    center_y_mm: float = 0.0
    edge_exclusion_mm: float = 0.0
    notch_deg: float = 270.0
    x_direction: int = 1
    y_direction: int = 1
    rotation_deg: float = 0.0

    @property
    def radius_mm(self) -> float:
        return self.diameter_mm / 2.0

    @property
    def usable_radius_mm(self) -> float:
        return self.radius_mm - self.edge_exclusion_mm

    def to_canonical_xy(self, x_mm: float, y_mm: float) -> tuple[float, float]:
        """将输入坐标经轴翻转与平面旋转映射至统一右手物理平面。"""
        dx = (x_mm - self.center_x_mm) * float(self.x_direction)
        dy = (y_mm - self.center_y_mm) * float(self.y_direction)
        if self.rotation_deg != 0.0:
            rad = math.radians(self.rotation_deg)
            c = math.cos(rad)
            s = math.sin(rad)
            rx = dx * c - dy * s
            ry = dx * s + dy * c
            dx, dy = rx, ry
        return self.center_x_mm + dx, self.center_y_mm + dy


@dataclass(frozen=True)
class MeasurementPoint:
    """单条带来源与有效性的原始测量记录。"""

    point_id: str
    order: int
    x_mm: float
    y_mm: float
    value: float | None
    unit: str = "nm"
    status: PointStatus = PointStatus.VALID
    reason: str = ""


@dataclass(frozen=True)
class PointStats:
    """仅由有效实测点计算的独立点级统计快照。"""

    n: int
    mean: float | None
    vmin: float | None
    vmax: float | None
    range_val: float | None
    sd_sample: float | None
    sigma3: float | None
    sigma3_pct: float | None
    range_pct: float | None
    ddof: int
    formula_version: str
    included_ids: tuple[str, ...]
    excluded_reasons: dict[str, str]
    diagnostics: tuple[DiagnosticIssue, ...] = ()


@dataclass(frozen=True)
class QueryResult:
    """固定物理坐标查询结果（独立于显示网格分辨率与缩放）。"""

    x_mm: float
    y_mm: float
    value: float | None
    domain_code: DomainCode
    support_code: SupportCode
    source: str
    nearest_distance_mm: float | None


@dataclass(frozen=True)
class GridResult:
    """晶圆二维数值场及完整掩膜契约。"""

    x_axis: np.ndarray
    y_axis: np.ndarray
    z: np.ndarray
    domain_mask: np.ndarray
    support_mask: np.ndarray
    method: str
    params: dict[str, Any]
    algorithm_version: str
    extrapolation_enabled: bool
    max_extrapolation_mm: float | None
    extrapolation_method: str | None
    geometry: WaferGeometry
    point_stats: PointStats
    diagnostics: tuple[DiagnosticIssue, ...] = field(default_factory=tuple)
