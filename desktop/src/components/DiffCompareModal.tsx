import React, { useEffect, useRef, useState } from "react";
import type {
  GridDensity,
  DecodedWaferResult,
  DiffFormula,
  ExperimentColumn,
  InterpMethod,
  PaletteMode,
  RateCalcConfig,
  TableSnapshot,
  ViewMode,
  WorkMode,
} from "../types";
import { decodeGridDto, drawWaferIntoRect, renderCompositeToDataUrl } from "../waferCanvas";
import { buildExperimentPointsPayload, DEFAULT_RATE_CONFIG } from "../payload";

interface DiffCompareModalProps {
  snapshot: TableSnapshot;
  workMode?: WorkMode;
  diffFormula?: DiffFormula;
  rateConfig?: RateCalcConfig;
  method: InterpMethod;
  density: GridDensity;
  viewMode: ViewMode;
  decimals: number;
  unit: string;
  onClose: () => void;
  onToast: (msg: string) => void;
}

const DIFF_SIZE = 420;

export const DiffCompareModal: React.FC<DiffCompareModalProps> = ({
  snapshot,
  workMode = "single",
  diffFormula = "post_minus_pre",
  rateConfig = DEFAULT_RATE_CONFIG,
  method,
  density,
  viewMode,
  decimals,
  unit,
  onClose,
  onToast,
}) => {
  const exps = snapshot.experiments;
  const [leftIdx, setLeftIdx] = useState(0);
  const [rightIdx, setRightIdx] = useState(exps.length > 1 ? 1 : 0);
  const [palette, setPalette] = useState<PaletteMode>("diverging");
  const [symZero, setSymZero] = useState(true);
  const [diffWafer, setDiffWafer] = useState<DecodedWaferResult | null>(null);
  const [symLimit, setSymLimit] = useState(1.0);
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [hoverText, setHoverText] = useState("悬停查看双片差值 A − B");
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    if (!window.waferScopeApi || exps.length === 0) return;
    const leftExp = exps[leftIdx];
    const rightExp = exps[rightIdx];
    if (!leftExp || !rightExp) return;

    const toPts = (exp: ExperimentColumn) =>
      buildExperimentPointsPayload(
        snapshot.rows,
        exp,
        workMode,
        diffFormula,
        rateConfig,
        snapshot.diameterMm,
        snapshot.edgeExclusionMm ?? 0
      ).payloadPoints;

    let cancelled = false;
    setErrMsg(null);
    window.waferScopeApi
      .computeDiff({
        geometry: { diameter_mm: snapshot.diameterMm, edge_exclusion_mm: snapshot.edgeExclusionMm ?? 0 },
        left_name: leftExp.name,
        right_name: rightExp.name,
        left_points: toPts(leftExp),
        right_points: toPts(rightExp),
        method,
        density,
        unit,
      })
      .then((resp) => {
        if (cancelled) return;
        if (!resp.ok || !resp.data) {
          setErrMsg(resp.error || "差值计算失败");
          setDiffWafer(null);
          return;
        }
        const d = resp.data;
        setSymLimit(d.symmetric_limit || 1.0);
        setDiffWafer({
          id: "diff_ab",
          name: `${d.left_name} − ${d.right_name}`,
          ok: true,
          error: null,
          stats: d.stats,
          grid: decodeGridDto(d.grid),
          points: d.points,
        });
      })
      .catch((err) => {
        if (!cancelled) setErrMsg((err as Error).message);
      });

    return () => {
      cancelled = true;
    };
  }, [snapshot, workMode, diffFormula, rateConfig, exps, leftIdx, rightIdx, method, density, unit]);

  const vmin = diffWafer
    ? symZero
      ? -symLimit
      : (diffWafer.stats.vmin ?? -1)
    : -1;
  const vmax = diffWafer
    ? symZero
      ? symLimit
      : (diffWafer.stats.vmax ?? 1)
    : 1;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !diffWafer) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetPx = Math.round(DIFF_SIZE * dpr);
    if (canvas.width !== targetPx || canvas.height !== targetPx) {
      canvas.width = targetPx;
      canvas.height = targetPx;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, DIFF_SIZE, DIFF_SIZE);
    drawWaferIntoRect(ctx, diffWafer, 0, 0, DIFF_SIZE, {
      diameterMm: snapshot.diameterMm,
      edgeExclusionMm: snapshot.edgeExclusionMm ?? 0,
      viewMode,
      paletteMode: palette,
      vmin,
      vmax,
      showPoints: true,
      showValues: diffWafer.points.length <= 49,
      decimals,
    });
  }, [diffWafer, snapshot.diameterMm, snapshot.edgeExclusionMm, viewMode, palette, vmin, vmax, decimals]);

  const handleHover = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const g = diffWafer?.grid;
    if (!g) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const rPx = DIFF_SIZE * 0.475;
    const rMm = snapshot.diameterMm / 2;
    const xMm = ((mx - DIFF_SIZE / 2) / rPx) * rMm;
    const yMm = ((DIFF_SIZE / 2 - my) / rPx) * rMm;
    const rDist = Math.hypot(xMm, yMm);
    if (rDist > rMm) {
      setHoverText("晶圆外部");
      return;
    }
    const edgeDist = rMm - rDist;
    const ix = Math.max(0, Math.min(g.nx - 1, Math.round(((xMm - g.xMin) / (g.xMax - g.xMin)) * (g.nx - 1))));
    const iy = Math.max(0, Math.min(g.ny - 1, Math.round(((yMm - g.yMin) / (g.yMax - g.yMin)) * (g.ny - 1))));
    const val = g.z[iy * g.nx + ix];
    setHoverText(
      Number.isFinite(val)
        ? `X=${xMm.toFixed(1)}, Y=${yMm.toFixed(1)} | 距边=${edgeDist.toFixed(1)}mm | Δ(A−B) = ${val >= 0 ? "+" : ""}${val.toFixed(decimals)}${unit ? " " + unit : ""}`
        : `X=${xMm.toFixed(1)}, Y=${yMm.toFixed(1)} | 距边=${edgeDist.toFixed(1)}mm | 无覆盖`
    );
  };

  const handleCopyDiff = async () => {
    if (!diffWafer || !window.waferScopeApi) return;
    const url = renderCompositeToDataUrl(
      diffWafer,
      {
        diameterMm: snapshot.diameterMm,
        edgeExclusionMm: snapshot.edgeExclusionMm ?? 0,
        viewMode,
        paletteMode: palette,
        vmin,
        vmax,
        showPoints: true,
        showValues: diffWafer.points.length <= 25,
        decimals,
      },
      unit,
      true
    );
    await window.waferScopeApi.copyImageDataUrl(url);
    onToast("已复制双片差值合成图 (A − B) 到剪贴板");
  };

  const st = diffWafer?.stats;
  const fmt = (v: number | null | undefined) => (v === null || v === undefined ? "N/A" : v.toFixed(decimals));

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ width: 920 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3>双片点级差值对比（A − B）</h3>
          <button className="primary" onClick={handleCopyDiff} disabled={!diffWafer}>复制差值合成图</button>
          <button onClick={onClose}>关闭</button>
        </div>

        <div className="pane-header" style={{ padding: "8px 16px" }}>
          <label>晶圆 A：</label>
          <select value={leftIdx} onChange={(e) => setLeftIdx(Number(e.target.value))}>
            {exps.map((e, i) => <option key={e.id} value={i}>{e.name}</option>)}
          </select>
          <strong style={{ padding: "0 4px" }}>−</strong>
          <label>晶圆 B：</label>
          <select value={rightIdx} onChange={(e) => setRightIdx(Number(e.target.value))}>
            {exps.map((e, i) => <option key={e.id} value={i}>{e.name}</option>)}
          </select>
          <button onClick={() => { setLeftIdx(rightIdx); setRightIdx(leftIdx); }}>互换 A/B</button>
          <select value={palette} onChange={(e) => setPalette(e.target.value as PaletteMode)}>
            <option value="diverging">蓝-白-红 (零中心推荐)</option>
            <option value="classic9">经典 9 色</option>
          </select>
          <label>
            <input type="checkbox" checked={symZero} onChange={(e) => setSymZero(e.target.checked)} /> 零中心对称色阶
          </label>
        </div>

        <div className="modal-body">
          {errMsg ? (
            <div className="card-err" style={{ width: "100%" }}>{errMsg}</div>
          ) : (
            <>
              <div className="inspector-left">
                <canvas
                  ref={canvasRef}
                  style={{ width: DIFF_SIZE, height: DIFF_SIZE, cursor: "crosshair" }}
                  onMouseMove={handleHover}
                  onMouseLeave={() => setHoverText("悬停查看双片差值 A − B")}
                />
                <div className="hover-readout">{hoverText}</div>
              </div>
              <div className="inspector-right">
                <table className="stat-table">
                  <tbody>
                    <tr><td>差值方向</td><td><strong>A − B</strong>（同点有效交集 N={st?.n ?? 0}）</td></tr>
                    <tr><td>Mean Δ</td><td>{fmt(st?.mean)}{unit ? ` ${unit}` : ""}</td></tr>
                    <tr><td>Max / Min Δ</td><td>{fmt(st?.vmax)} / {fmt(st?.vmin)}</td></tr>
                    <tr><td>Range Δ</td><td>{fmt(st?.range_val)}</td></tr>
                    <tr><td>3-sigma Δ</td><td>{fmt(st?.sigma3)}</td></tr>
                    <tr><td>Center − Edge</td><td>{fmt(st?.center_minus_edge)}</td></tr>
                    <tr><td>色阶范围</td><td>{vmin.toFixed(decimals)} ~ {vmax.toFixed(decimals)}</td></tr>
                  </tbody>
                </table>
                <div style={{ fontSize: 12, color: "#475569", lineHeight: 1.6 }}>
                  蓝色表示 A &lt; B（负差值），白色为零差值，红色表示 A &gt; B（正差值）。严格按同点编号与坐标一致取交集计算，绝不对缺配点补零。
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
