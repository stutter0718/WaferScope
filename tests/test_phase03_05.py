"""Phase 03–05 核心功能回归测试：点位模板、工艺派生/单位换算、多口径统计、差值图、XLSX 导入与批量导出。"""

from __future__ import annotations

import csv
import math
from pathlib import Path
import zipfile

import pytest

from waferscope_core import (
    MeasurementPoint,
    PointStatus,
    TEMPLATE_IDS,
    ValidationError,
    WaferGeometry,
    compute_extended_process_stats,
    convert_thickness,
    derive_removal_or_etch_rate,
    derive_wafer_difference,
    generate_template,
    parse_tabular_file,
    render_batch_contact_sheet,
)
from waferscope_core.bridge import dispatch_request


# ---------------------------------------------------------------------------
# Phase 03: 标准点位模板与纯标准库 XLSX/CSV 导入
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "tpl_id,expected_n",
    [
        ("5pt", 5),
        ("9pt", 9),
        ("13pt", 13),
        ("25pt", 25),
        ("49pt", 49),
        ("81pt", 81),
        ("121pt", 121),
        ("cardinal_4pt", 4),
    ],
)
def test_phase03_all_standard_templates(tpl_id: str, expected_n: int) -> None:
    tpl = generate_template(tpl_id, diameter_mm=200.0, edge_exclusion_mm=3.0)
    assert len(tpl.points) == expected_n
    assert len({p.point_id for p in tpl.points}) == expected_n
    for pt in tpl.points:
        assert math.hypot(pt.x_mm, pt.y_mm) <= 100.0 + 1e-6


def _write_minimal_xlsx(path: Path, rows: list[list[str | float]]) -> None:
    """用标准库构造合法最小 .xlsx 文件（无第三方依赖）。"""
    shared: list[str] = []
    shared_idx: dict[str, int] = {}

    def s_id(text: str) -> int:
        if text not in shared_idx:
            shared_idx[text] = len(shared)
            shared.append(text)
        return shared_idx[text]

    def col_name(c: int) -> str:
        s = ""
        n = c + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            s = chr(ord("A") + rem) + s
        return s

    row_xml_parts = []
    for r_i, row in enumerate(rows, start=1):
        cells = []
        for c_i, val in enumerate(row):
            ref = f"{col_name(c_i)}{r_i}"
            if isinstance(val, (int, float)):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            elif val != "":
                cells.append(f'<c r="{ref}" t="s"><v>{s_id(str(val))}</v></c>')
        row_xml_parts.append(f'<row r="{r_i}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{t}</t></si>" for t in shared)
        + "</sst>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        zf.writestr("xl/sharedStrings.xml", ss_xml)


def test_phase03_import_xlsx_and_wide_csv(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "doe_input.xlsx"
    _write_minimal_xlsx(
        xlsx_path,
        [
            ["point_id", "x_mm", "y_mm", "Pre_THK", "Post_THK"],
            ["P1", 0.0, 0.0, 1000.0, 880.0],
            ["P2", 50.0, 0.0, 1010.0, 890.0],
            ["P3", -50.0, 0.0, 990.0, ""],
        ],
    )
    parsed = parse_tabular_file(xlsx_path)
    assert parsed["format"] == "wide_table"
    assert len(parsed["rows"]) == 3
    assert [e["name"] for e in parsed["experiments"]] == ["Pre_THK", "Post_THK"]
    assert parsed["experiments"][1]["values"][2] == ""  # 缺失值严禁静默填 0


# ---------------------------------------------------------------------------
# Phase 04: 单位换算、Pre/Post 去除量与刻蚀速率、零时间拦截与负去除量标记
# ---------------------------------------------------------------------------
def test_phase04_unit_consistency_removal_and_etch_rate() -> None:
    # 1 μm = 1000 nm = 10000 Å
    assert convert_thickness(1.0, "um", "nm") == pytest.approx(1000.0, abs=1e-12)
    assert convert_thickness(1000.0, "A", "nm") == pytest.approx(100.0, abs=1e-12)

    pre = [
        MeasurementPoint("P1", 1, 0.0, 0.0, 10000.0),   # 1000 nm (in Å)
        MeasurementPoint("P2", 2, 50.0, 0.0, 10500.0),  # 1050 nm
        MeasurementPoint("P3", 3, -50.0, 0.0, 9000.0),  # 900 nm (will be negative removal)
        MeasurementPoint("P4", 4, 0.0, 50.0, None, status=PointStatus.MISSING),
    ]
    post = [
        MeasurementPoint("P1", 1, 0.0, 0.0, 0.88),      # 880 nm (in μm) -> removal = 120 nm
        MeasurementPoint("P2", 2, 50.0, 0.0, 0.90),     # 900 nm -> removal = 150 nm
        MeasurementPoint("P3", 3, -50.0, 0.0, 0.91),    # 910 nm -> removal = -10 nm
        MeasurementPoint("P4", 4, 0.0, 50.0, 0.85),
    ]

    # 120 nm in 2 min (120 s) => 1.0 nm/s == 60.0 nm/min == 600.0 Å/min
    r_nms = derive_removal_or_etch_rate(
        pre, post, mode="etch_rate", pre_unit="A", post_unit="um", output_unit="nm/s", process_time=120.0, time_unit="s"
    )
    r_nmmin = derive_removal_or_etch_rate(
        pre, post, mode="etch_rate", pre_unit="A", post_unit="um", output_unit="nm/min", process_time=2.0, time_unit="min"
    )
    assert r_nms.points[0].value == pytest.approx(1.0, abs=1e-12)
    assert r_nmmin.points[0].value == pytest.approx(60.0, abs=1e-12)
    assert r_nms.points[1].value == pytest.approx(1.25, abs=1e-12)
    assert r_nms.points[2].value == pytest.approx(-10.0 / 120.0, abs=1e-12)
    assert r_nms.negative_removal_ids == ("P3",)
    assert r_nms.points[3].status == PointStatus.MISSING

    # 零时间或负时间必须显式报错
    for bad_t in (0.0, -5.0, float("nan")):
        with pytest.raises(ValidationError) as exc:
            derive_removal_or_etch_rate(pre, post, mode="etch_rate", output_unit="nm/min", process_time=bad_t, time_unit="s")
        assert any(i.code == "INVALID_PROCESS_TIME" for i in exc.value.issues)


def test_phase04_extended_nu_and_center_edge_stats() -> None:
    geom = WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=3.0)
    # 中心 (0,0)=110，外环 (80,0)=90, (-80,0)=90, (0,80)=90, (0,-80)=90
    pts = [
        MeasurementPoint("C", 1, 0.0, 0.0, 110.0),
        MeasurementPoint("E1", 2, 80.0, 0.0, 90.0),
        MeasurementPoint("E2", 3, -80.0, 0.0, 90.0),
        MeasurementPoint("E3", 4, 0.0, 80.0, 90.0),
        MeasurementPoint("E4", 5, 0.0, -80.0, 90.0),
    ]
    st = compute_extended_process_stats(geom, pts)
    assert st.n == 5
    assert st.mean == pytest.approx(94.0, abs=1e-12)
    assert st.nu_half_range_mean_pct == pytest.approx(100.0 * 20.0 / (2.0 * 94.0), abs=1e-9)
    assert st.nu_minmax_sum_pct == pytest.approx(100.0 * 20.0 / 200.0, abs=1e-9)
    assert st.center_mean == pytest.approx(110.0, abs=1e-12)
    assert st.edge_mean == pytest.approx(90.0, abs=1e-12)
    assert st.center_minus_edge == pytest.approx(20.0, abs=1e-12)

    # 缺外环样本时 Center-Edge 必须返回 None 而非 0
    st_no_edge = compute_extended_process_stats(geom, [pts[0], MeasurementPoint("M", 2, 20.0, 0.0, 100.0)])
    assert st_no_edge.center_minus_edge is None


# ---------------------------------------------------------------------------
# Phase 05: 双片差值 A - B 符号与批量导出（单图 + DOE 总拼图 + 汇总 CSV）
# ---------------------------------------------------------------------------
def test_phase05_diff_sign_and_batch_export(tmp_path: Path) -> None:
    tpl = generate_template("9pt", diameter_mm=200.0)
    a_pts = [MeasurementPoint(p.point_id, p.order, p.x_mm, p.y_mm, 100.0 + 0.05 * p.x_mm) for p in tpl.points]
    b_pts = [MeasurementPoint(p.point_id, p.order, p.x_mm, p.y_mm, 98.0 + 0.02 * p.x_mm) for p in tpl.points]

    d_ab = derive_wafer_difference(a_pts, b_pts)
    d_ba = derive_wafer_difference(b_pts, a_pts)
    for pa, pb in zip(d_ab.points, d_ba.points):
        assert pa.value == pytest.approx(-float(pb.value), abs=1e-12)

    # 通过 bridge 端到端测试 compute_diff 与 export_batch
    r_diff = dispatch_request(
        {
            "request_id": "d1",
            "command": "compute_diff",
            "payload": {
                "geometry": {"diameter_mm": 200.0},
                "left_name": "Wafer A",
                "right_name": "Wafer B",
                "left_points": [{"point_id": p.point_id, "order": p.order, "x_mm": p.x_mm, "y_mm": p.y_mm, "value": p.value} for p in a_pts],
                "right_points": [{"point_id": p.point_id, "order": p.order, "x_mm": p.x_mm, "y_mm": p.y_mm, "value": p.value} for p in b_pts],
            },
        }
    )
    assert r_diff["ok"] is True
    assert r_diff["data"]["direction"] == "A - B"
    assert r_diff["data"]["stats"]["mean"] == pytest.approx(2.0, abs=1e-6)

    out_dir = tmp_path / "batch_out"
    r_exp = dispatch_request(
        {
            "request_id": "b1",
            "command": "export_batch",
            "payload": {
                "geometry": {"diameter_mm": 200.0},
                "output_dir": str(out_dir),
                "method": "directional_idw",
                "density": "Normal",
                "scale_mode": "unified",
                "unit": "nm",
                "experiments": [
                    {"id": "E1", "name": "Exp A", "points": [{"point_id": p.point_id, "order": p.order, "x_mm": p.x_mm, "y_mm": p.y_mm, "value": p.value} for p in a_pts]},
                    {"id": "E2", "name": "Exp B", "points": [{"point_id": p.point_id, "order": p.order, "x_mm": p.x_mm, "y_mm": p.y_mm, "value": p.value} for p in b_pts]},
                ],
            },
        }
    )
    assert r_exp["ok"] is True
    assert r_exp["data"]["exported_count"] == 2
    assert Path(r_exp["data"]["contact_sheet_path"]).is_file()
    summary_csv = Path(r_exp["data"]["summary_csv_path"])
    assert summary_csv.is_file()
    with summary_csv.open("r", encoding="utf-8-sig", newline="") as f:
        srows = list(csv.DictReader(f))
    assert len(srows) == 2 and srows[0]["experiment"] == "Exp A"
    assert srows[0]["excluded_count"] == "0"


def test_soft_exclude_outlier_propagation_end_to_end(tmp_path: Path) -> None:
    """手动软剔除异常点（status='excluded'）必须在批量计算、工艺派生、双片差值与批量导出中严格一致。"""
    tpl = generate_template("9pt", diameter_mm=200.0)
    # 制造 P1 为明显异常跳点（999.0），其余 8 点恒为 100.0
    exp_a_pts = []
    exp_b_pts = []
    for p in tpl.points:
        is_outlier = p.point_id == "P1"
        exp_a_pts.append(
            {
                "point_id": p.point_id,
                "order": p.order,
                "x_mm": p.x_mm,
                "y_mm": p.y_mm,
                "value": 999.0 if is_outlier else 100.0,
                "status": "excluded" if is_outlier else "valid",
                "reason": "manual_exclude" if is_outlier else "",
            }
        )
        exp_b_pts.append(
            {
                "point_id": p.point_id,
                "order": p.order,
                "x_mm": p.x_mm,
                "y_mm": p.y_mm,
                "value": 95.0,
                "status": "valid",
            }
        )

    # 1. compute_batch: 统计应精确为 n=8, mean=100.0, excluded_count=1，不受 999.0 污染
    r_batch = dispatch_request(
        {
            "request_id": "ex1",
            "command": "compute_batch",
            "payload": {
                "geometry": {"diameter_mm": 200.0},
                "method": "directional_idw",
                "density": "Low",
                "experiments": [{"id": "EA", "name": "OutlierWafer", "points": exp_a_pts}],
            },
        }
    )
    assert r_batch["ok"] is True
    res_a = r_batch["data"]["results"][0]
    assert res_a["ok"] is True
    assert res_a["stats"]["n"] == 8
    assert res_a["stats"]["excluded_count"] == 1
    assert res_a["stats"]["mean"] == pytest.approx(100.0, abs=1e-12)
    assert res_a["stats"]["vmax"] == pytest.approx(100.0, abs=1e-12)

    # 2. derive_process: P1 应保持 missing（value=None），其余 8 点为 100 - 95 = 5.0
    r_proc = dispatch_request(
        {
            "request_id": "ex2",
            "command": "derive_process",
            "payload": {
                "mode": "removal",
                "pre_points": exp_a_pts,
                "post_points": exp_b_pts,
                "pre_unit": "nm",
                "post_unit": "nm",
                "output_unit": "nm",
            },
        }
    )
    assert r_proc["ok"] is True
    by_id = {p["point_id"]: p for p in r_proc["data"]["points"]}
    assert by_id["P1"]["value"] is None and by_id["P1"]["status"] == "missing"
    assert by_id["P2"]["value"] == pytest.approx(5.0, abs=1e-12)

    # 3. compute_diff: 同点有效交集仅 8 点，Mean Δ = 5.0
    r_diff = dispatch_request(
        {
            "request_id": "ex3",
            "command": "compute_diff",
            "payload": {
                "geometry": {"diameter_mm": 200.0},
                "left_name": "A",
                "right_name": "B",
                "left_points": exp_a_pts,
                "right_points": exp_b_pts,
            },
        }
    )
    assert r_diff["ok"] is True
    assert r_diff["data"]["stats"]["n"] == 8
    assert r_diff["data"]["stats"]["mean"] == pytest.approx(5.0, abs=1e-12)

    # 4. export_batch: batch_summary.csv 如实记录 excluded_count=1、excluded_point_ids="P1" 与距边距离
    out_dir = tmp_path / "batch_excl"
    r_exp = dispatch_request(
        {
            "request_id": "ex4",
            "command": "export_batch",
            "payload": {
                "geometry": {"diameter_mm": 200.0, "edge_exclusion_mm": 3.0},
                "output_dir": str(out_dir),
                "experiments": [{"id": "EA", "name": "OutlierWafer", "points": exp_a_pts}],
            },
        }
    )
    assert r_exp["ok"] is True
    with Path(r_exp["data"]["summary_csv_path"]).open("r", encoding="utf-8-sig", newline="") as f:
        srows = list(csv.DictReader(f))
    assert srows[0]["n"] == "8"
    assert srows[0]["excluded_count"] == "1"
    assert srows[0]["excluded_point_ids"] == "P1"
    assert float(srows[0]["edge_exclusion_mm"]) == pytest.approx(3.0, abs=1e-6)
    expected_min_edge = min(100.0 - ((p.x_mm ** 2 + p.y_mm ** 2) ** 0.5) for p in tpl.points if p.point_id != "P1")
    assert float(srows[0]["min_edge_dist_mm"]) == pytest.approx(expected_min_edge, abs=1e-3)
