"""Phase 07 自动化验收测试：.waferscope 离线往返、原子断写恢复、迁移、自定义模板与离线 HTML 审计报告。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest

from waferscope_core.bridge import dispatch_request
from waferscope_core.custom_templates import (
    delete_custom_template,
    list_custom_templates,
    save_custom_template,
)
from waferscope_core.models import ValidationError
from waferscope_core.project_io import (
    PROJECT_FORMAT_ID,
    PROJECT_SCHEMA_VERSION,
    atomic_write_text,
    load_project_file,
    save_project_file,
)
from waferscope_core.templates import generate_template


def test_project_roundtrip_single_diff_excluded_and_manual_scale(tmp_path: Path) -> None:
    """离线往返测试：完整保留单片/差值双工作区、软剔除点、单片锁限与 ER 速率配置。"""
    proj_path = tmp_path / "doe_session.waferscope"
    state = {
        "workMode": "diff",
        "diffFormula": "er_pre_minus_post",
        "rateConfig": {"inputUnit": "A", "timeValue": 45, "timeUnit": "s", "outputUnit": "nm/min"},
        "method": "directional_idw",
        "density": "Normal",
        "viewMode": "Color Contour",
        "paletteMode": "classic9",
        "scaleMode": "independent",
        "unit": "",
        "decimals": 1,
        "showPoints": True,
        "showValues": True,
        "singleSnapshot": {
            "workMode": "single",
            "diameterMm": 200,
            "edgeExclusionMm": 3,
            "rows": [{"pointId": "P1", "xStr": "0", "yStr": "0"}],
            "experiments": [
                {
                    "id": "e1",
                    "name": "W01",
                    "values": ["100.5"],
                    "excludedPointIds": ["P1"],
                    "manualScale": {"min": 95.0, "max": 105.0},
                }
            ],
        },
        "diffSnapshot": {
            "workMode": "diff",
            "diameterMm": 300,
            "edgeExclusionMm": 5,
            "rows": [{"pointId": "P1", "xStr": "0", "yStr": "0"}],
            "experiments": [
                {
                    "id": "d1",
                    "name": "LotA-W01",
                    "values": [],
                    "preValues": ["1000.0"],
                    "postValues": ["880.0"],
                    "processTimeStr": "30",
                    "excludedPointIds": [],
                    "manualScale": {"min": 100.0, "max": 300.0},
                }
            ],
        },
    }

    r_save = dispatch_request({"request_id": "p1", "command": "save_project", "payload": {"file_path": str(proj_path), "state": state}})
    assert r_save["ok"] is True
    assert proj_path.is_file()
    assert r_save["data"]["schema_version"] == PROJECT_SCHEMA_VERSION

    r_load = dispatch_request({"request_id": "p2", "command": "load_project", "payload": {"file_path": str(proj_path)}})
    assert r_load["ok"] is True
    assert r_load["data"]["warnings"] == []
    assert r_load["data"]["state"] == state


def test_atomic_write_crash_recovery_preserves_previous_file(tmp_path: Path) -> None:
    """断写恢复测试：模拟写入中途异常中断，原 .waferscope 文件必须完好无损且不遗留 .tmp 垃圾文件。"""
    proj_path = tmp_path / "critical.waferscope"
    save_project_file(proj_path, {"workMode": "single", "marker": "v1_good"})
    before_bytes = proj_path.read_bytes()

    with mock.patch("waferscope_core.project_io.os.replace", side_effect=OSError("模拟断电")):
        with pytest.raises(OSError):
            atomic_write_text(proj_path, '{"corrupted": true}')

    # 原文件字节完全未受损，且无残留 .tmp 文件
    assert proj_path.read_bytes() == before_bytes
    assert list(tmp_path.glob("*.tmp")) == []
    loaded = load_project_file(proj_path)
    assert loaded["state"]["marker"] == "v1_good"


def test_project_schema_migration_and_corruption_handling(tmp_path: Path) -> None:
    """支持旧版 0.9 迁移，且对损坏 JSON 或未知未来主版本显式报错不崩溃。"""
    legacy_path = tmp_path / "legacy.waferscope"
    legacy_doc = {
        "format": PROJECT_FORMAT_ID,
        "schema_version": "0.9",
        "state": {"diameterMm": 200},
    }
    legacy_path.write_text(json.dumps(legacy_doc), encoding="utf-8")
    loaded = load_project_file(legacy_path)
    assert loaded["schema_version"] == PROJECT_SCHEMA_VERSION
    assert loaded["state"]["workMode"] == "single"
    assert any("迁移" in w for w in loaded["warnings"])

    bad_path = tmp_path / "bad.waferscope"
    bad_path.write_text("{truncated", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_project_file(bad_path)

    future_path = tmp_path / "future.waferscope"
    future_path.write_text(json.dumps({"format": PROJECT_FORMAT_ID, "schema_version": "9.9", "state": {}}), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_project_file(future_path)


def test_custom_template_crud_persistence(tmp_path: Path) -> None:
    """自定义点位模板持久化增删查改验证。"""
    store = tmp_path / "custom_templates.json"
    rows = [{"pointId": "P1", "xStr": "0", "yStr": "0"}, {"pointId": "P2", "xStr": "90", "yStr": "0"}]
    rec = save_custom_template("产线 2 点快检", 200.0, 5.0, rows, store_path=store)
    assert rec["point_count"] == 2
    items = list_custom_templates(store_path=store)
    assert len(items) == 1 and items[0]["name"] == "产线 2 点快检"

    # 同名保存覆盖不重复
    save_custom_template("产线 2 点快检", 300.0, 3.0, rows, store_path=store)
    items2 = list_custom_templates(store_path=store)
    assert len(items2) == 1 and items2[0]["diameter_mm"] == 300.0

    del_res = delete_custom_template(items2[0]["template_id"], store_path=store)
    assert del_res["deleted"] is True and del_res["remaining"] == 0


def test_offline_html_report_self_contained_and_recomputable(tmp_path: Path) -> None:
    """离线 HTML 审计报告自含无外链、含 Base64 高清图且关键统计与核心复算一致。"""
    tpl = generate_template("9pt", diameter_mm=200.0, edge_exclusion_mm=3.0)
    pts = [
        {"point_id": p.point_id, "order": p.order, "x_mm": p.x_mm, "y_mm": p.y_mm, "value": 100.0 + 0.05 * p.x_mm}
        for p in tpl.points
    ]
    out_html = tmp_path / "audit_report.html"
    resp = dispatch_request(
        {
            "request_id": "h1",
            "command": "export_html_report",
            "payload": {
                "geometry": {"diameter_mm": 200.0, "edge_exclusion_mm": 3.0},
                "output_path": str(out_html),
                "title": "DOE 离线验证报告",
                "unit": "nm",
                "decimals": 1,
                "experiments": [{"id": "E1", "name": "W01-Test", "points": pts}],
            },
        }
    )
    assert resp["ok"] is True
    assert out_html.is_file()
    content = out_html.read_text(encoding="utf-8")
    assert "data:image/png;base64," in content
    assert "http://" not in content and "https://" not in content
    assert "W01-Test" in content
    assert resp["data"]["records"][0]["mean"] == pytest.approx(100.0, abs=1e-6)


def test_export_tabular_xlsx_and_csv_single_mode_roundtrip(tmp_path: Path) -> None:
    """单片模式导出 .xlsx（原始数据 + 统计汇总）与 .csv，且导出文件可无损重新导回。"""
    import zipfile
    from waferscope_core.io_excel import parse_tabular_file

    rows = [
        {"pointId": "P1", "xStr": "0", "yStr": "0"},
        {"pointId": "P2", "xStr": "80", "yStr": "0"},
        {"pointId": "P3", "xStr": "0", "yStr": "80"},
    ]
    exp_payload = {
        "id": "e1",
        "name": "W01",
        "values": ["500.0", "510.0", ""],
        "points": [
            {"point_id": "P1", "order": 1, "x_mm": 0.0, "y_mm": 0.0, "value": 500.0, "status": "valid"},
            {"point_id": "P2", "order": 2, "x_mm": 80.0, "y_mm": 0.0, "value": 510.0, "status": "valid"},
            {"point_id": "P3", "order": 3, "x_mm": 0.0, "y_mm": 80.0, "value": None, "status": "missing"},
        ],
    }

    xlsx_path = tmp_path / "single_out.xlsx"
    r_xlsx = dispatch_request(
        {
            "request_id": "tx1",
            "command": "export_tabular",
            "payload": {
                "geometry": {"diameter_mm": 200.0, "edge_exclusion_mm": 3.0},
                "output_path": str(xlsx_path),
                "work_mode": "single",
                "unit": "nm",
                "rows": rows,
                "experiments": [exp_payload],
            },
        }
    )
    assert r_xlsx["ok"] is True
    assert r_xlsx["data"]["sheet_names"] == ["原始数据", "统计汇总"]
    assert xlsx_path.is_file()
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()
        assert "xl/worksheets/sheet2.xml" in zf.namelist()

    # 无损重新导回（EdgeDist_mm 辅助列自动跳过，空值不填 0）
    reimp = parse_tabular_file(xlsx_path)
    assert len(reimp["rows"]) == 3
    assert len(reimp["experiments"]) == 1
    assert reimp["experiments"][0]["name"] == "W01"
    assert reimp["experiments"][0]["values"] == ["500.0", "510.0", ""]

    csv_path = tmp_path / "single_out.csv"
    r_csv = dispatch_request(
        {
            "request_id": "tx2",
            "command": "export_tabular",
            "payload": {
                "geometry": {"diameter_mm": 200.0, "edge_exclusion_mm": 3.0},
                "output_path": str(csv_path),
                "work_mode": "single",
                "unit": "nm",
                "rows": rows,
                "experiments": [exp_payload],
            },
        }
    )
    assert r_csv["ok"] is True
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    reimp_csv = parse_tabular_file(csv_path)
    assert len(reimp_csv["experiments"]) == 1 and reimp_csv["experiments"][0]["values"] == ["500.0", "510.0", ""]


def test_export_tabular_xlsx_and_csv_diff_mode_with_excluded_point(tmp_path: Path) -> None:
    """差值模式（含软剔除点）导出 3 工作表 .xlsx（Pre/Post 原始 + 计算结果 + 统计汇总）与三联列 .csv。"""
    import csv as _csv
    import zipfile

    rows = [
        {"pointId": "P1", "xStr": "0", "yStr": "0"},
        {"pointId": "P2", "xStr": "100", "yStr": "0"},
        {"pointId": "P3", "xStr": "0", "yStr": "100"},
    ]
    exp_payload = {
        "id": "d1",
        "name": "Slot01",
        "values": [],
        "preValues": ["1000.0", "1000.0", "1000.0"],
        "postValues": ["1120.0", "1130.0", "1999.0"],
        "points": [
            {"point_id": "P1", "order": 1, "x_mm": 0.0, "y_mm": 0.0, "value": 120.0, "status": "valid"},
            {"point_id": "P2", "order": 2, "x_mm": 100.0, "y_mm": 0.0, "value": 130.0, "status": "valid"},
            {"point_id": "P3", "order": 3, "x_mm": 0.0, "y_mm": 100.0, "value": 999.0, "status": "excluded", "reason": "manual_exclude"},
        ],
    }

    xlsx_path = tmp_path / "diff_out.xlsx"
    r_xlsx = dispatch_request(
        {
            "request_id": "td1",
            "command": "export_tabular",
            "payload": {
                "geometry": {"diameter_mm": 300.0, "edge_exclusion_mm": 3.0},
                "output_path": str(xlsx_path),
                "work_mode": "diff",
                "diff_formula_label": "Post-Pre",
                "unit": "nm",
                "rows": rows,
                "experiments": [exp_payload],
            },
        }
    )
    assert r_xlsx["ok"] is True
    assert r_xlsx["data"]["sheet_names"] == ["Pre_Post原始数据", "计算结果_Post-Pre", "统计汇总"]
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        sheet2_xml = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
        sheet3_xml = zf.read("xl/worksheets/sheet3.xml").decode("utf-8")
        assert "120.0" in sheet2_xml and "130.0" in sheet2_xml and "999.0" not in sheet2_xml
        assert "125.0" in sheet3_xml and "P3" in sheet3_xml

    csv_path = tmp_path / "diff_out.csv"
    r_csv = dispatch_request(
        {
            "request_id": "td2",
            "command": "export_tabular",
            "payload": {
                "geometry": {"diameter_mm": 300.0, "edge_exclusion_mm": 3.0},
                "output_path": str(csv_path),
                "work_mode": "diff",
                "diff_formula_label": "ER",
                "unit": "nm/min",
                "rows": rows,
                "experiments": [exp_payload],
            },
        }
    )
    assert r_csv["ok"] is True
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        crows = list(_csv.reader(f))
    assert crows[0] == ["PointID", "X", "Y", "EdgeDist_mm", "Slot01_Pre", "Slot01_Post", "Slot01_ER(nm/min)"]
    assert crows[1][4:7] == ["1000.0", "1120.0", "120.0"]
    # 被软剔除的 P3 保留原始 Pre/Post，计算结果格留空不填 0
    assert crows[3][4:7] == ["1000.0", "1999.0", ""]


def test_nominal_edge_distance_filters_wafer_flat_recessed_points() -> None:
    """最外圈标称距边必须自动过滤 wafer flat/notch 附近向内缩进的测点。"""
    import math as _math
    from waferscope_core.geometry import estimate_nominal_edge_distance_mm
    from waferscope_core.models import MeasurementPoint, WaferGeometry

    geom = WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=5.0)
    pts: list[MeasurementPoint] = []
    # 20 个标准外圈点距边 5.0 mm (r=95.0)
    for k in range(20):
        ang = 2.0 * _math.pi * k / 24.0
        pts.append(MeasurementPoint(f"O{k}", k + 1, 95.0 * _math.cos(ang), 95.0 * _math.sin(ang), 500.0))
    # 4 个 wafer flat 附近内缩点距边 6.0 ~ 8.5 mm (r=94.0 ~ 91.5)
    for j, rad in enumerate((94.0, 93.0, 92.0, 91.5), start=1):
        pts.append(MeasurementPoint(f"F{j}", 20 + j, 0.0, -rad, 500.0))
    # 内圈与中心点
    pts.append(MeasurementPoint("C0", 25, 0.0, 0.0, 500.0))

    assert estimate_nominal_edge_distance_mm(geom, pts) == pytest.approx(5.0, abs=1e-3)
