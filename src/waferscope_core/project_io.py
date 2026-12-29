"""Phase 07 项目文件持久化（.waferscope）、原子断写保护、版本迁移与离线 HTML 审计报告。

核心保证：
- 原子写入（写同目录临时文件 -> flush + fsync -> os.replace 替换），断电或异常中断绝不破坏原文件。
- 严格记录 schema_version、算法版本、校验和（SHA-256），加载时执行结构校验与版本迁移。
- 导出单文件自含离线 HTML 报告（零外部 CDN/字体/网络请求，内嵌高清 PNG 与完整统计审计表）。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence

from .directional_idw import DIRECTIONAL_IDW_VERSION, render_wafer_classic_style
from .geometry import estimate_nominal_edge_distance_mm
from .interpolation import ALGORITHM_VERSION
from .models import DiagnosticIssue, MeasurementPoint, PointStatus, ValidationError, WaferGeometry
from .process import compute_extended_process_stats

PROJECT_SCHEMA_VERSION = "1.0"
PROJECT_FORMAT_ID = "waferscope-project"


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def compute_content_sha256(state: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json_bytes(state)).hexdigest()


def atomic_write_text(path: str | Path, content: str, *, encoding: str = "utf-8") -> Path:
    """原子写入文本文件：先写同目录 .tmp 并 fsync，再 os.replace 覆盖目标。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target


def build_project_document(state: Mapping[str, Any], *, project_name: str = "") -> dict[str, Any]:
    """将桌面端完整工作区状态封装为版本化 .waferscope 文档。"""
    if not isinstance(state, Mapping):
        raise ValidationError([DiagnosticIssue(code="INVALID_PROJECT_STATE", message="项目状态必须为对象")])
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_state = json.loads(json.dumps(state, ensure_ascii=False, allow_nan=False))
    return {
        "format": PROJECT_FORMAT_ID,
        "schema_version": PROJECT_SCHEMA_VERSION,
        "saved_at_utc": now_iso,
        "project_name": project_name,
        "engine_versions": {
            "algorithm_version": ALGORITHM_VERSION,
            "directional_idw_version": DIRECTIONAL_IDW_VERSION,
        },
        "content_sha256": compute_content_sha256(clean_state),
        "state": clean_state,
    }


def migrate_project_document(raw_doc: Any) -> tuple[dict[str, Any], list[str]]:
    """校验并按需迁移 .waferscope 文档到当前 schema_version。"""
    if not isinstance(raw_doc, dict):
        raise ValidationError([DiagnosticIssue(code="INVALID_PROJECT_FILE", message="项目文件根节点不是有效 JSON 对象")])

    fmt = raw_doc.get("format")
    if fmt != PROJECT_FORMAT_ID:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_FORMAT", message=f"非 WaferScope 项目文件（format={fmt}）")])

    schema = str(raw_doc.get("schema_version", ""))
    warnings: list[str] = []

    if schema == "0.9":
        # 兼容早期 0.9 草案结构：补全缺失的 workMode / diffFormula 默认值
        state = dict(raw_doc.get("state") or {})
        state.setdefault("workMode", "single")
        state.setdefault("diffFormula", "post_minus_pre")
        raw_doc = dict(raw_doc)
        raw_doc["state"] = state
        raw_doc["schema_version"] = PROJECT_SCHEMA_VERSION
        warnings.append("已自动将旧版 0.9 项目迁移至 1.0 格式")
    elif schema != PROJECT_SCHEMA_VERSION:
        raise ValidationError(
            [
                DiagnosticIssue(
                    code="UNSUPPORTED_SCHEMA_VERSION",
                    message=f"不支持的项目文件版本 {schema}（当前支持 {PROJECT_SCHEMA_VERSION}）",
                )
            ]
        )

    state = raw_doc.get("state")
    if not isinstance(state, dict):
        raise ValidationError([DiagnosticIssue(code="MISSING_PROJECT_STATE", message="项目文件缺少有效 state 节点")])

    recorded_hash = raw_doc.get("content_sha256")
    if recorded_hash:
        actual_hash = compute_content_sha256(state)
        if actual_hash != recorded_hash:
            warnings.append("检测到项目文件内容哈希与保存记录不一致（可能被外部手工编辑）")

    return raw_doc, warnings


def save_project_file(path: str | Path, state: Mapping[str, Any], *, project_name: str = "") -> dict[str, Any]:
    """原子保存 .waferscope 项目文件，返回保存元数据。"""
    target = Path(path)
    doc = build_project_document(state, project_name=project_name or target.stem)
    text = json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    atomic_write_text(target, text, encoding="utf-8")
    return {
        "file_path": str(target),
        "schema_version": doc["schema_version"],
        "saved_at_utc": doc["saved_at_utc"],
        "content_sha256": doc["content_sha256"],
    }


def load_project_file(path: str | Path) -> dict[str, Any]:
    """读取、校验并按需迁移 .waferscope 项目文件。"""
    src = Path(path)
    if not src.is_file():
        raise ValidationError([DiagnosticIssue(code="FILE_NOT_FOUND", message=f"找不到项目文件: {src}")])
    try:
        raw_text = src.read_text(encoding="utf-8-sig")
        raw_doc = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError([DiagnosticIssue(code="CORRUPT_PROJECT_FILE", message=f"项目文件损坏或无法解析 JSON: {exc}")]) from exc

    doc, warnings = migrate_project_document(raw_doc)
    return {
        "file_path": str(src),
        "project_name": str(doc.get("project_name") or src.stem),
        "schema_version": doc["schema_version"],
        "saved_at_utc": doc.get("saved_at_utc"),
        "content_sha256": doc.get("content_sha256"),
        "warnings": warnings,
        "state": doc["state"],
    }


def export_offline_html_report(
    geometry: WaferGeometry,
    experiments: Sequence[tuple[str, Sequence[MeasurementPoint], float | None, float | None]],
    output_path: str | Path,
    *,
    title: str = "WaferScope 离线分析报告",
    work_mode: str = "single",
    diff_formula: str = "post_minus_pre",
    method: str = "directional_idw",
    density: str = "Normal",
    view_mode: str = "Color Contour",
    scale_mode: str = "independent",
    global_vmin: float | None = None,
    global_vmax: float | None = None,
    unit: str = "",
    decimals: int = 1,
    show_site_values: bool = True,
) -> dict[str, Any]:
    """生成 100% 离线自含单文件 HTML 审计报告（零外链、内嵌高清 Base64 PNG 与多口径统计表）。"""
    if not experiments:
        raise ValidationError([DiagnosticIssue(code="EMPTY_REPORT", message="没有可导出的实验数据")])

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    render_method = method if method in ("directional_idw", "rbf_tps") else "directional_idw"
    u_suf = f" {unit}" if unit else ""

    all_ext = [compute_extended_process_stats(geometry, pts) for _, pts, _, _ in experiments]
    auto_gmin = min((st.vmin for st in all_ext if st.vmin is not None), default=0.0)
    auto_gmax = max((st.vmax for st in all_ext if st.vmax is not None), default=1.0)
    use_gmin = auto_gmin if global_vmin is None else float(global_vmin)
    use_gmax = auto_gmax if global_vmax is None else float(global_vmax)

    cards_html: list[str] = []
    table_rows_html: list[str] = []
    summary_records: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="waferscope_report_") as tmpdir:
        tmp_root = Path(tmpdir)
        for idx, ((name, pts, evmin, evmax), ext) in enumerate(zip(experiments, all_ext), start=1):
            if evmin is not None and evmax is not None and evmin <= evmax:
                lo, hi = evmin, evmax
                scale_note = f"单片锁限 ({lo:.{decimals}f}~{hi:.{decimals}f})"
            elif scale_mode == "manual" and global_vmin is not None and global_vmax is not None:
                lo, hi = use_gmin, use_gmax
                scale_note = f"全局锁限 ({lo:.{decimals}f}~{hi:.{decimals}f})"
            elif scale_mode == "unified":
                lo, hi = use_gmin, use_gmax
                scale_note = f"统一色阶 ({lo:.{decimals}f}~{hi:.{decimals}f})"
            else:
                lo, hi = ext.vmin, ext.vmax
                scale_note = "各片独立"

            png_file = tmp_root / f"wafer_{idx:02d}.png"
            render_wafer_classic_style(
                geometry,
                pts,
                png_file,
                method=render_method,
                density=density,
                view_mode=view_mode,
                vmin=lo,
                vmax=hi,
                unit=unit,
                decimals=decimals,
                show_site_values=show_site_values,
                show_summary=True,
                title=name,
                dpi=140,
            )
            b64_png = base64.b64encode(png_file.read_bytes()).decode("ascii")

            excluded_ids = [p.point_id for p in pts if p.status == PointStatus.EXCLUDED]
            min_edge = estimate_nominal_edge_distance_mm(geometry, pts)

            fmt = lambda v, d=decimals: "N/A" if v is None else f"{v:.{d}f}"
            cards_html.append(
                f"""
                <div class="card">
                  <img src="data:image/png;base64,{b64_png}" alt="{html.escape(name)}" />
                  <div class="meta">
                    <span><strong>{html.escape(name)}</strong></span>
                    <span>N={ext.n}{f' (剔除 {len(excluded_ids)})' if excluded_ids else ''} · {html.escape(scale_note)}</span>
                  </div>
                </div>
                """
            )
            table_rows_html.append(
                f"""
                <tr>
                  <td>{idx}</td>
                  <td><strong>{html.escape(name)}</strong></td>
                  <td>{ext.n}</td>
                  <td>{len(excluded_ids)}{f' ({html.escape(";".join(excluded_ids))})' if excluded_ids else ''}</td>
                  <td>{fmt(min_edge, 1)}</td>
                  <td>{fmt(ext.mean)}{html.escape(u_suf)}</td>
                  <td>{fmt(ext.sigma3)}</td>
                  <td>{fmt(ext.nu_3sigma_mean_pct, 2)}%</td>
                  <td>{fmt(ext.nu_half_range_mean_pct, 2)}%</td>
                  <td>{fmt(ext.nu_minmax_sum_pct, 2)}%</td>
                  <td>{fmt(ext.vmax)} / {fmt(ext.vmin)}</td>
                  <td>{fmt(ext.center_minus_edge)}</td>
                </tr>
                """
            )
            summary_records.append(
                {
                    "name": name,
                    "n": ext.n,
                    "mean": ext.mean,
                    "sigma3": ext.sigma3,
                    "range_val": ext.range_val,
                    "excluded_count": len(excluded_ids),
                    "min_edge_dist_mm": min_edge,
                }
            )

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode_desc = f"差值模式 ({diff_formula})" if work_mode == "diff" else "单片模式"
    method_label = "定向IDW" if method == "directional_idw" else method
    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>{html.escape(title)}</title>
  <style>
    body {{ font-family: "Segoe UI", "Microsoft YaHei", sans-serif; margin: 24px; color: #0f172a; background: #f8fafc; }}
    .hdr {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 16px 20px; margin-bottom: 18px; }}
    .hdr h1 {{ margin: 0 0 8px 0; font-size: 20px; }}
    .params {{ display: flex; flex-wrap: wrap; gap: 14px; font-size: 12.5px; color: #475569; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); gap: 16px; margin-bottom: 22px; }}
    .card {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 10px; }}
    .card img {{ width: 100%; height: auto; display: block; }}
    .meta {{ display: flex; justify-content: space-between; font-size: 12px; color: #475569; padding-top: 6px; border-top: 1px solid #f1f5f9; }}
    table {{ width: 100%; border-collapse: collapse; background: #fff; font-size: 12.5px; border: 1px solid #cbd5e1; }}
    th, td {{ border: 1px solid #e2e8f0; padding: 7px 8px; text-align: right; }}
    th {{ background: #f1f5f9; text-align: center; font-weight: 600; }}
    td:nth-child(2) {{ text-align: left; }}
    .footer {{ margin-top: 16px; font-size: 11.5px; color: #64748b; }}
  </style>
</head>
<body>
  <div class="hdr">
    <h1>{html.escape(title)}</h1>
    <div class="params">
      <span>生成时间：{html.escape(generated_at)}</span>
      <span>工作模式：{html.escape(mode_desc)}</span>
      <span>晶圆直径：{geometry.diameter_mm:g} mm · 距边 EE：{geometry.edge_exclusion_mm:g} mm</span>
      <span>算法：{html.escape(method_label)}{f' ({density})' if method == 'directional_idw' else ''} · 视图：{html.escape(view_mode)}</span>
      <span>算法版本：{html.escape(ALGORITHM_VERSION)}</span>
    </div>
  </div>

  <div class="grid">
    {''.join(cards_html)}
  </div>

  <h2>点级统计审计总表（严格基于原始/同点派生有效测点，样本标准差 n−1）</h2>
  <table>
    <thead>
      <tr>
        <th>#</th>
        <th>实验名称</th>
        <th>有效点 N</th>
        <th>软剔除</th>
        <th>最外距边(mm)</th>
        <th>Mean</th>
        <th>3-sigma</th>
        <th>3σ/Mean</th>
        <th>NU%(半极差/均值)</th>
        <th>NU%(MinMax)</th>
        <th>Max / Min</th>
        <th>Center−Edge</th>
      </tr>
    </thead>
    <tbody>
      {''.join(table_rows_html)}
    </tbody>
  </table>
  <div class="footer">本报告由 WaferScope 本地离线生成，所有图像与统计参数均自含于单一 HTML 文件内，无任何外部网络依赖。</div>
</body>
</html>
"""
    atomic_write_text(out_path, html_doc, encoding="utf-8")
    return {
        "output_path": str(out_path),
        "wafer_count": len(experiments),
        "records": summary_records,
    }
