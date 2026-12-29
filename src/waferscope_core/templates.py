"""标准晶圆点位模板生成器（5 / 9 / 13 / 25 / 49 / 81 / 121 点及 4 点对角测试模板）。

说明：点位几何按给定直径与边缘排除带等比生成，明确记录模板版本号、坐标方向与点序，
不宣称绑定任何特定商业量测机台的专有编号规则。
"""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class TemplatePoint:
    point_id: str
    order: int
    x_mm: float
    y_mm: float


@dataclass(frozen=True)
class WaferTemplate:
    template_id: str
    version: str
    name: str
    diameter_mm: float
    edge_exclusion_mm: float
    notch_deg: float
    points: tuple[TemplatePoint, ...]


def _concentric_ring(n_on_ring: int, radius: float, start_deg: float = 0.0) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for k in range(n_on_ring):
        ang = math.radians(start_deg + 360.0 * k / n_on_ring)
        pts.append((radius * math.cos(ang), radius * math.sin(ang)))
    return pts


def _square_lattice_in_circle(target_n: int, max_radius: float) -> list[tuple[float, float]]:
    """在圆内生成严格等于 target_n 的规则对称方阵点（先按半径，再按 y、x 排序）。"""
    # 对 49 / 81 / 121 选取精确圆内整数格点半径平方阈值
    exact_specs = {
        49: (4, 16),   # 49 pts
        81: (5, 25),   # 81 pts
        121: (6, 37),  # 121 pts (x^2+y^2 <= 37 has exact 121 integer lattice points!)
    }
    if target_n in exact_specs:
        half, r2_max = exact_specs[target_n]
        r_unit = math.sqrt(r2_max)
        raw = [
            (ax, ay)
            for ay in range(-half, half + 1)
            for ax in range(-half, half + 1)
            if ax * ax + ay * ay <= r2_max
        ]
        # 若某格点规格恰好略多/略少，按半径严格截断
        if len(raw) != target_n:
            raw.sort(key=lambda t: (t[0] * t[0] + t[1] * t[1], t[1], t[0]))
            raw = raw[:target_n]
        max_norm = max(math.hypot(ax, ay) for ax, ay in raw) or 1.0
        scale = max_radius / max_norm
        pts = [(ax * scale, ay * scale) for ax, ay in raw]
        pts.sort(key=lambda t: (round(t[1], 6), round(t[0], 6)))
        return pts
    raise ValueError(f"不支持的方阵点数: {target_n}")


def generate_template(
    template_id: str,
    *,
    diameter_mm: float = 200.0,
    edge_exclusion_mm: float = 3.0,
    notch_deg: float = 270.0,
) -> WaferTemplate:
    """按模板 ID 与晶圆物理参数生成不可变版本化点位模板。"""
    usable_r = diameter_mm / 2.0 - edge_exclusion_mm
    if usable_r <= 0.0:
        raise ValueError("有效可用半径必须大于 0")
    # 最外圈测点留出 10% 裕量或位于 0.85 * usable_r
    outer_r = usable_r * 0.85

    if template_id == "5pt":
        name = "5 点标准十字"
        coords = [(0.0, 0.0)] + _concentric_ring(4, outer_r, 0.0)
    elif template_id == "9pt":
        name = "9 点单环"
        coords = [(0.0, 0.0)] + _concentric_ring(8, outer_r, 0.0)
    elif template_id == "13pt":
        name = "13 点双环 (1+4+8)"
        coords = [(0.0, 0.0)] + _concentric_ring(4, outer_r * 0.5, 0.0) + _concentric_ring(8, outer_r, 0.0)
    elif template_id == "25pt":
        name = "25 点三环 (1+8+16)"
        coords = [(0.0, 0.0)] + _concentric_ring(8, outer_r * 0.5, 0.0) + _concentric_ring(16, outer_r, 0.0)
    elif template_id == "49pt":
        name = "49 点规则方阵"
        coords = _square_lattice_in_circle(49, outer_r)
    elif template_id == "81pt":
        name = "81 点规则方阵"
        coords = _square_lattice_in_circle(81, outer_r)
    elif template_id == "121pt":
        name = "121 点规则方阵"
        coords = _square_lattice_in_circle(121, outer_r)
    elif template_id == "cardinal_4pt":
        name = "4 点对角测试模板"
        scale = diameter_mm / 200.0
        coords = [(-12.0 * scale, -16.0 * scale), (30.0 * scale, -40.0 * scale), (-15.0 * scale, 36.0 * scale), (60.0 * scale, 60.0 * scale)]
    else:
        raise ValueError(f"未知模板 ID: {template_id}")

    t_pts = tuple(
        TemplatePoint(
            point_id=f"P{i + 1:03d}" if len(coords) >= 100 else f"P{i + 1}",
            order=i + 1,
            x_mm=round(x, 3),
            y_mm=round(y, 3),
        )
        for i, (x, y) in enumerate(coords)
    )
    return WaferTemplate(
        template_id=template_id,
        version="1.0.0",
        name=name,
        diameter_mm=diameter_mm,
        edge_exclusion_mm=edge_exclusion_mm,
        notch_deg=notch_deg,
        points=t_pts,
    )


TEMPLATE_IDS: tuple[str, ...] = ("5pt", "9pt", "13pt", "25pt", "49pt", "81pt", "121pt", "cardinal_4pt")
