import React, { useEffect, useRef } from "react";
import type { DecodedWaferResult, PaletteMode, ViewMode } from "../types";
import { CLASSIC_9_RGB, drawWaferIntoRect } from "../waferCanvas";
import { estimateNominalEdgeDistanceMm } from "../payload";

interface WaferCardProps {
  wafer: DecodedWaferResult;
  diameterMm: number;
  edgeExclusionMm?: number;
  viewMode: ViewMode;
  paletteMode: PaletteMode;
  vmin: number;
  vmax: number;
  showPoints: boolean;
  showValues: boolean;
  decimals: number;
  unit: string;
  checked: boolean;
  onToggleCheck: () => void;
  onQuickCopy: () => void;
  onSelect: () => void;
}

const CARD_CANVAS_SIZE = 188;

export const WaferCard: React.FC<WaferCardProps> = ({
  wafer,
  diameterMm,
  edgeExclusionMm = 0,
  viewMode,
  paletteMode,
  vmin,
  vmax,
  showPoints,
  showValues,
  decimals,
  unit,
  checked,
  onToggleCheck,
  onQuickCopy,
  onSelect,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !wafer.ok) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = CARD_CANVAS_SIZE * dpr;
    canvas.height = CARD_CANVAS_SIZE * dpr;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, CARD_CANVAS_SIZE, CARD_CANVAS_SIZE);

    drawWaferIntoRect(ctx, wafer, 0, 0, CARD_CANVAS_SIZE, {
      diameterMm,
      edgeExclusionMm,
      viewMode,
      paletteMode,
      vmin,
      vmax,
      showPoints,
      showValues,
      decimals,
    });
  }, [wafer, diameterMm, edgeExclusionMm, viewMode, paletteMode, vmin, vmax, showPoints, showValues, decimals]);

  const st = wafer.stats;
  const minEdgeDist = estimateNominalEdgeDistanceMm(wafer.points, diameterMm);
  const fmt = (v: number | null) => (v === null ? "—" : v.toFixed(decimals));
  const gradientCss =
    paletteMode === "viridis"
      ? "linear-gradient(to top, #440154, #3b528b, #21918c, #5ec962, #fde725)"
      : `linear-gradient(to top, ${CLASSIC_9_RGB.map((c) => `rgb(${c[0]},${c[1]},${c[2]})`).join(",")})`;

  return (
    <div
      className={`wafer-card ${checked ? "selected" : ""}`}
      onClick={onSelect}
      title="点击放大查看悬停读数、双击剔除异常点或导出高清 PNG"
    >
      <div className="card-head">
        <label
          className="card-check-wrap"
          onClick={(e) => e.stopPropagation()}
          title="勾选用于局部批量复制（不勾选时默认批量复制全部）"
        >
          <input type="checkbox" checked={checked} onChange={onToggleCheck} />
          <span className="card-title">{wafer.name}</span>
        </label>
        <div className="card-head-right">
          <span className="card-meta" title={minEdgeDist !== null ? `最外圈标称距边 ${minEdgeDist.toFixed(1)} mm（已自动过滤 flat/notch 内缩点）` : undefined}>
            N={st.n}
            {minEdgeDist !== null && `·边${minEdgeDist.toFixed(0)}`}
            {wafer.manualScale && (
              <span
                className="lock-badge"
                style={{ marginLeft: 3 }}
                title={`单片手动锁定色阶：${wafer.manualScale.min.toFixed(decimals)} ~ ${wafer.manualScale.max.toFixed(decimals)}`}
              >
                锁
              </span>
            )}
            {(wafer.excludedPoints?.length ?? 0) > 0 && (
              <span className="excluded-badge" style={{ marginLeft: 3 }} title={`已手动剔除 ${wafer.excludedPoints!.length} 个异常点`}>
                -{wafer.excludedPoints!.length}
              </span>
            )}
          </span>
          {wafer.ok && (
            <button
              className="card-copy-btn"
              onClick={(e) => {
                e.stopPropagation();
                onQuickCopy();
              }}
              title="一键复制此片带统计合成图到剪贴板（直接贴 PPT）"
            >
              复制
            </button>
          )}
        </div>
      </div>

      {!wafer.ok ? (
        st.n === 0 ? (
          <div className="card-empty">待录入数据（可直接从 Excel 粘贴）</div>
        ) : (
          <div className="card-err">{wafer.error || "计算失败"}</div>
        )
      ) : (
        <div className="card-canvas-wrap">
          <canvas
            ref={canvasRef}
            className="card-canvas"
            style={{ width: CARD_CANVAS_SIZE, height: CARD_CANVAS_SIZE }}
          />
          <div className="mini-cb">
            <span>{vmax.toFixed(Math.min(decimals, 2))}</span>
            <div className="mini-cb-bar" style={{ background: gradientCss }} />
            <span>{vmin.toFixed(Math.min(decimals, 2))}</span>
          </div>
        </div>
      )}

      <div className="card-stats">
        <span>Mean: {fmt(st.mean)}{unit ? ` ${unit}` : ""}</span>
        <span>Max: {fmt(st.vmax)}</span>
        <span>3σ%: {st.sigma3_pct !== null ? `${st.sigma3_pct.toFixed(1)}%` : "—"}</span>
        <span>Min: {fmt(st.vmin)}</span>
        <span>Rng%: {st.range_pct !== null ? `${st.range_pct.toFixed(1)}%` : "—"}</span>
        <span>Rng: {fmt(st.range_val)}</span>
      </div>
    </div>
  );
};
