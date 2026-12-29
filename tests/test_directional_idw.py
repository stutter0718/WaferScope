"""定向 IDW 插值、恒定场保护、确定性渲染与 stdio 桥接回归测试。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from waferscope_core.bridge import dispatch_request
from waferscope_core.directional_idw import (
    evaluate_directional_idw_grid,
    query_directional_idw_grid,
    render_wafer_classic_style,
)
from waferscope_core.models import MeasurementPoint, WaferGeometry
from waferscope_core.templates import generate_template


def test_directional_idw_constant_field_no_crash_and_exact_value(tmp_path: Path) -> None:
    """恒定场必须精确返回常数值且高清渲染零异常。"""
    geom = WaferGeometry(diameter_mm=200.0)
    pts = [
        MeasurementPoint("P1", 1, 0.0, 0.0, 100.0),
        MeasurementPoint("P2", 2, 60.0, 0.0, 100.0),
        MeasurementPoint("P3", 3, -60.0, 0.0, 100.0),
        MeasurementPoint("P4", 4, 0.0, 60.0, 100.0),
    ]
    grid = evaluate_directional_idw_grid(geom, pts, density="Normal")
    assert np.allclose(grid.z, 100.0, atol=1e-12)
    _, _, val = query_directional_idw_grid(grid, 25.0, -15.0)
    assert val == pytest.approx(100.0, abs=1e-12)

    out_png = tmp_path / "const_field.png"
    res = render_wafer_classic_style(geom, pts, out_png, density="Normal", unit="nm", decimals=1)
    assert res.is_constant_field is True
    assert out_png.is_file() and out_png.stat().st_size > 2000


def test_directional_idw_deterministic_rendering_and_modes(tmp_path: Path) -> None:
    """同一输入连续渲染两次必须字节级完全确定，且支持全部三种视图模式。"""
    geom = WaferGeometry(diameter_mm=200.0)
    tpl = generate_template("49pt", diameter_mm=200.0, edge_exclusion_mm=3.0)
    pts = [
        MeasurementPoint(p.point_id, p.order, p.x_mm, p.y_mm, 500.0 + 0.04 * p.x_mm - 0.02 * p.y_mm)
        for p in tpl.points
    ]
    p1 = tmp_path / "det1.png"
    p2 = tmp_path / "det2.png"
    render_wafer_classic_style(geom, pts, p1, view_mode="Color Contour", density="Low")
    render_wafer_classic_style(geom, pts, p2, view_mode="Color Contour", density="Low")
    assert hashlib.sha256(p1.read_bytes()).hexdigest() == hashlib.sha256(p2.read_bytes()).hexdigest()

    for vm in ("Color Gradient", "Sites Value"):
        out = tmp_path / f"{vm.replace(' ', '_').lower()}.png"
        render_wafer_classic_style(geom, pts, out, view_mode=vm, density="Low")
        assert out.is_file() and out.stat().st_size > 2000


def test_bridge_ping_and_compute_batch_directional_idw() -> None:
    """stdio 桥接核心 ping 与 directional_idw 批量计算端到端通过。"""
    r_ping = dispatch_request({"request_id": "1", "command": "ping", "payload": {}})
    assert r_ping["ok"] is True
    assert "directional_idw" in r_ping["data"]["methods"]

    tpl = generate_template("9pt", diameter_mm=200.0)
    pts = [
        {"point_id": p.point_id, "order": p.order, "x_mm": p.x_mm, "y_mm": p.y_mm, "value": 505.0 + i * 0.5}
        for i, p in enumerate(tpl.points)
    ]
    r_batch = dispatch_request(
        {
            "request_id": "2",
            "command": "compute_batch",
            "payload": {
                "geometry": {"diameter_mm": 200.0},
                "method": "directional_idw",
                "density": "Normal",
                "experiments": [{"id": "E1", "name": "W01", "points": pts}],
            },
        }
    )
    assert r_batch["ok"] is True
    assert r_batch["data"]["results"][0]["ok"] is True
    assert r_batch["data"]["results"][0]["stats"]["n"] == 9
