import React, { useState } from "react";
import type { ExperimentColumn, TableSnapshot } from "../types";
import { buildExperimentPointsPayload } from "../payload";

interface ProcessModalProps {
  snapshot: TableSnapshot;
  onAddDerivedColumn: (col: ExperimentColumn, outputUnit: string, summaryMsg: string) => void;
  onClose: () => void;
}

export const ProcessModal: React.FC<ProcessModalProps> = ({
  snapshot,
  onAddDerivedColumn,
  onClose,
}) => {
  const exps = snapshot.experiments;
  const [preIdx, setPreIdx] = useState(0);
  const [postIdx, setPostIdx] = useState(exps.length > 1 ? 1 : 0);
  const [mode, setMode] = useState<"removal" | "etch_rate">("removal");
  const [preUnit, setPreUnit] = useState("nm");
  const [postUnit, setPostUnit] = useState("nm");
  const [timeVal, setTimeVal] = useState("60");
  const [timeUnit, setTimeUnit] = useState<"s" | "min">("s");
  const [outUnit, setOutUnit] = useState("nm");
  const [outName, setOutName] = useState("");
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleModeChange = (nextMode: "removal" | "etch_rate") => {
    setMode(nextMode);
    setOutUnit(nextMode === "removal" ? "nm" : "nm/min");
  };

  const handleRun = async () => {
    if (!window.waferScopeApi) return;
    setErrMsg(null);
    const preExp = exps[preIdx];
    const postExp = exps[postIdx];
    if (!preExp || !postExp) return;

    const toPts = (exp: ExperimentColumn) =>
      buildExperimentPointsPayload(
        snapshot.rows,
        exp,
        "single",
        "post_minus_pre",
        undefined,
        snapshot.diameterMm,
        snapshot.edgeExclusionMm ?? 0
      ).payloadPoints;

    setBusy(true);
    try {
      const resp = await window.waferScopeApi.deriveProcess({
        mode,
        pre_points: toPts(preExp),
        post_points: toPts(postExp),
        pre_unit: preUnit,
        post_unit: postUnit,
        output_unit: outUnit,
        process_time: mode === "etch_rate" ? Number(timeVal) : null,
        time_unit: timeUnit,
      });
      if (!resp.ok || !resp.data) {
        setErrMsg(resp.error || "工艺派生计算失败");
        return;
      }
      const d = resp.data;
      const defaultName =
        mode === "removal"
          ? `Rem(${preExp.name}-${postExp.name})`
          : `ER(${preExp.name}-${postExp.name})`;
      const valsById = new Map(d.points.map((p) => [p.point_id, p.value]));
      const values = snapshot.rows.map((r) => {
        const v = valsById.get(r.pointId);
        return v === null || v === undefined ? "" : Number(v.toFixed(4)).toString();
      });
      const negWarn =
        d.negative_removal_ids.length > 0
          ? `（注意：${d.negative_removal_ids.length} 点去除量为负已保留）`
          : "";
      onAddDerivedColumn(
        { id: `drv_${Date.now()}`, name: outName.trim() || defaultName, values },
        d.output_unit,
        `已生成派生列「${outName.trim() || defaultName}」[${d.output_unit}]${negWarn}`
      );
      onClose();
    } catch (err) {
      setErrMsg((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" style={{ width: 540 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3>工艺派生计算（Removal / Etch Rate）</h3>
          <button onClick={onClose}>关闭</button>
        </div>
        <div style={{ padding: 18, display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "grid", gridTemplateColumns: "110px 1fr 90px", gap: 8, alignItems: "center" }}>
            <label>计算类型</label>
            <select value={mode} onChange={(e) => handleModeChange(e.target.value as "removal" | "etch_rate")} style={{ gridColumn: "span 2" }}>
              <option value="removal">去除量 Removal = Pre THK − Post THK</option>
              <option value="etch_rate">刻蚀速率 Etch Rate = (Pre − Post) / Process Time</option>
            </select>

            <label>Pre THK 列</label>
            <select value={preIdx} onChange={(e) => setPreIdx(Number(e.target.value))}>
              {exps.map((e, i) => (
                <option key={e.id} value={i}>{e.name}</option>
              ))}
            </select>
            <select value={preUnit} onChange={(e) => setPreUnit(e.target.value)}>
              <option value="A">Å</option>
              <option value="nm">nm</option>
              <option value="um">μm</option>
            </select>

            <label>Post THK 列</label>
            <select value={postIdx} onChange={(e) => setPostIdx(Number(e.target.value))}>
              {exps.map((e, i) => (
                <option key={e.id} value={i}>{e.name}</option>
              ))}
            </select>
            <select value={postUnit} onChange={(e) => setPostUnit(e.target.value)}>
              <option value="A">Å</option>
              <option value="nm">nm</option>
              <option value="um">μm</option>
            </select>

            {mode === "etch_rate" && (
              <>
                <label>工艺时长</label>
                <input type="number" step="any" value={timeVal} onChange={(e) => setTimeVal(e.target.value)} />
                <select value={timeUnit} onChange={(e) => setTimeUnit(e.target.value as "s" | "min")}>
                  <option value="s">秒 (s)</option>
                  <option value="min">分钟 (min)</option>
                </select>
              </>
            )}

            <label>输出单位</label>
            <select value={outUnit} onChange={(e) => setOutUnit(e.target.value)} style={{ gridColumn: "span 2" }}>
              {mode === "removal" ? (
                <>
                  <option value="nm">nm</option>
                  <option value="A">Å</option>
                  <option value="um">μm</option>
                </>
              ) : (
                <>
                  <option value="nm/min">nm/min</option>
                  <option value="nm/s">nm/s</option>
                  <option value="A/min">Å/min</option>
                  <option value="A/s">Å/s</option>
                  <option value="um/min">μm/min</option>
                </>
              )}
            </select>

            <label>新实验列名</label>
            <input
              type="text"
              value={outName}
              onChange={(e) => setOutName(e.target.value)}
              placeholder="留空自动命名"
              style={{ gridColumn: "span 2" }}
            />
          </div>

          {errMsg && <div className="card-err" style={{ textAlign: "left", padding: "8px 10px" }}>{errMsg}</div>}

          <div style={{ fontSize: 11.5, color: "#475569", lineHeight: 1.55 }}>
            先统一换算为内部基准单位 (nm、s) 再按同点 pointId 做差与求速率；缺测点保持空值不填 0；工艺时长须严格大于 0；负去除量自动保留并提示。
          </div>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button onClick={onClose}>取消</button>
            <button className="primary" onClick={handleRun} disabled={busy}>
              {busy ? "计算中..." : "生成派生实验列"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
