import React, { useEffect, useMemo, useRef, useState } from "react";
import type {
  GridDensity,
  DecodedWaferResult,
  DiffFormula,
  InterpMethod,
  ManualScaleLimit,
  PaletteMode,
  ViewMode,
  WorkMode,
} from "../types";
import { drawWaferIntoRect, renderCompositeToDataUrl } from "../waferCanvas";
import { estimateNominalEdgeDistanceMm, getDiffFormulaLabel, isRateFormula } from "../payload";

interface WaferInspectorModalProps {
  wafer: DecodedWaferResult;
  workMode?: WorkMode;
  diffFormula?: DiffFormula;
  diameterMm: number;
  edgeExclusionMm?: number;
  method: InterpMethod;
  density: GridDensity;
  viewMode: ViewMode;
  paletteMode: PaletteMode;
  vmin: number;
  vmax: number;
  showPoints: boolean;
  showValues: boolean;
  decimals: number;
  unit: string;
  onSetManualScale: (expId: string, scale: ManualScaleLimit | null) => void;
  onToggleExcludePoint: (expId: string, pointId: string) => void;
  onRestoreAllExcluded: (expId: string) => void;
  onClose: () => void;
  onToast: (msg: string) => void;
}

interface HitPoint {
  pointId: string;
  x: number;
  y: number;
  value: number | null;
  preValue?: number | null;
  postValue?: number | null;
  excluded: boolean;
}

const BIG_SIZE = 440;
const SNAP_RADIUS_PX = 13;

export const WaferInspectorModal: React.FC<WaferInspectorModalProps> = ({
  wafer,
  workMode = "single",
  diffFormula = "post_minus_pre",
  diameterMm,
  edgeExclusionMm = 0,
  method,
  density,
  viewMode,
  paletteMode,
  vmin,
  vmax,
  showPoints,
  showValues,
  decimals,
  unit,
  onSetManualScale,
  onToggleExcludePoint,
  onRestoreAllExcluded,
  onClose,
  onToast,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const baseCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const [hoverInfo, setHoverInfo] = useState<string>("移动鼠标读取坐标与估值；双击任意测点可剔除或恢复");
  const [hoveredPointId, setHoveredPointId] = useState<string | null>(null);
  const [highlightOutliers, setHighlightOutliers] = useState(true);
  const isLocked = Boolean(wafer.manualScale);
  const [lockMinStr, setLockMinStr] = useState<string>(() =>
    (wafer.manualScale?.min ?? vmin).toFixed(decimals)
  );
  const [lockMaxStr, setLockMaxStr] = useState<string>(() =>
    (wafer.manualScale?.max ?? vmax).toFixed(decimals)
  );

  useEffect(() => {
    setLockMinStr((wafer.manualScale?.min ?? vmin).toFixed(decimals));
    setLockMaxStr((wafer.manualScale?.max ?? vmax).toFixed(decimals));
  }, [wafer.id, wafer.manualScale?.min, wafer.manualScale?.max, vmin, vmax, decimals]);

  const applyManualScale = () => {
    const lo = Number(lockMinStr);
    const hi = Number(lockMaxStr);
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
      onToast("上下限必须为有效数字");
      return;
    }
    if (lo > hi) {
      onToast("下限不能大于上限");
      return;
    }
    onSetManualScale(wafer.id, { min: lo, max: hi });
  };

  const excludedPoints = wafer.excludedPoints ?? [];

  // 仅作视觉提示的疑似离群点（|v - Mean| > 3σ），绝不自动删点
  const suspectedOutliers = useMemo(() => {
    const st = wafer.stats;
    if (st.n < 4 || st.mean === null || st.sd_sample === null || st.sd_sample <= 1e-12) {
      return [] as Array<{ pointId: string; value: number; zScore: number }>;
    }
    const list: Array<{ pointId: string; value: number; zScore: number }> = [];
    for (const pt of wafer.points) {
      const z = Math.abs(pt.value - st.mean) / st.sd_sample;
      if (z > 3.0) {
        list.push({ pointId: pt.pointId, value: pt.value, zScore: z });
      }
    }
    list.sort((a, b) => b.zScore - a.zScore);
    return list;
  }, [wafer.points, wafer.stats]);

  const outlierIdSet = useMemo(() => {
    if (!highlightOutliers) return undefined;
    return new Set(suspectedOutliers.map((o) => o.pointId));
  }, [highlightOutliers, suspectedOutliers]);

  const findNearestPoint = (mx: number, my: number): HitPoint | null => {
    const cx = BIG_SIZE / 2;
    const cy = BIG_SIZE / 2;
    const rPx = BIG_SIZE * 0.475;
    const scalePxPerMm = rPx / (diameterMm / 2);

    let best: HitPoint | null = null;
    let bestDist = SNAP_RADIUS_PX;

    for (const pt of wafer.points) {
      const px = cx + pt.x * scalePxPerMm;
      const py = cy - pt.y * scalePxPerMm;
      const d = Math.hypot(mx - px, my - py);
      if (d <= bestDist) {
        bestDist = d;
        best = {
          pointId: pt.pointId,
          x: pt.x,
          y: pt.y,
          value: pt.value,
          preValue: pt.preValue,
          postValue: pt.postValue,
          excluded: false,
        };
      }
    }
    for (const ep of excludedPoints) {
      const px = cx + ep.x * scalePxPerMm;
      const py = cy - ep.y * scalePxPerMm;
      const d = Math.hypot(mx - px, my - py);
      if (d <= bestDist) {
        bestDist = d;
        best = {
          pointId: ep.pointId,
          x: ep.x,
          y: ep.y,
          value: ep.value,
          preValue: ep.preValue,
          postValue: ep.postValue,
          excluded: true,
        };
      }
    }
    return best;
  };

  const edgeMetrics = useMemo(() => {
    const rMm = diameterMm / 2;
    const minEdge = estimateNominalEdgeDistanceMm(wafer.points, diameterMm);
    let insideEeCount = 0;
    for (const pt of wafer.points) {
      const ed = rMm - Math.hypot(pt.x, pt.y);
      if (edgeExclusionMm > 0 && ed < edgeExclusionMm - 1e-6) {
        insideEeCount++;
      }
    }
    return { minEdge, insideEeCount };
  }, [wafer.points, diameterMm, edgeExclusionMm]);

  // 1. 仅在数据/渲染参数变化时重绘离屏晶圆底图，避免鼠标悬停反复重算插值栅格导致闪烁
  useEffect(() => {
    if (!wafer.ok) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetPx = Math.round(BIG_SIZE * dpr);
    let base = baseCanvasRef.current;
    if (!base) {
      base = document.createElement("canvas");
      baseCanvasRef.current = base;
    }
    if (base.width !== targetPx || base.height !== targetPx) {
      base.width = targetPx;
      base.height = targetPx;
    }
    const bctx = base.getContext("2d");
    if (!bctx) return;
    bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    bctx.clearRect(0, 0, BIG_SIZE, BIG_SIZE);
    drawWaferIntoRect(bctx, wafer, 0, 0, BIG_SIZE, {
      diameterMm,
      edgeExclusionMm,
      viewMode,
      paletteMode,
      vmin,
      vmax,
      showPoints,
      showValues,
      decimals,
      showExcludedMarkers: true,
      hoveredPointId: null,
      outlierPointIds: outlierIdSet,
    });
  }, [wafer, diameterMm, edgeExclusionMm, viewMode, paletteMode, vmin, vmax, showPoints, showValues, decimals, outlierIdSet]);

  // 2. 悬停高亮层轻量合成（不重置 canvas.width，零白帧、零闪烁）
  useEffect(() => {
    const canvas = canvasRef.current;
    const base = baseCanvasRef.current;
    if (!canvas || !base || !wafer.ok) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetPx = Math.round(BIG_SIZE * dpr);
    if (canvas.width !== targetPx || canvas.height !== targetPx) {
      canvas.width = targetPx;
      canvas.height = targetPx;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, BIG_SIZE, BIG_SIZE);
    ctx.drawImage(base, 0, 0, BIG_SIZE, BIG_SIZE);

    if (hoveredPointId) {
      const cx = BIG_SIZE / 2;
      const cy = BIG_SIZE / 2;
      const rPx = BIG_SIZE * 0.475;
      const scalePxPerMm = rPx / (diameterMm / 2);
      const validHit = wafer.points.find((p) => p.pointId === hoveredPointId);
      if (validHit) {
        const px = cx + validHit.x * scalePxPerMm;
        const py = cy - validHit.y * scalePxPerMm;
        const dotR = viewMode === "Sites Value" ? Math.max(3.5, BIG_SIZE * 0.015) : Math.max(2.2, BIG_SIZE * 0.009);
        ctx.save();
        ctx.beginPath();
        ctx.arc(px, py, dotR + 6.5, 0, Math.PI * 2);
        ctx.strokeStyle = "#1D4ED8";
        ctx.lineWidth = 2.2;
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(px, py, dotR + 8.5, 0, Math.PI * 2);
        ctx.strokeStyle = "rgba(255,255,255,0.9)";
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.restore();
      } else {
        const exHit = excludedPoints.find((ep) => ep.pointId === hoveredPointId);
        if (exHit) {
          const px = cx + exHit.x * scalePxPerMm;
          const py = cy - exHit.y * scalePxPerMm;
          const crossR = Math.max(4.2, BIG_SIZE * 0.012);
          ctx.save();
          ctx.beginPath();
          ctx.arc(px, py, crossR + 3.5, 0, Math.PI * 2);
          ctx.fillStyle = "rgba(254, 243, 199, 0.92)";
          ctx.fill();
          ctx.setLineDash([2.5, 2]);
          ctx.strokeStyle = "#D97706";
          ctx.lineWidth = 2.0;
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.moveTo(px - crossR * 0.72, py - crossR * 0.72);
          ctx.lineTo(px + crossR * 0.72, py + crossR * 0.72);
          ctx.moveTo(px + crossR * 0.72, py - crossR * 0.72);
          ctx.lineTo(px - crossR * 0.72, py + crossR * 0.72);
          ctx.strokeStyle = "#B45309";
          ctx.lineWidth = 2.0;
          ctx.stroke();
          ctx.restore();
        }
      }
    }
  }, [wafer, diameterMm, edgeExclusionMm, viewMode, paletteMode, vmin, vmax, showPoints, showValues, decimals, outlierIdSet, hoveredPointId, excludedPoints]);

  const handleMouseMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;

    const hit = findNearestPoint(mx, my);
    if (hit) {
      setHoveredPointId(hit.pointId);
      const valStr = hit.value === null ? "N/A" : `${hit.value.toFixed(decimals)}${unit ? " " + unit : ""}`;
      const hitEdge = diameterMm / 2 - Math.hypot(hit.x, hit.y);
      const prePostExtra =
        workMode === "diff" &&
        hit.preValue !== null &&
        hit.preValue !== undefined &&
        hit.postValue !== null &&
        hit.postValue !== undefined
          ? ` | Pre=${hit.preValue.toFixed(decimals)}, Post=${hit.postValue.toFixed(decimals)}`
          : "";
      const metricTag =
        workMode === "diff"
          ? isRateFormula(diffFormula)
            ? diffFormula === "er_pre_minus_post"
              ? "ER="
              : "DR="
            : "Δ="
          : "";
      if (hit.excluded) {
        setHoverInfo(`[已剔除] ${hit.pointId} (${hit.x.toFixed(1)}, ${hit.y.toFixed(1)}) | 距边=${hitEdge.toFixed(1)}mm${prePostExtra} | ${metricTag}${valStr} | 双击恢复`);
      } else {
        setHoverInfo(`测点 ${hit.pointId} (${hit.x.toFixed(1)}, ${hit.y.toFixed(1)}) | 距边=${hitEdge.toFixed(1)}mm${prePostExtra} | ${metricTag}${valStr} | 双击剔除`);
      }
      return;
    }

    if (hoveredPointId !== null) setHoveredPointId(null);

    const g = wafer.grid;
    if (!g) return;
    const cx = BIG_SIZE / 2;
    const cy = BIG_SIZE / 2;
    const rPx = BIG_SIZE * 0.475;
    const radiusMm = diameterMm / 2;

    const xMm = ((mx - cx) / rPx) * radiusMm;
    const yMm = ((cy - my) / rPx) * radiusMm;
    const rDist = Math.hypot(xMm, yMm);
    if (rDist > radiusMm) {
      setHoverInfo("晶圆外部");
      return;
    }
    const edgeDist = radiusMm - rDist;

    const fx = ((xMm - g.xMin) / (g.xMax - g.xMin)) * (g.nx - 1);
    const fy = ((yMm - g.yMin) / (g.yMax - g.yMin)) * (g.ny - 1);
    const ix = Math.max(0, Math.min(g.nx - 1, Math.round(fx)));
    const iy = Math.max(0, Math.min(g.ny - 1, Math.round(fy)));
    const val = g.z[iy * g.nx + ix];
    if (!Number.isFinite(val)) {
      setHoverInfo(`X=${xMm.toFixed(1)}, Y=${yMm.toFixed(1)} | R=${rDist.toFixed(1)}, 距边=${edgeDist.toFixed(1)}mm | 无覆盖`);
    } else {
      setHoverInfo(
        `X=${xMm.toFixed(1)}, Y=${yMm.toFixed(1)} | R=${rDist.toFixed(1)}, 距边=${edgeDist.toFixed(1)}mm | 估值=${val.toFixed(decimals)}${unit ? " " + unit : ""}`
      );
    }
  };

  const handleDoubleClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const hit = findNearestPoint(mx, my);
    if (!hit) return;

    if (!hit.excluded && wafer.points.length <= 1) {
      onToast("至少需保留 1 个有效实测点，无法继续剔除");
      return;
    }
    onToggleExcludePoint(wafer.id, hit.pointId);
  };

  const handleCopy = async (includeSummary: boolean) => {
    const dataUrl = renderCompositeToDataUrl(
      wafer,
      {
        diameterMm,
        edgeExclusionMm,
        viewMode,
        paletteMode,
        vmin,
        vmax,
        showPoints,
        showValues,
        decimals,
        showExcludedMarkers: false,
      },
      unit,
      includeSummary
    );
    if (window.waferScopeApi) {
      await window.waferScopeApi.copyImageDataUrl(dataUrl);
      onToast(includeSummary ? "已复制带统计合成图到剪贴板（已自动隐藏剔除 × 标记）" : "已复制晶圆单图到剪贴板");
    }
  };

  const handleExportPng = async () => {
    if (!window.waferScopeApi) return;
    const allPts = [
      ...wafer.points.map((p, idx) => ({
        point_id: p.pointId,
        order: idx + 1,
        x_mm: p.x,
        y_mm: p.y,
        value: p.value,
        status: "valid",
      })),
      ...excludedPoints.map((ep, idx) => ({
        point_id: ep.pointId,
        order: wafer.points.length + idx + 1,
        x_mm: ep.x,
        y_mm: ep.y,
        value: ep.value,
        status: "excluded",
        reason: "manual_exclude",
      })),
    ];
    const res = await window.waferScopeApi.exportPngDialog({
      geometry: { diameter_mm: diameterMm, edge_exclusion_mm: edgeExclusionMm },
      points: allPts,
      method: method === "directional_idw" || method === "rbf_tps" ? method : "linear",
      style: paletteMode === "classic9" && (method === "directional_idw" || method === "rbf_tps") ? "classic9" : "scientific",
      density,
      view_mode: viewMode,
      vmin,
      vmax,
      unit,
      decimals,
      show_site_values: showValues,
      show_summary: true,
      title: wafer.name,
    });
    if (!res.canceled && res.resp?.ok) {
      onToast(`已导出高清 PNG：${res.resp.data?.output_path}`);
    } else if (!res.canceled) {
      onToast(`导出失败：${res.resp?.error || "未知错误"}`);
    }
  };

  const st = wafer.stats;
  const fmt = (v: number | null) => (v === null ? "N/A" : v.toFixed(decimals));

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ width: 930 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3>
            {wafer.name}
            {workMode === "diff" && (
              <span className="brand-badge" style={{ marginLeft: 8 }}>
                {getDiffFormulaLabel(diffFormula)}
              </span>
            )}
            {" · 单图详情与异常点管理"}
          </h3>
          <button onClick={() => handleCopy(false)}>复制单图</button>
          <button className="primary" onClick={() => handleCopy(true)}>复制合成图 (含统计)</button>
          <button onClick={handleExportPng}>导出高清 PNG</button>
          <button onClick={onClose}>关闭</button>
        </div>

        <div className="modal-body">
          <div className="inspector-left">
            {!wafer.ok && (
              <div className="card-err" style={{ width: BIG_SIZE }}>
                {wafer.error || "当前有效点数不足以完成该算法插值，可点击右侧恢复被剔除点或按 Ctrl+Z 撤销"}
              </div>
            )}
            <canvas
              ref={canvasRef}
              style={{ width: BIG_SIZE, height: BIG_SIZE, cursor: hoveredPointId ? "pointer" : "crosshair", display: wafer.ok ? "block" : "none" }}
              onMouseMove={handleMouseMove}
              onDoubleClick={handleDoubleClick}
              onMouseLeave={() => {
                setHoveredPointId(null);
                setHoverInfo("移动鼠标读取坐标与估值；双击任意测点可剔除或恢复");
              }}
            />
            <div className="hover-readout">{hoverInfo}</div>
          </div>

          <div className="inspector-right">
            <table className="stat-table">
              <tbody>
                <tr>
                  <td>有效点数</td>
                  <td>
                    <strong>{st.n}</strong>
                    {excludedPoints.length > 0 ? (
                      <span className="excluded-badge" style={{ marginLeft: 8 }}>已手动剔除 {excludedPoints.length} 点</span>
                    ) : (
                      <span> （排除 {st.excluded_count}）</span>
                    )}
                  </td>
                </tr>
                <tr><td>Mean</td><td>{fmt(st.mean)}{unit ? ` ${unit}` : ""}</td></tr>
                <tr><td>3-sigma</td><td>{fmt(st.sigma3)} [{st.sigma3_pct !== null ? `${st.sigma3_pct.toFixed(2)}%` : "N/A"}]</td></tr>
                <tr><td>NU% (半极差/均值)</td><td>{st.range_pct !== null ? `${st.range_pct.toFixed(2)}%` : "N/A"}</td></tr>
                <tr><td>NU% (Max−Min)/(Max+Min)</td><td>{st.nu_minmax_sum_pct !== null && st.nu_minmax_sum_pct !== undefined ? `${st.nu_minmax_sum_pct.toFixed(2)}%` : "N/A"}</td></tr>
                <tr><td>Range (Max / Min)</td><td>{fmt(st.range_val)} ({fmt(st.vmax)} / {fmt(st.vmin)})</td></tr>
                <tr><td>Center − Edge</td><td>{st.center_minus_edge !== null && st.center_minus_edge !== undefined ? `${st.center_minus_edge >= 0 ? "+" : ""}${st.center_minus_edge.toFixed(decimals)} (C:${st.center_n}/E:${st.edge_n})` : "缺区无值"}</td></tr>
                <tr>
                  <td>最外圈距边</td>
                  <td>
                    {edgeMetrics.minEdge !== null ? <strong>{edgeMetrics.minEdge.toFixed(1)} mm</strong> : "N/A"}
                    {edgeExclusionMm > 0 ? ` （已开启边缘裁切 ${edgeExclusionMm} mm）` : " （已滤 flat 内缩点）"}
                  </td>
                </tr>
                <tr>
                  <td>算法与色阶</td>
                  <td>
                    {method === "directional_idw" ? `定向IDW (${density})` : method} | {vmin.toFixed(decimals)} ~ {vmax.toFixed(decimals)}
                    {isLocked && <span className="lock-badge" style={{ marginLeft: 6 }}>单片已锁</span>}
                  </td>
                </tr>
              </tbody>
            </table>

            <div className="scale-lock-box">
              <div className="box-head">
                <label style={{ display: "flex", alignItems: "center", gap: 5, fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={isLocked}
                    onChange={(e) => {
                      if (e.target.checked) {
                        applyManualScale();
                      } else {
                        onSetManualScale(wafer.id, null);
                      }
                    }}
                  />
                  单片手动锁定上下限
                </label>
                {isLocked && (
                  <button className="mini-btn" onClick={() => onSetManualScale(wafer.id, null)}>
                    恢复自动
                  </button>
                )}
              </div>
              <div className="scale-lock-row">
                <label>下限</label>
                <input
                  className="num-small"
                  style={{ width: 88 }}
                  type="number"
                  step="any"
                  value={lockMinStr}
                  onChange={(e) => setLockMinStr(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") applyManualScale();
                  }}
                />
                <span>~</span>
                <label>上限</label>
                <input
                  className="num-small"
                  style={{ width: 88 }}
                  type="number"
                  step="any"
                  value={lockMaxStr}
                  onChange={(e) => setLockMaxStr(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") applyManualScale();
                  }}
                />
                <button className="primary mini-btn" onClick={applyManualScale}>
                  应用锁定
                </button>
              </div>
            </div>

            <div className="outlier-box">
              <div className="box-head">
                <label style={{ display: "flex", alignItems: "center", gap: 5, fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={highlightOutliers}
                    onChange={(e) => setHighlightOutliers(e.target.checked)}
                  />
                  高亮疑似离群点 (|x − Mean| &gt; 3σ)
                </label>
                <span style={{ fontSize: 11, color: "#64748b" }}>仅提示，不自动删除</span>
              </div>
              {suspectedOutliers.length === 0 ? (
                <div style={{ fontSize: 11.5, color: "#64748b" }}>当前有效点中无超过 3σ 的疑似离群点</div>
              ) : (
                <div className="chip-list">
                  {suspectedOutliers.map((o) => (
                    <button
                      key={o.pointId}
                      className="point-chip warn"
                      onMouseEnter={() => setHoveredPointId(o.pointId)}
                      onMouseLeave={() => setHoveredPointId(null)}
                      onClick={() => {
                        if (wafer.points.length <= 1) {
                          onToast("至少需保留 1 个有效实测点，无法继续剔除");
                          return;
                        }
                        onToggleExcludePoint(wafer.id, o.pointId);
                      }}
                      title="点击剔除此疑似离群点（保留原始数值，随时可恢复）"
                    >
                      {o.pointId}: {o.value.toFixed(decimals)} ({o.zScore.toFixed(1)}σ) ×
                    </button>
                  ))}
                </div>
              )}
            </div>

            {excludedPoints.length > 0 && (
              <div className="excluded-box">
                <div className="box-head">
                  <strong>已剔除点位（原始值已保留）</strong>
                  <button onClick={() => onRestoreAllExcluded(wafer.id)}>恢复全部 ({excludedPoints.length})</button>
                </div>
                <div className="chip-list">
                  {excludedPoints.map((ep) => (
                    <button
                      key={ep.pointId}
                      className="point-chip muted"
                      onMouseEnter={() => setHoveredPointId(ep.pointId)}
                      onMouseLeave={() => setHoveredPointId(null)}
                      onClick={() => onToggleExcludePoint(wafer.id, ep.pointId)}
                      title="点击恢复此点参与计算"
                    >
                      {ep.pointId} ({ep.value !== null ? ep.value.toFixed(decimals) : "N/A"}) ↺ 恢复
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div style={{ fontSize: 11.5, color: "#475569", lineHeight: 1.55 }}>
              交互说明：在左侧晶圆图上<strong>双击任意测点</strong>可软剔除异常点，<strong>再次双击灰色 ×</strong> 可原位恢复，支持 <code>Ctrl+Z</code> 撤销；仅作用于当前实验片，复制与导出图片默认自动隐藏 × 占位符。
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
