import type {
  CoordRow,
  DiffFormula,
  ExcludedPointItem,
  ExperimentColumn,
  RateCalcConfig,
  WaferPointItem,
  WorkMode,
} from "./types";

export interface BuiltExperimentPayload {
  payloadPoints: Array<Record<string, unknown>>;
  validPoints: WaferPointItem[];
  excludedPoints: ExcludedPointItem[];
  error?: string;
}

const THICKNESS_TO_NM: Record<string, number> = {
  A: 0.1,
  Å: 0.1,
  nm: 1.0,
  um: 1000.0,
  μm: 1000.0,
};

const TIME_TO_SEC: Record<string, number> = {
  s: 1.0,
  min: 60.0,
};

const RATE_FROM_NM_PER_S: Record<string, number> = {
  "A/s": 10.0,
  "Å/s": 10.0,
  "A/min": 600.0,
  "Å/min": 600.0,
  "nm/s": 1.0,
  "nm/min": 60.0,
  "um/min": 0.06,
  "μm/min": 0.06,
};

export function isRateFormula(formula: DiffFormula): boolean {
  return formula === "er_pre_minus_post" || formula === "dr_post_minus_pre";
}

export function getDiffFormulaLabel(formula: DiffFormula): string {
  switch (formula) {
    case "post_minus_pre":
      return "Post − Pre";
    case "pre_minus_post":
      return "Pre − Post";
    case "er_pre_minus_post":
      return "ER (Pre−Post)/Time";
    case "dr_post_minus_pre":
      return "DR (Post−Pre)/Time";
  }
}

export const DEFAULT_RATE_CONFIG: RateCalcConfig = {
  inputUnit: "nm",
  timeValue: 60,
  timeUnit: "s",
  outputUnit: "nm/min",
};

/**
 * 估算最外圈测点的标称距边距离 (mm)，自动过滤 wafer flat / notch 处向内缩进的少数点。
 * 算法：取距边最小候选带 [dMin, dMin + 2.5mm] 按 0.35mm 聚类，优先取最外圆周主集群均值。
 */
export function estimateNominalEdgeDistanceMm(
  coords: ReadonlyArray<{ x: number; y: number }>,
  diameterMm: number
): number | null {
  const radiusMm = diameterMm / 2;
  if (!Number.isFinite(radiusMm) || radiusMm <= 0) return null;
  const dists: number[] = [];
  for (const pt of coords) {
    if (!Number.isFinite(pt.x) || !Number.isFinite(pt.y)) continue;
    const d = radiusMm - Math.hypot(pt.x, pt.y);
    if (d >= -1e-3 && d <= radiusMm) {
      dists.push(Math.max(0, d));
    }
  }
  if (dists.length === 0) return null;
  dists.sort((a, b) => a - b);
  const dMin = dists[0];

  const band = dists.filter((d) => d <= dMin + 2.5);
  const clusters: number[][] = [];
  for (const d of band) {
    const last = clusters[clusters.length - 1];
    if (!last || d - last[0] > 0.35) {
      clusters.push([d]);
    } else {
      last.push(d);
    }
  }
  if (clusters.length === 0) return Number(dMin.toFixed(2));

  let chosen = clusters[0];
  if (chosen.length <= 1 && clusters.length > 1) {
    const dominant = clusters.reduce((best, cur) => (cur.length > best.length ? cur : best), chosen);
    if (dominant.length >= 4) chosen = dominant;
  }
  const avg = chosen.reduce((acc, v) => acc + v, 0) / chosen.length;
  return Number(avg.toFixed(2));
}

export function estimateNominalEdgeFromRows(rows: ReadonlyArray<CoordRow>, diameterMm: number): number | null {
  const pts: Array<{ x: number; y: number }> = [];
  for (const r of rows) {
    const x = Number(r.xStr);
    const y = Number(r.yStr);
    if (Number.isFinite(x) && Number.isFinite(y)) pts.push({ x, y });
  }
  return estimateNominalEdgeDistanceMm(pts, diameterMm);
}

/**
 * 将单个实验组装为 Python 后端协议点数组，同时拆分有效点与手动软剔除点。
 * - single 模式：直接使用 exp.values
 * - diff 模式：严格按同点配对计算 Post-Pre / Pre-Post / ER=(Pre-Post)/Time / DR=(Post-Pre)/Time
 *   任一侧缺失均保持 missing 不填 0；工艺时长 <= 0 时显式标错绝不静默除零。
 */
export function buildExperimentPointsPayload(
  rows: CoordRow[],
  exp: ExperimentColumn,
  workMode: WorkMode = "single",
  diffFormula: DiffFormula = "post_minus_pre",
  rateConfig: RateCalcConfig = DEFAULT_RATE_CONFIG,
  diameterMm = 200,
  edgeCropMm = 0
): BuiltExperimentPayload {
  const excludedSet = new Set(exp.excludedPointIds ?? []);
  const payloadPoints: Array<Record<string, unknown>> = [];
  const validPoints: WaferPointItem[] = [];
  const excludedPoints: ExcludedPointItem[] = [];
  const radiusMm = diameterMm / 2;
  const hasEdgeCrop = Number.isFinite(edgeCropMm) && edgeCropMm > 0 && edgeCropMm < radiusMm;
  const EDGE_CROP_TOL = 0.05; // 0.05 mm 浮点防误伤容差

  const needRate = workMode === "diff" && isRateFormula(diffFormula);
  let rateFactor = 1.0;
  let rateError: string | undefined;

  if (needRate) {
    const customTimeRaw = (exp.processTimeStr ?? "").trim();
    const effectiveTime = customTimeRaw !== "" ? Number(customTimeRaw) : rateConfig.timeValue;
    if (!Number.isFinite(effectiveTime) || effectiveTime <= 0) {
      rateError = `工艺时长必须大于 0（当前收到 ${customTimeRaw || rateConfig.timeValue}）`;
    } else {
      const inFactor = THICKNESS_TO_NM[rateConfig.inputUnit] ?? 1.0;
      const tSec = effectiveTime * (TIME_TO_SEC[rateConfig.timeUnit] ?? 1.0);
      const outFactor = RATE_FROM_NM_PER_S[rateConfig.outputUnit] ?? 60.0;
      rateFactor = (inFactor / tSec) * outFactor;
    }
  }

  for (let i = 0; i < rows.length; i++) {
    const row = rows[i];
    const x = Number(row.xStr);
    const y = Number(row.yStr);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    const isEdgeCropped = hasEdgeCrop && (radiusMm - Math.hypot(x, y)) < (edgeCropMm - EDGE_CROP_TOL);

    if (workMode === "diff") {
      if (rateError) {
        payloadPoints.push({
          point_id: row.pointId,
          order: i + 1,
          x_mm: x,
          y_mm: y,
          value: null,
          status: "invalid",
          reason: rateError,
        });
        continue;
      }

      const preRaw = (exp.preValues?.[i] ?? "").trim();
      const postRaw = (exp.postValues?.[i] ?? "").trim();
      if (preRaw === "" || postRaw === "") {
        payloadPoints.push({
          point_id: row.pointId,
          order: i + 1,
          x_mm: x,
          y_mm: y,
          value: null,
          status: "missing",
        });
        continue;
      }

      const preV = Number(preRaw);
      const postV = Number(postRaw);
      const bothFinite = Number.isFinite(preV) && Number.isFinite(postV);
      let computedV: number | null = null;
      if (bothFinite) {
        const rawDelta =
          diffFormula === "pre_minus_post" || diffFormula === "er_pre_minus_post"
            ? preV - postV
            : postV - preV;
        computedV = needRate ? rawDelta * rateFactor : rawDelta;
      }

      if (excludedSet.has(row.pointId)) {
        payloadPoints.push({
          point_id: row.pointId,
          order: i + 1,
          x_mm: x,
          y_mm: y,
          value: computedV,
          status: "excluded",
          reason: "manual_exclude",
        });
        excludedPoints.push({
          pointId: row.pointId,
          x,
          y,
          value: computedV,
          preValue: Number.isFinite(preV) ? preV : null,
          postValue: Number.isFinite(postV) ? postV : null,
        });
      } else if (isEdgeCropped) {
        payloadPoints.push({
          point_id: row.pointId,
          order: i + 1,
          x_mm: x,
          y_mm: y,
          value: computedV,
          status: "excluded",
          reason: "edge_crop",
        });
      } else {
        payloadPoints.push({
          point_id: row.pointId,
          order: i + 1,
          x_mm: x,
          y_mm: y,
          value: computedV,
          status: bothFinite ? "valid" : "invalid",
        });
        if (bothFinite && computedV !== null) {
          validPoints.push({
            pointId: row.pointId,
            x,
            y,
            value: computedV,
            preValue: preV,
            postValue: postV,
          });
        }
      }
      continue;
    }

    // 单片模式
    const rawV = (exp.values[i] ?? "").trim();
    if (rawV === "") {
      payloadPoints.push({
        point_id: row.pointId,
        order: i + 1,
        x_mm: x,
        y_mm: y,
        value: null,
        status: "missing",
      });
      continue;
    }

    const v = Number(rawV);
    const isFiniteVal = Number.isFinite(v);

    if (excludedSet.has(row.pointId)) {
      payloadPoints.push({
        point_id: row.pointId,
        order: i + 1,
        x_mm: x,
        y_mm: y,
        value: rawV,
        status: "excluded",
        reason: "manual_exclude",
      });
      excludedPoints.push({
        pointId: row.pointId,
        x,
        y,
        value: isFiniteVal ? v : null,
      });
    } else if (isEdgeCropped) {
      payloadPoints.push({
        point_id: row.pointId,
        order: i + 1,
        x_mm: x,
        y_mm: y,
        value: rawV,
        status: "excluded",
        reason: "edge_crop",
      });
    } else {
      payloadPoints.push({
        point_id: row.pointId,
        order: i + 1,
        x_mm: x,
        y_mm: y,
        value: rawV,
        status: isFiniteVal ? "valid" : "invalid",
      });
      if (isFiniteVal) {
        validPoints.push({ pointId: row.pointId, x, y, value: v });
      }
    }
  }

  return { payloadPoints, validPoints, excludedPoints, error: rateError };
}
