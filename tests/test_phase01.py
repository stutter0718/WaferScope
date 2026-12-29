"""Phase 01 验收测试套件：覆盖 PHASE_01_PLAN.md V01–V07 及 建议增补矩阵。"""

from __future__ import annotations

import math
from pathlib import Path
import random

import numpy as np
import pytest

from waferscope_core import (
    DomainCode,
    MeasurementPoint,
    PointStatus,
    SupportCode,
    ValidationError,
    WaferGeometry,
    WaferInterpolator,
    build_grid_axes,
    classify_domain,
    compute_point_stats,
    render_wafer_2d,
    validate_geometry,
)
from waferscope_core.benchmarks import ANALYTIC_FIELDS, make_49pt_coords, make_points_from_field


# ---------------------------------------------------------------------------
# V01: 物理域、直径、平移圆心、排除带与非法参数校验
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("diameter", [100.0, 150.0, 200.0, 300.0, 125.5])
@pytest.mark.parametrize("edge_excl", [0.0, 3.0])
def test_v01_domain_classification_and_boundaries(diameter: float, edge_excl: float) -> None:
    cx, cy = 12.5, -7.5
    geom = WaferGeometry(diameter_mm=diameter, center_x_mm=cx, center_y_mm=cy, edge_exclusion_mm=edge_excl)
    r = diameter / 2.0
    ru = r - edge_excl

    # 精确边界探针：内侧、排除带等号、排除带内、片外圆周等号、片外
    probe_x = np.array([cx, cx + ru, cx + ru + 1e-4, cx + r, cx + r + 1e-4], dtype=np.float64)
    probe_y = np.array([cy, cy, cy, cy, cy], dtype=np.float64)
    dom = classify_domain(geom, probe_x, probe_y)

    assert dom[0] == DomainCode.USABLE_WAFER
    assert dom[1] == DomainCode.USABLE_WAFER  # 半径等号归入内侧
    if edge_excl > 0.0:
        assert dom[2] == DomainCode.EDGE_EXCLUSION
        assert dom[3] == DomainCode.EDGE_EXCLUSION
    else:
        assert dom[3] == DomainCode.USABLE_WAFER
    assert dom[4] == DomainCode.OUTSIDE_WAFER


@pytest.mark.parametrize("grid_size", [201, 401, 801])
def test_v01_grid_domain_matches_independent_distance(grid_size: int) -> None:
    geom = WaferGeometry(diameter_mm=200.0, center_x_mm=5.0, center_y_mm=-3.0, edge_exclusion_mm=4.0)
    x_ax, y_ax = build_grid_axes(geom, grid_size=grid_size)
    xx, yy = np.meshgrid(x_ax, y_ax)
    dom = classify_domain(geom, xx, yy)
    dist = np.hypot(xx - 5.0, yy + 3.0)

    assert np.array_equal(dom == DomainCode.OUTSIDE_WAFER, dist > 100.0 + 1e-12)
    assert np.array_equal(dom == DomainCode.USABLE_WAFER, dist <= 96.0 + 1e-12)
    assert np.array_equal(dom == DomainCode.EDGE_EXCLUSION, (dist > 96.0 + 1e-12) & (dist <= 100.0 + 1e-12))


@pytest.mark.parametrize(
    "bad_geom",
    [
        WaferGeometry(diameter_mm=0.0),
        WaferGeometry(diameter_mm=-200.0),
        WaferGeometry(diameter_mm=float("nan")),
        WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=-1.0),
        WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=100.0),
        WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=120.0),
        WaferGeometry(diameter_mm=200.0, x_direction=2),
    ],
)
def test_v01_invalid_geometry_raises(bad_geom: WaferGeometry) -> None:
    with pytest.raises(ValidationError):
        validate_geometry(bad_geom)


# ---------------------------------------------------------------------------
# V02: 常量 (0, 100, -50)、仿射平面 100+0.04x-0.02y、手算三角形重心与无覆盖区分
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("const_val", [0.0, 100.0, -50.0])
@pytest.mark.parametrize("method", ["linear", "nearest", "cubic", "rbf_tps"])
def test_v02_constant_fields_exact_and_exterior_blank(const_val: float, method: str) -> None:
    geom = WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=2.0)
    coords = make_49pt_coords(100.0, 0.7)
    pts = [
        MeasurementPoint(f"P{i+1}", i + 1, x, y, const_val)
        for i, (x, y) in enumerate(coords)
    ]
    grid = WaferInterpolator(geom, pts, method=method, extrapolate=False).evaluate_grid(grid_size=201)

    in_mask = grid.support_mask == SupportCode.INSIDE_HULL
    no_cov = grid.support_mask == SupportCode.NO_COVERAGE
    none_mask = grid.support_mask == SupportCode.NONE

    assert np.any(in_mask) and np.any(no_cov) and np.any(none_mask)
    assert np.max(np.abs(grid.z[in_mask] - const_val)) <= 1e-9
    # 凸包外与排除带默认零有限值，严格区别于有效 0.0
    assert not np.any(np.isfinite(grid.z[no_cov]))
    assert not np.any(np.isfinite(grid.z[none_mask]))


@pytest.mark.parametrize("method", ["linear", "cubic", "rbf_tps"])
def test_v02_affine_plane_on_asymmetric_12pt(method: str) -> None:
    """结合不对称 12 点验证候选插值算法在仿射平面上的数值精度。"""
    geom = WaferGeometry(diameter_mm=200.0)
    asym_xy = [
        (-63, -27), (-58, 34), (-26, -64), (-18, 62),
        (-23, -11), (-11, 21), (17, -24), (24, 14),
        (36, -56), (31, 58), (64, -21), (59, 29),
    ]
    pts = [
        MeasurementPoint(f"A{i+1}", i + 1, float(x), float(y), 100.0 + 0.04 * x - 0.02 * y)
        for i, (x, y) in enumerate(asym_xy)
    ]
    interp = WaferInterpolator(geom, pts, method=method, extrapolate=False)
    # 5 个凸包内探针 + 1 个凸包外探针 (80,0)
    probes = [(0.0, 0.0), (50.0, 0.0), (-50.0, 0.0), (0.0, 50.0), (0.0, -50.0), (80.0, 0.0)]
    qrs = interp.query_points(probes)
    for (x, y), qr in zip(probes[:5], qrs[:5]):
        z_true = 100.0 + 0.04 * x - 0.02 * y
        assert qr.support_code == SupportCode.INSIDE_HULL
        assert qr.value is not None
        assert abs(qr.value - z_true) <= 1e-9
    assert qrs[5].support_code == SupportCode.NO_COVERAGE
    assert qrs[5].value is None


def test_v02_hand_computed_triangle_barycenter() -> None:
    geom = WaferGeometry(diameter_mm=200.0)
    pts = [
        MeasurementPoint("T1", 1, -30.0, -10.0, 12.0),
        MeasurementPoint("T2", 2, 45.0, -20.0, 39.0),
        MeasurementPoint("T3", 3, 15.0, 50.0, 99.0),
    ]
    cx_tri = (-30.0 + 45.0 + 15.0) / 3.0
    cy_tri = (-10.0 - 20.0 + 50.0) / 3.0
    expected = (12.0 + 39.0 + 99.0) / 3.0
    qr = WaferInterpolator(geom, pts, method="linear").query_points([(cx_tri, cy_tri)])[0]
    assert qr.support_code == SupportCode.INSIDE_HULL
    assert qr.value is not None
    assert abs(qr.value - expected) <= 1e-12


# ---------------------------------------------------------------------------
# V03: 非线性场、非网格探针与线性无过冲约束
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("field_name", ["center_high", "center_low", "edge_high", "edge_low", "local_peak"])
def test_v03_linear_strictly_bounded_no_overshoot(field_name: str) -> None:
    geom = WaferGeometry(diameter_mm=200.0)
    pts = make_points_from_field(make_49pt_coords(100.0, 0.8), field_name, radius_mm=100.0)
    vals = [float(p.value) for p in pts]
    vmin, vmax = min(vals), max(vals)

    grid = WaferInterpolator(geom, pts, method="linear", extrapolate=False).evaluate_grid(grid_size=201)
    finite = grid.z[np.isfinite(grid.z)]
    assert float(np.min(finite)) >= vmin - 1e-9
    assert float(np.max(finite)) <= vmax + 1e-9


# ---------------------------------------------------------------------------
# V04: 噪声与留出试验（训练集重建凸包、区内区外分离）
# ---------------------------------------------------------------------------
def test_v04_outer_ring_holdout_rebuilds_hull_no_silent_zero() -> None:
    geom = WaferGeometry(diameter_mm=200.0)
    pts = make_points_from_field(make_49pt_coords(100.0, 0.8), "affine", radius_mm=100.0, noise_seed=42017)
    train = [p for p in pts if math.hypot(p.x_mm, p.y_mm) < 65.0]
    outer = [p for p in pts if math.hypot(p.x_mm, p.y_mm) >= 65.0]
    assert len(outer) > 0

    interp_off = WaferInterpolator(geom, train, method="linear", extrapolate=False)
    qrs_off = interp_off.query_points([(p.x_mm, p.y_mm) for p in outer])
    assert all(q.support_code == SupportCode.NO_COVERAGE and q.value is None for q in qrs_off)

    interp_on = WaferInterpolator(geom, train, method="linear", extrapolate=True, extrapolation_method="idw_positive")
    qrs_on = interp_on.query_points([(p.x_mm, p.y_mm) for p in outer])
    assert all(q.support_code == SupportCode.EXTRAPOLATED and q.value is not None for q in qrs_on)


# ---------------------------------------------------------------------------
# V05 + 增补: 退化与非法输入诊断，同格异点不合并
# ---------------------------------------------------------------------------
def test_v05_degenerate_and_invalid_inputs_rejected() -> None:
    geom = WaferGeometry(diameter_mm=200.0)

    # 空集
    with pytest.raises(ValidationError) as e_empty:
        WaferInterpolator(geom, [])
    assert any(i.code == "EMPTY_POINT_SET" for i in e_empty.value.issues)

    # 1 点 / 2 点
    with pytest.raises(ValidationError) as e_one:
        WaferInterpolator(geom, [MeasurementPoint("P1", 1, 0.0, 0.0, 100.0)])
    assert any(i.code == "INSUFFICIENT_POINTS" for i in e_one.value.issues)

    with pytest.raises(ValidationError) as e_two:
        WaferInterpolator(geom, [MeasurementPoint("P1", 1, 0.0, 0.0, 100.0), MeasurementPoint("P2", 2, 10.0, 0.0, 101.0)])
    assert any(i.code == "INSUFFICIENT_POINTS" for i in e_two.value.issues)

    # 共线 / 近共线
    collinear = [
        MeasurementPoint("C1", 1, -20.0, -10.0, 100.0),
        MeasurementPoint("C2", 2, 0.0, 0.0, 101.0),
        MeasurementPoint("C3", 3, 20.0, 10.0, 102.0),
    ]
    with pytest.raises(ValidationError) as e_col:
        WaferInterpolator(geom, collinear)
    assert any(i.code == "COLLINEAR_OR_DEGENERATE" for i in e_col.value.issues)

    # 重复坐标冲突
    dup_conflict = [
        MeasurementPoint("D1", 1, 0.0, 0.0, 10.0),
        MeasurementPoint("D2", 2, 0.0, 0.0, 90.0),
        MeasurementPoint("D3", 3, 20.0, 0.0, 50.0),
        MeasurementPoint("D4", 4, 0.0, 20.0, 60.0),
    ]
    with pytest.raises(ValidationError) as e_dup:
        WaferInterpolator(geom, dup_conflict)
    assert any(i.code == "DUPLICATE_COORD_CONFLICT" and "D1" in (i.point_id or "") for i in e_dup.value.issues)

    # NaN / Inf / 片外点 / 全部缺失
    bad_nan = [
        MeasurementPoint("N1", 1, 0.0, 0.0, float("nan")),
        MeasurementPoint("N2", 2, 10.0, 0.0, 100.0),
        MeasurementPoint("N3", 3, 0.0, 10.0, 100.0),
    ]
    with pytest.raises(ValidationError) as e_nan:
        WaferInterpolator(geom, bad_nan)
    assert any(i.code == "NON_FINITE_VALUE" and i.point_id == "N1" for i in e_nan.value.issues)

    out_wafer = [
        MeasurementPoint("O1", 1, 105.0, 0.0, 100.0),
        MeasurementPoint("O2", 2, 0.0, 0.0, 100.0),
        MeasurementPoint("O3", 3, 0.0, 10.0, 100.0),
    ]
    with pytest.raises(ValidationError) as e_out:
        WaferInterpolator(geom, out_wafer)
    assert any(i.code == "OUT_OF_WAFER_POINT" and i.point_id == "O1" for i in e_out.value.issues)

    all_missing = [
        MeasurementPoint("M1", 1, 0.0, 0.0, None, status=PointStatus.MISSING),
        MeasurementPoint("M2", 2, 10.0, 0.0, None, status=PointStatus.MISSING),
        MeasurementPoint("M3", 3, 0.0, 10.0, None, status=PointStatus.MISSING),
    ]
    with pytest.raises(ValidationError) as e_miss:
        WaferInterpolator(geom, all_missing)
    assert any(i.code == "ALL_POINTS_MISSING_OR_INVALID" for i in e_miss.value.issues)


def test_same_cell_distinct_points_not_merged_and_order_invariant() -> None:
    """相距近的合法不同点绝不因网格分辨率被合并，且逆序输入结果一致。"""
    geom = WaferGeometry(diameter_mm=200.0)
    pts = [
        MeasurementPoint("S1", 1, 0.25, 0.25, 10.0),
        MeasurementPoint("S2", 2, 1.75, 1.75, 90.0),
        MeasurementPoint("S3", 3, -30.0, -20.0, 35.0),
        MeasurementPoint("S4", 4, 25.0, -15.0, 55.0),
    ]
    pts_rev = list(reversed(pts))

    interp_a = WaferInterpolator(geom, pts, method="linear")
    interp_b = WaferInterpolator(geom, pts_rev, method="linear")

    probes = [(0.25, 0.25), (1.75, 1.75), (1.0, 1.0), (0.0, -5.0)]
    qa = interp_a.query_points(probes)
    qb = interp_b.query_points(probes)

    assert abs(qa[0].value - 10.0) <= 1e-12 and qa[0].source == "measured"
    assert abs(qa[1].value - 90.0) <= 1e-12 and qa[1].source == "measured"
    for a, b in zip(qa, qb):
        assert a.value == pytest.approx(b.value, abs=1e-12)
        assert a.support_code == b.support_code


# ---------------------------------------------------------------------------
# V06 + 增补: 坐标变换、打乱顺序、固定物理查询分辨率无关、统计完全隔离
# ---------------------------------------------------------------------------
def test_v06_physical_query_invariant_across_resolutions_and_shuffling() -> None:
    """直接规避 边界缺陷：固定物理查询与点级统计完全不随显示网格分辨率、外推开关或输入行序变化。"""
    geom = WaferGeometry(diameter_mm=200.0)
    pts = make_points_from_field(make_49pt_coords(100.0, 0.8), "local_peak", radius_mm=100.0)
    shuffled = list(pts)
    random.Random(2026).shuffle(shuffled)

    interp1 = WaferInterpolator(geom, pts, method="linear", extrapolate=False)
    interp2 = WaferInterpolator(geom, shuffled, method="linear", extrapolate=False)
    interp_ext = WaferInterpolator(geom, pts, method="linear", extrapolate=True, extrapolation_method="idw_positive")

    g201 = interp1.evaluate_grid(201)
    g401 = interp1.evaluate_grid(401)
    g801 = interp1.evaluate_grid(801)
    g_ext = interp_ext.evaluate_grid(401)

    # 点级统计在任何网格与外推开关下完全恒等
    for g in (g201, g401, g801, g_ext):
        assert g.point_stats.mean == pytest.approx(interp1.point_stats.mean, abs=1e-15)
        assert g.point_stats.sd_sample == pytest.approx(interp1.point_stats.sd_sample, abs=1e-15)
        assert g.point_stats.n == 49

    # 固定物理点多次查询完全稳定且与打乱行序一致
    probes = [(0.0, 0.0), (15.3, -22.7), (41.2, 8.9), (-33.5, 19.1)]
    q1 = interp1.query_points(probes)
    q1_repeat = interp1.query_points(probes)
    q2 = interp2.query_points(probes)
    for a, ar, b in zip(q1, q1_repeat, q2):
        assert a.value == ar.value
        assert a.value == pytest.approx(b.value, abs=1e-12)


def test_v06_mirror_and_90deg_rotation_physical_consistency() -> None:
    pts = make_points_from_field(make_49pt_coords(100.0, 0.8), "affine", radius_mm=100.0)
    g_base = WaferGeometry(diameter_mm=200.0)
    g_mirror = WaferGeometry(diameter_mm=200.0, x_direction=-1)
    g_rot90 = WaferGeometry(diameter_mm=200.0, rotation_deg=90.0)

    i_base = WaferInterpolator(g_base, pts, method="linear")
    i_mirror = WaferInterpolator(g_mirror, pts, method="linear")
    i_rot90 = WaferInterpolator(g_rot90, pts, method="linear")

    # 原始输入点 (30, 15) 镜像后位于 (-30, 15)，逆时针旋转 90° 后位于 (-15, 30)
    v_base = i_base.query_points([(30.0, 15.0)], already_canonical=True)[0].value
    v_mir = i_mirror.query_points([(-30.0, 15.0)], already_canonical=True)[0].value
    v_rot = i_rot90.query_points([(-15.0, 30.0)], already_canonical=True)[0].value

    assert v_base == pytest.approx(v_mir, abs=1e-10)
    assert v_base == pytest.approx(v_rot, abs=1e-10)
    assert i_base.point_stats.mean == pytest.approx(i_rot90.point_stats.mean, abs=1e-15)


# ---------------------------------------------------------------------------
# V07: 离线 2D 参考图、恒定场零跨度安全（规避 边界缺陷）、锁限截断统计与外推隔离
# ---------------------------------------------------------------------------
def test_v07_rendering_constant_field_clipping_and_extrapolation(tmp_path: Path) -> None:
    geom = WaferGeometry(diameter_mm=200.0, edge_exclusion_mm=3.0)
    coords = make_49pt_coords(100.0, 0.8)

    # 1. 恒定场渲染不崩溃且明确标记恒定场（规避 边界缺陷）
    pts_const = make_points_from_field(coords, "const_100", radius_mm=100.0)
    g_const = WaferInterpolator(geom, pts_const, method="linear", extrapolate=False).evaluate_grid(201)
    r_const = render_wafer_2d(g_const, pts_const, tmp_path / "const.png")
    assert r_const.output_path.is_file() and r_const.output_path.stat().st_size > 1000
    assert r_const.is_constant_field is True
    assert r_const.vmin_used < 100.0 < r_const.vmax_used
    assert r_const.extrapolated_node_count == 0
    assert r_const.no_coverage_node_count > 0

    # 2. 手动锁色限报告截断节点数，且不改变点级统计；开启有限外推可识别且不入统计
    pts_local = make_points_from_field(coords, "local_peak", radius_mm=100.0)
    g_ext = WaferInterpolator(
        geom, pts_local, method="linear", extrapolate=True, max_extrapolation_mm=12.0, extrapolation_method="idw_positive"
    ).evaluate_grid(201)
    r_ext = render_wafer_2d(g_ext, pts_local, tmp_path / "ext.png", vmin=100.05, vmax=101.0)
    assert r_ext.output_path.is_file()
    assert r_ext.clipped_low_count > 0 and r_ext.clipped_high_count > 0
    assert r_ext.extrapolated_node_count > 0
    assert g_ext.point_stats.n == 49
    assert g_ext.point_stats.vmax == pytest.approx(max(float(p.value) for p in pts_local), abs=1e-12)


def test_stats_zero_mean_and_single_sample_protection() -> None:
    """验证零均值、负均值与单点统计保护，绝不除零崩溃。"""
    s_zero = compute_point_stats(
        [MeasurementPoint("Z1", 1, -10.0, 0.0, -5.0), MeasurementPoint("Z2", 2, 10.0, 0.0, 5.0)]
    )
    assert s_zero.mean == 0.0
    assert s_zero.sigma3_pct is None and s_zero.range_pct is None
    assert any(d.code == "ZERO_MEAN_DENOMINATOR" for d in s_zero.diagnostics)

    s_one = compute_point_stats([MeasurementPoint("S1", 1, 0.0, 0.0, 42.0)])
    assert s_one.n == 1 and s_one.sd_sample is None and s_one.sigma3 is None
