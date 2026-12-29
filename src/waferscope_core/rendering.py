"""Phase 01 离线 2D 等比例参考绘图模块（Matplotlib Agg 后端）。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Circle, Patch
import numpy as np
from scipy.spatial import ConvexHull

from .models import DomainCode, GridResult, MeasurementPoint, PointStatus, SupportCode


@dataclass(frozen=True)
class RenderResult:
    """参考图导出元数据及色阶截断诊断。"""

    output_path: Path
    width_px: int
    height_px: int
    vmin_used: float
    vmax_used: float
    is_constant_field: bool
    clipped_low_count: int
    clipped_high_count: int
    finite_node_count: int
    no_coverage_node_count: int
    extrapolated_node_count: int


def render_wafer_2d(
    grid: GridResult,
    points: Sequence[MeasurementPoint],
    output_path: str | Path,
    *,
    title: str = "WaferScope Phase 01 Reference Map",
    unit: str = "nm",
    vmin: float | None = None,
    vmax: float | None = None,
    cmap_name: str = "viridis",
    show_points: bool = True,
    show_hull_boundary: bool = True,
    dpi: int = 150,
    figsize: tuple[float, float] = (6.4, 5.6),
) -> RenderResult:
    """绘制等比例 2D 晶圆参考图，显式区分有效插值、外推、无覆盖、排除带与恒定场。"""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    geom = grid.geometry
    z = grid.z
    finite_mask = np.isfinite(z)
    finite_vals = z[finite_mask]
    finite_count = int(np.sum(finite_mask))
    no_cov_count = int(np.sum(grid.support_mask == SupportCode.NO_COVERAGE))
    ext_count = int(np.sum(grid.support_mask == SupportCode.EXTRAPOLATED))

    if finite_count == 0:
        lo, hi = 0.0, 1.0
        is_const = False
    else:
        data_min = float(np.min(finite_vals))
        data_max = float(np.max(finite_vals))
        lo = data_min if vmin is None else float(vmin)
        hi = data_max if vmax is None else float(vmax)
        is_const = abs(hi - lo) <= 1e-12
        if is_const:
            # 显式避免零跨度除零与对数溢出（彻底规避 边界缺陷 类崩溃）
            pad = max(1e-3, abs(lo) * 1e-3)
            lo -= pad
            hi += pad
        elif lo > hi:
            raise ValueError(f"色限下界 vmin ({lo}) 不得大于上界 vmax ({hi})")

    clipped_low = int(np.sum(finite_vals < lo)) if (vmin is not None and finite_count > 0) else 0
    clipped_high = int(np.sum(finite_vals > hi)) if (vmax is not None and finite_count > 0) else 0

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    ax.set_aspect("equal", adjustable="box")

    # 1. 底层背景：物理圆与边缘排除带、无覆盖区底色
    wafer_bg = Circle(
        (geom.center_x_mm, geom.center_y_mm),
        geom.radius_mm,
        facecolor="#D9DCE0" if geom.edge_exclusion_mm > 0.0 else "#EFEFEF",
        edgecolor="#222222",
        linewidth=1.4,
        zorder=1,
    )
    ax.add_patch(wafer_bg)

    if geom.edge_exclusion_mm > 0.0:
        usable_bg = Circle(
            (geom.center_x_mm, geom.center_y_mm),
            geom.usable_radius_mm,
            facecolor="#EFEFEF",
            edgecolor="#555555",
            linestyle="--",
            linewidth=1.0,
            zorder=2,
        )
        ax.add_patch(usable_bg)

    # 2. 数值场图层（仅在有限节点绘制，NO_COVERAGE 保持可见浅灰底色）
    cmap = matplotlib.colormaps[cmap_name].with_extremes(bad=(0.0, 0.0, 0.0, 0.0))
    mesh = ax.pcolormesh(
        grid.x_axis,
        grid.y_axis,
        np.ma.masked_invalid(z),
        cmap=cmap,
        vmin=lo,
        vmax=hi,
        shading="auto",
        zorder=3,
    )

    # 若存在外推区域，叠加半透明斜线提示外推边界
    if ext_count > 0:
        ext_mask = (grid.support_mask == SupportCode.EXTRAPOLATED).astype(np.float64)
        ax.contourf(
            grid.x_axis,
            grid.y_axis,
            ext_mask,
            levels=[0.5, 1.5],
            colors="none",
            hatches=["////"],
            zorder=4,
        )

    # 3. 测点凸包边界线与原始测点叠加
    valid_canon = [
        geom.to_canonical_xy(p.x_mm, p.y_mm)
        for p in points
        if p.status == PointStatus.VALID and p.value is not None and math.isfinite(p.value)
    ]
    if show_hull_boundary and len(valid_canon) >= 3:
        pts_arr = np.asarray(valid_canon, dtype=np.float64)
        hull = ConvexHull(pts_arr)
        verts = np.append(hull.vertices, hull.vertices[0])
        ax.plot(
            pts_arr[verts, 0],
            pts_arr[verts, 1],
            color="#111111",
            linestyle=":",
            linewidth=1.1,
            zorder=5,
        )

    if show_points and valid_canon:
        pts_arr = np.asarray(valid_canon, dtype=np.float64)
        ax.scatter(
            pts_arr[:, 0],
            pts_arr[:, 1],
            s=18,
            facecolors="#FFFFFF",
            edgecolors="#111111",
            linewidths=0.9,
            zorder=6,
            label="Measured sites",
        )

    # 4. 外圆边框与 Notch 方向标记
    wafer_border = Circle(
        (geom.center_x_mm, geom.center_y_mm),
        geom.radius_mm,
        facecolor="none",
        edgecolor="#111111",
        linewidth=1.5,
        zorder=7,
    )
    ax.add_patch(wafer_border)

    notch_rad = math.radians(geom.notch_deg)
    nx = geom.center_x_mm + geom.radius_mm * math.cos(notch_rad)
    ny = geom.center_y_mm + geom.radius_mm * math.sin(notch_rad)
    ax.scatter([nx], [ny], s=42, marker="v", color="#C62828", zorder=8, label="Notch direction")

    # 5. 色条、标题与图例信息
    cbar = fig.colorbar(mesh, ax=ax, fraction=0.046, pad=0.04)
    cbar.set_label(f"Value ({unit})")

    subtitle_parts = [
        f"method={grid.method}",
        f"N={grid.point_stats.n}",
        f"extrap={'ON' if grid.extrapolation_enabled else 'OFF'}",
    ]
    if is_const and finite_count > 0:
        subtitle_parts.append(f"CONST={float(finite_vals[0]):.3f}")
    if clipped_low > 0 or clipped_high > 0:
        subtitle_parts.append(f"clipped(L/H)={clipped_low}/{clipped_high}")
    ax.set_title(f"{title}\n" + " | ".join(subtitle_parts), fontsize=10)
    ax.set_xlabel("X (mm)")
    ax.set_ylabel("Y (mm)")
    pad_lim = geom.radius_mm * 1.08
    ax.set_xlim(geom.center_x_mm - pad_lim, geom.center_x_mm + pad_lim)
    ax.set_ylim(geom.center_y_mm - pad_lim, geom.center_y_mm + pad_lim)

    legend_handles = [
        Patch(facecolor="#EFEFEF", edgecolor="#888888", label=f"No coverage ({no_cov_count})"),
    ]
    if geom.edge_exclusion_mm > 0.0:
        legend_handles.append(Patch(facecolor="#D9DCE0", edgecolor="#555555", linestyle="--", label=f"Edge excl ({geom.edge_exclusion_mm:g} mm)"))
    if ext_count > 0:
        legend_handles.append(Patch(facecolor="none", edgecolor="#333333", hatch="////", label=f"Extrapolated ({ext_count})"))
    ax.legend(handles=legend_handles, loc="lower right", fontsize=7.5, framealpha=0.9)

    fig.tight_layout()
    fig.savefig(out_path, dpi=dpi)
    width_px = int(round(fig.get_figwidth() * dpi))
    height_px = int(round(fig.get_figheight() * dpi))
    plt.close(fig)

    return RenderResult(
        output_path=out_path,
        width_px=width_px,
        height_px=height_px,
        vmin_used=lo,
        vmax_used=hi,
        is_constant_field=is_const,
        clipped_low_count=clipped_low,
        clipped_high_count=clipped_high,
        finite_node_count=finite_count,
        no_coverage_node_count=no_cov_count,
        extrapolated_node_count=ext_count,
    )
