import type {
  DecodedGrid,
  DecodedWaferResult,
  ExcludedPointItem,
  GridDto,
  ManualScaleLimit,
  PaletteMode,
  ViewMode,
  WaferPointItem,
  WaferResultDto,
} from "./types";
import { estimateNominalEdgeDistanceMm } from "./payload";

// 经典 9 色等距锚点（低端品红 -> 中值纯绿 -> 高端正红）
export const CLASSIC_9_RGB: ReadonlyArray<[number, number, number]> = [
  [255, 0, 255],
  [0, 0, 255],
  [0, 127, 255],
  [0, 255, 127],
  [0, 255, 0],
  [157, 255, 0],
  [255, 255, 0],
  [255, 127, 0],
  [255, 0, 0],
];

const VIRIDIS_9_RGB: ReadonlyArray<[number, number, number]> = [
  [68, 1, 84],
  [72, 40, 120],
  [62, 74, 137],
  [49, 104, 142],
  [38, 130, 142],
  [31, 158, 137],
  [53, 183, 121],
  [109, 205, 89],
  [253, 231, 37],
];

export function decodeBase64Bytes(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

export function decodeGridDto(dto: GridDto): DecodedGrid {
  const zBytes = decodeBase64Bytes(dto.z_b64);
  const z = new Float64Array(zBytes.buffer, zBytes.byteOffset, zBytes.byteLength / 8);
  return {
    ny: dto.shape[0],
    nx: dto.shape[1],
    xMin: dto.x_min,
    xMax: dto.x_max,
    yMin: dto.y_min,
    yMax: dto.y_max,
    z,
    domainMask: decodeBase64Bytes(dto.domain_mask_b64),
    supportMask: decodeBase64Bytes(dto.support_mask_b64),
    method: dto.method,
    density: dto.density,
  };
}

export function decodeWaferResult(
  dto: WaferResultDto,
  points: WaferPointItem[],
  excludedPoints: ExcludedPointItem[] = [],
  manualScale: ManualScaleLimit | null = null
): DecodedWaferResult {
  return {
    id: dto.id,
    name: dto.name,
    ok: dto.ok,
    error: dto.error,
    stats: dto.stats,
    grid: dto.grid ? decodeGridDto(dto.grid) : null,
    points,
    excludedPoints,
    manualScale,
  };
}

const DIVERGING_9_RGB: ReadonlyArray<[number, number, number]> = [
  [33, 102, 172],
  [67, 147, 195],
  [146, 197, 222],
  [209, 229, 240],
  [247, 247, 247],
  [253, 219, 199],
  [244, 165, 130],
  [214, 96, 77],
  [178, 24, 43],
];

function getPalette(mode: PaletteMode): ReadonlyArray<[number, number, number]> {
  if (mode === "viridis") return VIRIDIS_9_RGB;
  if (mode === "diverging") return DIVERGING_9_RGB;
  return CLASSIC_9_RGB;
}

function sampleSmoothColor(t: number, palette: ReadonlyArray<[number, number, number]>): [number, number, number] {
  const clamped = Math.max(0, Math.min(1, t));
  const pos = clamped * (palette.length - 1);
  const i0 = Math.min(palette.length - 2, Math.floor(pos));
  const f = pos - i0;
  const c0 = palette[i0];
  const c1 = palette[i0 + 1];
  return [
    Math.round(c0[0] + (c1[0] - c0[0]) * f),
    Math.round(c0[1] + (c1[1] - c0[1]) * f),
    Math.round(c0[2] + (c1[2] - c0[2]) * f),
  ];
}

function mapValueToAnchorIdx(val: number, lo: number, hi: number): number {
  const span = hi - lo;
  if (Math.abs(span) <= 1e-12) return 4;
  const norm = Math.max(0, Math.min(1, (val - lo) / span));
  const normRounded = Math.round(norm * 100) / 100;
  let bestIdx = 0;
  let bestDist = Infinity;
  for (let k = 0; k < 9; k++) {
    const d = Math.abs(normRounded - k / 8);
    if (d < bestDist - 1e-12) {
      bestDist = d;
      bestIdx = k;
    }
  }
  return bestIdx;
}

function applyMajoritySmooth(indices: Int8Array, ny: number, nx: number): Int8Array {
  const out = new Int8Array(indices);
  for (let y = 0; y < ny; y++) {
    const ym = y > 0 ? y - 1 : y;
    const yp = y < ny - 1 ? y + 1 : y;
    for (let x = 0; x < nx; x++) {
      const idx = y * nx + x;
      const center = indices[idx];
      if (center < 0) continue;
      const xm = x > 0 ? x - 1 : x;
      const xp = x < nx - 1 ? x + 1 : x;
      const n0 = indices[y * nx + xm];
      const n1 = indices[y * nx + xp];
      const n2 = indices[ym * nx + x];
      const n3 = indices[yp * nx + x];
      const nbrs = [n0, n1, n2, n3];
      for (let i = 0; i < 2; i++) {
        const cand = nbrs[i];
        if (cand < 0 || cand === center) continue;
        let cnt = 0;
        for (let j = 0; j < 4; j++) {
          if (nbrs[j] === cand) cnt++;
        }
        if (cnt >= 3) {
          out[idx] = cand;
          break;
        }
      }
    }
  }
  return out;
}

export interface WaferDrawOptions {
  diameterMm: number;
  edgeExclusionMm?: number;
  viewMode: ViewMode;
  paletteMode: PaletteMode;
  vmin: number;
  vmax: number;
  showPoints: boolean;
  showValues: boolean;
  decimals: number;
  showExcludedMarkers?: boolean;
  hoveredPointId?: string | null;
  outlierPointIds?: ReadonlySet<string>;
}

/** 在给定 Canvas 2D 上下文指定正方形区域内渲染晶圆主体 */
export function drawWaferIntoRect(
  ctx: CanvasRenderingContext2D,
  wafer: DecodedWaferResult,
  ox: number,
  oy: number,
  size: number,
  opts: WaferDrawOptions
): void {
  const palette = getPalette(opts.paletteMode);
  const cx = ox + size / 2;
  const cy = oy + size / 2;
  const rPx = size * 0.475;
  const radiusMm = opts.diameterMm / 2;
  const ee = opts.edgeExclusionMm ?? 0;
  const hasCrop = ee > 0 && ee < radiusMm;
  const activeRPx = hasCrop ? rPx * (1 - ee / radiusMm) : rPx;
  const isConst = Math.abs(opts.vmax - opts.vmin) <= 1e-12;

  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, rPx, 0, Math.PI * 2);
  ctx.fillStyle = hasCrop ? "#E5E9F0" : "#F0F2F5";
  ctx.fill();
  ctx.clip();

  // 开启边缘裁切时，仅在有效内圆 activeRPx 内绘制彩色热图，外环清晰留白为边缘排除带
  if (hasCrop) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, activeRPx, 0, Math.PI * 2);
    ctx.fillStyle = "#F0F2F5";
    ctx.fill();
    ctx.clip();
  }

  if (wafer.grid && opts.viewMode !== "Sites Value") {
    const g = wafer.grid;
    const off = document.createElement("canvas");
    off.width = g.nx;
    off.height = g.ny;
    const octx = off.getContext("2d")!;
    const imgData = octx.createImageData(g.nx, g.ny);
    const data = imgData.data;

    if (opts.viewMode === "Color Contour") {
      const rawIdx = new Int8Array(g.ny * g.nx);
      for (let i = 0; i < g.z.length; i++) {
        const v = g.z[i];
        rawIdx[i] = Number.isFinite(v) ? mapValueToAnchorIdx(v, opts.vmin, opts.vmax) : -1;
      }
      const smoothed = g.method === "directional_idw" ? applyMajoritySmooth(rawIdx, g.ny, g.nx) : rawIdx;
      for (let y = 0; y < g.ny; y++) {
        // Canvas Y 轴向下，物理 Y 轴向上 -> 翻转行
        const destY = g.ny - 1 - y;
        for (let x = 0; x < g.nx; x++) {
          const srcIdx = y * g.nx + x;
          const pOff = (destY * g.nx + x) * 4;
          const cIdx = smoothed[srcIdx];
          if (cIdx < 0) {
            data[pOff + 3] = 0;
          } else {
            const rgb = palette[cIdx];
            data[pOff] = rgb[0];
            data[pOff + 1] = rgb[1];
            data[pOff + 2] = rgb[2];
            data[pOff + 3] = 255;
          }
        }
      }
    } else {
      const span = opts.vmax - opts.vmin;
      for (let y = 0; y < g.ny; y++) {
        const destY = g.ny - 1 - y;
        for (let x = 0; x < g.nx; x++) {
          const srcIdx = y * g.nx + x;
          const pOff = (destY * g.nx + x) * 4;
          const v = g.z[srcIdx];
          if (!Number.isFinite(v)) {
            data[pOff + 3] = 0;
          } else {
            const t = isConst ? 0.5 : (v - opts.vmin) / span;
            const rgb = sampleSmoothColor(t, palette);
            data[pOff] = rgb[0];
            data[pOff + 1] = rgb[1];
            data[pOff + 2] = rgb[2];
            data[pOff + 3] = 255;
          }
        }
      }
    }
    octx.putImageData(imgData, 0, 0);

    // 按实际网格物理范围映射至圆片坐标系（兼容 扩展物理网格 [-D-4h, ...]）
    const scalePxPerMm = rPx / radiusMm;
    const dx = cx + g.xMin * scalePxPerMm;
    const dy = cy - g.yMax * scalePxPerMm;
    const dw = (g.xMax - g.xMin) * scalePxPerMm;
    const dh = (g.yMax - g.yMin) * scalePxPerMm;
    ctx.imageSmoothingEnabled = opts.viewMode === "Color Gradient";
    ctx.drawImage(off, dx, dy, dw, dh);
  } else {
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(ox, oy, size, size);
  }

  if (hasCrop) {
    ctx.restore();
  }

  // 绘制实测点与可选数值标注
  if (opts.showPoints) {
    const scalePxPerMm = rPx / radiusMm;
    const dotR = opts.viewMode === "Sites Value" ? Math.max(3.5, size * 0.015) : Math.max(2.2, size * 0.009);
    const fontSize = Math.max(9, Math.min(16, Math.round(size * (wafer.points.length <= 16 ? 0.036 : 0.028))));
    ctx.font = `600 ${fontSize}px Arial, "Segoe UI", "Microsoft YaHei", sans-serif`;

    for (const pt of wafer.points) {
      const px = cx + pt.x * scalePxPerMm;
      const py = cy - pt.y * scalePxPerMm;

      ctx.beginPath();
      ctx.arc(px, py, dotR, 0, Math.PI * 2);
      if (opts.viewMode === "Sites Value") {
        const cIdx = mapValueToAnchorIdx(pt.value, opts.vmin, opts.vmax);
        const rgb = palette[cIdx];
        ctx.fillStyle = `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
        ctx.fill();
        ctx.strokeStyle = "#1E293B";
        ctx.lineWidth = 1;
        ctx.stroke();
      } else {
        ctx.fillStyle = "#0F172A";
        ctx.fill();
        ctx.strokeStyle = "#FFFFFF";
        ctx.lineWidth = 0.85;
        ctx.stroke();
      }

      if (opts.outlierPointIds?.has(pt.pointId)) {
        ctx.save();
        ctx.beginPath();
        ctx.setLineDash([3, 2]);
        ctx.arc(px, py, dotR + 5.5, 0, Math.PI * 2);
        ctx.strokeStyle = "#EA580C";
        ctx.lineWidth = 1.8;
        ctx.stroke();
        ctx.restore();
      }

      if (opts.hoveredPointId === pt.pointId) {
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
      }

      if (opts.showValues && size >= 180) {
        const label = pt.value.toFixed(opts.decimals);
        const tw = ctx.measureText(label).width;
        const halfW = tw / 2 + 2;
        const halfH = fontSize * 0.56 + 1.5;
        const rSafe = activeRPx - 4;

        // 上半圆外围点优先放点下方（向圆心内收），避免右上/左上弧边文字冲出圆外
        const radialRatio = Math.hypot(pt.x, pt.y) / Math.max(1e-6, radiusMm);
        const placeBelow = pt.y > radiusMm * 0.35 && radialRatio > 0.52;
        let ly = placeBelow ? py + dotR + halfH + 2 : py - dotR - halfH - 1;
        let lx = px;

        // 按圆弦精确约束标签四角 (lx ± halfW, ly ± halfH) 全部落在 rSafe 圆内
        const clampYForTextWidth = (yTry: number): number => {
          const maxDyAllowed = Math.sqrt(Math.max(0, rSafe * rSafe - halfW * halfW)) - halfH;
          if (maxDyAllowed <= 0) return cy;
          return Math.max(cy - maxDyAllowed, Math.min(cy + maxDyAllowed, yTry));
        };
        ly = clampYForTextWidth(ly);

        const maxAbsDy = Math.max(Math.abs(ly - halfH - cy), Math.abs(ly + halfH - cy));
        const chordHalfX = Math.sqrt(Math.max(0, rSafe * rSafe - maxAbsDy * maxAbsDy));
        const minLx = cx - chordHalfX + halfW;
        const maxLx = cx + chordHalfX - halfW;
        if (minLx <= maxLx) {
          lx = Math.max(minLx, Math.min(maxLx, lx));
        } else {
          lx = cx;
        }

        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.save();
        ctx.lineJoin = "round";
        ctx.lineWidth = Math.max(2.4, fontSize * 0.24);
        ctx.strokeStyle = "rgba(255,255,255,0.82)";
        ctx.strokeText(label, lx, ly);
        ctx.fillStyle = "#0F172A";
        ctx.fillText(label, lx, ly);
        ctx.restore();
      }
    }
  }

  // 仅在交互预览开启时绘制已软剔除测点的轻量化虚线空心叉 × 占位符（复制/导出图默认不绘制）
  if (opts.showExcludedMarkers && wafer.excludedPoints && wafer.excludedPoints.length > 0) {
    const scalePxPerMm = rPx / radiusMm;
    const crossR = Math.max(4.2, size * 0.012);
    for (const ep of wafer.excludedPoints) {
      const px = cx + ep.x * scalePxPerMm;
      const py = cy - ep.y * scalePxPerMm;
      const isHovered = opts.hoveredPointId === ep.pointId;

      ctx.save();
      ctx.beginPath();
      ctx.arc(px, py, crossR + 2.5, 0, Math.PI * 2);
      ctx.fillStyle = isHovered ? "rgba(254, 243, 199, 0.92)" : "rgba(255, 255, 255, 0.72)";
      ctx.fill();
      ctx.setLineDash([2.5, 2]);
      ctx.strokeStyle = isHovered ? "#D97706" : "#64748B";
      ctx.lineWidth = isHovered ? 2.0 : 1.2;
      ctx.stroke();
      ctx.setLineDash([]);

      ctx.beginPath();
      ctx.moveTo(px - crossR * 0.72, py - crossR * 0.72);
      ctx.lineTo(px + crossR * 0.72, py + crossR * 0.72);
      ctx.moveTo(px + crossR * 0.72, py - crossR * 0.72);
      ctx.lineTo(px - crossR * 0.72, py + crossR * 0.72);
      ctx.strokeStyle = isHovered ? "#B45309" : "#475569";
      ctx.lineWidth = isHovered ? 2.0 : 1.4;
      ctx.stroke();
      ctx.restore();
    }
  }

  ctx.restore();

  // 清晰晶圆圆周外框
  ctx.beginPath();
  ctx.arc(cx, cy, rPx, 0, Math.PI * 2);
  ctx.strokeStyle = "#1E293B";
  ctx.lineWidth = Math.max(1.2, size * 0.004);
  ctx.stroke();

  // 开启边缘裁切时绘制清晰虚线有效区边界
  if (hasCrop) {
    ctx.save();
    ctx.beginPath();
    ctx.setLineDash([4, 3]);
    ctx.arc(cx, cy, activeRPx, 0, Math.PI * 2);
    ctx.strokeStyle = "rgba(30, 41, 59, 0.78)";
    ctx.lineWidth = Math.max(1.0, size * 0.003);
    ctx.stroke();
    ctx.setLineDash([]);

    if (size >= 300) {
      const tag = `裁边 ${Number(ee.toFixed(1))}mm`;
      ctx.font = '600 11px "Segoe UI", "Microsoft YaHei", sans-serif';
      const tw = ctx.measureText(tag).width;
      const ty = cy + activeRPx - 8;
      ctx.fillStyle = "rgba(255, 255, 255, 0.88)";
      ctx.fillRect(cx - tw / 2 - 4, ty - 7, tw + 8, 14);
      ctx.fillStyle = "#334155";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(tag, cx, ty);
    }
    ctx.restore();
  }
}

/** 渲染大字号 PPT 友好 经典 9 色合成图（圆片 + 大字 9 色色条 + 底部大号三行居中对齐统计） */
export function renderCompositeToDataUrl(
  wafer: DecodedWaferResult,
  opts: WaferDrawOptions,
  unit: string,
  includeSummary: boolean
): string {
  const width = 780;
  const height = includeSummary ? 764 : 600;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "#FFFFFF";
  ctx.fillRect(0, 0, width, height);

  // 标题
  ctx.fillStyle = "#0F172A";
  ctx.font = '700 22px Arial, "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(wafer.name, 295, 22);

  // 晶圆主体
  drawWaferIntoRect(ctx, wafer, 22, 40, 546, opts);

  // 右侧 9 色色条（大字号无截字，带刻度线）
  const cbX = 590;
  const cbY = 64;
  const cbW = 36;
  const cbH = 496;
  const palette = getPalette(opts.paletteMode);
  const isConst = Math.abs(opts.vmax - opts.vmin) <= 1e-12;

  if (opts.viewMode === "Color Gradient" && !isConst) {
    const grad = ctx.createLinearGradient(0, cbY + cbH, 0, cbY);
    for (let k = 0; k < palette.length; k++) {
      const rgb = palette[k];
      grad.addColorStop(k / (palette.length - 1), `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`);
    }
    ctx.fillStyle = grad;
    ctx.fillRect(cbX, cbY, cbW, cbH);
    ctx.strokeStyle = "#334155";
    ctx.lineWidth = 1;
    ctx.strokeRect(cbX, cbY, cbW, cbH);
  } else {
    const blockH = cbH / 9;
    for (let k = 0; k < 9; k++) {
      const rgb = palette[8 - k];
      ctx.fillStyle = `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
      ctx.fillRect(cbX, cbY + k * blockH, cbW, blockH);
    }
    // 色块间横线与右侧短刻度线（与参考图样式一致）
    ctx.strokeStyle = "#475569";
    ctx.lineWidth = 1;
    for (let k = 0; k <= 9; k++) {
      const yLine = cbY + k * blockH;
      ctx.beginPath();
      ctx.moveTo(cbX, yLine);
      ctx.lineTo(cbX + cbW + 6, yLine);
      ctx.stroke();
    }
  }

  ctx.fillStyle = "#0F172A";
  ctx.font = '500 20px Arial, "Segoe UI", sans-serif';
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  if (isConst) {
    ctx.fillText(`${opts.vmin.toFixed(opts.decimals)}`, cbX + cbW + 12, cbY + cbH / 2);
  } else {
    const blockH = cbH / 9;
    for (let k = 0; k < 9; k++) {
      const val = opts.vmax - ((opts.vmax - opts.vmin) * k) / 8;
      const ty = opts.viewMode === "Color Gradient" ? cbY + (k * cbH) / 8 : cbY + (k + 0.5) * blockH;
      ctx.fillText(val.toFixed(opts.decimals), cbX + cbW + 12, ty);
    }
  }

  // 底部大号清晰三行对齐统计（缩放贴进 PPT 依旧锐利清晰）
  if (includeSummary) {
    const st = wafer.stats;
    const u = unit ? ` ${unit}` : "";
    const fmt = (v: number | null) => (v === null ? "N/A" : v.toFixed(opts.decimals));
    const meanVal = `${fmt(st.mean)}${u}`;
    const s3Val =
      st.sigma3 !== null
        ? `${fmt(st.sigma3)}${u} [${st.sigma3_pct !== null ? st.sigma3_pct.toFixed(1) + "%" : "N/A"}]`
        : "N/A";
    const rgVal =
      st.range_val !== null
        ? `${fmt(st.range_val)}${u} [${st.range_pct !== null ? st.range_pct.toFixed(1) + "%" : "N/A"}]`
        : "N/A";

    ctx.font = '500 32px Arial, "Segoe UI", "Microsoft YaHei", sans-serif';
    ctx.fillStyle = "#0F172A";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";

    const rows: Array<[string, string]> = [
      ["Mean", meanVal],
      ["3-sigma", s3Val],
      ["Range", rgVal],
    ];
    const maxValW = Math.max(...rows.map(([, v]) => ctx.measureText(v).width));
    const labelColW = ctx.measureText("3-sigma").width + 8;
    const colonW = ctx.measureText(": ").width;
    const totalBlockW = labelColW + colonW + maxValW;
    const startX = Math.max(24, Math.min(200, Math.round((590 - totalBlockW) / 2)));
    const colonX = startX + labelColW;
    const valX = colonX + colonW;

    const baseY = 626;
    const lineH = 48;
    rows.forEach(([lbl, val], idx) => {
      const y = baseY + idx * lineH;
      ctx.fillText(lbl, startX, y);
      ctx.fillText(":", colonX, y);
      ctx.fillText(val, valX, y);
    });
  }

  return canvas.toDataURL("image/png");
}

export interface ContactSheetOptions {
  diameterMm: number;
  edgeExclusionMm?: number;
  viewMode: ViewMode;
  paletteMode: PaletteMode;
  sharedScale: boolean;
  globalVmin: number;
  globalVmax: number;
  resolveWaferScale: (w: DecodedWaferResult) => { vmin: number; vmax: number };
  showPoints: boolean;
  showValues: boolean;
  decimals: number;
  unit: string;
  cols: number; // 0 = 自动适配 16:9 PPT 排版
  includeStats: boolean;
  subtitle?: string;
}

function choosePptCols(n: number, requestedCols: number): number {
  if (requestedCols > 0) return Math.min(requestedCols, Math.max(1, n));
  if (n <= 4) return Math.max(1, n);
  if (n <= 6) return 3;
  if (n <= 8) return 4;
  if (n === 9) return 3;
  if (n <= 12) return 4;
  return 5;
}

/**
 * 渲染面向 PPT 汇报的高分辨率 DOE 拼版对比总图（白底、清晰排版、统一或独立色条、零截字）。
 */
export function renderContactSheetToDataUrl(
  wafers: DecodedWaferResult[],
  opts: ContactSheetOptions
): string {
  const validWafers = wafers.filter((w) => w.ok);
  const list = validWafers.length > 0 ? validWafers : wafers;
  const n = Math.max(1, list.length);
  const cols = choosePptCols(n, opts.cols);
  const rows = Math.ceil(n / cols);

  const padX = 28;
  const headerH = opts.subtitle ? 48 : 18;
  const padBottom = 24;
  const gapX = 20;
  const gapY = 20;
  const waferSize = opts.sharedScale ? 280 : 256;
  const cellW = opts.sharedScale ? waferSize + 36 : waferSize + 92;
  const titleH = 34;
  const statsH = opts.includeStats ? 86 : 10;
  const cellH = titleH + waferSize + statsH + 10;
  const sharedCbW = opts.sharedScale ? 152 : 0;

  const totalW = padX * 2 + cols * cellW + (cols - 1) * gapX + sharedCbW;
  const totalH = headerH + rows * cellH + (rows - 1) * gapY + padBottom;

  const canvas = document.createElement("canvas");
  canvas.width = totalW;
  canvas.height = totalH;
  const ctx = canvas.getContext("2d")!;

  ctx.fillStyle = "#FFFFFF";
  ctx.fillRect(0, 0, totalW, totalH);

  if (opts.subtitle) {
    ctx.fillStyle = "#0F172A";
    ctx.font = '700 20px Arial, "Segoe UI", "Microsoft YaHei", sans-serif';
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(opts.subtitle, padX, 24);
  }

  const palette = getPalette(opts.paletteMode);
  const u = opts.unit ? ` ${opts.unit}` : "";
  const fmt = (v: number | null) => (v === null ? "N/A" : v.toFixed(opts.decimals));

  for (let i = 0; i < list.length; i++) {
    const w = list[i];
    const r = Math.floor(i / cols);
    const c = i % cols;
    const x0 = padX + c * (cellW + gapX);
    const y0 = headerH + r * (cellH + gapY);

    // 淡灰极细外框，便于 PPT 白底区分卡片边界
    ctx.strokeStyle = "#E2E8F0";
    ctx.lineWidth = 1;
    ctx.strokeRect(x0 + 0.5, y0 + 0.5, cellW - 1, cellH - 1);

    // 标题
    ctx.fillStyle = "#0F172A";
    ctx.font = '700 18px Arial, "Segoe UI", "Microsoft YaHei", sans-serif';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(w.name, x0 + cellW / 2, y0 + 18, cellW - 16);

    const sc = opts.resolveWaferScale(w);
    const mapX = opts.sharedScale ? x0 + (cellW - waferSize) / 2 : x0 + 10;
    const mapY = y0 + titleH;

    if (w.ok) {
      drawWaferIntoRect(ctx, w, mapX, mapY, waferSize, {
        diameterMm: opts.diameterMm,
        edgeExclusionMm: opts.edgeExclusionMm,
        viewMode: opts.viewMode,
        paletteMode: opts.paletteMode,
        vmin: sc.vmin,
        vmax: sc.vmax,
        showPoints: opts.showPoints,
        showValues: opts.showValues,
        decimals: opts.decimals,
        showExcludedMarkers: false,
      });

      // 独立色阶模式下，每片右侧附带清晰色条与上下限
      if (!opts.sharedScale) {
        const cbX = mapX + waferSize + 10;
        const cbY = mapY + 20;
        const cbW = 16;
        const cbH = waferSize - 40;
        const isConst = Math.abs(sc.vmax - sc.vmin) <= 1e-12;
        if (opts.viewMode === "Color Gradient" && !isConst) {
          const grad = ctx.createLinearGradient(0, cbY + cbH, 0, cbY);
          for (let k = 0; k < palette.length; k++) {
            const rgb = palette[k];
            grad.addColorStop(k / (palette.length - 1), `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`);
          }
          ctx.fillStyle = grad;
          ctx.fillRect(cbX, cbY, cbW, cbH);
          ctx.strokeStyle = "#475569";
          ctx.lineWidth = 0.8;
          ctx.strokeRect(cbX, cbY, cbW, cbH);
        } else {
          const bh = cbH / 9;
          for (let k = 0; k < 9; k++) {
            const rgb = palette[8 - k];
            ctx.fillStyle = `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
            ctx.fillRect(cbX, cbY + k * bh, cbW, bh);
          }
          ctx.strokeStyle = "#475569";
          ctx.lineWidth = 0.8;
          ctx.strokeRect(cbX, cbY, cbW, cbH);
        }
        ctx.fillStyle = "#0F172A";
        ctx.font = '500 13px Arial, "Segoe UI", sans-serif';
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(sc.vmax.toFixed(Math.min(opts.decimals, 2)), cbX + cbW + 5, cbY + 6);
        ctx.fillText(((sc.vmin + sc.vmax) / 2).toFixed(Math.min(opts.decimals, 2)), cbX + cbW + 5, cbY + cbH / 2);
        ctx.fillText(sc.vmin.toFixed(Math.min(opts.decimals, 2)), cbX + cbW + 5, cbY + cbH - 6);
      }
    }

    if (opts.includeStats) {
      const st = w.stats;
      const meanVal = `${fmt(st.mean)}${u}`;
      const s3Val =
        st.sigma3 !== null
          ? `${fmt(st.sigma3)}${u} [${st.sigma3_pct !== null ? st.sigma3_pct.toFixed(1) + "%" : "N/A"}]`
          : "N/A";
      const rgVal =
        st.range_val !== null
          ? `${fmt(st.range_val)}${u} [${st.range_pct !== null ? st.range_pct.toFixed(1) + "%" : "N/A"}]`
          : "N/A";

      ctx.fillStyle = "#0F172A";
      ctx.font = '500 17.5px Arial, "Segoe UI", "Microsoft YaHei", sans-serif';
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";

      const statRows: Array<[string, string]> = [
        ["Mean", meanVal],
        ["3-sigma", s3Val],
        ["Range", rgVal],
      ];
      const lblW = ctx.measureText("3-sigma").width + 5;
      const colW = ctx.measureText(": ").width;
      const maxValW = Math.max(...statRows.map(([, v]) => ctx.measureText(v).width));
      const blkW = Math.min(cellW - 16, lblW + colW + maxValW);
      const sx = x0 + Math.max(8, Math.round((cellW - blkW) / 2));
      const cxColon = sx + lblW;
      const vx = cxColon + colW;
      const maxAllowValW = Math.max(60, x0 + cellW - 8 - vx);

      statRows.forEach(([lbl, val], idx) => {
        const ty = mapY + waferSize + 19 + idx * 26;
        ctx.fillText(lbl, sx, ty);
        ctx.fillText(":", cxColon, ty);
        ctx.fillText(val, vx, ty, maxAllowValW);
      });
    }
  }

  // 统一 / 手动色阶模式下在拼版总图右侧绘制公共 9 色大色条（大字号无截字）
  if (opts.sharedScale) {
    const gridRight = padX + cols * cellW + (cols - 1) * gapX;
    const cbX = gridRight + 24;
    const cbH = Math.min(580, Math.max(260, rows * cellH - 40));
    const cbY = headerH + (rows * cellH + (rows - 1) * gapY - cbH) / 2;
    const cbW = 32;
    const isConst = Math.abs(opts.globalVmax - opts.globalVmin) <= 1e-12;

    if (opts.unit) {
      ctx.fillStyle = "#0F172A";
      ctx.font = '700 16px Arial, "Segoe UI", "Microsoft YaHei", sans-serif';
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText(opts.unit, cbX + cbW / 2, cbY - 10);
    }

    if (opts.viewMode === "Color Gradient" && !isConst) {
      const grad = ctx.createLinearGradient(0, cbY + cbH, 0, cbY);
      for (let k = 0; k < palette.length; k++) {
        const rgb = palette[k];
        grad.addColorStop(k / (palette.length - 1), `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`);
      }
      ctx.fillStyle = grad;
      ctx.fillRect(cbX, cbY, cbW, cbH);
      ctx.strokeStyle = "#334155";
      ctx.lineWidth = 1;
      ctx.strokeRect(cbX, cbY, cbW, cbH);
    } else {
      const bh = cbH / 9;
      for (let k = 0; k < 9; k++) {
        const rgb = palette[8 - k];
        ctx.fillStyle = `rgb(${rgb[0]},${rgb[1]},${rgb[2]})`;
        ctx.fillRect(cbX, cbY + k * bh, cbW, bh);
      }
      ctx.strokeStyle = "#475569";
      ctx.lineWidth = 1;
      for (let k = 0; k <= 9; k++) {
        const yLine = cbY + k * bh;
        ctx.beginPath();
        ctx.moveTo(cbX, yLine);
        ctx.lineTo(cbX + cbW + 5, yLine);
        ctx.stroke();
      }
    }

    ctx.fillStyle = "#0F172A";
    ctx.font = '500 18px Arial, "Segoe UI", sans-serif';
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    if (isConst) {
      ctx.fillText(`${opts.globalVmin.toFixed(opts.decimals)}`, cbX + cbW + 10, cbY + cbH / 2);
    } else {
      const bh = cbH / 9;
      for (let k = 0; k < 9; k++) {
        const val = opts.globalVmax - ((opts.globalVmax - opts.globalVmin) * k) / 8;
        const ty = opts.viewMode === "Color Gradient" ? cbY + (k * cbH) / 8 : cbY + (k + 0.5) * bh;
        ctx.fillText(val.toFixed(opts.decimals), cbX + cbW + 10, ty);
      }
    }
  }

  return canvas.toDataURL("image/png");
}

/** 组装标准制表符 TSV 汇总表，可直接 Ctrl+V 粘贴至 Excel / PPT 表格 */
export function buildSummaryTsv(
  wafers: DecodedWaferResult[],
  diameterMm: number,
  unit: string,
  decimals: number
): string {
  const f = (v: number | null | undefined, d = decimals) =>
    v === null || v === undefined || !Number.isFinite(v) ? "" : v.toFixed(d);

  const header = [
    "Experiment",
    "N",
    "Excluded",
    "MinEdge(mm)",
    `Mean${unit ? `(${unit})` : ""}`,
    `3-Sigma${unit ? `(${unit})` : ""}`,
    "3-Sigma(%)",
    "NU%_HalfRange(%)",
    "NU%_MinMax(%)",
    `Max${unit ? `(${unit})` : ""}`,
    `Min${unit ? `(${unit})` : ""}`,
    `Range${unit ? `(${unit})` : ""}`,
    "Center-Edge",
  ].join("\t");

  const lines = [header];
  for (const w of wafers) {
    const st = w.stats;
    const minEdge = estimateNominalEdgeDistanceMm(w.points, diameterMm);
    lines.push(
      [
        w.name,
        String(st.n),
        String(w.excludedPoints?.length ?? st.excluded_count ?? 0),
        f(minEdge, 2),
        f(st.mean),
        f(st.sigma3),
        f(st.sigma3_pct, 2),
        f(st.range_pct, 2),
        f(st.nu_minmax_sum_pct, 2),
        f(st.vmax),
        f(st.vmin),
        f(st.range_val),
        f(st.center_minus_edge),
      ].join("\t")
    );
  }
  return lines.join("\r\n");
}
