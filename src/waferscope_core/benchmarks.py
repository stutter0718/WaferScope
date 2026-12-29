"""Phase 01 科学计算评估基准、留出验证与小规模耗时/内存剖析。"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import statistics
import time
import tracemalloc
from typing import Callable

import numpy as np

from .interpolation import WaferInterpolator
from .models import DomainCode, MeasurementPoint, SupportCode, WaferGeometry
from .rendering import render_wafer_2d

ANALYTIC_FIELDS: dict[str, Callable[[np.ndarray, np.ndarray, float], np.ndarray]] = {
    "const_zero": lambda x, y, r: np.zeros_like(x, dtype=np.float64),
    "const_100": lambda x, y, r: np.full_like(x, 100.0, dtype=np.float64),
    "const_neg50": lambda x, y, r: np.full_like(x, -50.0, dtype=np.float64),
    "affine": lambda x, y, r: 100.0 + 0.04 * x - 0.02 * y,
    "center_high": lambda x, y, r: 100.0 + 2.0 * np.exp(-8.0 * (x * x + y * y) / (r * r)),
    "center_low": lambda x, y, r: 100.0 - 2.0 * np.exp(-8.0 * (x * x + y * y) / (r * r)),
    "edge_high": lambda x, y, r: 100.0 + 2.0 * np.power((x * x + y * y) / (r * r), 3),
    "edge_low": lambda x, y, r: 100.0 - 2.0 * np.power((x * x + y * y) / (r * r), 3),
    "local_peak": lambda x, y, r: 100.0 + 2.0 * np.exp(-(((x - 0.4 * r) ** 2 + (y + 0.1 * r) ** 2) / (2.0 * (0.12 * r) ** 2))),
}


def make_49pt_coords(radius_mm: float = 100.0, outer_ratio: float = 0.8) -> list[tuple[float, float]]:
    """生成规则 49 点验证布局（最外圈半径 = radius_mm * outer_ratio）。"""
    step = (radius_mm * outer_ratio) / 4.0
    coords: list[tuple[float, float]] = []
    for by in range(-4, 5):
        for ax in range(-4, 5):
            if ax * ax + by * by <= 16:
                coords.append((ax * step, by * step))
    assert len(coords) == 49
    return coords


def make_121pt_coords(radius_mm: float = 100.0, outer_ratio: float = 0.85) -> list[tuple[float, float]]:
    """生成约 121 点（实际 113–121 点）的密集规则布局用于性能测试，精确取 121 点。"""
    step = (radius_mm * outer_ratio) / 6.0
    candidates: list[tuple[float, float, float]] = []
    for by in range(-6, 7):
        for ax in range(-6, 7):
            x, y = ax * step, by * step
            r2 = x * x + y * y
            if r2 <= (radius_mm * outer_ratio) ** 2 + 1e-9:
                candidates.append((r2, y, x))
    candidates.sort()
    # 取半径由内到外前 121 个点（若不足则放宽半径）
    if len(candidates) < 121:
        step = (radius_mm * 0.92) / 6.2
        candidates = []
        for by in range(-7, 8):
            for ax in range(-7, 8):
                x, y = ax * step, by * step
                r2 = x * x + y * y
                if r2 <= (radius_mm * 0.92) ** 2 + 1e-9:
                    candidates.append((r2, y, x))
        candidates.sort()
    chosen = [(x, y) for _, y, x in candidates[:121]]
    assert len(chosen) == 121
    return chosen


def make_points_from_field(
    coords: list[tuple[float, float]],
    field_name: str,
    radius_mm: float = 100.0,
    noise_seed: int | None = None,
    noise_sigma: float = 0.3,
) -> list[MeasurementPoint]:
    fn = ANALYTIC_FIELDS[field_name]
    xs = np.asarray([c[0] for c in coords], dtype=np.float64)
    ys = np.asarray([c[1] for c in coords], dtype=np.float64)
    vals = fn(xs, ys, radius_mm)
    if noise_seed is not None:
        rng = np.random.Generator(np.random.PCG64(noise_seed))
        vals = vals + rng.normal(0.0, noise_sigma, size=len(coords))
    return [
        MeasurementPoint(
            point_id=f"P{i + 1:03d}",
            order=i + 1,
            x_mm=float(xs[i]),
            y_mm=float(ys[i]),
            value=float(vals[i]),
            unit="nm",
        )
        for i in range(len(coords))
    ]


def zone_metrics(
    x_grid: np.ndarray,
    y_grid: np.ndarray,
    z_pred: np.ndarray,
    z_true: np.ndarray,
    valid_mask: np.ndarray,
    radius_mm: float,
) -> dict[str, dict[str, float | int | str]]:
    """按归一化半径 0-0.5 / 0.5-0.8 / 0.8-1.0 分区诊断误差（非工艺 Center-Edge）。"""
    r_norm = np.hypot(x_grid, y_grid) / radius_mm
    zones = [("0.0-0.5", 0.0, 0.5), ("0.5-0.8", 0.5, 0.8), ("0.8-1.0", 0.8, 1.0 + 1e-12)]
    out: dict[str, dict[str, float | int | str]] = {}
    for label, lo, hi in zones:
        if lo == 0.0:
            zmask = valid_mask & (r_norm >= lo) & (r_norm <= hi)
        else:
            zmask = valid_mask & (r_norm > lo) & (r_norm <= hi)
        cnt = int(np.sum(zmask))
        if cnt == 0:
            out[label] = {"count": 0, "status": "no_sample"}
        else:
            err = z_pred[zmask] - z_true[zmask]
            out[label] = {
                "count": cnt,
                "mae": float(np.mean(np.abs(err))),
                "rmse": float(np.sqrt(np.mean(err * err))),
                "max_abs": float(np.max(np.abs(err))),
            }
    return out


def run_analytic_benchmark(
    methods: tuple[str, ...] = ("linear", "nearest", "cubic", "rbf_tps"),
    grid_size: int = 401,
    diameter_mm: float = 200.0,
) -> list[dict[str, object]]:
    """在 49 点与 9 类解析场上对比各候选插值方法（凸包内误差、过冲、覆盖率与分区误差）。"""
    geom = WaferGeometry(diameter_mm=diameter_mm, edge_exclusion_mm=0.0)
    radius_mm = geom.radius_mm
    coords = make_49pt_coords(radius_mm=radius_mm, outer_ratio=0.8)
    rows: list[dict[str, object]] = []

    for field_name, fn in ANALYTIC_FIELDS.items():
        pts = make_points_from_field(coords, field_name, radius_mm=radius_mm)
        obs_vals = np.asarray([p.value for p in pts], dtype=np.float64)
        obs_min, obs_max = float(np.min(obs_vals)), float(np.max(obs_vals))

        for method in methods:
            interp = WaferInterpolator(geom, pts, method=method, extrapolate=False)
            grid = interp.evaluate_grid(grid_size=grid_size)
            xx, yy = np.meshgrid(grid.x_axis, grid.y_axis)
            z_true = fn(xx, yy, radius_mm)

            usable_mask = grid.domain_mask == DomainCode.USABLE_WAFER
            in_mask = grid.support_mask == SupportCode.INSIDE_HULL
            finite_in = in_mask & np.isfinite(grid.z)

            err = grid.z[finite_in] - z_true[finite_in]
            mae = float(np.mean(np.abs(err)))
            rmse = float(np.sqrt(np.mean(err * err)))
            max_abs = float(np.max(np.abs(err)))
            overshoot_hi = max(0.0, float(np.max(grid.z[finite_in])) - obs_max)
            overshoot_lo = max(0.0, obs_min - float(np.min(grid.z[finite_in])))
            overshoot = max(overshoot_hi, overshoot_lo)

            # 峰位偏移（针对 local_peak / center_high）
            peak_shift_mm = ""
            if field_name in ("local_peak", "center_high"):
                idx_true = np.argmax(np.where(finite_in, z_true, -np.inf))
                idx_pred = np.argmax(np.where(finite_in, grid.z, -np.inf))
                tx, ty = xx.ravel()[idx_true], yy.ravel()[idx_true]
                px, py = xx.ravel()[idx_pred], yy.ravel()[idx_pred]
                peak_shift_mm = f"{math.hypot(px - tx, py - ty):.4f}"

            coverage = int(np.sum(finite_in)) / int(np.sum(usable_mask))
            zones = zone_metrics(xx, yy, grid.z, z_true, finite_in, radius_mm)
            rows.append(
                {
                    "field": field_name,
                    "method": method,
                    "n_points": len(pts),
                    "grid_size": grid_size,
                    "usable_nodes": int(np.sum(usable_mask)),
                    "in_hull_nodes": int(np.sum(finite_in)),
                    "coverage_ratio": round(coverage, 6),
                    "mae": mae,
                    "rmse": rmse,
                    "max_abs": max_abs,
                    "overshoot": overshoot,
                    "peak_shift_mm": peak_shift_mm,
                    "zone_0_05_rmse": zones["0.0-0.5"].get("rmse", "no_sample"),
                    "zone_05_08_rmse": zones["0.5-0.8"].get("rmse", "no_sample"),
                    "zone_08_10_rmse": zones["0.8-1.0"].get("rmse", "no_sample"),
                }
            )
    return rows


def run_holdout_and_noise_benchmark(
    methods: tuple[str, ...] = ("linear", "nearest", "cubic", "rbf_tps"),
    seeds: range = range(42017, 42047),
) -> list[dict[str, object]]:
    """执行 V04：30 组噪声种子 (42017–42046) + 逐点留一、整圈留出、缺中心验证。"""
    geom = WaferGeometry(diameter_mm=200.0)
    radius_mm = geom.radius_mm
    coords = make_49pt_coords(radius_mm=radius_mm, outer_ratio=0.8)
    fn_truth = ANALYTIC_FIELDS["local_peak"]
    rows: list[dict[str, object]] = []

    # 1. 30-seed noise evaluation on const_100 (against noiseless truth 100.0)
    for method in methods:
        seed_rmses: list[float] = []
        seed_max_abs: list[float] = []
        for seed in seeds:
            pts = make_points_from_field(coords, "const_100", radius_mm=radius_mm, noise_seed=seed, noise_sigma=0.3)
            interp = WaferInterpolator(geom, pts, method=method, extrapolate=False)
            grid = interp.evaluate_grid(grid_size=201)
            in_mask = (grid.support_mask == SupportCode.INSIDE_HULL) & np.isfinite(grid.z)
            err = grid.z[in_mask] - 100.0
            seed_rmses.append(float(np.sqrt(np.mean(err * err))))
            seed_max_abs.append(float(np.max(np.abs(err))))
        rows.append(
            {
                "experiment": "noise_30seeds_const100",
                "method": method,
                "region": "in_hull",
                "n_eval": len(seed_rmses),
                "rmse_vs_truth": statistics.mean(seed_rmses),
                "max_abs_vs_truth": max(seed_max_abs),
                "rmse_vs_obs": "",
                "note": f"seeds 42017..42046 median_rmse={statistics.median(seed_rmses):.5f}",
            }
        )

    # 2. Holdout experiments on noisy local_peak (seed=42017)
    base_pts = make_points_from_field(coords, "local_peak", radius_mm=radius_mm, noise_seed=42017, noise_sigma=0.3)
    radii = [math.hypot(p.x_mm, p.y_mm) for p in base_pts]
    max_r = max(radii)

    # 2a. LOOCV (逐点留一)
    for method in methods:
        in_err_truth: list[float] = []
        in_err_obs: list[float] = []
        out_count = 0
        for idx, held in enumerate(base_pts):
            train = [p for j, p in enumerate(base_pts) if j != idx]
            interp = WaferInterpolator(geom, train, method=method, extrapolate=False)
            qr = interp.query_points([(held.x_mm, held.y_mm)])[0]
            z_true = float(fn_truth(np.array([held.x_mm]), np.array([held.y_mm]), radius_mm)[0])
            if qr.support_code == SupportCode.INSIDE_HULL and qr.value is not None:
                in_err_truth.append(qr.value - z_true)
                in_err_obs.append(qr.value - float(held.value))
            else:
                out_count += 1
        rows.append(
            {
                "experiment": "loocv_local_peak_s42017",
                "method": method,
                "region": "train_in_hull",
                "n_eval": len(in_err_truth),
                "rmse_vs_truth": math.sqrt(sum(e * e for e in in_err_truth) / len(in_err_truth)),
                "max_abs_vs_truth": max(abs(e) for e in in_err_truth),
                "rmse_vs_obs": math.sqrt(sum(e * e for e in in_err_obs) / len(in_err_obs)),
                "note": f"hull_vertex_outside_train_hull={out_count} (excluded from in_hull error)",
            }
        )

    # 2b. Outer-ring holdout (整圈留出: r >= 0.9 * max_r) + explicit bounded extrapolation comparison
    outer_idx = {i for i, r in enumerate(radii) if r >= 0.85 * max_r}
    train_ring = [p for i, p in enumerate(base_pts) if i not in outer_idx]
    held_ring = [p for i, p in enumerate(base_pts) if i in outer_idx]
    for method in methods:
        for extrap_flag, extrap_mode in [(False, None), (True, "nearest"), (True, "idw_positive")]:
            if extrap_flag and method != "linear":
                continue
            interp = WaferInterpolator(
                geom,
                train_ring,
                method=method,
                extrapolate=extrap_flag,
                extrapolation_method=extrap_mode or "nearest",
            )
            qrs = interp.query_points([(p.x_mm, p.y_mm) for p in held_ring])
            ext_errs_t, ext_errs_o = [], []
            no_cov = 0
            for p, qr in zip(held_ring, qrs):
                z_true = float(fn_truth(np.array([p.x_mm]), np.array([p.y_mm]), radius_mm)[0])
                if qr.value is None:
                    no_cov += 1
                else:
                    ext_errs_t.append(qr.value - z_true)
                    ext_errs_o.append(qr.value - float(p.value))
            label = method if not extrap_flag else f"{method}+extrap_{extrap_mode}"
            rows.append(
                {
                    "experiment": "outer_ring_holdout",
                    "method": label,
                    "region": "train_out_hull",
                    "n_eval": len(ext_errs_t),
                    "rmse_vs_truth": math.sqrt(sum(e * e for e in ext_errs_t) / len(ext_errs_t)) if ext_errs_t else "",
                    "max_abs_vs_truth": max(abs(e) for e in ext_errs_t) if ext_errs_t else "",
                    "rmse_vs_obs": math.sqrt(sum(e * e for e in ext_errs_o) / len(ext_errs_o)) if ext_errs_o else "",
                    "note": f"no_coverage={no_cov}/{len(held_ring)} (留空不计为零误差)",
                }
            )

    # 2c. Center holdout (缺中心 r == 0)
    center_idx = [i for i, r in enumerate(radii) if r <= 1e-9]
    train_no_c = [p for i, p in enumerate(base_pts) if i not in center_idx]
    held_c = base_pts[center_idx[0]]
    z_true_c = float(fn_truth(np.array([held_c.x_mm]), np.array([held_c.y_mm]), radius_mm)[0])
    for method in methods:
        interp = WaferInterpolator(geom, train_no_c, method=method, extrapolate=False)
        qr = interp.query_points([(held_c.x_mm, held_c.y_mm)])[0]
        assert qr.value is not None
        rows.append(
            {
                "experiment": "center_holdout",
                "method": method,
                "region": "train_in_hull",
                "n_eval": 1,
                "rmse_vs_truth": abs(qr.value - z_true_c),
                "max_abs_vs_truth": abs(qr.value - z_true_c),
                "rmse_vs_obs": abs(qr.value - float(held_c.value)),
                "note": f"pred={qr.value:.4f} true={z_true_c:.4f} obs={held_c.value:.4f}",
            }
        )

    return rows


def run_performance_profile(repeats: int = 5) -> list[dict[str, object]]:
    """按路线图前置小规模耗时与峰值内存剖析（每配置至少重复 5 次）。"""
    geom = WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=3.0)
    configs = [
        (49, make_49pt_coords(100.0, 0.8), 201),
        (49, make_49pt_coords(100.0, 0.8), 401),
        (121, make_121pt_coords(100.0, 0.85), 401),
        (121, make_121pt_coords(100.0, 0.85), 801),
    ]
    rows: list[dict[str, object]] = []
    for n_pts, coords, gsize in configs:
        pts = make_points_from_field(coords, "local_peak", radius_mm=100.0)
        for method in ("linear", "nearest", "cubic", "rbf_tps"):
            times_ms: list[float] = []
            peak_kib_max = 0.0
            for _ in range(repeats):
                tracemalloc.start()
                t0 = time.perf_counter()
                interp = WaferInterpolator(geom, pts, method=method, extrapolate=False)
                _ = interp.evaluate_grid(grid_size=gsize)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                times_ms.append(elapsed_ms)
                peak_kib_max = max(peak_kib_max, peak / 1024.0)
            rows.append(
                {
                    "n_points": n_pts,
                    "grid_size": gsize,
                    "method": method,
                    "repeats": repeats,
                    "median_ms": round(statistics.median(times_ms), 3),
                    "min_ms": round(min(times_ms), 3),
                    "max_ms": round(max(times_ms), 3),
                    "peak_memory_mib": round(peak_kib_max / 1024.0, 3),
                }
            )
    return rows


def generate_phase01_artifacts(out_dir: str | Path) -> dict[str, object]:
    """一键生成 Phase 01 全部误差表、留出表、性能剖析表与参考图。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    analytic_rows = run_analytic_benchmark()
    holdout_rows = run_holdout_and_noise_benchmark()
    perf_rows = run_performance_profile(repeats=5)

    def write_csv(path: Path, data: list[dict[str, object]]) -> None:
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(data[0].keys()), lineterminator="\n")
            writer.writeheader()
            writer.writerows(data)

    write_csv(out / "analytic_metrics.csv", analytic_rows)
    write_csv(out / "holdout_metrics.csv", holdout_rows)
    write_csv(out / "perf_profile.csv", perf_rows)

    # 生成 4 张典型 Phase 01 参考验证图（含 V07 恒定场、边缘排除、无覆盖、显式外推、手动色限截断）
    geom_ee = WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=3.0, notch_deg=270.0)
    coords49 = make_49pt_coords(100.0, 0.8)

    pts_local = make_points_from_field(coords49, "local_peak", radius_mm=100.0)
    pts_const = make_points_from_field(coords49, "const_100", radius_mm=100.0)

    r1 = render_wafer_2d(
        WaferInterpolator(geom_ee, pts_local, method="linear", extrapolate=False).evaluate_grid(401),
        pts_local,
        out / "ref_local_linear_nocov.png",
        title="Local Peak · Linear (Default No-Extrapolation + 3mm EE)",
    )
    r2 = render_wafer_2d(
        WaferInterpolator(
            geom_ee, pts_local, method="linear", extrapolate=True, max_extrapolation_mm=15.0, extrapolation_method="idw_positive"
        ).evaluate_grid(401),
        pts_local,
        out / "ref_local_linear_extrap15.png",
        title="Local Peak · Linear + Bounded IDW Extrapolation (<=15mm)",
        vmin=99.8,
        vmax=101.2,
    )
    r3 = render_wafer_2d(
        WaferInterpolator(geom_ee, pts_const, method="linear", extrapolate=False).evaluate_grid(401),
        pts_const,
        out / "ref_const100_safe.png",
        title="Constant 100 nm · Safe Zero-Span Colorbar (边界缺陷 Prevention)",
    )
    r4 = render_wafer_2d(
        WaferInterpolator(geom_ee, pts_local, method="cubic", extrapolate=False).evaluate_grid(401),
        pts_local,
        out / "ref_local_cubic_nocov.png",
        title="Local Peak · Cubic (Clough-Tocher) Comparison",
    )

    summary = {
        "analytic_rows": len(analytic_rows),
        "holdout_rows": len(holdout_rows),
        "perf_rows": len(perf_rows),
        "renders": [
            {
                "file": r.output_path.name,
                "size_px": [r.width_px, r.height_px],
                "vmin_used": r.vmin_used,
                "vmax_used": r.vmax_used,
                "is_constant_field": r.is_constant_field,
                "clipped_low": r.clipped_low_count,
                "clipped_high": r.clipped_high_count,
                "finite_nodes": r.finite_node_count,
                "no_coverage_nodes": r.no_coverage_node_count,
                "extrapolated_nodes": r.extrapolated_node_count,
            }
            for r in (r1, r2, r3, r4)
        ],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    info = generate_phase01_artifacts(root / "results" / "phase01")
    print(json.dumps(info, indent=2, ensure_ascii=False))
