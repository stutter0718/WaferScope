import React, { useEffect, useMemo, useState } from "react";
import type {
  CoordRow,
  CustomTemplateRecord,
  DiffFormula,
  ExperimentColumn,
  RateCalcConfig,
  TableSnapshot,
  WorkMode,
} from "../types";
import { BUILTIN_DEFAULT_TEMPLATES, parseExcelClipboard } from "../presets";
import { getDiffFormulaLabel, isRateFormula } from "../payload";

interface DataTablePanelProps {
  workMode: WorkMode;
  diffFormula: DiffFormula;
  rateConfig: RateCalcConfig;
  snapshot: TableSnapshot;
  widthPx: number;
  transposed: boolean;
  onToggleTransposed: () => void;
  onNaturalWidthChange?: (widthPx: number) => void;
  onResetPanelWidth?: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onChange: (next: TableSnapshot) => void;
  onUndo: () => void;
  onRedo: () => void;
  onToggleExcludePoint: (expId: string, pointId: string) => void;
  onRestoreAllExcluded: (expId: string) => void;
  onClearData: () => void;
  onImportTabular: () => void;
  onExportTabular: () => void;
  customTemplates: CustomTemplateRecord[];
  onLoadTemplateRecord: (tpl: CustomTemplateRecord) => void;
  onSaveCustomTemplate: (name: string) => void;
  onDeleteCustomTemplate: (templateId: string) => void;
  onCollapse?: () => void;
}

function isInvalidNumber(raw: string, allowEmpty: boolean): boolean {
  const s = raw.trim();
  if (s === "") return !allowEmpty;
  const n = Number(s);
  return !Number.isFinite(n);
}

/** 精确测量单行文本渲染宽度（缓存离屏 Canvas 上下文，极快零抖动） */
let measureCtx: CanvasRenderingContext2D | null = null;
function measureTextPx(text: string, font = '12px Consolas, "Courier New", monospace'): number {
  if (!text) return 0;
  if (typeof document === "undefined") return text.length * 8;
  if (!measureCtx) {
    const c = document.createElement("canvas");
    measureCtx = c.getContext("2d");
  }
  if (!measureCtx) return text.length * 8;
  measureCtx.font = font;
  return measureCtx.measureText(text).width;
}

export const DataTablePanel: React.FC<DataTablePanelProps> = ({
  workMode,
  diffFormula,
  rateConfig,
  snapshot,
  widthPx,
  transposed,
  onToggleTransposed,
  onNaturalWidthChange,
  onResetPanelWidth,
  canUndo,
  canRedo,
  onChange,
  onUndo,
  onRedo,
  onToggleExcludePoint,
  onRestoreAllExcluded,
  onClearData,
  onImportTabular,
  onExportTabular,
  customTemplates,
  onLoadTemplateRecord,
  onSaveCustomTemplate,
  onDeleteCustomTemplate,
  onCollapse,
}) => {
  const [customColWidths, setCustomColWidths] = useState<Record<string, number>>({});
  const [savingTpl, setSavingTpl] = useState(false);
  const [managingTpl, setManagingTpl] = useState(false);
  const [newTplName, setNewTplName] = useState("");
  const [ctxMenu, setCtxMenu] = useState<{
    x: number;
    y: number;
    expId: string;
    expName: string;
    pointId: string;
    isExcluded: boolean;
    excludedCount: number;
  } | null>(null);

  const isDiff = workMode === "diff";
  const formulaLabel = getDiffFormulaLabel(diffFormula);
  const showPerExpTime = isDiff && isRateFormula(diffFormula);

  useEffect(() => {
    if (!ctxMenu) return;
    const close = () => setCtxMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("click", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [ctxMenu]);

  // 逐列按表头与单元格实际文本精确自动计算推荐列宽（类似 Excel 自动适应列宽）
  const autoColWidths = useMemo(() => {
    const widths: Record<string, number> = {};
    const hdrFont = '600 11.5px "Segoe UI", "Microsoft YaHei", sans-serif';
    const cellFont = '12px Consolas, "Courier New", monospace';

    if (!transposed) {
      widths.idx = Math.max(32, Math.ceil(measureTextPx(String(snapshot.rows.length), cellFont)) + 16);

      let maxX = measureTextPx("X (mm)", hdrFont);
      let maxY = measureTextPx("Y (mm)", hdrFont);
      for (const r of snapshot.rows) {
        maxX = Math.max(maxX, measureTextPx(r.xStr, cellFont));
        maxY = Math.max(maxY, measureTextPx(r.yStr, cellFont));
      }
      widths.x = Math.max(54, Math.min(110, Math.ceil(maxX) + 18));
      widths.y = Math.max(54, Math.min(110, Math.ceil(maxY) + 18));
      widths.edge = 60;

      for (const exp of snapshot.experiments) {
        const hdrNameW = Math.ceil(measureTextPx(exp.name || "Exp", hdrFont));
        const extraHdr = 26 + ((exp.excludedPointIds?.length ?? 0) > 0 ? 26 : 0) + (showPerExpTime ? 54 : 0);

        if (!isDiff) {
          let maxValW = 36;
          for (const v of exp.values) {
            if (v) maxValW = Math.max(maxValW, measureTextPx(v, cellFont));
          }
          const needed = Math.max(hdrNameW + extraHdr, Math.ceil(maxValW) + 20);
          widths[`exp:${exp.id}`] = Math.max(76, Math.min(220, needed));
        } else {
          let maxPreW = measureTextPx("Pre", hdrFont);
          let maxPostW = measureTextPx("Post", hdrFont);
          for (const v of exp.preValues ?? []) {
            if (v) maxPreW = Math.max(maxPreW, measureTextPx(v, cellFont));
          }
          for (const v of exp.postValues ?? []) {
            if (v) maxPostW = Math.max(maxPostW, measureTextPx(v, cellFont));
          }
          let preW = Math.max(58, Math.min(140, Math.ceil(maxPreW) + 18));
          let postW = Math.max(58, Math.min(140, Math.ceil(maxPostW) + 18));
          const minPairW = Math.min(260, hdrNameW + extraHdr + 6);
          if (preW + postW < minPairW) {
            const addEach = Math.ceil((minPairW - preW - postW) / 2);
            preW += addEach;
            postW += addEach;
          }
          widths[`pre:${exp.id}`] = preW;
          widths[`post:${exp.id}`] = postW;
        }
      }
    } else {
      let maxNameW = measureTextPx("实验名称", hdrFont);
      for (const exp of snapshot.experiments) {
        maxNameW = Math.max(maxNameW, measureTextPx(exp.name || "Exp", hdrFont));
      }
      widths.expName = Math.max(116, Math.min(220, Math.ceil(maxNameW) + (isDiff ? 66 : 36)));

      for (let ri = 0; ri < snapshot.rows.length; ri++) {
        const row = snapshot.rows[ri];
        let maxW = measureTextPx(row.pointId, hdrFont);
        for (const exp of snapshot.experiments) {
          if (!isDiff) {
            const v = exp.values[ri];
            if (v) maxW = Math.max(maxW, measureTextPx(v, cellFont));
          } else {
            const v1 = exp.preValues?.[ri];
            const v2 = exp.postValues?.[ri];
            if (v1) maxW = Math.max(maxW, measureTextPx(v1, cellFont));
            if (v2) maxW = Math.max(maxW, measureTextPx(v2, cellFont));
          }
        }
        widths[`pt:${row.pointId}`] = Math.max(54, Math.min(130, Math.ceil(maxW) + 18));
      }
    }
    return widths;
  }, [snapshot.rows, snapshot.experiments, isDiff, transposed, showPerExpTime]);

  const getColW = (key: string): number => customColWidths[key] ?? autoColWidths[key] ?? 72;

  const totalGridWidthPx = useMemo(() => {
    let total = 0;
    if (!transposed) {
      total += getColW("idx") + getColW("x") + getColW("y") + getColW("edge");
      for (const exp of snapshot.experiments) {
        if (!isDiff) total += getColW(`exp:${exp.id}`);
        else total += getColW(`pre:${exp.id}`) + getColW(`post:${exp.id}`);
      }
    } else {
      total += getColW("expName");
      for (const row of snapshot.rows) {
        total += getColW(`pt:${row.pointId}`);
      }
    }
    return total;
  }, [autoColWidths, customColWidths, snapshot.experiments, snapshot.rows, isDiff, transposed]);

  // 把表格所有列总宽实时汇报给外层面板，自动适配左侧面板宽度
  useEffect(() => {
    if (!onNaturalWidthChange) return;
    onNaturalWidthChange(totalGridWidthPx + 18);
  }, [totalGridWidthPx, onNaturalWidthChange]);

  /** Excel 风格：按住列头右边界拖动手动调节该列宽；双击该边界恢复该列自动适配 */
  const startColResize = (e: React.MouseEvent, colKey: string, minW = 46) => {
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = getColW(colKey);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: MouseEvent) => {
      const nextW = Math.max(minW, Math.min(360, Math.round(startW + (ev.clientX - startX))));
      setCustomColWidths((prev) => ({ ...prev, [colKey]: nextW }));
    };
    const onUp = () => {
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const resetColWidth = (e: React.MouseEvent, colKey: string) => {
    e.preventDefault();
    e.stopPropagation();
    setCustomColWidths((prev) => {
      const next = { ...prev };
      delete next[colKey];
      return next;
    });
  };

  const handleAutoFitAll = () => {
    setCustomColWidths({});
    onResetPanelWidth?.();
  };

  const openCellContextMenu = (
    e: React.MouseEvent,
    exp: ExperimentColumn,
    pointId: string,
    hasAnyValue: boolean
  ) => {
    const isExcluded = (exp.excludedPointIds ?? []).includes(pointId);
    if (!hasAnyValue && !isExcluded) return;
    e.preventDefault();
    setCtxMenu({
      x: Math.min(e.clientX, window.innerWidth - 210),
      y: Math.min(e.clientY, window.innerHeight - 100),
      expId: exp.id,
      expName: exp.name,
      pointId,
      isExcluded,
      excludedCount: (exp.excludedPointIds ?? []).length,
    });
  };

  const updateCoord = (rowIdx: number, field: "xStr" | "yStr", val: string) => {
    const nextRows = snapshot.rows.map((r, i) => (i === rowIdx ? { ...r, [field]: val } : r));
    onChange({ ...snapshot, rows: nextRows });
  };

  const updateExpCell = (expIdx: number, rowIdx: number, val: string) => {
    const nextExps = snapshot.experiments.map((exp, ei) => {
      if (ei !== expIdx) return exp;
      const nextVals = [...exp.values];
      nextVals[rowIdx] = val;
      return { ...exp, values: nextVals };
    });
    onChange({ ...snapshot, experiments: nextExps });
  };

  const updateDiffCell = (expIdx: number, rowIdx: number, side: "pre" | "post", val: string) => {
    const nextExps = snapshot.experiments.map((exp, ei) => {
      if (ei !== expIdx) return exp;
      const key = side === "pre" ? "preValues" : "postValues";
      const cur = [...(exp[key] ?? snapshot.rows.map(() => ""))];
      cur[rowIdx] = val;
      return { ...exp, [key]: cur };
    });
    onChange({ ...snapshot, experiments: nextExps });
  };

  const renameExp = (expIdx: number, name: string) => {
    const nextExps = snapshot.experiments.map((exp, ei) => (ei === expIdx ? { ...exp, name } : exp));
    onChange({ ...snapshot, experiments: nextExps });
  };

  const updateExpTime = (expIdx: number, timeStr: string) => {
    const nextExps = snapshot.experiments.map((exp, ei) =>
      ei === expIdx ? { ...exp, processTimeStr: timeStr } : exp
    );
    onChange({ ...snapshot, experiments: nextExps });
  };

  const addExperiment = () => {
    const nextNum = snapshot.experiments.length + 1;
    const empty = snapshot.rows.map(() => "");
    const newExp: ExperimentColumn = isDiff
      ? { id: `exp_${Date.now()}_${nextNum}`, name: `Exp ${nextNum}`, values: [], preValues: [...empty], postValues: [...empty] }
      : { id: `exp_${Date.now()}_${nextNum}`, name: `Exp ${nextNum}`, values: empty };
    onChange({ ...snapshot, experiments: [...snapshot.experiments, newExp] });
  };

  const deleteExperiment = (expIdx: number) => {
    if (snapshot.experiments.length <= 1) return;
    onChange({ ...snapshot, experiments: snapshot.experiments.filter((_, i) => i !== expIdx) });
  };

  const addRow = () => {
    const idx = snapshot.rows.length + 1;
    const nextRows: CoordRow[] = [...snapshot.rows, { pointId: `P${idx}`, xStr: "0", yStr: "0" }];
    const nextExps = snapshot.experiments.map((exp) =>
      isDiff
        ? {
            ...exp,
            preValues: [...(exp.preValues ?? snapshot.rows.map(() => "")), ""],
            postValues: [...(exp.postValues ?? snapshot.rows.map(() => "")), ""],
          }
        : { ...exp, values: [...exp.values, ""] }
    );
    onChange({ ...snapshot, rows: nextRows, experiments: nextExps });
  };

  const handlePasteNormal = (e: React.ClipboardEvent<HTMLInputElement>, startRow: number, startCol: number) => {
    const text = e.clipboardData.getData("text/plain");
    if (!text.includes("\t") && !text.includes("\n") && !text.includes("\r")) return;
    e.preventDefault();
    const matrix = parseExcelClipboard(text);
    if (matrix.length === 0) return;

    const neededRows = startRow + matrix.length;
    const maxCols = Math.max(...matrix.map((r) => r.length));
    const endColExclusive = startCol + maxCols;

    const nextRows = [...snapshot.rows];
    while (nextRows.length < neededRows) {
      nextRows.push({ pointId: `P${nextRows.length + 1}`, xStr: "", yStr: "" });
    }

    if (!isDiff) {
      const neededExps = Math.max(snapshot.experiments.length, endColExclusive - 2);
      const nextExps = snapshot.experiments.map((exp) => {
        const vals = [...exp.values];
        while (vals.length < neededRows) vals.push("");
        return { ...exp, values: vals };
      });
      while (nextExps.length < neededExps) {
        nextExps.push({ id: `exp_${Date.now()}_${nextExps.length + 1}`, name: `Exp ${nextExps.length + 1}`, values: Array(neededRows).fill("") });
      }
      for (let r = 0; r < matrix.length; r++) {
        const ri = startRow + r;
        for (let c = 0; c < matrix[r].length; c++) {
          const ci = startCol + c;
          if (ci === 0) nextRows[ri] = { ...nextRows[ri], xStr: matrix[r][c] };
          else if (ci === 1) nextRows[ri] = { ...nextRows[ri], yStr: matrix[r][c] };
          else nextExps[ci - 2].values[ri] = matrix[r][c];
        }
      }
      onChange({ ...snapshot, rows: nextRows, experiments: nextExps });
      return;
    }

    const dataColsNeeded = Math.max(0, endColExclusive - 2);
    const neededExps = Math.max(snapshot.experiments.length, Math.ceil(dataColsNeeded / 2));
    const nextExps = snapshot.experiments.map((exp) => {
      const pre = [...(exp.preValues ?? [])];
      const post = [...(exp.postValues ?? [])];
      while (pre.length < neededRows) pre.push("");
      while (post.length < neededRows) post.push("");
      return { ...exp, preValues: pre, postValues: post };
    });
    while (nextExps.length < neededExps) {
      nextExps.push({
        id: `exp_${Date.now()}_${nextExps.length + 1}`,
        name: `Exp ${nextExps.length + 1}`,
        values: [],
        preValues: Array(neededRows).fill(""),
        postValues: Array(neededRows).fill(""),
      });
    }

    for (let r = 0; r < matrix.length; r++) {
      const ri = startRow + r;
      for (let c = 0; c < matrix[r].length; c++) {
        const ci = startCol + c;
        if (ci === 0) nextRows[ri] = { ...nextRows[ri], xStr: matrix[r][c] };
        else if (ci === 1) nextRows[ri] = { ...nextRows[ri], yStr: matrix[r][c] };
        else {
          const offset = ci - 2;
          const ei = Math.floor(offset / 2);
          if (offset % 2 === 0) nextExps[ei].preValues![ri] = matrix[r][c];
          else nextExps[ei].postValues![ri] = matrix[r][c];
        }
      }
    }
    onChange({ ...snapshot, rows: nextRows, experiments: nextExps });
  };

  const handlePasteTransposed = (
    e: React.ClipboardEvent<HTMLInputElement>,
    startVirtualRow: number,
    startPt: number
  ) => {
    const text = e.clipboardData.getData("text/plain");
    if (!text.includes("\t") && !text.includes("\n") && !text.includes("\r")) return;
    e.preventDefault();
    const matrix = parseExcelClipboard(text);
    if (matrix.length === 0) return;

    const maxCols = Math.max(...matrix.map((r) => r.length));
    const neededPts = Math.max(snapshot.rows.length, startPt + maxCols);
    const nextRows = [...snapshot.rows];
    while (nextRows.length < neededPts) {
      nextRows.push({ pointId: `P${nextRows.length + 1}`, xStr: "0", yStr: "0" });
    }

    if (!isDiff) {
      const neededExps = Math.max(snapshot.experiments.length, startVirtualRow + matrix.length);
      const nextExps = snapshot.experiments.map((exp) => {
        const vals = [...exp.values];
        while (vals.length < neededPts) vals.push("");
        return { ...exp, values: vals };
      });
      while (nextExps.length < neededExps) {
        nextExps.push({ id: `exp_${Date.now()}_${nextExps.length + 1}`, name: `Exp ${nextExps.length + 1}`, values: Array(neededPts).fill("") });
      }
      for (let r = 0; r < matrix.length; r++) {
        const ei = startVirtualRow + r;
        for (let c = 0; c < matrix[r].length; c++) {
          nextExps[ei].values[startPt + c] = matrix[r][c];
        }
      }
      onChange({ ...snapshot, rows: nextRows, experiments: nextExps });
      return;
    }

    const neededExps = Math.max(snapshot.experiments.length, Math.ceil((startVirtualRow + matrix.length) / 2));
    const nextExps = snapshot.experiments.map((exp) => {
      const pre = [...(exp.preValues ?? [])];
      const post = [...(exp.postValues ?? [])];
      while (pre.length < neededPts) pre.push("");
      while (post.length < neededPts) post.push("");
      return { ...exp, preValues: pre, postValues: post };
    });
    while (nextExps.length < neededExps) {
      nextExps.push({
        id: `exp_${Date.now()}_${nextExps.length + 1}`,
        name: `Exp ${nextExps.length + 1}`,
        values: [],
        preValues: Array(neededPts).fill(""),
        postValues: Array(neededPts).fill(""),
      });
    }
    for (let r = 0; r < matrix.length; r++) {
      const vr = startVirtualRow + r;
      const ei = Math.floor(vr / 2);
      const target = vr % 2 === 0 ? nextExps[ei].preValues! : nextExps[ei].postValues!;
      for (let c = 0; c < matrix[r].length; c++) {
        target[startPt + c] = matrix[r][c];
      }
    }
    onChange({ ...snapshot, rows: nextRows, experiments: nextExps });
  };

  return (
    <aside className="table-pane" style={{ width: widthPx }}>
      <div className="pane-header">
        <span className="pane-title">
          {isDiff ? `Pre/Post 表 (${snapshot.rows.length}×${snapshot.experiments.length})` : `数据表 (${snapshot.rows.length}×${snapshot.experiments.length})`}
        </span>
        <button onClick={onToggleTransposed} title="切换行/列视图（支持横向实验表直接粘贴）">
          {transposed ? "纵表" : "转置"}
        </button>
        <button onClick={handleAutoFitAll} title="按当前数据重新自动适配全部列宽与面板宽度">
          适配宽
        </button>
        <button onClick={onUndo} disabled={!canUndo}>撤销</button>
        <button onClick={onRedo} disabled={!canRedo}>重做</button>
        <button onClick={addExperiment}>+ 实验</button>
        <button onClick={addRow}>+ 测点</button>
        <button
          className="btn-danger-mini"
          onClick={onClearData}
          title="清空当前所有实验数值（保留 X/Y 点位坐标，支持 Ctrl+Z 撤销）"
        >
          清空数据
        </button>
        {onCollapse && (
          <button onClick={onCollapse} title="收起左侧数据表，扩大晶圆画廊视野">«</button>
        )}
      </div>

      <div className="pane-header" style={{ paddingTop: 5, paddingBottom: 5 }}>
        <select
          defaultValue=""
          onChange={(e) => {
            const val = e.target.value;
            e.target.value = "";
            if (!val) return;
            const found =
              BUILTIN_DEFAULT_TEMPLATES.find((t) => t.template_id === val) ??
              customTemplates.find((t) => t.template_id === val);
            if (found) onLoadTemplateRecord(found);
          }}
          title="切换默认模板或已保存的自定义点位模板"
        >
          <option value="" disabled>点位模板...</option>
          {BUILTIN_DEFAULT_TEMPLATES.length > 0 && (
            <optgroup label="默认模板">
              {BUILTIN_DEFAULT_TEMPLATES.map((bt) => (
                <option key={bt.template_id} value={bt.template_id}>
                  {bt.name} ({bt.point_count}点)
                </option>
              ))}
            </optgroup>
          )}
          {customTemplates.length > 0 ? (
            <optgroup label="自定义模板">
              {customTemplates.map((ct) => (
                <option key={ct.template_id} value={ct.template_id}>
                  ★ {ct.name} ({ct.point_count}点 · D{ct.diameter_mm})
                </option>
              ))}
            </optgroup>
          ) : (
            BUILTIN_DEFAULT_TEMPLATES.length === 0 && (
              <option value="" disabled>暂无已保存模板（请先点「存模板」）</option>
            )
          )}
        </select>
        <button
          onClick={() => {
            setSavingTpl((v) => !v);
            setManagingTpl(false);
            setNewTplName(`自定义${snapshot.rows.length}点_D${snapshot.diameterMm}`);
          }}
          title="将当前表格的 X/Y 测点坐标保存为自定义模板"
        >
          存模板
        </button>
        <button
          className={managingTpl ? "active-btn" : ""}
          onClick={() => {
            setManagingTpl((v) => !v);
            setSavingTpl(false);
          }}
          title="查看、套用或删除自定义点位模板"
        >
          管理模板{customTemplates.length > 0 ? ` (${customTemplates.length})` : ""}
        </button>
        <button onClick={onImportTabular}>导入 Excel/CSV</button>
        <button onClick={onExportTabular} title="将当前数据与统计导出为 .xlsx（含多工作表）或 .csv">导出 Excel/CSV</button>
      </div>

      {savingTpl && (
        <div className="pane-header" style={{ paddingTop: 5, paddingBottom: 5, background: "#eff6ff" }}>
          <input
            type="text"
            value={newTplName}
            onChange={(e) => setNewTplName(e.target.value)}
            placeholder="输入模板名称..."
            style={{ flex: 1, minWidth: 110 }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && newTplName.trim()) {
                onSaveCustomTemplate(newTplName.trim());
                setSavingTpl(false);
              }
            }}
          />
          <button
            className="primary"
            onClick={() => {
              if (newTplName.trim()) {
                onSaveCustomTemplate(newTplName.trim());
                setSavingTpl(false);
              }
            }}
          >
            保存
          </button>
          <button onClick={() => setSavingTpl(false)}>取消</button>
        </div>
      )}

      {managingTpl && (
        <div className="tpl-mgr-panel">
          <div className="tpl-mgr-head">
            <strong>点位模板管理</strong>
            <button className="mini-btn" onClick={() => setManagingTpl(false)}>收起</button>
          </div>
          {BUILTIN_DEFAULT_TEMPLATES.map((bt) => (
            <div key={bt.template_id} className="tpl-row">
              <span className="tpl-name">
                {bt.name} <small>({bt.point_count}点 · D{bt.diameter_mm} · 默认)</small>
              </span>
              <button
                className="mini-btn"
                onClick={() => {
                  onLoadTemplateRecord(bt);
                  setManagingTpl(false);
                }}
              >
                套用
              </button>
            </div>
          ))}
          {customTemplates.length === 0 ? (
            <div style={{ fontSize: 11.5, color: "#64748b", padding: "4px 2px" }}>
              暂无自定义模板（点「存模板」可保存当前坐标）
            </div>
          ) : (
            customTemplates.map((ct) => (
              <div key={ct.template_id} className="tpl-row">
                <span className="tpl-name">
                  ★ {ct.name} <small>({ct.point_count}点 · D{ct.diameter_mm})</small>
                </span>
                <div style={{ display: "flex", gap: 4 }}>
                  <button
                    className="mini-btn"
                    onClick={() => {
                      onLoadTemplateRecord(ct);
                      setManagingTpl(false);
                    }}
                  >
                    套用
                  </button>
                  <button
                    className="mini-btn btn-danger-mini"
                    onClick={() => onDeleteCustomTemplate(ct.template_id)}
                    title={`删除自定义模板「${ct.name}」`}
                  >
                    删除
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      )}

      <div className="paste-hint">
        {isDiff
          ? showPerExpTime
            ? `速率模式 (${formulaLabel}，默认 ${rateConfig.timeValue}${rateConfig.timeUnit} → ${rateConfig.outputUnit}) · 拖表头列边可调列宽`
            : `差值模式 (${formulaLabel}) · 列宽自动适配，拖动表头竖线或右侧分隔条可手动调宽`
          : "列宽按数据自动适配 · 拖动表头竖线或右侧分隔条可手动调宽（双击还原）· 右键可软剔除"}
      </div>

      <div className="table-scroll">
        {!transposed ? (
          <table className="data-grid" style={{ tableLayout: "fixed", width: totalGridWidthPx }}>
            <colgroup>
              <col style={{ width: getColW("idx") }} />
              <col style={{ width: getColW("x") }} />
              <col style={{ width: getColW("y") }} />
              <col style={{ width: getColW("edge") }} />
              {!isDiff
                ? snapshot.experiments.map((exp) => (
                    <col key={exp.id} style={{ width: getColW(`exp:${exp.id}`) }} />
                  ))
                : snapshot.experiments.map((exp) => (
                    <React.Fragment key={exp.id}>
                      <col style={{ width: getColW(`pre:${exp.id}`) }} />
                      <col style={{ width: getColW(`post:${exp.id}`) }} />
                    </React.Fragment>
                  ))}
            </colgroup>
            <thead>
              {!isDiff ? (
                <tr>
                  <th>#</th>
                  <th className="resizable-th">
                    X (mm)
                    <span
                      className="col-resizer"
                      onMouseDown={(e) => startColResize(e, "x")}
                      onDoubleClick={(e) => resetColWidth(e, "x")}
                      title="拖动调整列宽；双击自动适配"
                    />
                  </th>
                  <th className="resizable-th">
                    Y (mm)
                    <span
                      className="col-resizer"
                      onMouseDown={(e) => startColResize(e, "y")}
                      onDoubleClick={(e) => resetColWidth(e, "y")}
                      title="拖动调整列宽；双击自动适配"
                    />
                  </th>
                  <th className="resizable-th" title="测点距晶圆外缘距离 = R − √(X²+Y²)">
                    距边
                    <span
                      className="col-resizer"
                      onMouseDown={(e) => startColResize(e, "edge", 44)}
                      onDoubleClick={(e) => resetColWidth(e, "edge")}
                      title="拖动调整列宽；双击自动适配"
                    />
                  </th>
                  {snapshot.experiments.map((exp, ei) => {
                    const exCount = (exp.excludedPointIds ?? []).length;
                    const colKey = `exp:${exp.id}`;
                    return (
                      <th key={exp.id} className="resizable-th">
                        <div className="exp-hdr-wrap">
                          <input className="exp-hdr-input" value={exp.name} onChange={(e) => renameExp(ei, e.target.value)} />
                          {exCount > 0 && (
                            <span className="excluded-badge" title={`已软剔除 ${exCount} 个测点`}>-{exCount}</span>
                          )}
                          <button
                            className="exp-del-btn"
                            onClick={() => deleteExperiment(ei)}
                            disabled={snapshot.experiments.length <= 1}
                            title="删除该实验"
                          >
                            ×
                          </button>
                        </div>
                        <span
                          className="col-resizer"
                          onMouseDown={(e) => startColResize(e, colKey, 64)}
                          onDoubleClick={(e) => resetColWidth(e, colKey)}
                          title="拖动调整此列宽；双击自动适配"
                        />
                      </th>
                    );
                  })}
                </tr>
              ) : (
                <>
                  <tr>
                    <th rowSpan={2}>#</th>
                    <th rowSpan={2} className="resizable-th">
                      X (mm)
                      <span
                        className="col-resizer"
                        onMouseDown={(e) => startColResize(e, "x")}
                        onDoubleClick={(e) => resetColWidth(e, "x")}
                      />
                    </th>
                    <th rowSpan={2} className="resizable-th">
                      Y (mm)
                      <span
                        className="col-resizer"
                        onMouseDown={(e) => startColResize(e, "y")}
                        onDoubleClick={(e) => resetColWidth(e, "y")}
                      />
                    </th>
                    <th rowSpan={2} className="resizable-th" title="测点距晶圆外缘距离 = R − √(X²+Y²)">
                      距边
                      <span
                        className="col-resizer"
                        onMouseDown={(e) => startColResize(e, "edge", 44)}
                        onDoubleClick={(e) => resetColWidth(e, "edge")}
                      />
                    </th>
                    {snapshot.experiments.map((exp, ei) => {
                      const exCount = (exp.excludedPointIds ?? []).length;
                      const tRaw = exp.processTimeStr ?? "";
                      const tBad = showPerExpTime && tRaw.trim() !== "" && (!Number.isFinite(Number(tRaw)) || Number(tRaw) <= 0);
                      return (
                        <th key={exp.id} colSpan={2} className="col-exp-pair">
                          <div className="exp-hdr-wrap">
                            <input
                              className="exp-hdr-input"
                              value={exp.name}
                              onChange={(e) => renameExp(ei, e.target.value)}
                            />
                            {showPerExpTime && (
                              <input
                                className={`exp-time-input ${tBad ? "invalid" : ""}`}
                                value={tRaw}
                                placeholder={`${rateConfig.timeValue}${rateConfig.timeUnit}`}
                                title={`可选：单独覆盖本实验工艺时长 (${rateConfig.timeUnit})`}
                                onChange={(e) => updateExpTime(ei, e.target.value)}
                              />
                            )}
                            {exCount > 0 && (
                              <span className="excluded-badge" title={`已软剔除 ${exCount} 个测点`}>-{exCount}</span>
                            )}
                            <button
                              className="exp-del-btn"
                              onClick={() => deleteExperiment(ei)}
                              disabled={snapshot.experiments.length <= 1}
                              title="删除该实验"
                            >
                              ×
                            </button>
                          </div>
                        </th>
                      );
                    })}
                  </tr>
                  <tr className="sub-hdr-row">
                    {snapshot.experiments.map((exp) => (
                      <React.Fragment key={`${exp.id}_sub`}>
                        <th className="sub-th pre-th resizable-th">
                          Pre
                          <span
                            className="col-resizer"
                            onMouseDown={(e) => startColResize(e, `pre:${exp.id}`, 48)}
                            onDoubleClick={(e) => resetColWidth(e, `pre:${exp.id}`)}
                            title="拖动调整 Pre 列宽；双击自动适配"
                          />
                        </th>
                        <th className="sub-th post-th resizable-th">
                          Post
                          <span
                            className="col-resizer"
                            onMouseDown={(e) => startColResize(e, `post:${exp.id}`, 48)}
                            onDoubleClick={(e) => resetColWidth(e, `post:${exp.id}`)}
                            title="拖动调整 Post 列宽；双击自动适配"
                          />
                        </th>
                      </React.Fragment>
                    ))}
                  </tr>
                </>
              )}
            </thead>
            <tbody>
              {snapshot.rows.map((row, ri) => {
                const xNum = Number(row.xStr);
                const yNum = Number(row.yStr);
                const edgeDist =
                  Number.isFinite(xNum) && Number.isFinite(yNum)
                    ? snapshot.diameterMm / 2 - Math.hypot(xNum, yNum)
                    : null;
                const eeMm = snapshot.edgeExclusionMm ?? 0;
                const edgeClass =
                  edgeDist === null
                    ? ""
                    : edgeDist < -1e-6
                      ? "edge-out"
                      : eeMm > 0 && edgeDist < eeMm - 1e-6
                        ? "edge-ee"
                        : "";
                return (
                  <tr key={row.pointId}>
                    <td className="cell-idx">{ri + 1}</td>
                    <td>
                      <input
                        className={`cell-input ${isInvalidNumber(row.xStr, false) ? "invalid" : ""}`}
                        value={row.xStr}
                        onChange={(e) => updateCoord(ri, "xStr", e.target.value)}
                        onPaste={(e) => handlePasteNormal(e, ri, 0)}
                      />
                    </td>
                    <td>
                      <input
                        className={`cell-input ${isInvalidNumber(row.yStr, false) ? "invalid" : ""}`}
                        value={row.yStr}
                        onChange={(e) => updateCoord(ri, "yStr", e.target.value)}
                        onPaste={(e) => handlePasteNormal(e, ri, 1)}
                      />
                    </td>
                    <td
                      className={`cell-edge ${edgeClass}`}
                      title={
                        edgeDist === null
                          ? "坐标无效"
                          : `径向 R=${(snapshot.diameterMm / 2 - edgeDist).toFixed(2)} mm | 距晶圆边缘 ${edgeDist.toFixed(2)} mm`
                      }
                    >
                      {edgeDist === null ? "—" : edgeDist.toFixed(1)}
                    </td>

                    {!isDiff
                      ? snapshot.experiments.map((exp, ei) => {
                          const val = exp.values[ri] ?? "";
                          const isExcluded = (exp.excludedPointIds ?? []).includes(row.pointId);
                          return (
                            <td key={exp.id} onContextMenu={(e) => openCellContextMenu(e, exp, row.pointId, val.trim() !== "")}>
                              <input
                                className={`cell-input ${isInvalidNumber(val, true) ? "invalid" : ""} ${isExcluded ? "excluded" : ""}`}
                                value={val}
                                placeholder="—"
                                title={isExcluded ? "已手动软剔除（右键恢复参与计算，原始值已保留）" : "右键可软剔除此异常点"}
                                onChange={(e) => updateExpCell(ei, ri, e.target.value)}
                                onPaste={(e) => handlePasteNormal(e, ri, ei + 2)}
                              />
                            </td>
                          );
                        })
                      : snapshot.experiments.map((exp, ei) => {
                          const preVal = exp.preValues?.[ri] ?? "";
                          const postVal = exp.postValues?.[ri] ?? "";
                          const hasAny = preVal.trim() !== "" || postVal.trim() !== "";
                          const isExcluded = (exp.excludedPointIds ?? []).includes(row.pointId);
                          return (
                            <React.Fragment key={exp.id}>
                              <td
                                className="pair-pre-td"
                                onContextMenu={(e) => openCellContextMenu(e, exp, row.pointId, hasAny)}
                              >
                                <input
                                  className={`cell-input ${isInvalidNumber(preVal, true) ? "invalid" : ""} ${isExcluded ? "excluded" : ""}`}
                                  value={preVal}
                                  placeholder="Pre"
                                  title={isExcluded ? "该测点已软剔除（右键恢复）" : "Pre 测量值（右键可软剔除该点）"}
                                  onChange={(e) => updateDiffCell(ei, ri, "pre", e.target.value)}
                                  onPaste={(e) => handlePasteNormal(e, ri, 2 + ei * 2)}
                                />
                              </td>
                              <td
                                className="pair-post-td"
                                onContextMenu={(e) => openCellContextMenu(e, exp, row.pointId, hasAny)}
                              >
                                <input
                                  className={`cell-input ${isInvalidNumber(postVal, true) ? "invalid" : ""} ${isExcluded ? "excluded" : ""}`}
                                  value={postVal}
                                  placeholder="Post"
                                  title={isExcluded ? "该测点已软剔除（右键恢复）" : "Post 测量值（右键可软剔除该点）"}
                                  onChange={(e) => updateDiffCell(ei, ri, "post", e.target.value)}
                                  onPaste={(e) => handlePasteNormal(e, ri, 2 + ei * 2 + 1)}
                                />
                              </td>
                            </React.Fragment>
                          );
                        })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : (
          <table className="data-grid" style={{ tableLayout: "fixed", width: totalGridWidthPx }}>
            <colgroup>
              <col style={{ width: getColW("expName") }} />
              {snapshot.rows.map((row) => (
                <col key={row.pointId} style={{ width: getColW(`pt:${row.pointId}`) }} />
              ))}
            </colgroup>
            <thead>
              <tr>
                <th className="resizable-th">
                  实验名称
                  <span
                    className="col-resizer"
                    onMouseDown={(e) => startColResize(e, "expName", 90)}
                    onDoubleClick={(e) => resetColWidth(e, "expName")}
                    title="拖动调整列宽；双击自动适配"
                  />
                </th>
                {snapshot.rows.map((row) => {
                  const xNum = Number(row.xStr);
                  const yNum = Number(row.yStr);
                  const ed =
                    Number.isFinite(xNum) && Number.isFinite(yNum)
                      ? (snapshot.diameterMm / 2 - Math.hypot(xNum, yNum)).toFixed(1)
                      : "—";
                  const colKey = `pt:${row.pointId}`;
                  return (
                    <th key={row.pointId} className="resizable-th" title={`(${row.xStr}, ${row.yStr}) mm | 距边 ${ed} mm`}>
                      {row.pointId}
                      <span
                        className="col-resizer"
                        onMouseDown={(e) => startColResize(e, colKey, 46)}
                        onDoubleClick={(e) => resetColWidth(e, colKey)}
                        title="拖动调整此列宽；双击自动适配"
                      />
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {!isDiff
                ? snapshot.experiments.map((exp, ei) => (
                    <tr key={exp.id}>
                      <td style={{ background: "#f8fafc", padding: "0 4px" }}>
                        <div className="exp-hdr-wrap">
                          <input className="exp-hdr-input" value={exp.name} onChange={(e) => renameExp(ei, e.target.value)} />
                          <button
                            className="exp-del-btn"
                            onClick={() => deleteExperiment(ei)}
                            disabled={snapshot.experiments.length <= 1}
                          >
                            ×
                          </button>
                        </div>
                      </td>
                      {snapshot.rows.map((row, ri) => {
                        const val = exp.values[ri] ?? "";
                        const isExcluded = (exp.excludedPointIds ?? []).includes(row.pointId);
                        return (
                          <td key={row.pointId} onContextMenu={(e) => openCellContextMenu(e, exp, row.pointId, val.trim() !== "")}>
                            <input
                              className={`cell-input ${isInvalidNumber(val, true) ? "invalid" : ""} ${isExcluded ? "excluded" : ""}`}
                              value={val}
                              placeholder="—"
                              title={isExcluded ? "已手动软剔除（右键恢复参与计算，原始值已保留）" : "右键可软剔除此异常点"}
                              onChange={(e) => updateExpCell(ei, ri, e.target.value)}
                              onPaste={(e) => handlePasteTransposed(e, ei, ri)}
                            />
                          </td>
                        );
                      })}
                    </tr>
                  ))
                : snapshot.experiments.map((exp, ei) => (
                    <React.Fragment key={exp.id}>
                      <tr>
                        <td style={{ background: "#f8fafc", padding: "0 4px" }}>
                          <div className="exp-hdr-wrap">
                            <input className="exp-hdr-input" value={exp.name} onChange={(e) => renameExp(ei, e.target.value)} />
                            <span className="side-tag pre">Pre</span>
                            <button
                              className="exp-del-btn"
                              onClick={() => deleteExperiment(ei)}
                              disabled={snapshot.experiments.length <= 1}
                            >
                              ×
                            </button>
                          </div>
                        </td>
                        {snapshot.rows.map((row, ri) => {
                          const preVal = exp.preValues?.[ri] ?? "";
                          const postVal = exp.postValues?.[ri] ?? "";
                          const isExcluded = (exp.excludedPointIds ?? []).includes(row.pointId);
                          return (
                            <td
                              key={`${row.pointId}_pre`}
                              onContextMenu={(e) => openCellContextMenu(e, exp, row.pointId, preVal.trim() !== "" || postVal.trim() !== "")}
                            >
                              <input
                                className={`cell-input ${isInvalidNumber(preVal, true) ? "invalid" : ""} ${isExcluded ? "excluded" : ""}`}
                                value={preVal}
                                placeholder="Pre"
                                onChange={(e) => updateDiffCell(ei, ri, "pre", e.target.value)}
                                onPaste={(e) => handlePasteTransposed(e, ei * 2, ri)}
                              />
                            </td>
                          );
                        })}
                      </tr>
                      <tr>
                        <td style={{ background: "#f1f5f9", padding: "0 4px", textAlign: "right" }}>
                          <span className="side-tag post">Post</span>
                        </td>
                        {snapshot.rows.map((row, ri) => {
                          const preVal = exp.preValues?.[ri] ?? "";
                          const postVal = exp.postValues?.[ri] ?? "";
                          const isExcluded = (exp.excludedPointIds ?? []).includes(row.pointId);
                          return (
                            <td
                              key={`${row.pointId}_post`}
                              onContextMenu={(e) => openCellContextMenu(e, exp, row.pointId, preVal.trim() !== "" || postVal.trim() !== "")}
                            >
                              <input
                                className={`cell-input ${isInvalidNumber(postVal, true) ? "invalid" : ""} ${isExcluded ? "excluded" : ""}`}
                                value={postVal}
                                placeholder="Post"
                                onChange={(e) => updateDiffCell(ei, ri, "post", e.target.value)}
                                onPaste={(e) => handlePasteTransposed(e, ei * 2 + 1, ri)}
                              />
                            </td>
                          );
                        })}
                      </tr>
                    </React.Fragment>
                  ))}
            </tbody>
          </table>
        )}
      </div>

      {ctxMenu && (
        <div
          className="ctx-menu"
          style={{ left: ctxMenu.x, top: ctxMenu.y }}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="ctx-menu-title">
            {ctxMenu.expName} · {ctxMenu.pointId}
          </div>
          <button
            className="ctx-menu-item"
            onClick={() => {
              onToggleExcludePoint(ctxMenu.expId, ctxMenu.pointId);
              setCtxMenu(null);
            }}
          >
            {ctxMenu.isExcluded ? "↺ 恢复此测点参与计算" : "✕ 软剔除此测点（保留原值）"}
          </button>
          {ctxMenu.excludedCount > 0 && (
            <button
              className="ctx-menu-item"
              onClick={() => {
                onRestoreAllExcluded(ctxMenu.expId);
                setCtxMenu(null);
              }}
            >
              ↺ 恢复本实验全部剔除点 ({ctxMenu.excludedCount})
            </button>
          )}
        </div>
      )}
    </aside>
  );
};
