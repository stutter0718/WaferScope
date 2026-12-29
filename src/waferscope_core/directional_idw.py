"""定向 IDW 插值与经典 9 色晶圆可视化核心实现。

基于四方向半平面最近点 1/d 加权 IDW、单次四邻等权平滑与 9 色等距色锚，
提供 100% 确定性渲染、恒定场零跨度安全保护与动态留白防截字。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as path_effects
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, ListedColormap
from matplotlib.patches import Circle, Rectangle
import numpy as np
from scipy.interpolate import RBFInterpolator

from .geometry import BOUNDARY_TOL, validate_geometry
from .models import (
    DiagnosticIssue,
    DomainCode,
    GridResult,
    MeasurementPoint,
    PointStats,
    PointStatus,
    SupportCode,
    ValidationError,
    WaferGeometry,
)
from .stats import compute_point_stats

DIRECTIONAL_IDW_VERSION = "1.0.0-directional-idw"
GRID_STEP_PX = {"Low": 10, "Normal": 5, "High": 2}
GRID_DENSITIES = ("Low", "Normal", "High")

# 经典 9 色等距锚点（0/8 低端品红 -> 4/8 中值纯绿 -> 8/8 高端正红）
CLASSIC_9_HEX: tuple[str, ...] = (
    "#FF00FF",
    "#0000FF",
    "#007FFF",
    "#00FF7F",
    "#00FF00",
    "#9DFF00",
    "#FFFF00",
    "#FF7F00",
    "#FF0000",
)

CLASSIC_9_RGB = np.array(
    [
        [255, 0, 255],
        [0, 0, 255],
        [0, 127, 255],
        [0, 255, 127],
        [0, 255, 0],
        [157, 255, 0],
        [255, 255, 0],
        [255, 127, 0],
        [255, 0, 0],
    ],
    dtype=np.uint8,
)

CMAP_CLASSIC_DISCRETE = ListedColormap(list(CLASSIC_9_HEX), name="classic9_discrete")
CMAP_CLASSIC_GRADIENT = LinearSegmentedColormap.from_list("classic9_gradient", list(CLASSIC_9_HEX), N=256)


def _extract_ordered_valid_points(
    geometry: WaferGeometry,
    points: Sequence[MeasurementPoint],
) -> tuple[np.ndarray, np.ndarray, list[MeasurementPoint]]:
    """保留原始输入行序提取有效点（兼容模式需严格保留首点优先与等距稳定排序）。"""
    validate_geometry(geometry)
    valid_pts: list[MeasurementPoint] = []
    coords: list[tuple[float, float]] = []
    vals: list[float] = []
    issues: list[DiagnosticIssue] = []

    for pt in points:
        if pt.status in (PointStatus.MISSING, PointStatus.EXCLUDED):
            continue
        if not (math.isfinite(pt.x_mm) and math.isfinite(pt.y_mm)):
            issues.append(DiagnosticIssue(code="NON_FINITE_COORD", point_id=pt.point_id, message="坐标包含非有限值"))
            continue
        if pt.value is None or not math.isfinite(pt.value):
            issues.append(DiagnosticIssue(code="NON_FINITE_VALUE", point_id=pt.point_id, message="测点值缺失或非有限"))
            continue
        cx, cy = geometry.to_canonical_xy(pt.x_mm, pt.y_mm)
        valid_pts.append(pt)
        coords.append((cx, cy))
        vals.append(float(pt.value))

    if issues:
        raise ValidationError(issues)
    if len(valid_pts) == 0:
        raise ValidationError([DiagnosticIssue(code="EMPTY_POINT_SET", message="无有效测点")])

    return np.asarray(coords, dtype=np.float64), np.asarray(vals, dtype=np.float64), valid_pts


def build_directional_idw_grid_axes(diameter_mm: float, density: str = "Normal") -> tuple[float, np.ndarray, np.ndarray]:
    """按定向 IDW 网格步长规则生成规则坐标轴（2 px/mm，起点 -D-4h，共 floor((2D+8h)/h) 节点）。"""
    if density not in GRID_STEP_PX:
        raise ValidationError([DiagnosticIssue(code="INVALID_DENSITY", message=f"未知密度 '{density}'，允许：{GRID_DENSITIES}")])
    h_px = GRID_STEP_PX[density]
    d_px = int(round(diameter_mm))
    start_px = -d_px - 4 * h_px
    count = (2 * d_px + 8 * h_px) // h_px
    axis = (start_px + np.arange(count, dtype=np.float64) * h_px) / 2.0
    return h_px / 2.0, axis, axis.copy()


def evaluate_directional_idw_grid(
    geometry: WaferGeometry,
    points: Sequence[MeasurementPoint],
    *,
    density: str = "Normal",
) -> GridResult:
    """净室向量化计算 定向 IDW场（四方向最近点 1/d IDW + 单次四邻等权平均 + 闭单元首点优先）。"""
    xy, z_pts, valid_pts = _extract_ordered_valid_points(geometry, points)
    stats = compute_point_stats(points)
    step_mm, x_axis, y_axis = build_directional_idw_grid_axes(geometry.diameter_mm, density=density)

    nx, ny = len(x_axis), len(y_axis)
    xx, yy = np.meshgrid(x_axis, y_axis)  # shape (ny, nx)
    qx = xx.ravel()[:, None]  # (G, 1)
    qy = yy.ravel()[:, None]  # (G, 1)
    px = xy[:, 0][None, :]    # (1, N)
    py = xy[:, 1][None, :]    # (1, N)
    n_grid = qx.shape[0]

    # 1. 闭单元 [qx, qx + h] x [qy, qy + h] 首点优先命中判定
    in_cell = (
        (px >= qx - BOUNDARY_TOL)
        & (px <= qx + step_mm + BOUNDARY_TOL)
        & (py >= qy - BOUNDARY_TOL)
        & (py <= qy + step_mm + BOUNDARY_TOL)
    )
    has_hit = np.any(in_cell, axis=1)
    first_hit_idx = np.argmax(in_cell, axis=1)

    stage1 = np.empty(n_grid, dtype=np.float64)
    if np.any(has_hit):
        stage1[has_hit] = z_pts[first_hit_idx[has_hit]]

    # 2. 非命中单元：四个重叠半平面各取欧氏距离最近点（精确等距时 argmin 严格保留输入先后顺序！）
    non_hit_idx = np.flatnonzero(~has_hit)
    if len(non_hit_idx) > 0:
        nqx = qx[non_hit_idx]
        nqy = qy[non_hit_idx]
        dx = px - nqx
        dy = py - nqy
        dist = np.hypot(dx, dy)

        w_sum = np.zeros(len(non_hit_idx), dtype=np.float64)
        v_sum = np.zeros(len(non_hit_idx), dtype=np.float64)
        row_arange = np.arange(len(non_hit_idx))

        half_planes = (
            dx < -BOUNDARY_TOL,  # Left:  px < qx
            dx > BOUNDARY_TOL,   # Right: px > qx
            dy < -BOUNDARY_TOL,  # Down:  py < qy
            dy > BOUNDARY_TOL,   # Up:    py > qy
        )
        for mask in half_planes:
            has_cand = np.any(mask, axis=1)
            if not np.any(has_cand):
                continue
            masked_d = np.where(mask, dist, np.inf)
            # 对距离按 1e-11 四舍五入以避免浮点尾数噪音破坏精确等距稳定次序
            best_col = np.argmin(np.round(masked_d, 11), axis=1)
            valid_rows = row_arange[has_cand]
            chosen_col = best_col[has_cand]
            chosen_d = dist[valid_rows, chosen_col]
            safe = chosen_d > 0.0
            if np.any(safe):
                vr = valid_rows[safe]
                cc = chosen_col[safe]
                inv_d = 1.0 / chosen_d[safe]
                w_sum[vr] += inv_d
                v_sum[vr] += z_pts[cc] * inv_d

        stage1[non_hit_idx] = np.where(w_sum > 0.0, v_sum / np.where(w_sum > 0.0, w_sum, 1.0), 0.0)

    f_grid = stage1.reshape((ny, nx))
    hit_grid = has_hit.reshape((ny, nx))

    # 3. 单次四邻等权平均（非命中节点取存在的上下左右四邻初值均值；命中节点保持首点值）
    g_grid = f_grid.copy()
    acc = np.zeros_like(f_grid)
    cnt = np.zeros_like(f_grid)

    acc[:, 1:] += f_grid[:, :-1]
    cnt[:, 1:] += 1.0
    acc[:, :-1] += f_grid[:, 1:]
    cnt[:, :-1] += 1.0
    acc[1:, :] += f_grid[:-1, :]
    cnt[1:, :] += 1.0
    acc[:-1, :] += f_grid[1:, :]
    cnt[:-1, :] += 1.0

    non_hit_2d = ~hit_grid
    g_grid[non_hit_2d] = acc[non_hit_2d] / np.where(cnt[non_hit_2d] > 0.0, cnt[non_hit_2d], 1.0)

    # 物理域与支持域标记（计算场完整保留便于边界悬停查询，渲染时再做圆形裁切）
    r = geometry.radius_mm
    dist_center = np.hypot(xx - geometry.center_x_mm, yy - geometry.center_y_mm)
    domain_mask = np.where(dist_center <= r + BOUNDARY_TOL, DomainCode.USABLE_WAFER, DomainCode.OUTSIDE_WAFER).astype(
        np.uint8
    )
    support_mask = np.where(domain_mask == DomainCode.USABLE_WAFER, SupportCode.INSIDE_HULL, SupportCode.NONE).astype(
        np.uint8
    )

    return GridResult(
        x_axis=x_axis,
        y_axis=y_axis,
        z=g_grid,
        domain_mask=domain_mask,
        support_mask=support_mask,
        method="directional_idw",
        params={"density": density, "step_mm": step_mm, "grid_shape": [ny, nx]},
        algorithm_version=DIRECTIONAL_IDW_VERSION,
        extrapolation_enabled=True,
        max_extrapolation_mm=None,
        extrapolation_method="directional_idw",
        geometry=geometry,
        point_stats=stats,
        diagnostics=(),
    )


def query_directional_idw_grid(grid: GridResult, x_mm: float, y_mm: float) -> tuple[float, float, float]:
    """按最近网格节点查询 定向 IDW估值，返回 (grid_x_mm, grid_y_mm, value)。"""
    ix = int(np.argmin(np.abs(grid.x_axis - x_mm)))
    iy = int(np.argmin(np.abs(grid.y_axis - y_mm)))
    return float(grid.x_axis[ix]), float(grid.y_axis[iy]), float(grid.z[iy, ix])


def _map_values_to_classic9_indices(z: np.ndarray, lo: float, hi: float, *, majority_smooth: bool = True) -> np.ndarray:
    """将数值场按经典 9 色锚点映射为 0..8 索引，并可选执行 3/4 邻色一致修正（确定性无并发抖动）。"""
    span = hi - lo
    if abs(span) <= 1e-12:
        # 恒定场统一落入中间纯绿（索引 4），恒定场零跨度安全兜底
        return np.full(z.shape, 4, dtype=np.int32)

    norm = np.clip((z - lo) / span, 0.0, 1.0)
    # 色阶离散映射：先四舍五入到两位小数，再按距离最近的 1/8 锚点归类（等距取较低锚点）
    norm_r = np.round(norm, 2)
    anchors = np.arange(9, dtype=np.float64) / 8.0
    dists = np.abs(norm_r[..., None] - anchors[None, None, :])
    idx = np.argmin(dists, axis=-1).astype(np.int32)

    if not majority_smooth:
        return idx

    # 确定性四邻颜色众数修正：四邻中至少 3 个同色且与中心不同，则替换中心颜色
    ny, nx = idx.shape
    out = idx.copy()
    pad = np.pad(idx, 1, mode="edge")
    left = pad[1:-1, :-2]
    right = pad[1:-1, 2:]
    down = pad[:-2, 1:-1]
    up = pad[2:, 1:-1]

    # 对每个候选色 c 检查是否有 >=3 个邻居等于 c
    for c in range(9):
        cnt = (left == c).astype(np.int8) + (right == c).astype(np.int8) + (down == c).astype(np.int8) + (up == c).astype(np.int8)
        replace = (cnt >= 3) & (idx != c)
        out[replace] = c
    return out


@dataclass(frozen=True)
class ClassicRenderResult:
    """定向 IDW工业风格渲染输出元数据。"""

    output_path: Path
    method: str
    view_mode: str
    density: str
    vmin_used: float
    vmax_used: float
    is_constant_field: bool
    point_stats: PointStats


def render_wafer_classic_style(
    geometry: WaferGeometry,
    points: Sequence[MeasurementPoint],
    output_path: str | Path,
    *,
    method: str = "directional_idw",  # "directional_idw" | "rbf_tps"
    density: str = "Normal",
    view_mode: str = "Color Contour",  # "Color Contour" | "Color Gradient" | "Sites Value"
    vmin: float | None = None,
    vmax: float | None = None,
    unit: str = "",
    decimals: int = 3,
    show_site_values: bool = True,
    show_summary: bool = True,
    title: str = "",
    dpi: int = 160,
) -> ClassicRenderResult:
    """渲染经典 9 色工业风格晶圆图（防截字动态留白、恒定场安全兜底、100% 确定性渲染）。"""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    stats = compute_point_stats(points)
    r = geometry.radius_mm

    lo = float(stats.vmin) if vmin is None else float(vmin)
    hi = float(stats.vmax) if vmax is None else float(vmax)
    is_const = abs(hi - lo) <= 1e-12

    if method == "directional_idw":
        grid = evaluate_directional_idw_grid(geometry, points, density=density)
        x_ax, y_ax, z_grid = grid.x_axis, grid.y_axis, grid.z
    elif method == "rbf_tps":
        xy, z_pts, _ = _extract_ordered_valid_points(geometry, points)
        x_ax = np.linspace(geometry.center_x_mm - r, geometry.center_x_mm + r, 401, dtype=np.float64)
        y_ax = np.linspace(geometry.center_y_mm - r, geometry.center_y_mm + r, 401, dtype=np.float64)
        xx, yy = np.meshgrid(x_ax, y_ax)
        interp = RBFInterpolator(xy, z_pts, kernel="thin_plate_spline", degree=1, smoothing=0.0)
        z_grid = interp(np.column_stack((xx.ravel(), yy.ravel()))).reshape(xx.shape)
    else:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_METHOD", message=f"经典 9 色风格渲染暂支持 directional_idw / rbf_tps，收到 {method}")])

    # 画布布局：单图或带底部大号三行对齐统计摘要的 PPT 友好合成图（彻底杜绝截字与缩放看不清）
    if show_summary:
        fig = plt.figure(figsize=(6.6, 6.7), dpi=dpi, facecolor="white")
        ax_map = fig.add_axes([0.03, 0.23, 0.71, 0.71], facecolor="white")
        ax_cb = fig.add_axes([0.765, 0.26, 0.052, 0.65], facecolor="white")
        ax_txt = fig.add_axes([0.03, 0.03, 0.94, 0.19], facecolor="white")
        ax_txt.axis("off")
    else:
        fig = plt.figure(figsize=(6.4, 5.3), dpi=dpi, facecolor="white")
        ax_map = fig.add_axes([0.03, 0.05, 0.72, 0.88], facecolor="white")
        ax_cb = fig.add_axes([0.78, 0.09, 0.052, 0.80], facecolor="white")
        ax_txt = None

    ax_map.set_aspect("equal", adjustable="box")
    ax_map.axis("off")

    has_crop = 0.0 < geometry.edge_exclusion_mm < r
    active_r = r - geometry.edge_exclusion_mm if has_crop else r
    if has_crop:
        ax_map.add_patch(
            Circle((geometry.center_x_mm, geometry.center_y_mm), r, facecolor="#E5E9F0", edgecolor="none", zorder=1)
        )
    circle_clip = Circle((geometry.center_x_mm, geometry.center_y_mm), active_r, transform=ax_map.transData)

    if view_mode == "Color Contour":
        color_idx = _map_values_to_classic9_indices(z_grid, lo, hi, majority_smooth=True)
        rgb_img = CLASSIC_9_RGB[color_idx]
        im = ax_map.imshow(
            rgb_img,
            origin="lower",
            extent=[float(x_ax[0]), float(x_ax[-1]), float(y_ax[0]), float(y_ax[-1])],
            interpolation="nearest",
            zorder=2,
        )
        im.set_clip_path(circle_clip)
    elif view_mode == "Color Gradient":
        if is_const:
            rgb_const = np.broadcast_to(CLASSIC_9_RGB[4], (len(y_ax), len(x_ax), 3))
            im = ax_map.imshow(
                rgb_const,
                origin="lower",
                extent=[float(x_ax[0]), float(x_ax[-1]), float(y_ax[0]), float(y_ax[-1])],
                interpolation="bilinear",
                zorder=2,
            )
        else:
            im = ax_map.imshow(
                np.clip(z_grid, lo, hi),
                origin="lower",
                extent=[float(x_ax[0]), float(x_ax[-1]), float(y_ax[0]), float(y_ax[-1])],
                cmap=CMAP_CLASSIC_GRADIENT,
                vmin=lo,
                vmax=hi,
                interpolation="bilinear",
                zorder=2,
            )
        im.set_clip_path(circle_clip)
    elif view_mode == "Sites Value":
        ax_map.add_patch(Circle((geometry.center_x_mm, geometry.center_y_mm), r, facecolor="white", edgecolor="none", zorder=1))
    else:
        raise ValidationError([DiagnosticIssue(code="INVALID_VIEW_MODE", message=f"未知视图模式 '{view_mode}'")])

    # 晶圆外圆线
    ax_map.add_patch(
        Circle((geometry.center_x_mm, geometry.center_y_mm), r, facecolor="none", edgecolor="#1A1A1A", linewidth=1.3, zorder=5)
    )
    # 边缘排除带（距边 EE 参考虚线圈）
    if geometry.edge_exclusion_mm > 0.0 and geometry.edge_exclusion_mm < r:
        ee_r = r - geometry.edge_exclusion_mm
        ax_map.add_patch(
            Circle(
                (geometry.center_x_mm, geometry.center_y_mm),
                ee_r,
                facecolor="none",
                edgecolor="#334155",
                linewidth=0.85,
                linestyle="--",
                alpha=0.8,
                zorder=5,
            )
        )

    # 测点叠加与数值标签（Sites Value 模式按色锚着点色，常规模式黑点白描边）
    fmt = f"{{:.{decimals}f}}"
    valid_pts = [p for p in points if p.status == PointStatus.VALID and p.value is not None and math.isfinite(p.value)]
    min_edge_dist: float | None = None
    for p in valid_pts:
        cx, cy = geometry.to_canonical_xy(p.x_mm, p.y_mm)
        edge_d = r - math.hypot(cx - geometry.center_x_mm, cy - geometry.center_y_mm)
        min_edge_dist = edge_d if min_edge_dist is None else min(min_edge_dist, edge_d)
        pv = float(p.value)
        if view_mode == "Sites Value":
            if is_const:
                dot_color = CLASSIC_9_HEX[4]
            else:
                norm_v = round(min(max((pv - lo) / (hi - lo), 0.0), 1.0), 2)
                c_idx = int(np.argmin(np.abs(norm_v - np.arange(9) / 8.0)))
                dot_color = CLASSIC_9_HEX[c_idx]
            ax_map.scatter([cx], [cy], s=36, facecolors=dot_color, edgecolors="#222222", linewidths=0.7, zorder=6)
        else:
            ax_map.scatter([cx], [cy], s=16, facecolors="#111111", edgecolors="#FFFFFF", linewidths=0.5, zorder=6)

        if show_site_values:
            val_str = fmt.format(pv)
            fsize = 8.2 if len(valid_pts) <= 25 else 7.0
            rel_x = cx - geometry.center_x_mm
            rel_y = cy - geometry.center_y_mm
            rad_ratio = math.hypot(rel_x, rel_y) / max(1e-6, r)
            # 估算字符宽与高（以晶圆半径 r 为单位），确保标签四角严格落在圆周内不溢出
            half_w = r * (0.0175 if len(valid_pts) <= 25 else 0.0145) * max(3, len(val_str))
            half_h = r * (0.030 if len(valid_pts) <= 25 else 0.026)
            r_safe = r * 0.965

            place_below = rel_y > r * 0.35 and rad_ratio > 0.52
            ly_rel = rel_y - r * 0.056 if place_below else rel_y + r * 0.052
            lx_rel = rel_x

            max_dy = math.sqrt(max(0.0, r_safe * r_safe - half_w * half_w)) - half_h
            if max_dy > 0.0:
                ly_rel = max(-max_dy, min(max_dy, ly_rel))
            else:
                ly_rel = 0.0

            abs_dy = max(abs(ly_rel - half_h), abs(ly_rel + half_h))
            chord_x = math.sqrt(max(0.0, r_safe * r_safe - abs_dy * abs_dy))
            max_lx = chord_x - half_w
            if max_lx > 0.0:
                lx_rel = max(-max_lx, min(max_lx, lx_rel))
            else:
                lx_rel = 0.0

            ax_map.text(
                geometry.center_x_mm + lx_rel,
                geometry.center_y_mm + ly_rel,
                val_str,
                fontsize=fsize,
                ha="center",
                va="center",
                color="#0F172A",
                path_effects=[path_effects.withStroke(linewidth=2.0, foreground=(1.0, 1.0, 1.0, 0.80))],
                zorder=7,
            )

    pad_lim = r * 1.04
    ax_map.set_xlim(geometry.center_x_mm - pad_lim, geometry.center_x_mm + pad_lim)
    ax_map.set_ylim(geometry.center_y_mm - pad_lim, geometry.center_y_mm + pad_lim)
    if title:
        fig.text(0.40, 0.96, title, ha="center", va="center", fontsize=10.0, fontweight="bold", color="#111111")

    # 右侧 9 色色条（完整留白防截字，恒定场显式标注）
    ax_cb.set_xlim(0, 1)
    ax_cb.set_ylim(0, 9)
    ax_cb.axis("off")
    if view_mode == "Color Gradient" and not is_const:
        grad = np.linspace(0.0, 1.0, 256)[:, None]
        ax_cb.imshow(grad, aspect="auto", origin="lower", cmap=CMAP_CLASSIC_GRADIENT, extent=[0, 1, 0, 9])
        ax_cb.add_patch(Rectangle((0.0, 0.0), 1.0, 9.0, facecolor="none", edgecolor="#333333", linewidth=0.7))
    else:
        for idx, col in enumerate(CLASSIC_9_HEX):
            ax_cb.add_patch(Rectangle((0.0, idx), 1.0, 1.0, facecolor=col, edgecolor="none"))
        for k in range(10):
            ax_cb.plot([0.0, 1.18], [k, k], color="#475569", linewidth=0.75, clip_on=False)

    if is_const:
        ax_cb.text(1.30, 4.5, f"{fmt.format(lo)}", va="center", ha="left", fontsize=12.0, color="#0F172A")
    else:
        for k in range(9):
            val = lo + (hi - lo) * k / 8.0
            y_pos = 0.5 + k if view_mode != "Color Gradient" else k * 9.0 / 8.0
            ax_cb.text(1.30, y_pos, fmt.format(val), va="center", ha="left", fontsize=12.0, color="#0F172A")

    # 底部大号三行居中对齐统计（与 PPT 缩放清晰标准严格一致）
    if ax_txt is not None:
        u_suf = f" {unit}" if unit else ""
        mean_str = f"{fmt.format(stats.mean)}{u_suf}" if stats.mean is not None else "N/A"
        if stats.sigma3 is not None and stats.sigma3_pct is not None:
            s3_str = f"{fmt.format(stats.sigma3)}{u_suf} [{stats.sigma3_pct:.1f}%]"
        elif stats.sigma3 is not None:
            s3_str = f"{fmt.format(stats.sigma3)}{u_suf} [N/A]"
        else:
            s3_str = "N/A"
        if stats.range_val is not None and stats.range_pct is not None:
            rg_str = f"{fmt.format(stats.range_val)}{u_suf} [{stats.range_pct:.1f}%]"
        elif stats.range_val is not None:
            rg_str = f"{fmt.format(stats.range_val)}{u_suf} [N/A]"
        else:
            rg_str = "N/A"

        lbl_x, colon_x, val_x = 0.14, 0.305, 0.332
        for y_row, lbl, val in ((0.80, "Mean", mean_str), (0.47, "3-sigma", s3_str), (0.14, "Range", rg_str)):
            ax_txt.text(lbl_x, y_row, lbl, fontsize=17.5, family="sans-serif", color="#0F172A", va="center")
            ax_txt.text(colon_x, y_row, ":", fontsize=17.5, family="sans-serif", color="#0F172A", va="center")
            ax_txt.text(val_x, y_row, val, fontsize=17.5, family="sans-serif", color="#0F172A", va="center")

    fig.savefig(out_path, dpi=dpi, facecolor="white")
    plt.close(fig)

    return ClassicRenderResult(
        output_path=out_path,
        method=method,
        view_mode=view_mode,
        density=density,
        vmin_used=lo,
        vmax_used=hi,
        is_constant_field=is_const,
        point_stats=stats,
    )


def render_batch_contact_sheet(
    geometry: WaferGeometry,
    experiments: Sequence[tuple[str, Sequence[MeasurementPoint]]],
    output_path: str | Path,
    *,
    method: str = "directional_idw",
    density: str = "Normal",
    view_mode: str = "Color Contour",
    vmin: float | None = None,
    vmax: float | None = None,
    unit: str = "",
    decimals: int = 2,
    cols: int | None = None,
    dpi: int = 150,
) -> Path:
    """将多组（如 25 组）晶圆图拼版导出为一张高分辨率 DOE 总对比图 PNG。"""
    n_exp = len(experiments)
    if n_exp == 0:
        raise ValidationError([DiagnosticIssue(code="EMPTY_BATCH", message="批量导出列表为空")])

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_cols = cols if (cols is not None and cols > 0) else min(5, max(1, math.ceil(math.sqrt(n_exp))))
    n_rows = math.ceil(n_exp / n_cols)

    # 预计算全局色阶（若未手动指定）
    all_stats = [compute_point_stats(pts) for _, pts in experiments]
    g_min = min((st.vmin for st in all_stats if st.vmin is not None), default=0.0)
    g_max = max((st.vmax for st in all_stats if st.vmax is not None), default=1.0)
    use_lo = g_min if vmin is None else float(vmin)
    use_hi = g_max if vmax is None else float(vmax)
    is_const = abs(use_hi - use_lo) <= 1e-12

    fig_w = n_cols * 2.85 + 1.35
    fig_h = n_rows * 3.35 + 0.70
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=dpi, facecolor="white")
    r = geometry.radius_mm
    fmt = f"{{:.{decimals}f}}"
    u_suf = f" {unit}" if unit else ""

    for idx, ((name, pts), st) in enumerate(zip(experiments, all_stats)):
        row = idx // n_cols
        col = idx % n_cols
        ax = fig.add_axes(
            [
                (col * 2.85 + 0.18) / fig_w,
                ((n_rows - 1 - row) * 3.35 + 0.90) / fig_h,
                2.45 / fig_w,
                2.20 / fig_h,
            ],
            facecolor="white",
        )
        ax.set_aspect("equal", adjustable="box")
        ax.axis("off")

        grid = evaluate_directional_idw_grid(geometry, pts, density=density)
        has_crop = 0.0 < geometry.edge_exclusion_mm < r
        active_r = r - geometry.edge_exclusion_mm if has_crop else r
        if has_crop:
            ax.add_patch(
                Circle((geometry.center_x_mm, geometry.center_y_mm), r, facecolor="#E5E9F0", edgecolor="none", zorder=1)
            )
        circle_clip = Circle((geometry.center_x_mm, geometry.center_y_mm), active_r, transform=ax.transData)
        if view_mode == "Color Contour":
            c_idx = _map_values_to_classic9_indices(grid.z, use_lo, use_hi, majority_smooth=True)
            im = ax.imshow(
                CLASSIC_9_RGB[c_idx],
                origin="lower",
                extent=[float(grid.x_axis[0]), float(grid.x_axis[-1]), float(grid.y_axis[0]), float(grid.y_axis[-1])],
                interpolation="nearest",
                zorder=2,
            )
            im.set_clip_path(circle_clip)
        else:
            im = ax.imshow(
                np.clip(grid.z, use_lo, use_hi),
                origin="lower",
                extent=[float(grid.x_axis[0]), float(grid.x_axis[-1]), float(grid.y_axis[0]), float(grid.y_axis[-1])],
                cmap=CMAP_CLASSIC_GRADIENT,
                vmin=use_lo,
                vmax=use_hi if not is_const else use_lo + 1.0,
                interpolation="bilinear",
                zorder=2,
            )
            im.set_clip_path(circle_clip)

        ax.add_patch(Circle((geometry.center_x_mm, geometry.center_y_mm), r, facecolor="none", edgecolor="#1E293B", linewidth=1.0, zorder=5))
        ax.set_xlim(geometry.center_x_mm - r * 1.04, geometry.center_x_mm + r * 1.04)
        ax.set_ylim(geometry.center_y_mm - r * 1.04, geometry.center_y_mm + r * 1.04)
        ax.set_title(name, fontsize=10.5, fontweight="bold", pad=4)

        m_str = f"{fmt.format(st.mean)}{u_suf}" if st.mean is not None else "N/A"
        s3_str = (
            f"{fmt.format(st.sigma3)}{u_suf} [{st.sigma3_pct:.1f}%]"
            if st.sigma3 is not None and st.sigma3_pct is not None
            else "N/A"
        )
        rg_str = (
            f"{fmt.format(st.range_val)}{u_suf} [{st.range_pct:.1f}%]"
            if st.range_val is not None and st.range_pct is not None
            else "N/A"
        )
        for y_off, lbl, val in ((-0.06, "Mean", m_str), (-0.175, "3-sigma", s3_str), (-0.29, "Range", rg_str)):
            ax.text(0.06, y_off, lbl, transform=ax.transAxes, ha="left", va="top", fontsize=9.8, family="sans-serif", color="#0F172A")
            ax.text(0.35, y_off, ":", transform=ax.transAxes, ha="left", va="top", fontsize=9.8, family="sans-serif", color="#0F172A")
            ax.text(0.39, y_off, val, transform=ax.transAxes, ha="left", va="top", fontsize=9.8, family="sans-serif", color="#0F172A")

    # 公共右侧 9 色色条
    ax_cb = fig.add_axes([(n_cols * 2.85 + 0.18) / fig_w, 0.12, 0.30 / fig_w, 0.76], facecolor="white")
    ax_cb.set_xlim(0, 1)
    ax_cb.set_ylim(0, 9)
    ax_cb.axis("off")
    for k, hex_c in enumerate(CLASSIC_9_HEX):
        ax_cb.add_patch(Rectangle((0, k), 1, 1, facecolor=hex_c, edgecolor="none"))
    for k in range(10):
        ax_cb.plot([0.0, 1.18], [k, k], color="#475569", linewidth=0.65, clip_on=False)
    if is_const:
        ax_cb.text(1.30, 4.5, f"{fmt.format(use_lo)}", va="center", ha="left", fontsize=10.5, color="#0F172A")
    else:
        for k in range(9):
            val = use_lo + (use_hi - use_lo) * k / 8.0
            ax_cb.text(1.30, 0.5 + k, fmt.format(val), va="center", ha="left", fontsize=10.5, color="#0F172A")

    method_disp = "Directional-IDW" if method == "directional_idw" else method
    fig.text(
        0.5,
        1.0 - 0.26 / fig_h,
        f"WaferScope Batch Comparison ({n_exp} wafers · {method_disp}/{density} · Scale {fmt.format(use_lo)}–{fmt.format(use_hi)}{u_suf})",
        ha="center",
        va="center",
        fontsize=10.5,
        fontweight="bold",
        color="#0F172A",
    )
    fig.savefig(out_path, dpi=dpi, facecolor="white")
    plt.close(fig)
    return out_path
