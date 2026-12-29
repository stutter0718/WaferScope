"""纯 Python 标准库离线表格导入器（支持 三行表头 CSV、标准宽表 CSV 与 Excel .xlsx）。

零第三方依赖、零许可证负担、完全离线。
"""

from __future__ import annotations

import csv
import math
from pathlib import Path
import re
from typing import Any, Sequence
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape
import zipfile

from .geometry import estimate_nominal_edge_distance_mm
from .models import DiagnosticIssue, MeasurementPoint, PointStatus, ValidationError, WaferGeometry
from .process import compute_extended_process_stats
from .project_io import atomic_write_text

_NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def read_xlsx_first_sheet(file_path: str | Path) -> list[list[str]]:
    """使用标准库 zipfile + ElementTree 读取 .xlsx 第一个工作表的全部文本/数值矩阵。"""
    path = Path(file_path)
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root_ss = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root_ss.findall(f"{_NS_MAIN}si"):
                parts = [t.text or "" for t in si.iter(f"{_NS_MAIN}t")]
                shared.append("".join(parts))

        sheet_candidates = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_candidates:
            raise ValidationError([DiagnosticIssue(code="EMPTY_XLSX", message="XLSX 文件不包含工作表")])

        root_sh = ET.fromstring(zf.read(sheet_candidates[0]))
        sheet_data = root_sh.find(f"{_NS_MAIN}sheetData")
        if sheet_data is None:
            return []

        rows_map: dict[int, dict[int, str]] = {}
        max_col = 0
        max_row = 0
        for row_el in sheet_data.findall(f"{_NS_MAIN}row"):
            r_idx = int(row_el.attrib.get("r", len(rows_map) + 1)) - 1
            max_row = max(max_row, r_idx)
            row_dict = rows_map.setdefault(r_idx, {})
            for c_el in row_el.findall(f"{_NS_MAIN}c"):
                ref = c_el.attrib.get("r", "")
                m = _CELL_REF_RE.match(ref)
                c_idx = _col_letters_to_index(m.group(1)) if m else len(row_dict)
                max_col = max(max_col, c_idx)
                cell_type = c_el.attrib.get("t", "")
                if cell_type == "inlineStr":
                    val_str = "".join(t.text or "" for t in c_el.iter(f"{_NS_MAIN}t"))
                else:
                    v_el = c_el.find(f"{_NS_MAIN}v")
                    raw = v_el.text if (v_el is not None and v_el.text is not None) else ""
                    if cell_type == "s" and raw != "":
                        s_idx = int(raw)
                        val_str = shared[s_idx] if 0 <= s_idx < len(shared) else ""
                    else:
                        val_str = raw
                row_dict[c_idx] = val_str.strip()

        matrix: list[list[str]] = []
        for r in range(max_row + 1):
            rd = rows_map.get(r, {})
            matrix.append([rd.get(c, "") for c in range(max_col + 1)])
        return matrix


def _is_float(s: str) -> bool:
    try:
        return math.isfinite(float(s))
    except ValueError:
        return False


def parse_tabular_file(file_path: str | Path) -> dict[str, Any]:
    """智能识别并解析 三行表头 CSV、标准宽表 CSV 或 Excel .xlsx。

    返回统一的桌面表格快照：{diameter_mm, rows: [{pointId, xStr, yStr}], experiments: [{id, name, values}], warnings}
    """
    path = Path(file_path)
    ext = path.suffix.lower()
    if ext == ".xlsx":
        matrix = read_xlsx_first_sheet(path)
    elif ext in (".csv", ".tsv", ".txt"):
        delim = "\t" if ext == ".tsv" else ","
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            matrix = [[c.strip() for c in r] for r in csv.reader(f, delimiter=delim) if any(c.strip() for c in r)]
    else:
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_FILE_TYPE", message=f"暂不支持的文件类型: {ext}")])

    if len(matrix) < 2:
        raise ValidationError([DiagnosticIssue(code="EMPTY_TABLE", message="文件有效行数不足")])

    warnings: list[str] = []

    # 情形 1：三行表头单片 CSV 格式（第1行直径、第2行点数、第3行起 X,Y,Z）
    if (
        len(matrix) >= 3
        and len(matrix[0]) >= 1
        and _is_float(matrix[0][0])
        and (len(matrix[0]) == 1 or all(c == "" for c in matrix[0][1:]))
        and _is_float(matrix[1][0])
        and (len(matrix[1]) == 1 or all(c == "" for c in matrix[1][1:]))
    ):
        diameter_mm = float(matrix[0][0])
        declared = int(float(matrix[1][0]))
        rows = []
        vals = []
        for idx, r in enumerate(matrix[2:], start=1):
            if len(r) < 3:
                continue
            rows.append({"pointId": f"P{idx}", "xStr": r[0], "yStr": r[1]})
            vals.append(r[2])
        if len(rows) != declared:
            warnings.append(f"文件声明点数为 {declared}，实际解析 {len(rows)} 行")
        return {
            "format": "simple_header_csv",
            "diameter_mm": diameter_mm,
            "rows": rows,
            "experiments": [{"id": f"imp_{path.stem}", "name": path.stem, "values": vals}],
            "warnings": warnings,
        }

    # 情形 2：标准宽表（含表头，例如 point_id, x, y, Exp1, Exp2... 或 x, y, Exp1, Exp2...）
    header = matrix[0]
    has_header = not (_is_float(header[0]) and len(header) >= 2 and _is_float(header[1]))
    data_rows = matrix[1:] if has_header else matrix
    if not data_rows:
        raise ValidationError([DiagnosticIssue(code="NO_DATA_ROWS", message="未检测到数据行")])

    # 定位 x, y 列索引（并跳过导出的只读辅助列如 EdgeDist_mm / 距边）
    x_col, y_col, id_col = 0, 1, -1
    skip_cols: set[int] = set()
    if has_header:
        lower = [h.lower().replace(" ", "") for h in header]
        for i, h in enumerate(lower):
            if h in ("point_id", "pointid", "site", "id", "#"):
                id_col = i
            elif h in ("x", "x_mm", "x(mm)"):
                x_col = i
            elif h in ("y", "y_mm", "y(mm)"):
                y_col = i
            elif h in ("edgedist_mm", "edgedist", "edge_dist_mm", "距边", "距边(mm)"):
                skip_cols.add(i)
        if id_col == 0 and x_col == 0:
            x_col, y_col = 1, 2

    exp_cols = [c for c in range(len(header)) if c not in (id_col, x_col, y_col) and c not in skip_cols]
    if not exp_cols:
        raise ValidationError([DiagnosticIssue(code="NO_EXPERIMENT_COLUMNS", message="未找到任何实验数值列")])

    rows = []
    exp_values: list[list[str]] = [[] for _ in exp_cols]
    max_r = 0.0
    for idx, r in enumerate(data_rows, start=1):
        pid = r[id_col] if (0 <= id_col < len(r) and r[id_col]) else f"P{idx}"
        xs = r[x_col] if x_col < len(r) else ""
        ys = r[y_col] if y_col < len(r) else ""
        if _is_float(xs) and _is_float(ys):
            max_r = max(max_r, math.hypot(float(xs), float(ys)))
        rows.append({"pointId": pid, "xStr": xs, "yStr": ys})
        for ei, col in enumerate(exp_cols):
            exp_values[ei].append(r[col] if col < len(r) else "")

    # 推断标准晶圆直径（仅作初始建议值，用户可在界面修改）
    inferred_d = 100.0 if max_r <= 50.0 else (150.0 if max_r <= 75.0 else (200.0 if max_r <= 100.0 else 300.0))
    experiments = [
        {
            "id": f"imp_{ei + 1}",
            "name": (header[col] if has_header and header[col] else f"Exp {ei + 1}"),
            "values": exp_values[ei],
        }
        for ei, col in enumerate(exp_cols)
    ]
    return {
        "format": "wide_table",
        "diameter_mm": inferred_d,
        "rows": rows,
        "experiments": experiments,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 纯 Python 标准库原生 Excel (.xlsx) & CSV 导出器（零第三方依赖、零许可证负担）
# ---------------------------------------------------------------------------

def _col_index_to_letters(idx: int) -> str:
    """0-based 列号转 Excel 列字母（0 -> A, 25 -> Z, 26 -> AA）。"""
    out: list[str] = []
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def _sanitize_sheet_name(name: str, existing: set[str]) -> str:
    cleaned = re.sub(r"[:\\/?*\[\]]", "_", name).strip() or "Sheet"
    cleaned = cleaned[:31]
    base = cleaned
    suffix = 2
    while cleaned in existing:
        tag = f"_{suffix}"
        cleaned = f"{base[: 31 - len(tag)]}{tag}"
        suffix += 1
    existing.add(cleaned)
    return cleaned


def _build_worksheet_xml(rows: Sequence[Sequence[Any]]) -> str:
    """生成符合 ECMA-376 标准的工作表 XML（首行加粗冻结、数值列原生数字格式、自动列宽）。"""
    col_widths: dict[int, float] = {}
    for r_idx, row in enumerate(rows):
        for c_idx, cell in enumerate(row):
            if cell is None or cell == "":
                continue
            s = f"{cell:.4f}" if isinstance(cell, float) else str(cell)
            # 粗略估算含中文字符的显示宽度
            w = sum(1.8 if ord(ch) > 127 else 1.0 for ch in s) + (3.0 if r_idx == 0 else 2.2)
            col_widths[c_idx] = min(38.0, max(col_widths.get(c_idx, 9.0), w))

    cols_xml = ""
    if col_widths:
        col_items = [
            f'<col min="{c + 1}" max="{c + 1}" width="{col_widths[c]:.1f}" customWidth="1"/>'
            for c in sorted(col_widths)
        ]
        cols_xml = "<cols>" + "".join(col_items) + "</cols>"

    row_xml_parts: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        style_attr = ' s="1"' if r_idx == 1 else ""
        for c_idx, val in enumerate(row):
            if val is None or val == "":
                continue
            ref = f"{_col_index_to_letters(c_idx)}{r_idx}"
            if isinstance(val, bool):
                cells_xml.append(f'<c r="{ref}" t="b"{style_attr}><v>{1 if val else 0}</v></c>')
            elif isinstance(val, (int, float)) and math.isfinite(val):
                cells_xml.append(f'<c r="{ref}"{style_attr}><v>{val}</v></c>')
            else:
                text = _xml_escape(str(val))
                cells_xml.append(
                    f'<c r="{ref}" t="inlineStr"{style_attr}><is><t xml:space="preserve">{text}</t></is></c>'
                )
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        "</sheetView></sheetViews>"
        f"{cols_xml}"
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        "</worksheet>"
    )


def write_xlsx_workbook(output_path: str | Path, sheets: Sequence[tuple[str, Sequence[Sequence[Any]]]]) -> Path:
    """使用纯 Python 标准库原子写出多工作表标准 .xlsx 文件（Excel / WPS 直接零警告打开）。"""
    if not sheets:
        raise ValidationError([DiagnosticIssue(code="EMPTY_WORKBOOK", message="工作簿不包含任何工作表")])

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.tmp")

    used_names: set[str] = set()
    normalized_sheets = [(_sanitize_sheet_name(name, used_names), rows) for name, rows in sheets]

    content_types_sheets = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(normalized_sheets) + 1)
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f"{content_types_sheets}"
        "</Types>"
    )

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    wb_sheets_xml = "".join(
        f'<sheet name="{_xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(normalized_sheets, start=1)
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{wb_sheets_xml}</sheets>"
        "</workbook>"
    )

    wb_rels_items = "".join(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(normalized_sheets) + 1)
    )
    style_rid = len(normalized_sheets) + 1
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{wb_rels_items}"
        f'<Relationship Id="rId{style_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    # 样式 0 = 普通单元格；样式 1 = 首行表头（加粗 + 浅蓝灰底色）
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FF0F172A"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/><bgColor indexed="64"/></patternFill></fill>'
        "</fills>"
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        "</cellXfs>"
        "</styleSheet>"
    )

    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types_xml)
            zf.writestr("_rels/.rels", root_rels_xml)
            zf.writestr("xl/workbook.xml", workbook_xml)
            zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
            zf.writestr("xl/styles.xml", styles_xml)
            for idx, (_, rows) in enumerate(normalized_sheets, start=1):
                zf.writestr(f"xl/worksheets/sheet{idx}.xml", _build_worksheet_xml(rows))
        tmp_path.replace(target)
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target


def _to_number_or_str(raw: Any) -> Any:
    if raw is None:
        return ""
    if isinstance(raw, (int, float)):
        return raw if math.isfinite(raw) else ""
    s = str(raw).strip()
    if s == "":
        return ""
    try:
        v = float(s)
        return v if math.isfinite(v) else s
    except ValueError:
        return s


def export_tabular_data(
    output_path: str | Path,
    *,
    geometry: WaferGeometry,
    work_mode: str,
    diff_formula_label: str,
    unit: str,
    rows: Sequence[dict[str, Any]],
    experiments: Sequence[dict[str, Any]],
    computed_points_by_exp: Sequence[Sequence[MeasurementPoint]],
) -> dict[str, Any]:
    """将单片模式或差值模式（含 Pre/Post、差值/速率结果与全口径统计汇总）导出为 .xlsx 或 .csv。"""
    target = Path(output_path)
    ext = target.suffix.lower()
    if ext not in (".xlsx", ".csv"):
        raise ValidationError([DiagnosticIssue(code="UNSUPPORTED_EXPORT_EXT", message=f"导出仅支持 .xlsx 或 .csv，收到 {ext}")])

    is_diff = work_mode == "diff"
    r_mm = geometry.radius_mm

    # 构建基础坐标与距边列
    base_rows: list[tuple[str, Any, Any, Any]] = []
    for idx, row in enumerate(rows, start=1):
        pid = str(row.get("pointId", f"P{idx}"))
        xv = _to_number_or_str(row.get("xStr", ""))
        yv = _to_number_or_str(row.get("yStr", ""))
        if isinstance(xv, (int, float)) and isinstance(yv, (int, float)):
            ed: Any = round(r_mm - math.hypot(float(xv), float(yv)), 3)
        else:
            ed = ""
        base_rows.append((pid, xv, yv, ed))

    # 构建点级统计汇总表（单片与差值模式共用，严格基于有效实测/同点派生点）
    summary_header = [
        "Index",
        "Experiment",
        "Mode",
        "N",
        "Excluded_N",
        "Excluded_PointIDs",
        "Diameter_mm",
        "EE_mm",
        "MinEdge_mm",
        "Unit",
        "Mean",
        "3-Sigma",
        "3-Sigma(%)",
        "NU%_HalfRange(%)",
        "NU%_MinMax(%)",
        "Max",
        "Min",
        "Range",
        "Center-Edge",
    ]
    summary_rows: list[list[Any]] = [summary_header]
    mode_tag = f"Diff ({diff_formula_label})" if is_diff else "Single"

    for idx, (exp, pts) in enumerate(zip(experiments, computed_points_by_exp), start=1):
        name = str(exp.get("name", f"Exp {idx}"))
        ext_st = compute_extended_process_stats(geometry, pts)
        excluded_ids = [p.point_id for p in pts if p.status == PointStatus.EXCLUDED]
        est_edge = estimate_nominal_edge_distance_mm(geometry, pts)
        min_edge = round(est_edge, 3) if est_edge is not None else ""
        summary_rows.append(
            [
                idx,
                name,
                mode_tag,
                ext_st.n,
                len(excluded_ids),
                ";".join(excluded_ids),
                geometry.diameter_mm,
                geometry.edge_exclusion_mm,
                min_edge,
                unit,
                "" if ext_st.mean is None else round(ext_st.mean, 6),
                "" if ext_st.sigma3 is None else round(ext_st.sigma3, 6),
                "" if ext_st.nu_3sigma_mean_pct is None else round(ext_st.nu_3sigma_mean_pct, 4),
                "" if ext_st.nu_half_range_mean_pct is None else round(ext_st.nu_half_range_mean_pct, 4),
                "" if ext_st.nu_minmax_sum_pct is None else round(ext_st.nu_minmax_sum_pct, 4),
                "" if ext_st.vmax is None else round(ext_st.vmax, 6),
                "" if ext_st.vmin is None else round(ext_st.vmin, 6),
                "" if ext_st.range_val is None else round(ext_st.range_val, 6),
                "" if ext_st.center_minus_edge is None else round(ext_st.center_minus_edge, 6),
            ]
        )

    if ext == ".xlsx":
        sheets: list[tuple[str, list[list[Any]]]] = []
        if not is_diff:
            # Sheet 1: 原始宽表（与导入器 100% 往返兼容）
            hdr = ["PointID", "X", "Y", "EdgeDist_mm"] + [str(e.get("name", f"Exp {i + 1}")) for i, e in enumerate(experiments)]
            data_sheet: list[list[Any]] = [hdr]
            for ri, (pid, xv, yv, ed) in enumerate(base_rows):
                row_vals = [pid, xv, yv, ed]
                for exp in experiments:
                    vals = exp.get("values") or []
                    row_vals.append(_to_number_or_str(vals[ri] if ri < len(vals) else ""))
                data_sheet.append(row_vals)
            sheets.append(("原始数据", data_sheet))
        else:
            # Sheet 1: Pre / Post 原始成对宽表（导入差值模式可 100% 两两配对还原）
            raw_hdr = ["PointID", "X", "Y", "EdgeDist_mm"]
            for i, e in enumerate(experiments):
                ename = str(e.get("name", f"Exp {i + 1}"))
                raw_hdr.extend([f"{ename}_Pre", f"{ename}_Post"])
            raw_sheet: list[list[Any]] = [raw_hdr]
            for ri, (pid, xv, yv, ed) in enumerate(base_rows):
                rvals = [pid, xv, yv, ed]
                for exp in experiments:
                    pre_arr = exp.get("preValues") or []
                    post_arr = exp.get("postValues") or []
                    rvals.append(_to_number_or_str(pre_arr[ri] if ri < len(pre_arr) else ""))
                    rvals.append(_to_number_or_str(post_arr[ri] if ri < len(post_arr) else ""))
                raw_sheet.append(rvals)
            sheets.append(("Pre_Post原始数据", raw_sheet))

            # Sheet 2: 计算结果宽表（Post-Pre / Pre-Post / ER / DR，软剔除与缺测留空）
            res_hdr = ["PointID", "X", "Y", "EdgeDist_mm"] + [
                f"{e.get('name', f'Exp {i + 1}')}{f' ({unit})' if unit else ''}" for i, e in enumerate(experiments)
            ]
            res_sheet: list[list[Any]] = [res_hdr]
            pts_maps = [
                {p.point_id: p for p in pts}
                for pts in computed_points_by_exp
            ]
            for pid, xv, yv, ed in base_rows:
                rvals = [pid, xv, yv, ed]
                for pmap in pts_maps:
                    mp = pmap.get(pid)
                    if mp is not None and mp.status == PointStatus.VALID and mp.value is not None and math.isfinite(mp.value):
                        rvals.append(round(float(mp.value), 6))
                    else:
                        rvals.append("")
                res_sheet.append(rvals)
            sheets.append((f"计算结果_{diff_formula_label}", res_sheet))

        sheets.append(("统计汇总", summary_rows))
        write_xlsx_workbook(target, sheets)
        return {
            "output_path": str(target),
            "format": "xlsx",
            "sheet_names": [s[0] for s in sheets],
            "row_count": len(base_rows),
            "experiment_count": len(experiments),
        }

    # CSV 导出（UTF-8 BOM，Excel 双击打开不乱码）
    csv_lines: list[list[Any]] = []
    if not is_diff:
        csv_lines.append(["PointID", "X", "Y", "EdgeDist_mm"] + [str(e.get("name", f"Exp {i + 1}")) for i, e in enumerate(experiments)])
        for ri, (pid, xv, yv, ed) in enumerate(base_rows):
            row_vals = [pid, xv, yv, ed]
            for exp in experiments:
                vals = exp.get("values") or []
                row_vals.append(_to_number_or_str(vals[ri] if ri < len(vals) else ""))
            csv_lines.append(row_vals)
    else:
        hdr = ["PointID", "X", "Y", "EdgeDist_mm"]
        for i, e in enumerate(experiments):
            ename = str(e.get("name", f"Exp {i + 1}"))
            suffix = f"{diff_formula_label}{f'({unit})' if unit else ''}"
            hdr.extend([f"{ename}_Pre", f"{ename}_Post", f"{ename}_{suffix}"])
        csv_lines.append(hdr)
        pts_maps = [{p.point_id: p for p in pts} for pts in computed_points_by_exp]
        for ri, (pid, xv, yv, ed) in enumerate(base_rows):
            row_vals = [pid, xv, yv, ed]
            for exp, pmap in zip(experiments, pts_maps):
                pre_arr = exp.get("preValues") or []
                post_arr = exp.get("postValues") or []
                row_vals.append(_to_number_or_str(pre_arr[ri] if ri < len(pre_arr) else ""))
                row_vals.append(_to_number_or_str(post_arr[ri] if ri < len(post_arr) else ""))
                mp = pmap.get(pid)
                if mp is not None and mp.status == PointStatus.VALID and mp.value is not None and math.isfinite(mp.value):
                    row_vals.append(round(float(mp.value), 6))
                else:
                    row_vals.append("")
            csv_lines.append(row_vals)

    import io as _io

    buf = _io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerows(csv_lines)
    atomic_write_text(target, buf.getvalue(), encoding="utf-8-sig")
    return {
        "output_path": str(target),
        "format": "csv",
        "sheet_names": [],
        "row_count": len(base_rows),
        "experiment_count": len(experiments),
    }
