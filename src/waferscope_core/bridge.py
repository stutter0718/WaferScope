"""常驻 Python 科学计算子进程桥接服务（stdin/stdout 4 字节大端长度前缀 JSON 协议）。

设计原则：
- 零 HTTP 端口、零网络监听、纯本地离线。
- 日志全部输出到 stderr，stdout 严格只承载协议帧，确保二进制数组传输无污染。
- 浮点网格数组以小端 float64 + Base64 传输，伴随 uint8 domain_mask / support_mask，
  彻底避免 NaN 在 JSON 序列化中丢失。
"""

from __future__ import annotations

import base64
import csv
import json
import math
from pathlib import Path
import struct
import sys
import traceback
from typing import Any

import numpy as np

from .directional_idw import (
    CLASSIC_9_HEX,
    DIRECTIONAL_IDW_VERSION,
    evaluate_directional_idw_grid,
    query_directional_idw_grid,
    render_batch_contact_sheet,
    render_wafer_classic_style,
)
from .custom_templates import (
    delete_custom_template,
    list_custom_templates,
    save_custom_template,
)
from .geometry import estimate_nominal_edge_distance_mm
from .interpolation import ALGORITHM_VERSION, WaferInterpolator
from .io_excel import export_tabular_data, parse_tabular_file
from .project_io import (
    PROJECT_SCHEMA_VERSION,
    export_offline_html_report,
    load_project_file,
    save_project_file,
)
from .models import (
    DomainCode,
    GridResult,
    MeasurementPoint,
    PointStats,
    PointStatus,
    SupportCode,
    ValidationError,
    WaferGeometry,
)
from .process import (
    ProcessExtendedStats,
    compute_extended_process_stats,
    derive_removal_or_etch_rate,
    derive_wafer_difference,
)
from .rendering import render_wafer_2d
from .stats import compute_point_stats
from .templates import TEMPLATE_IDS, generate_template

PROTOCOL_VERSION = "1.0"


def _encode_array(arr: np.ndarray, dtype: str) -> str:
    contig = np.ascontiguousarray(arr, dtype=dtype)
    return base64.b64encode(contig.tobytes()).decode("ascii")


def _stats_to_dict(st: PointStats, ext: ProcessExtendedStats | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "n": st.n,
        "mean": st.mean,
        "vmin": st.vmin,
        "vmax": st.vmax,
        "range_val": st.range_val,
        "sd_sample": st.sd_sample,
        "sigma3": st.sigma3,
        "sigma3_pct": st.sigma3_pct,
        "range_pct": st.range_pct,
        "ddof": st.ddof,
        "formula_version": st.formula_version,
        "excluded_count": len(st.excluded_reasons),
        "diagnostics": [{"code": d.code, "point_id": d.point_id, "message": d.message} for d in st.diagnostics],
    }
    if ext is not None:
        out["nu_minmax_sum_pct"] = ext.nu_minmax_sum_pct
        out["center_mean"] = ext.center_mean
        out["edge_mean"] = ext.edge_mean
        out["center_minus_edge"] = ext.center_minus_edge
        out["center_n"] = ext.center_n
        out["edge_n"] = ext.edge_n
        out["formula_versions"] = ext.formula_versions
    return out


def _parse_geometry(raw: dict[str, Any]) -> WaferGeometry:
    return WaferGeometry(
        diameter_mm=float(raw.get("diameter_mm", 200.0)),
        center_x_mm=float(raw.get("center_x_mm", 0.0)),
        center_y_mm=float(raw.get("center_y_mm", 0.0)),
        edge_exclusion_mm=float(raw.get("edge_exclusion_mm", 0.0)),
        notch_deg=float(raw.get("notch_deg", 270.0)),
        x_direction=int(raw.get("x_direction", 1)),
        y_direction=int(raw.get("y_direction", 1)),
        rotation_deg=float(raw.get("rotation_deg", 0.0)),
    )


def _parse_points(raw_points: list[dict[str, Any]]) -> list[MeasurementPoint]:
    pts: list[MeasurementPoint] = []
    for idx, item in enumerate(raw_points):
        raw_val = item.get("value")
        status_str = item.get("status", "valid")
        if raw_val is None or raw_val == "":
            val = None
            status = PointStatus.MISSING if status_str == "valid" else PointStatus(status_str)
        else:
            try:
                val = float(raw_val)
                if not math.isfinite(val):
                    status = PointStatus.INVALID
                else:
                    status = PointStatus(status_str)
            except (TypeError, ValueError):
                val = None
                status = PointStatus.INVALID
        pts.append(
            MeasurementPoint(
                point_id=str(item.get("point_id", f"P{idx + 1}")),
                order=int(item.get("order", idx + 1)),
                x_mm=float(item["x_mm"]),
                y_mm=float(item["y_mm"]),
                value=val,
                unit=str(item.get("unit", "nm")),
                status=status,
                reason=str(item.get("reason", "")),
            )
        )
    return pts


def _compute_single_wafer(
    geom: WaferGeometry,
    points: list[MeasurementPoint],
    *,
    method: str,
    density: str,
    grid_size: int,
    extrapolate: bool,
    extrapolation_method: str,
    max_extrapolation_mm: float | None,
) -> GridResult:
    if method == "directional_idw":
        return evaluate_directional_idw_grid(geom, points, density=density)
    interp = WaferInterpolator(
        geom,
        points,
        method=method,
        extrapolate=extrapolate,
        extrapolation_method=extrapolation_method,
        max_extrapolation_mm=max_extrapolation_mm,
        allow_out_of_wafer=False,
    )
    return interp.evaluate_grid(grid_size=grid_size)


def _handle_compute_batch(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    method = str(payload.get("method", "directional_idw"))
    density = str(payload.get("density", "Normal"))
    grid_size = int(payload.get("grid_size", 201))
    extrapolate = bool(payload.get("extrapolate", False))
    extrapolation_method = str(payload.get("extrapolation_method", "idw_positive"))
    max_ext_raw = payload.get("max_extrapolation_mm")
    max_ext = None if max_ext_raw is None else float(max_ext_raw)

    experiments = payload.get("experiments", [])
    results_out: list[dict[str, Any]] = []
    global_min: float | None = None
    global_max: float | None = None

    for exp in experiments:
        exp_id = str(exp.get("id", ""))
        exp_name = str(exp.get("name", exp_id))
        pts = _parse_points(exp.get("points", []))
        try:
            grid = _compute_single_wafer(
                geom,
                pts,
                method=method,
                density=density,
                grid_size=grid_size,
                extrapolate=extrapolate,
                extrapolation_method=extrapolation_method,
                max_extrapolation_mm=max_ext,
            )
            st = grid.point_stats
            ext_st = compute_extended_process_stats(
                geom,
                pts,
                apply_edge_exclusion=bool(payload.get("apply_edge_exclusion_to_stats", False)),
            )
            if st.vmin is not None:
                global_min = st.vmin if global_min is None else min(global_min, st.vmin)
            if st.vmax is not None:
                global_max = st.vmax if global_max is None else max(global_max, st.vmax)

            ny, nx = grid.z.shape
            results_out.append(
                {
                    "id": exp_id,
                    "name": exp_name,
                    "ok": True,
                    "error": None,
                    "stats": _stats_to_dict(st, ext_st),
                    "grid": {
                        "shape": [ny, nx],
                        "dtype": "float64",
                        "endian": "little",
                        "x_min": float(grid.x_axis[0]),
                        "x_max": float(grid.x_axis[-1]),
                        "y_min": float(grid.y_axis[0]),
                        "y_max": float(grid.y_axis[-1]),
                        "method": grid.method,
                        "density": density if method == "directional_idw" else None,
                        "algorithm_version": grid.algorithm_version,
                        "z_b64": _encode_array(grid.z, "<f8"),
                        "domain_mask_b64": _encode_array(grid.domain_mask, "u1"),
                        "support_mask_b64": _encode_array(grid.support_mask, "u1"),
                    },
                }
            )
        except ValidationError as exc:
            st_fallback = compute_point_stats(pts)
            results_out.append(
                {
                    "id": exp_id,
                    "name": exp_name,
                    "ok": False,
                    "error": str(exc),
                    "issues": [{"code": i.code, "point_id": i.point_id, "message": i.message} for i in exc.issues],
                    "stats": _stats_to_dict(st_fallback),
                    "grid": None,
                }
            )

    return {
        "geometry": {
            "diameter_mm": geom.diameter_mm,
            "radius_mm": geom.radius_mm,
            "edge_exclusion_mm": geom.edge_exclusion_mm,
            "notch_deg": geom.notch_deg,
        },
        "global_vmin": global_min,
        "global_vmax": global_max,
        "results": results_out,
    }


def _handle_query_point(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    pts = _parse_points(payload.get("points", []))
    method = str(payload.get("method", "directional_idw"))
    density = str(payload.get("density", "Normal"))
    x_mm = float(payload["x_mm"])
    y_mm = float(payload["y_mm"])

    if method == "directional_idw":
        grid = evaluate_directional_idw_grid(geom, pts, density=density)
        gx, gy, val = query_directional_idw_grid(grid, x_mm, y_mm)
        return {
            "x_mm": x_mm,
            "y_mm": y_mm,
            "grid_x_mm": gx,
            "grid_y_mm": gy,
            "value": val,
            "source": "directional_idw_grid",
        }

    interp = WaferInterpolator(
        geom,
        pts,
        method=method,
        extrapolate=bool(payload.get("extrapolate", False)),
        extrapolation_method=str(payload.get("extrapolation_method", "idw_positive")),
        max_extrapolation_mm=payload.get("max_extrapolation_mm"),
    )
    qr = interp.query_points([(x_mm, y_mm)], already_canonical=True)[0]
    return {
        "x_mm": qr.x_mm,
        "y_mm": qr.y_mm,
        "grid_x_mm": qr.x_mm,
        "grid_y_mm": qr.y_mm,
        "value": qr.value,
        "source": qr.source,
        "domain_code": int(qr.domain_code),
        "support_code": int(qr.support_code),
    }


def _handle_export_png(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    pts = _parse_points(payload.get("points", []))
    out_path = Path(str(payload["output_path"]))
    method = str(payload.get("method", "directional_idw"))
    style = str(payload.get("style", "classic9"))
    density = str(payload.get("density", "Normal"))
    view_mode = str(payload.get("view_mode", "Color Contour"))
    vmin = None if payload.get("vmin") is None else float(payload["vmin"])
    vmax = None if payload.get("vmax") is None else float(payload["vmax"])
    unit = str(payload.get("unit", ""))
    decimals = int(payload.get("decimals", 3))
    show_values = bool(payload.get("show_site_values", True))
    show_summary = bool(payload.get("show_summary", True))
    title = str(payload.get("title", ""))

    if style == "classic9" and method in ("directional_idw", "rbf_tps"):
        res = render_wafer_classic_style(
            geom,
            pts,
            out_path,
            method=method,
            density=density,
            view_mode=view_mode,
            vmin=vmin,
            vmax=vmax,
            unit=unit,
            decimals=decimals,
            show_site_values=show_values,
            show_summary=show_summary,
            title=title,
        )
        return {
            "output_path": str(res.output_path),
            "vmin_used": res.vmin_used,
            "vmax_used": res.vmax_used,
            "is_constant_field": res.is_constant_field,
        }

    interp = WaferInterpolator(
        geom,
        pts,
        method="linear" if method == "directional_idw" else method,
        extrapolate=bool(payload.get("extrapolate", False)),
    )
    grid = interp.evaluate_grid(grid_size=401)
    res2 = render_wafer_2d(grid, pts, out_path, title=title or "WaferScope Map", unit=unit or "nm", vmin=vmin, vmax=vmax)
    return {
        "output_path": str(res2.output_path),
        "vmin_used": res2.vmin_used,
        "vmax_used": res2.vmax_used,
        "is_constant_field": res2.is_constant_field,
        "clipped_low": res2.clipped_low_count,
        "clipped_high": res2.clipped_high_count,
    }


def _handle_parse_simple_header_csv(payload: dict[str, Any]) -> dict[str, Any]:
    path = Path(str(payload["file_path"]))
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.reader(f) if len(r) >= 3]
    if len(rows) < 3:
        raise ValidationError([DiagnosticIssue(code="INVALID_CSV_HEADER", message="CSV 行数不足，至少需直径、点数及数据行")])
    diameter_mm = float(rows[0][0])
    declared_count = int(float(rows[1][0]))
    pts: list[dict[str, Any]] = []
    warnings: list[str] = []
    for idx, r in enumerate(rows[2:], start=1):
        try:
            x = float(r[0])
            y = float(r[1])
            z = float(r[2]) if r[2].strip() != "" else None
        except ValueError:
            warnings.append(f"第 {idx + 2} 行包含非数值字段，已标记为缺失/无效")
            continue
        pts.append(
            {
                "point_id": f"P{idx}",
                "order": idx,
                "x_mm": x,
                "y_mm": y,
                "value": z,
                "status": "valid" if (z is not None and math.isfinite(z)) else "missing",
            }
        )
    if len(pts) != declared_count:
        warnings.append(f"文件声明点数为 {declared_count}，实际解析 {len(pts)} 行（已显式保留而非静默误报）")
    return {
        "file_name": path.name,
        "diameter_mm": diameter_mm,
        "declared_count": declared_count,
        "points": pts,
        "warnings": warnings,
    }


def _handle_get_template(payload: dict[str, Any]) -> dict[str, Any]:
    tpl = generate_template(
        str(payload.get("template_id", "49pt")),
        diameter_mm=float(payload.get("diameter_mm", 200.0)),
        edge_exclusion_mm=float(payload.get("edge_exclusion_mm", 3.0)),
        notch_deg=float(payload.get("notch_deg", 270.0)),
    )
    return {
        "template_id": tpl.template_id,
        "version": tpl.version,
        "name": tpl.name,
        "diameter_mm": tpl.diameter_mm,
        "edge_exclusion_mm": tpl.edge_exclusion_mm,
        "notch_deg": tpl.notch_deg,
        "rows": [{"pointId": p.point_id, "xStr": str(p.x_mm), "yStr": str(p.y_mm)} for p in tpl.points],
    }


def _handle_derive_process(payload: dict[str, Any]) -> dict[str, Any]:
    pre_pts = _parse_points(payload.get("pre_points", []))
    post_pts = _parse_points(payload.get("post_points", []))
    res = derive_removal_or_etch_rate(
        pre_pts,
        post_pts,
        mode=str(payload.get("mode", "removal")),
        pre_unit=str(payload.get("pre_unit", "nm")),
        post_unit=str(payload.get("post_unit", "nm")),
        output_unit=str(payload.get("output_unit", "nm")),
        process_time=None if payload.get("process_time") is None else float(payload["process_time"]),
        time_unit=str(payload.get("time_unit", "s")),
    )
    return {
        "mode": res.mode,
        "output_unit": res.output_unit,
        "negative_removal_ids": list(res.negative_removal_ids),
        "unmatched_ids": list(res.unmatched_ids),
        "diagnostics": [{"code": d.code, "point_id": d.point_id, "message": d.message} for d in res.diagnostics],
        "points": [
            {
                "point_id": p.point_id,
                "order": p.order,
                "x_mm": p.x_mm,
                "y_mm": p.y_mm,
                "value": p.value,
                "status": p.status.value,
            }
            for p in res.points
        ],
    }


def _handle_compute_diff(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    left_pts = _parse_points(payload.get("left_points", []))
    right_pts = _parse_points(payload.get("right_points", []))
    method = str(payload.get("method", "directional_idw"))
    density = str(payload.get("density", "Normal"))
    unit = str(payload.get("unit", "nm"))

    diff_res = derive_wafer_difference(left_pts, right_pts, unit=unit)
    diff_points = list(diff_res.points)
    grid = _compute_single_wafer(
        geom,
        diff_points,
        method=method,
        density=density,
        grid_size=201,
        extrapolate=False,
        extrapolation_method="idw_positive",
        max_extrapolation_mm=None,
    )
    st = grid.point_stats
    ext_st = compute_extended_process_stats(geom, diff_points)
    max_abs = max(abs(st.vmin or 0.0), abs(st.vmax or 0.0))
    ny, nx = grid.z.shape
    return {
        "left_name": str(payload.get("left_name", "A")),
        "right_name": str(payload.get("right_name", "B")),
        "direction": "A - B",
        "unit": unit,
        "unmatched_ids": list(diff_res.unmatched_ids),
        "symmetric_limit": max_abs,
        "stats": _stats_to_dict(st, ext_st),
        "points": [
            {"pointId": p.point_id, "x": p.x_mm, "y": p.y_mm, "value": p.value}
            for p in diff_points
            if p.status == PointStatus.VALID and p.value is not None
        ],
        "grid": {
            "shape": [ny, nx],
            "dtype": "float64",
            "endian": "little",
            "x_min": float(grid.x_axis[0]),
            "x_max": float(grid.x_axis[-1]),
            "y_min": float(grid.y_axis[0]),
            "y_max": float(grid.y_axis[-1]),
            "method": grid.method,
            "density": density if method == "directional_idw" else None,
            "algorithm_version": grid.algorithm_version,
            "z_b64": _encode_array(grid.z, "<f8"),
            "domain_mask_b64": _encode_array(grid.domain_mask, "u1"),
            "support_mask_b64": _encode_array(grid.support_mask, "u1"),
        },
    }


def _handle_export_batch(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    out_dir = Path(str(payload["output_dir"]))
    out_dir.mkdir(parents=True, exist_ok=True)
    method = str(payload.get("method", "directional_idw"))
    density = str(payload.get("density", "Normal"))
    view_mode = str(payload.get("view_mode", "Color Contour"))
    scale_mode = str(payload.get("scale_mode", "unified"))
    vmin_req = None if payload.get("vmin") is None else float(payload["vmin"])
    vmax_req = None if payload.get("vmax") is None else float(payload["vmax"])
    unit = str(payload.get("unit", ""))
    decimals = int(payload.get("decimals", 2))
    show_values = bool(payload.get("show_site_values", False))
    cols = None if payload.get("cols") in (None, 0) else int(payload["cols"])

    experiments_raw = payload.get("experiments", [])
    parsed_exps: list[tuple[str, list[MeasurementPoint]]] = []
    per_exp_limits: list[tuple[float | None, float | None]] = []
    for exp in experiments_raw:
        name = str(exp.get("name", exp.get("id", "wafer")))
        pts = _parse_points(exp.get("points", []))
        parsed_exps.append((name, pts))
        evmin = None if exp.get("vmin") is None else float(exp["vmin"])
        evmax = None if exp.get("vmax") is None else float(exp["vmax"])
        per_exp_limits.append((evmin, evmax))

    all_stats = [compute_point_stats(pts) for _, pts in parsed_exps]
    g_min = min((st.vmin for st in all_stats if st.vmin is not None), default=0.0)
    g_max = max((st.vmax for st in all_stats if st.vmax is not None), default=1.0)

    exported_files: list[str] = []
    summary_rows: list[dict[str, Any]] = []
    for idx, ((name, pts), st, (evmin, evmax)) in enumerate(zip(parsed_exps, all_stats, per_exp_limits), start=1):
        safe_name = "".join(ch if ch.isalnum() or ch in ("_", "-", " ") else "_" for ch in name).strip() or f"wafer_{idx:02d}"
        png_path = out_dir / f"{idx:02d}_{safe_name}.png"
        if evmin is not None and evmax is not None and evmin <= evmax:
            lo, hi = evmin, evmax
        elif scale_mode == "manual" and vmin_req is not None and vmax_req is not None:
            lo, hi = vmin_req, vmax_req
        elif scale_mode == "unified":
            lo, hi = g_min, g_max
        else:
            lo, hi = st.vmin, st.vmax

        render_method = method if method in ("directional_idw", "rbf_tps") else "directional_idw"
        render_wafer_classic_style(
            geom,
            pts,
            png_path,
            method=render_method,
            density=density,
            view_mode=view_mode,
            vmin=lo,
            vmax=hi,
            unit=unit,
            decimals=decimals,
            show_site_values=show_values,
            show_summary=True,
            title=name,
        )
        exported_files.append(str(png_path))

        ext = compute_extended_process_stats(geom, pts)
        excluded_ids = [p.point_id for p in pts if p.status == PointStatus.EXCLUDED]
        min_edge_mm = estimate_nominal_edge_distance_mm(geom, pts)
        summary_rows.append(
            {
                "index": idx,
                "experiment": name,
                "n": ext.n,
                "excluded_count": len(excluded_ids),
                "excluded_point_ids": ";".join(excluded_ids),
                "edge_exclusion_mm": f"{geom.edge_exclusion_mm:g}",
                "min_edge_dist_mm": "" if min_edge_mm is None else f"{min_edge_mm:.3f}",
                "unit": unit,
                "method": method,
                "density": density if method == "directional_idw" else "",
                "mean": "" if ext.mean is None else f"{ext.mean:.6f}",
                "min": "" if ext.vmin is None else f"{ext.vmin:.6f}",
                "max": "" if ext.vmax is None else f"{ext.vmax:.6f}",
                "range": "" if ext.range_val is None else f"{ext.range_val:.6f}",
                "sd_sample": "" if ext.sd_sample is None else f"{ext.sd_sample:.6f}",
                "sigma3": "" if ext.sigma3 is None else f"{ext.sigma3:.6f}",
                "nu_3sigma_mean_pct": "" if ext.nu_3sigma_mean_pct is None else f"{ext.nu_3sigma_mean_pct:.4f}",
                "nu_half_range_mean_pct": "" if ext.nu_half_range_mean_pct is None else f"{ext.nu_half_range_mean_pct:.4f}",
                "nu_minmax_sum_pct": "" if ext.nu_minmax_sum_pct is None else f"{ext.nu_minmax_sum_pct:.4f}",
                "center_mean": "" if ext.center_mean is None else f"{ext.center_mean:.6f}",
                "edge_mean": "" if ext.edge_mean is None else f"{ext.edge_mean:.6f}",
                "center_minus_edge": "" if ext.center_minus_edge is None else f"{ext.center_minus_edge:.6f}",
            }
        )

    contact_path = out_dir / "00_DOE_Batch_Overview.png"
    render_batch_contact_sheet(
        geom,
        parsed_exps,
        contact_path,
        method=method if method in ("directional_idw", "rbf_tps") else "directional_idw",
        density=density,
        view_mode=view_mode,
        vmin=vmin_req if scale_mode == "manual" else g_min,
        vmax=vmax_req if scale_mode == "manual" else g_max,
        unit=unit,
        decimals=decimals,
        cols=cols,
    )

    csv_path = out_dir / "batch_summary.csv"
    if summary_rows:
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()), lineterminator="\r\n")
            writer.writeheader()
            writer.writerows(summary_rows)

    return {
        "output_dir": str(out_dir),
        "exported_count": len(exported_files),
        "contact_sheet_path": str(contact_path),
        "summary_csv_path": str(csv_path),
    }


def _handle_export_tabular(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    raw_exps = payload.get("experiments", [])
    computed_pts_list = [_parse_points(exp.get("points", [])) for exp in raw_exps]
    return export_tabular_data(
        str(payload["output_path"]),
        geometry=geom,
        work_mode=str(payload.get("work_mode", "single")),
        diff_formula_label=str(payload.get("diff_formula_label", "Post-Pre")),
        unit=str(payload.get("unit", "")),
        rows=payload.get("rows") or [],
        experiments=raw_exps,
        computed_points_by_exp=computed_pts_list,
    )


def _handle_save_project(payload: dict[str, Any]) -> dict[str, Any]:
    return save_project_file(
        str(payload["file_path"]),
        payload.get("state") or {},
        project_name=str(payload.get("project_name", "")),
    )


def _handle_load_project(payload: dict[str, Any]) -> dict[str, Any]:
    return load_project_file(str(payload["file_path"]))


def _handle_export_html_report(payload: dict[str, Any]) -> dict[str, Any]:
    geom = _parse_geometry(payload.get("geometry", {}))
    experiments_raw = payload.get("experiments", [])
    parsed: list[tuple[str, list[MeasurementPoint], float | None, float | None]] = []
    for exp in experiments_raw:
        name = str(exp.get("name", exp.get("id", "wafer")))
        pts = _parse_points(exp.get("points", []))
        evmin = None if exp.get("vmin") is None else float(exp["vmin"])
        evmax = None if exp.get("vmax") is None else float(exp["vmax"])
        parsed.append((name, pts, evmin, evmax))
    return export_offline_html_report(
        geom,
        parsed,
        str(payload["output_path"]),
        title=str(payload.get("title", "WaferScope 离线分析报告")),
        work_mode=str(payload.get("work_mode", "single")),
        diff_formula=str(payload.get("diff_formula", "post_minus_pre")),
        method=str(payload.get("method", "directional_idw")),
        density=str(payload.get("density", "Normal")),
        view_mode=str(payload.get("view_mode", "Color Contour")),
        scale_mode=str(payload.get("scale_mode", "independent")),
        global_vmin=None if payload.get("vmin") is None else float(payload["vmin"]),
        global_vmax=None if payload.get("vmax") is None else float(payload["vmax"]),
        unit=str(payload.get("unit", "")),
        decimals=int(payload.get("decimals", 1)),
        show_site_values=bool(payload.get("show_site_values", True)),
    )


def _handle_list_custom_templates(_payload: dict[str, Any]) -> dict[str, Any]:
    return {"templates": list_custom_templates()}


def _handle_save_custom_template(payload: dict[str, Any]) -> dict[str, Any]:
    rec = save_custom_template(
        str(payload.get("name", "")),
        float(payload.get("diameter_mm", 200.0)),
        float(payload.get("edge_exclusion_mm", 3.0)),
        payload.get("rows") or [],
    )
    return {"template": rec, "templates": list_custom_templates()}


def _handle_delete_custom_template(payload: dict[str, Any]) -> dict[str, Any]:
    res = delete_custom_template(str(payload.get("template_id", "")))
    return {**res, "templates": list_custom_templates()}


def dispatch_request(msg: dict[str, Any]) -> dict[str, Any]:
    req_id = msg.get("request_id")
    revision = msg.get("revision")
    cmd = str(msg.get("command", ""))
    payload = msg.get("payload") or {}

    try:
        if cmd == "ping":
            data: dict[str, Any] = {
                "status": "ready",
                "protocol_version": PROTOCOL_VERSION,
                "algorithm_version": ALGORITHM_VERSION,
                "directional_idw_version": DIRECTIONAL_IDW_VERSION,
                "methods": ["directional_idw", "rbf_tps", "linear", "cubic"],
                "templates": list(TEMPLATE_IDS),
                "classic_palette": list(CLASSIC_9_HEX),
            }
        elif cmd == "compute_batch":
            data = _handle_compute_batch(payload)
        elif cmd == "query_point":
            data = _handle_query_point(payload)
        elif cmd == "export_png":
            data = _handle_export_png(payload)
        elif cmd == "parse_simple_header_csv":
            data = _handle_parse_simple_header_csv(payload)
        elif cmd == "import_tabular":
            data = parse_tabular_file(str(payload["file_path"]))
        elif cmd == "export_tabular":
            data = _handle_export_tabular(payload)
        elif cmd == "get_template":
            data = _handle_get_template(payload)
        elif cmd == "derive_process":
            data = _handle_derive_process(payload)
        elif cmd == "compute_diff":
            data = _handle_compute_diff(payload)
        elif cmd == "export_batch":
            data = _handle_export_batch(payload)
        elif cmd == "save_project":
            data = _handle_save_project(payload)
        elif cmd == "load_project":
            data = _handle_load_project(payload)
        elif cmd == "export_html_report":
            data = _handle_export_html_report(payload)
        elif cmd == "list_custom_templates":
            data = _handle_list_custom_templates(payload)
        elif cmd == "save_custom_template":
            data = _handle_save_custom_template(payload)
        elif cmd == "delete_custom_template":
            data = _handle_delete_custom_template(payload)
        else:
            return {
                "request_id": req_id,
                "revision": revision,
                "protocol_version": PROTOCOL_VERSION,
                "ok": False,
                "error": f"未知命令: {cmd}",
            }
        return {
            "request_id": req_id,
            "revision": revision,
            "protocol_version": PROTOCOL_VERSION,
            "ok": True,
            "data": data,
        }
    except Exception as exc:
        print(f"[waferscope-bridge] command={cmd} error={exc}", file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        return {
            "request_id": req_id,
            "revision": revision,
            "protocol_version": PROTOCOL_VERSION,
            "ok": False,
            "error": str(exc),
        }


def read_frame(stream: Any) -> dict[str, Any] | None:
    header = stream.read(4)
    if not header:
        return None
    if len(header) < 4:
        raise EOFError("协议帧头不完整")
    (length,) = struct.unpack(">I", header)
    body = stream.read(length)
    if len(body) < length:
        raise EOFError("协议帧体不完整")
    return json.loads(body.decode("utf-8"))


def write_frame(stream: Any, obj: dict[str, Any]) -> None:
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    stream.write(struct.pack(">I", len(raw)))
    stream.write(raw)
    stream.flush()


def serve_stdio() -> None:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        msg = read_frame(stdin)
        if msg is None:
            break
        resp = dispatch_request(msg)
        write_frame(stdout, resp)


if __name__ == "__main__":
    serve_stdio()
