import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  GridDensity,
  CustomTemplateRecord,
  DecodedWaferResult,
  DiffFormula,
  ExcludedPointItem,
  ExperimentColumn,
  InterpMethod,
  ManualScaleLimit,
  PaletteMode,
  RateCalcConfig,
  ScaleMode,
  TableSnapshot,
  ViewMode,
  WaferPointItem,
  WorkMode,
} from "./types";
import {
  makeDefaultDiffStartupSnapshot,
  makeDefaultStartupSnapshot,
} from "./presets";
import {
  buildExperimentPointsPayload,
  DEFAULT_RATE_CONFIG,
  estimateNominalEdgeFromRows,
  getDiffFormulaLabel,
  isRateFormula,
} from "./payload";
import {
  buildSummaryTsv,
  decodeWaferResult,
  renderCompositeToDataUrl,
  renderContactSheetToDataUrl,
} from "./waferCanvas";
import { DataTablePanel } from "./components/DataTablePanel";
import { WaferCard } from "./components/WaferCard";
import { WaferInspectorModal } from "./components/WaferInspectorModal";
import { ProcessModal } from "./components/ProcessModal";
import { DiffCompareModal } from "./components/DiffCompareModal";

function formatMethodLabel(m: InterpMethod): string {
  if (m === "directional_idw") return "定向IDW";
  if (m === "rbf_tps") return "TPS";
  if (m === "linear") return "分片线性";
  return "三次平滑";
}

export const App: React.FC = () => {
  const [workMode, setWorkMode] = useState<WorkMode>("single");
  const [diffFormula, setDiffFormula] = useState<DiffFormula>("post_minus_pre");
  const [rateInputUnit, setRateInputUnit] = useState<RateCalcConfig["inputUnit"]>(DEFAULT_RATE_CONFIG.inputUnit);
  const [rateTimeStr, setRateTimeStr] = useState<string>(String(DEFAULT_RATE_CONFIG.timeValue));
  const [rateTimeUnit, setRateTimeUnit] = useState<RateCalcConfig["timeUnit"]>(DEFAULT_RATE_CONFIG.timeUnit);
  const [rateOutputUnit, setRateOutputUnit] = useState<RateCalcConfig["outputUnit"]>(DEFAULT_RATE_CONFIG.outputUnit);

  const rateConfig: RateCalcConfig = useMemo(
    () => ({
      inputUnit: rateInputUnit,
      timeValue: Number(rateTimeStr),
      timeUnit: rateTimeUnit,
      outputUnit: rateOutputUnit,
    }),
    [rateInputUnit, rateTimeStr, rateTimeUnit, rateOutputUnit]
  );

  const [singleHistory, setSingleHistory] = useState<TableSnapshot[]>(() => [makeDefaultStartupSnapshot()]);
  const [singleHistIdx, setSingleHistIdx] = useState(0);
  const [diffHistory, setDiffHistory] = useState<TableSnapshot[]>(() => [makeDefaultDiffStartupSnapshot()]);
  const [diffHistIdx, setDiffHistIdx] = useState(0);

  const history = workMode === "diff" ? diffHistory : singleHistory;
  const histIdx = workMode === "diff" ? diffHistIdx : singleHistIdx;
  const snapshot = history[histIdx];

  const [method, setMethod] = useState<InterpMethod>("directional_idw");
  const [density, setDensity] = useState<GridDensity>("Normal");
  const [viewMode, setViewMode] = useState<ViewMode>("Color Contour");
  const [paletteMode, setPaletteMode] = useState<PaletteMode>("classic9");
  const [scaleMode, setScaleMode] = useState<ScaleMode>("independent");
  const [manualMin, setManualMin] = useState<string>("95");
  const [manualMax, setManualMax] = useState<string>("105");
  const [showPoints, setShowPoints] = useState(true);
  const [showValues, setShowValues] = useState(true);
  const [unit, setUnit] = useState("");
  const [decimals, setDecimals] = useState(1);
  const [gridCols, setGridCols] = useState<number>(0);
  const [showTable, setShowTable] = useState(true);
  const [tableTransposed, setTableTransposed] = useState(false);
  const [tableNaturalWidth, setTableNaturalWidth] = useState<number>(460);
  const [customTableWidth, setCustomTableWidth] = useState<number | null>(null);
  const [isResizingTable, setIsResizingTable] = useState(false);
  const [windowWidth, setWindowWidth] = useState<number>(() =>
    typeof window !== "undefined" ? window.innerWidth : 1480
  );
  const [showSettingsMenu, setShowSettingsMenu] = useState(false);
  const [showToolsMenu, setShowToolsMenu] = useState(false);
  const [projectFilePath, setProjectFilePath] = useState<string | null>(null);
  const [customTemplates, setCustomTemplates] = useState<CustomTemplateRecord[]>([]);

  useEffect(() => {
    const onResize = () => setWindowWidth(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const [bridgeStatus, setBridgeStatus] = useState<{ ok: boolean; text: string }>({
    ok: false,
    text: "正在连接 Python 内核...",
  });
  const [autoGenerate, setAutoGenerate] = useState(false);
  const [isComputing, setIsComputing] = useState(false);
  const [pendingByMode, setPendingByMode] = useState<Record<WorkMode, boolean>>({ single: false, diff: false });
  const [wafersByMode, setWafersByMode] = useState<Record<WorkMode, DecodedWaferResult[]>>({ single: [], diff: [] });
  const [globalScaleByMode, setGlobalScaleByMode] = useState<Record<WorkMode, { vmin: number; vmax: number }>>({
    single: { vmin: 0, vmax: 1 },
    diff: { vmin: 0, vmax: 1 },
  });
  const [computeMs, setComputeMs] = useState<number | null>(null);
  const wafers = wafersByMode[workMode];
  const globalScale = globalScaleByMode[workMode];
  const hasPendingChanges = pendingByMode[workMode];
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [showProcessModal, setShowProcessModal] = useState(false);
  const [showDiffModal, setShowDiffModal] = useState(false);
  const [exportingBatch, setExportingBatch] = useState(false);
  const [copyingBatch, setCopyingBatch] = useState(false);
  const [showCopyMenu, setShowCopyMenu] = useState(false);
  const [checkedIds, setCheckedIds] = useState<string[]>([]);
  const [toast, setToast] = useState<string | null>(null);

  const revisionRef = useRef(0);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => {
      setToast((prev) => (prev === msg ? null : prev));
    }, 3400);
  }, []);

  const pushSnapshot = useCallback(
    (next: TableSnapshot) => {
      const clampedEe = Math.max(
        0,
        Math.min(Math.max(0, next.diameterMm / 2 - 1), next.edgeExclusionMm ?? 0)
      );
      const tagged: TableSnapshot = { ...next, edgeExclusionMm: clampedEe, workMode };
      if (workMode === "diff") {
        setDiffHistory((prev) => {
          const sliced = prev.slice(0, diffHistIdx + 1);
          const appended = [...sliced, tagged];
          return appended.length > 40 ? appended.slice(appended.length - 40) : appended;
        });
        setDiffHistIdx((prev) => Math.min(prev + 1, 39));
      } else {
        setSingleHistory((prev) => {
          const sliced = prev.slice(0, singleHistIdx + 1);
          const appended = [...sliced, tagged];
          return appended.length > 40 ? appended.slice(appended.length - 40) : appended;
        });
        setSingleHistIdx((prev) => Math.min(prev + 1, 39));
      }
    },
    [workMode, singleHistIdx, diffHistIdx]
  );

  const undo = useCallback(() => {
    if (workMode === "diff") setDiffHistIdx((i) => Math.max(0, i - 1));
    else setSingleHistIdx((i) => Math.max(0, i - 1));
  }, [workMode]);

  const redo = useCallback(() => {
    if (workMode === "diff") setDiffHistIdx((i) => Math.min(diffHistory.length - 1, i + 1));
    else setSingleHistIdx((i) => Math.min(singleHistory.length - 1, i + 1));
  }, [workMode, diffHistory.length, singleHistory.length]);

  const switchWorkMode = useCallback(
    (nextMode: WorkMode) => {
      if (nextMode === workMode) return;
      setWorkMode(nextMode);
      setSelectedId(null);
      setCheckedIds([]);
      showToast(
        nextMode === "diff"
          ? `已切换至「差值模式 (Pre/Post)」，当前按 ${getDiffFormulaLabel(diffFormula)} 绘图`
          : "已切换至「单片模式」，各自模式数据独立保留"
      );
    },
    [workMode, diffFormula, showToast]
  );

  const isRateMode = workMode === "diff" && isRateFormula(diffFormula);
  const effectiveUnit = isRateMode ? rateOutputUnit : unit;

  const handleChangeDiffFormula = (nextFormula: DiffFormula) => {
    setDiffFormula(nextFormula);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey) {
        if ((e.target as HTMLElement)?.tagName !== "INPUT") {
          e.preventDefault();
          undo();
        }
      } else if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === "y" || (e.shiftKey && e.key.toLowerCase() === "z"))) {
        if ((e.target as HTMLElement)?.tagName !== "INPUT") {
          e.preventDefault();
          redo();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [undo, redo]);

  useEffect(() => {
    if (!window.waferScopeApi) {
      setBridgeStatus({ ok: false, text: "未检测到 Electron 桌面桥接" });
      return;
    }
    window.waferScopeApi
      .ping()
      .then((resp) => {
        if (resp.ok && resp.data) {
          setBridgeStatus({ ok: true, text: "离线计算内核就绪 (v1.0.0)" });
        } else {
          setBridgeStatus({ ok: false, text: `内核异常: ${resp.error || "未知"}` });
        }
      })
      .catch((err) => setBridgeStatus({ ok: false, text: `连接失败: ${err.message}` }));

    window.waferScopeApi
      .listCustomTemplates()
      .then((resp) => {
        if (resp.ok && resp.data) setCustomTemplates(resp.data.templates);
      })
      .catch(() => {});
  }, []);

  const buildExperimentsPayloadFor = useCallback(
    (
      snap: TableSnapshot,
      mode: WorkMode,
      formula: DiffFormula,
      rCfg: RateCalcConfig
    ) => {
      const validPointsByExp: Record<string, WaferPointItem[]> = {};
      const excludedPointsByExp: Record<string, ExcludedPointItem[]> = {};
      const manualScaleByExp: Record<string, ManualScaleLimit | null> = {};
      const edgeCropMm = snap.edgeExclusionMm ?? 0;
      const experimentsPayload = snap.experiments.map((exp) => {
        const built = buildExperimentPointsPayload(
          snap.rows,
          exp,
          mode,
          formula,
          rCfg,
          snap.diameterMm,
          edgeCropMm
        );
        validPointsByExp[exp.id] = built.validPoints;
        excludedPointsByExp[exp.id] = built.excludedPoints;
        manualScaleByExp[exp.id] = exp.manualScale ?? null;
        return {
          id: exp.id,
          name: exp.name,
          points: built.payloadPoints,
          vmin: exp.manualScale ? exp.manualScale.min : null,
          vmax: exp.manualScale ? exp.manualScale.max : null,
        };
      });
      return { experimentsPayload, validPointsByExp, excludedPointsByExp, manualScaleByExp };
    },
    []
  );

  const buildExperimentsPayload = useCallback(
    () => buildExperimentsPayloadFor(snapshot, workMode, diffFormula, rateConfig),
    [buildExperimentsPayloadFor, snapshot, workMode, diffFormula, rateConfig]
  );

  const executeComputeBatch = useCallback(
    async (
      snap: TableSnapshot,
      mode: WorkMode,
      formula: DiffFormula,
      rCfg: RateCalcConfig,
      mth: InterpMethod,
      dens: GridDensity,
      silentToast = true
    ) => {
      if (!window.waferScopeApi) return;
      const rev = ++revisionRef.current;
      setIsComputing(true);
      const { experimentsPayload, validPointsByExp, excludedPointsByExp, manualScaleByExp } =
        buildExperimentsPayloadFor(snap, mode, formula, rCfg);
      const t0 = performance.now();
      try {
        const resp = await window.waferScopeApi.computeBatch(
          {
            geometry: { diameter_mm: snap.diameterMm, edge_exclusion_mm: snap.edgeExclusionMm ?? 0 },
            method: mth,
            density: dens,
            grid_size: 201,
            extrapolate: false,
            experiments: experimentsPayload,
          },
          rev
        );
        if (rev !== revisionRef.current) return;
        const dt = performance.now() - t0;
        if (resp.ok && resp.data) {
          const decoded = resp.data.results.map((r) =>
            decodeWaferResult(
              r,
              validPointsByExp[r.id] || [],
              excludedPointsByExp[r.id] || [],
              manualScaleByExp[r.id] ?? null
            )
          );
          setWafersByMode((prev) => ({ ...prev, [mode]: decoded }));
          setGlobalScaleByMode((prev) => ({
            ...prev,
            [mode]: { vmin: resp.data!.global_vmin ?? 0, vmax: resp.data!.global_vmax ?? 1 },
          }));
          setPendingByMode((prev) => ({ ...prev, [mode]: false }));
          setComputeMs(dt);
          if (!silentToast) {
            const okCnt = decoded.filter((d) => d.ok).length;
            showToast(`已生成 ${okCnt}/${decoded.length} 张晶圆图（耗时 ${dt.toFixed(0)} ms）`);
          }
        } else {
          showToast(`批量计算失败：${resp.error || "未知错误"}`);
        }
      } catch (err) {
        if (rev === revisionRef.current) showToast(`计算通信异常：${(err as Error).message}`);
      } finally {
        if (rev === revisionRef.current) setIsComputing(false);
      }
    },
    [buildExperimentsPayloadFor, showToast]
  );

  const handleManualGenerate = useCallback(() => {
    void executeComputeBatch(snapshot, workMode, diffFormula, rateConfig, method, density, false);
  }, [executeComputeBatch, snapshot, workMode, diffFormula, rateConfig, method, density]);

  const handleSetWaferScale = useCallback(
    (expId: string, scale: ManualScaleLimit | null) => {
      let targetName = "";
      const nextExps = snapshot.experiments.map((exp) => {
        if (exp.id !== expId) return exp;
        targetName = exp.name;
        return { ...exp, manualScale: scale };
      });
      pushSnapshot({ ...snapshot, experiments: nextExps });
      // 单片锁限仅改变渲染色阶，直接更新已生成卡片中的 manualScale 实现毫秒级实时刷新
      setWafersByMode((prev) => ({
        ...prev,
        [workMode]: prev[workMode].map((w) => (w.id === expId ? { ...w, manualScale: scale } : w)),
      }));
      if (targetName) {
        showToast(
          scale
            ? `已锁定「${targetName}」色阶：${scale.min.toFixed(decimals)} ~ ${scale.max.toFixed(decimals)}`
            : `已恢复「${targetName}」自动色阶`
        );
      }
    },
    [snapshot, pushSnapshot, workMode, showToast, decimals]
  );

  const handleToggleExcludePoint = useCallback(
    (expId: string, pointId: string) => {
      let actionMsg = "";
      const nextExps = snapshot.experiments.map((exp) => {
        if (exp.id !== expId) return exp;
        const cur = new Set(exp.excludedPointIds ?? []);
        if (cur.has(pointId)) {
          cur.delete(pointId);
          actionMsg = `已恢复「${exp.name}」测点 ${pointId} 参与计算`;
        } else {
          cur.add(pointId);
          actionMsg = `已软剔除「${exp.name}」异常点 ${pointId}（原始值已保留，双击 × 或 Ctrl+Z 可恢复）`;
        }
        return { ...exp, excludedPointIds: Array.from(cur) };
      });
      const nextSnap: TableSnapshot = { ...snapshot, experiments: nextExps };
      pushSnapshot(nextSnap);
      // 大图双击软剔除或右键剔除时立刻重算当前结果，保持所见即所得
      if (selectedId !== null || autoGenerate) {
        void executeComputeBatch(nextSnap, workMode, diffFormula, rateConfig, method, density, true);
      }
      if (actionMsg) showToast(actionMsg);
    },
    [snapshot, pushSnapshot, selectedId, autoGenerate, executeComputeBatch, workMode, diffFormula, rateConfig, method, density, showToast]
  );

  const handleRestoreAllExcluded = useCallback(
    (expId: string) => {
      let targetName = "";
      const nextExps = snapshot.experiments.map((exp) => {
        if (exp.id !== expId) return exp;
        targetName = exp.name;
        return { ...exp, excludedPointIds: [] };
      });
      const nextSnap: TableSnapshot = { ...snapshot, experiments: nextExps };
      pushSnapshot(nextSnap);
      if (selectedId !== null || autoGenerate) {
        void executeComputeBatch(nextSnap, workMode, diffFormula, rateConfig, method, density, true);
      }
      if (targetName) showToast(`已恢复「${targetName}」全部被剔除测点`);
    },
    [snapshot, pushSnapshot, selectedId, autoGenerate, executeComputeBatch, workMode, diffFormula, rateConfig, method, density, showToast]
  );

  const handleClearExperimentData = useCallback(() => {
    const empty = snapshot.rows.map(() => "");
    const nextSnap: TableSnapshot = {
      ...snapshot,
      experiments:
        workMode === "diff"
          ? [
              { id: `diff_exp_${Date.now()}_1`, name: "Exp 1", values: [], preValues: [...empty], postValues: [...empty] },
              { id: `diff_exp_${Date.now()}_2`, name: "Exp 2", values: [], preValues: [...empty], postValues: [...empty] },
            ]
          : [
              { id: `exp_${Date.now()}_1`, name: "Exp 1", values: [...empty] },
              { id: `exp_${Date.now()}_2`, name: "Exp 2", values: [...empty] },
            ],
    };
    pushSnapshot(nextSnap);
    setWafersByMode((prev) => ({ ...prev, [workMode]: [] }));
    setPendingByMode((prev) => ({ ...prev, [workMode]: false }));
    setSelectedId(null);
    setCheckedIds([]);
    showToast("已清空全部实验数据（保留当前点位坐标，按 Ctrl+Z 可撤销）");
  }, [snapshot, workMode, pushSnapshot, showToast]);

  const handleNewProject = useCallback(() => {
    const hasAnyInput =
      singleHistory[singleHistIdx].experiments.some((e) => e.values.some((v) => v.trim() !== "")) ||
      diffHistory[diffHistIdx].experiments.some(
        (e) =>
          (e.preValues ?? []).some((v) => v.trim() !== "") ||
          (e.postValues ?? []).some((v) => v.trim() !== "")
      );
    if (hasAnyInput && !window.confirm("确定新建空白项目吗？当前未保存的实验数据将被清空重置。")) {
      return;
    }
    setSingleHistory([makeDefaultStartupSnapshot()]);
    setSingleHistIdx(0);
    setDiffHistory([makeDefaultDiffStartupSnapshot()]);
    setDiffHistIdx(0);
    setWorkMode("single");
    setDiffFormula("post_minus_pre");
    setWafersByMode({ single: [], diff: [] });
    setGlobalScaleByMode({ single: { vmin: 0, vmax: 1 }, diff: { vmin: 0, vmax: 1 } });
    setPendingByMode({ single: false, diff: false });
    setComputeMs(null);
    setProjectFilePath(null);
    setSelectedId(null);
    setCheckedIds([]);
    showToast("已新建空白项目");
  }, [singleHistory, singleHistIdx, diffHistory, diffHistIdx, showToast]);

  // 自动生成模式开启时防抖计算；手动模式下仅标记待刷新，避免录入/粘贴 100 片时反复重算卡顿
  const isFirstMountRef = useRef(true);
  useEffect(() => {
    if (isFirstMountRef.current) {
      isFirstMountRef.current = false;
      return;
    }
    if (!window.waferScopeApi) return;
    if (!autoGenerate) {
      const hasAnyData = snapshot.experiments.some((e) =>
        workMode === "diff"
          ? (e.preValues ?? []).some((v) => v.trim() !== "") && (e.postValues ?? []).some((v) => v.trim() !== "")
          : e.values.some((v) => v.trim() !== "")
      );
      setPendingByMode((prev) => ({ ...prev, [workMode]: hasAnyData }));
      return;
    }
    const timer = window.setTimeout(() => {
      void executeComputeBatch(snapshot, workMode, diffFormula, rateConfig, method, density, true);
    }, 150);
    return () => window.clearTimeout(timer);
  }, [snapshot, workMode, diffFormula, rateConfig, method, density, autoGenerate, executeComputeBatch]);

  const handleImportTabular = async () => {
    if (!window.waferScopeApi) return;
    const res = await window.waferScopeApi.importTabularDialog();
    if (res.canceled || res.items.length === 0) return;
    const validItems = res.items.filter((it) => it.ok && it.data);
    if (validItems.length === 0) {
      showToast(`导入失败：${res.items[0]?.error || "格式无效"}`);
      return;
    }
    const first = validItems[0].data!;
    const allRawCols =
      validItems.length === 1
        ? first.experiments
        : validItems.flatMap((it, idx) =>
            it.data!.experiments.map((e, ei) => ({ ...e, id: `imp_${Date.now()}_${idx}_${ei}` }))
          );

    const inferredEdge = estimateNominalEdgeFromRows(first.rows, first.diameter_mm);
    const edgeNote = inferredEdge !== null ? `（外圈距边 ${inferredEdge.toFixed(1)}mm）` : "";

    if (workMode === "diff") {
      // 差值模式：将导入列按相邻两两配对为 (Pre, Post)
      const paired: ExperimentColumn[] = [];
      for (let i = 0; i < allRawCols.length; i += 2) {
        const preCol = allRawCols[i];
        const postCol = allRawCols[i + 1];
        const pairName = postCol
          ? preCol.name.replace(/[\s_-]*pre$/i, "") || `Exp ${paired.length + 1}`
          : preCol.name || `Exp ${paired.length + 1}`;
        paired.push({
          id: `imp_diff_${Date.now()}_${paired.length + 1}`,
          name: pairName,
          values: [],
          preValues: [...preCol.values],
          postValues: postCol ? [...postCol.values] : first.rows.map(() => ""),
        });
      }
      const nextDiffSnap: TableSnapshot = {
        workMode: "diff",
        diameterMm: first.diameter_mm,
        edgeExclusionMm: 0,
        rows: first.rows,
        experiments: paired,
      };
      pushSnapshot(nextDiffSnap);
      void executeComputeBatch(nextDiffSnap, "diff", diffFormula, rateConfig, method, density, true);
      const oddHint = allRawCols.length % 2 === 1 ? "（末组仅含 Pre，请补填 Post）" : "";
      showToast(`已导入并两两配对 ${paired.length} 组 Pre/Post 实验${edgeNote}${oddHint}`);
      return;
    }

    if (validItems.length === 1) {
      const nextSingleSnap: TableSnapshot = {
        workMode: "single",
        diameterMm: first.diameter_mm,
        edgeExclusionMm: 0,
        rows: first.rows,
        experiments: first.experiments,
      };
      pushSnapshot(nextSingleSnap);
      void executeComputeBatch(nextSingleSnap, "single", diffFormula, rateConfig, method, density, true);
      const warnSuffix = first.warnings.length > 0 ? `（${first.warnings.join("；")}）` : "";
      showToast(`已导入 ${first.rows.length} 点 × ${first.experiments.length} 组${edgeNote}${warnSuffix}`);
    } else {
      const nextMergedSnap: TableSnapshot = {
        workMode: "single",
        diameterMm: first.diameter_mm,
        edgeExclusionMm: 0,
        rows: first.rows,
        experiments: allRawCols,
      };
      pushSnapshot(nextMergedSnap);
      void executeComputeBatch(nextMergedSnap, "single", diffFormula, rateConfig, method, density, true);
      showToast(`已合并导入 ${validItems.length} 份文件（共 ${allRawCols.length} 组实验）${edgeNote}`);
    }
  };

  const handleExportTabular = useCallback(async () => {
    if (!window.waferScopeApi) return;
    const { experimentsPayload } = buildExperimentsPayload();
    const enrichedExps = snapshot.experiments.map((exp, idx) => ({
      ...experimentsPayload[idx],
      values: exp.values,
      preValues: exp.preValues ?? [],
      postValues: exp.postValues ?? [],
    }));
    const formulaShort =
      diffFormula === "post_minus_pre"
        ? "Post-Pre"
        : diffFormula === "pre_minus_post"
          ? "Pre-Post"
          : diffFormula === "er_pre_minus_post"
            ? "ER"
            : "DR";
    const res = await window.waferScopeApi.exportTabularDialog({
      geometry: { diameter_mm: snapshot.diameterMm, edge_exclusion_mm: snapshot.edgeExclusionMm ?? 0 },
      work_mode: workMode,
      diff_formula_label: formulaShort,
      unit: effectiveUnit,
      rows: snapshot.rows,
      experiments: enrichedExps,
    });
    if (!res.canceled && res.resp?.ok && res.resp.data) {
      const d = res.resp.data;
      const sheetInfo = d.sheet_names.length > 0 ? `（工作表：${d.sheet_names.join(" / ")}）` : "";
      showToast(`已导出 ${d.format.toUpperCase()}（${d.row_count}点 × ${d.experiment_count}组）${sheetInfo} → ${d.output_path}`);
    } else if (!res.canceled) {
      showToast(`导出 Excel/CSV 失败：${res.resp?.error || "未知错误"}`);
    }
  }, [buildExperimentsPayload, snapshot, workMode, diffFormula, effectiveUnit, showToast]);

  const handleAddDerivedColumn = (col: ExperimentColumn, outputUnit: string, summaryMsg: string) => {
    pushSnapshot({ ...snapshot, experiments: [...snapshot.experiments, col] });
    setUnit(outputUnit);
    showToast(summaryMsg);
  };

  const handleExportBatch = async () => {
    if (!window.waferScopeApi || wafers.length === 0) return;
    setExportingBatch(true);
    try {
      const { experimentsPayload } = buildExperimentsPayload();
      const res = await window.waferScopeApi.exportBatchDialog({
        geometry: { diameter_mm: snapshot.diameterMm, edge_exclusion_mm: snapshot.edgeExclusionMm ?? 0 },
        method,
        density,
        view_mode: viewMode,
        scale_mode: scaleMode,
        vmin: scaleMode === "manual" ? Number(manualMin) : null,
        vmax: scaleMode === "manual" ? Number(manualMax) : null,
        unit: effectiveUnit,
        decimals,
        show_site_values: showValues,
        cols: gridCols,
        experiments: experimentsPayload,
      });
      if (!res.canceled && res.resp?.ok && res.resp.data) {
        showToast(
          `批量导出成功：${res.resp.data.exported_count} 张单图 + 拼版总图 + batch_summary.csv → ${res.resp.data.output_dir}`
        );
      } else if (!res.canceled) {
        showToast(`批量导出失败：${res.resp?.error || "未知错误"}`);
      }
    } finally {
      setExportingBatch(false);
    }
  };

  const handleSaveProject = useCallback(
    async (saveAs: boolean) => {
      if (!window.waferScopeApi) return;
      const statePayload = {
        workMode,
        diffFormula,
        rateConfig,
        method,
        density,
        viewMode,
        paletteMode,
        scaleMode,
        manualMin,
        manualMax,
        unit,
        decimals,
        showPoints,
        showValues,
        gridCols,
        singleSnapshot: singleHistory[singleHistIdx],
        diffSnapshot: diffHistory[diffHistIdx],
      };
      const res = await window.waferScopeApi.saveProjectDialog({
        state: statePayload,
        currentPath: saveAs ? null : projectFilePath,
      });
      if (!res.canceled && res.resp?.ok && res.resp.data) {
        setProjectFilePath(res.resp.data.file_path);
        showToast(`项目已保存（原子写入校验完成）：${res.resp.data.file_path}`);
      } else if (!res.canceled) {
        showToast(`保存项目失败：${res.resp?.error || "未知错误"}`);
      }
    },
    [
      workMode,
      diffFormula,
      rateConfig,
      method,
      density,
      viewMode,
      paletteMode,
      scaleMode,
      manualMin,
      manualMax,
      unit,
      decimals,
      showPoints,
      showValues,
      gridCols,
      singleHistory,
      singleHistIdx,
      diffHistory,
      diffHistIdx,
      projectFilePath,
      showToast,
    ]
  );

  const handleOpenProject = useCallback(async () => {
    if (!window.waferScopeApi) return;
    const res = await window.waferScopeApi.openProjectDialog();
    if (res.canceled) return;
    if (!res.resp?.ok || !res.resp.data) {
      showToast(`打开项目失败：${res.resp?.error || "文件损坏或格式不兼容"}`);
      return;
    }
    const d = res.resp.data;
    const st = d.state as Record<string, unknown>;
    if (st.singleSnapshot) {
      setSingleHistory([st.singleSnapshot as TableSnapshot]);
      setSingleHistIdx(0);
    }
    if (st.diffSnapshot) {
      setDiffHistory([st.diffSnapshot as TableSnapshot]);
      setDiffHistIdx(0);
    }
    if (st.workMode === "single" || st.workMode === "diff") setWorkMode(st.workMode);
    if (typeof st.diffFormula === "string") setDiffFormula(st.diffFormula as DiffFormula);
    if (st.rateConfig && typeof st.rateConfig === "object") {
      const rc = st.rateConfig as Partial<RateCalcConfig>;
      if (rc.inputUnit) setRateInputUnit(rc.inputUnit);
      if (rc.timeValue !== undefined) setRateTimeStr(String(rc.timeValue));
      if (rc.timeUnit) setRateTimeUnit(rc.timeUnit);
      if (rc.outputUnit) setRateOutputUnit(rc.outputUnit);
    }
    if (typeof st.method === "string") setMethod(st.method as InterpMethod);
    if (typeof st.density === "string") setDensity(st.density as GridDensity);
    if (typeof st.viewMode === "string") setViewMode(st.viewMode as ViewMode);
    if (typeof st.paletteMode === "string") setPaletteMode(st.paletteMode as PaletteMode);
    if (typeof st.scaleMode === "string") setScaleMode(st.scaleMode as ScaleMode);
    if (typeof st.manualMin === "string") setManualMin(st.manualMin);
    if (typeof st.manualMax === "string") setManualMax(st.manualMax);
    if (typeof st.unit === "string") setUnit(st.unit);
    if (typeof st.decimals === "number") setDecimals(st.decimals);
    if (typeof st.showPoints === "boolean") setShowPoints(st.showPoints);
    if (typeof st.showValues === "boolean") setShowValues(st.showValues);
    if (typeof st.gridCols === "number") setGridCols(st.gridCols);
    setProjectFilePath(d.file_path);
    setSelectedId(null);
    setCheckedIds([]);
    const loadedMode: WorkMode = st.workMode === "diff" ? "diff" : "single";
    const loadedSnap = (loadedMode === "diff" ? st.diffSnapshot : st.singleSnapshot) as TableSnapshot | undefined;
    if (loadedSnap) {
      const loadedFormula = (typeof st.diffFormula === "string" ? st.diffFormula : diffFormula) as DiffFormula;
      const loadedRate = (st.rateConfig && typeof st.rateConfig === "object" ? { ...rateConfig, ...(st.rateConfig as Partial<RateCalcConfig>) } : rateConfig) as RateCalcConfig;
      const loadedMethod = (typeof st.method === "string" ? st.method : method) as InterpMethod;
      const loadedDensity = (typeof st.density === "string" ? st.density : density) as GridDensity;
      void executeComputeBatch(loadedSnap, loadedMode, loadedFormula, loadedRate, loadedMethod, loadedDensity, true);
    }
    const warnStr = d.warnings.length > 0 ? `（${d.warnings.join("；")}）` : "";
    showToast(`已打开项目「${d.project_name}」${warnStr}`);
  }, [showToast, executeComputeBatch, diffFormula, rateConfig, method, density]);

  const handleExportHtmlReport = useCallback(async () => {
    if (!window.waferScopeApi || wafers.length === 0) return;
    const { experimentsPayload } = buildExperimentsPayload();
    const res = await window.waferScopeApi.exportHtmlReportDialog({
      geometry: { diameter_mm: snapshot.diameterMm, edge_exclusion_mm: snapshot.edgeExclusionMm ?? 0 },
      title: projectFilePath ? `WaferScope 分析报告 · ${projectFilePath.split(/[\\/]/).pop()}` : "WaferScope 离线分析报告",
      work_mode: workMode,
      diff_formula: diffFormula,
      method,
      density,
      view_mode: viewMode,
      scale_mode: scaleMode,
      vmin: scaleMode === "manual" ? Number(manualMin) : null,
      vmax: scaleMode === "manual" ? Number(manualMax) : null,
      unit: effectiveUnit,
      decimals,
      show_site_values: showValues,
      experiments: experimentsPayload,
    });
    if (!res.canceled && res.resp?.ok && res.resp.data) {
      showToast(`已导出离线自含 HTML 报告（${res.resp.data.wafer_count} 片）：${res.resp.data.output_path}`);
    } else if (!res.canceled) {
      showToast(`导出 HTML 报告失败：${res.resp?.error || "未知错误"}`);
    }
  }, [
    wafers.length,
    buildExperimentsPayload,
    snapshot.diameterMm,
    snapshot.edgeExclusionMm,
    projectFilePath,
    workMode,
    diffFormula,
    method,
    density,
    viewMode,
    scaleMode,
    manualMin,
    manualMax,
    effectiveUnit,
    decimals,
    showValues,
    showToast,
  ]);

  const handleSaveCustomTemplate = useCallback(
    async (name: string) => {
      if (!window.waferScopeApi) return;
      const resp = await window.waferScopeApi.saveCustomTemplate({
        name,
        diameter_mm: snapshot.diameterMm,
        edge_exclusion_mm: snapshot.edgeExclusionMm ?? 0,
        rows: snapshot.rows,
      });
      if (resp.ok && resp.data) {
        setCustomTemplates(resp.data.templates);
        showToast(`已保存自定义点位模板「${resp.data.template.name}」(${resp.data.template.point_count}点)`);
      } else {
        showToast(`保存模板失败：${resp.error || "未知错误"}`);
      }
    },
    [snapshot.diameterMm, snapshot.edgeExclusionMm, snapshot.rows, showToast]
  );

  const handleLoadCustomTemplate = useCallback(
    (tpl: CustomTemplateRecord) => {
      const empty = tpl.rows.map(() => "");
      pushSnapshot({
        workMode,
        diameterMm: tpl.diameter_mm,
        edgeExclusionMm: 0,
        rows: tpl.rows.map((r) => ({ ...r })),
        experiments:
          workMode === "diff"
            ? [
                { id: `exp_${Date.now()}_1`, name: "Exp 1", values: [], preValues: [...empty], postValues: [...empty] },
                { id: `exp_${Date.now()}_2`, name: "Exp 2", values: [], preValues: [...empty], postValues: [...empty] },
              ]
            : [
                { id: `exp_${Date.now()}_1`, name: "Exp 1", values: [...empty] },
                { id: `exp_${Date.now()}_2`, name: "Exp 2", values: [...empty] },
              ],
      });
      showToast(`已套用自定义模板「${tpl.name}」(${tpl.rows.length}点)`);
    },
    [workMode, pushSnapshot, showToast]
  );

  const handleDeleteCustomTemplate = useCallback(
    async (templateId: string) => {
      if (!window.waferScopeApi) return;
      const resp = await window.waferScopeApi.deleteCustomTemplate(templateId);
      if (resp.ok && resp.data) {
        setCustomTemplates(resp.data.templates);
        showToast("已删除该自定义点位模板");
      }
    },
    [showToast]
  );

  const menuHandlersRef = useRef<Record<string, () => void>>({});
  menuHandlersRef.current = {
    "new-project": () => { handleNewProject(); },
    "open-project": () => { void handleOpenProject(); },
    "save-project": () => { void handleSaveProject(false); },
    "save-project-as": () => { void handleSaveProject(true); },
    "import-tabular": () => { void handleImportTabular(); },
    "export-tabular": () => { void handleExportTabular(); },
    "export-html-report": () => { void handleExportHtmlReport(); },
    "export-batch": () => { void handleExportBatch(); },
    "generate-maps": () => { handleManualGenerate(); },
    "toggle-table": () => setShowTable((v) => !v),
    undo: () => {
      if ((document.activeElement as HTMLElement)?.tagName === "INPUT") {
        document.execCommand("undo");
      } else {
        undo();
      }
    },
    redo: () => {
      if ((document.activeElement as HTMLElement)?.tagName === "INPUT") {
        document.execCommand("redo");
      } else {
        redo();
      }
    },
  };

  useEffect(() => {
    if (!window.waferScopeApi?.onMenuAction) return;
    return window.waferScopeApi.onMenuAction((action) => {
      menuHandlersRef.current[action]?.();
    });
  }, []);

  useEffect(() => {
    if (!showCopyMenu && !showSettingsMenu && !showToolsMenu) return;
    const close = () => {
      setShowCopyMenu(false);
      setShowSettingsMenu(false);
      setShowToolsMenu(false);
    };
    window.addEventListener("click", close);
    return () => window.removeEventListener("click", close);
  }, [showCopyMenu, showSettingsMenu, showToolsMenu]);

  // 同步清理已删除实验的勾选状态
  useEffect(() => {
    const validIds = new Set(wafers.map((w) => w.id));
    setCheckedIds((prev) => {
      const next = prev.filter((id) => validIds.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [wafers]);

  const selectedWafer = useMemo(() => wafers.find((w) => w.id === selectedId) ?? null, [wafers, selectedId]);

  const checkedSet = useMemo(() => new Set(checkedIds), [checkedIds]);
  const targetWafers = useMemo(
    () => (checkedIds.length > 0 ? wafers.filter((w) => checkedSet.has(w.id)) : wafers),
    [wafers, checkedIds.length, checkedSet]
  );

  const toggleCheckWafer = useCallback((id: string) => {
    setCheckedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }, []);

  const resolveScale = useCallback(
    (w: DecodedWaferResult): { vmin: number; vmax: number } => {
      if (w.manualScale && Number.isFinite(w.manualScale.min) && Number.isFinite(w.manualScale.max) && w.manualScale.min <= w.manualScale.max) {
        return { vmin: w.manualScale.min, vmax: w.manualScale.max };
      }
      if (scaleMode === "manual") {
        const lo = Number(manualMin);
        const hi = Number(manualMax);
        if (Number.isFinite(lo) && Number.isFinite(hi) && lo <= hi) return { vmin: lo, vmax: hi };
      }
      if (scaleMode === "unified") return globalScale;
      return { vmin: w.stats.vmin ?? globalScale.vmin, vmax: w.stats.vmax ?? globalScale.vmax };
    },
    [scaleMode, manualMin, manualMax, globalScale]
  );

  const handleQuickCopyCard = useCallback(
    async (w: DecodedWaferResult) => {
      if (!window.waferScopeApi || !w.ok) return;
      const sc = resolveScale(w);
      const dataUrl = renderCompositeToDataUrl(
        w,
        {
          diameterMm: snapshot.diameterMm,
          edgeExclusionMm: snapshot.edgeExclusionMm ?? 0,
          viewMode,
          paletteMode,
          vmin: sc.vmin,
          vmax: sc.vmax,
          showPoints,
          showValues,
          decimals,
          showExcludedMarkers: false,
        },
        effectiveUnit,
        true
      );
      await window.waferScopeApi.copyImageDataUrl(dataUrl);
      showToast(`已复制「${w.name}」带统计合成图，直接切到 PPT 按 Ctrl+V 即可`);
    },
    [snapshot.diameterMm, snapshot.edgeExclusionMm, viewMode, paletteMode, resolveScale, showPoints, showValues, decimals, effectiveUnit, showToast]
  );

  const handleBatchCopyContactSheet = async (includeStats: boolean) => {
    if (!window.waferScopeApi || targetWafers.length === 0) return;
    setShowCopyMenu(false);
    setCopyingBatch(true);
    try {
      const ee = snapshot.edgeExclusionMm ?? 0;
      const hasPerWaferLock = targetWafers.some((w) => Boolean(w.manualScale));
      const shared = scaleMode !== "independent" && !hasPerWaferLock;
      const useLo = scaleMode === "manual" && Number.isFinite(Number(manualMin)) ? Number(manualMin) : globalScale.vmin;
      const useHi = scaleMode === "manual" && Number.isFinite(Number(manualMax)) ? Number(manualMax) : globalScale.vmax;
      const dataUrl = renderContactSheetToDataUrl(targetWafers, {
        diameterMm: snapshot.diameterMm,
        edgeExclusionMm: ee,
        viewMode,
        paletteMode,
        sharedScale: shared,
        globalVmin: useLo,
        globalVmax: useHi,
        resolveWaferScale: resolveScale,
        showPoints,
        showValues,
        decimals,
        unit: effectiveUnit,
        cols: gridCols,
        includeStats,
        subtitle: `WaferScope ${workMode === "diff" ? getDiffFormulaLabel(diffFormula) : "晶圆"} 对比 (${targetWafers.length}片 · D=${snapshot.diameterMm}mm${ee > 0 ? ` · EE=${ee}mm` : ""} · ${formatMethodLabel(method)}${method === "directional_idw" ? "/" + density : ""})`,
      });
      await window.waferScopeApi.copyImageDataUrl(dataUrl);
      showToast(
        `已复制 ${targetWafers.length} 片 PPT 拼版对比图${includeStats ? "（含统计）" : "（纯图紧凑版）"}，切到 PowerPoint 按 Ctrl+V 即可粘贴`
      );
    } finally {
      setCopyingBatch(false);
    }
  };

  const handleBatchCopyMultiFiles = async () => {
    if (!window.waferScopeApi || targetWafers.length === 0) return;
    setShowCopyMenu(false);
    setCopyingBatch(true);
    try {
      const validList = targetWafers.filter((w) => w.ok);
      const items = validList.map((w) => {
        const sc = resolveScale(w);
        return {
          name: w.name,
          dataUrl: renderCompositeToDataUrl(
            w,
            {
              diameterMm: snapshot.diameterMm,
              edgeExclusionMm: snapshot.edgeExclusionMm ?? 0,
              viewMode,
              paletteMode,
              vmin: sc.vmin,
              vmax: sc.vmax,
              showPoints,
              showValues,
              decimals,
              showExcludedMarkers: false,
            },
            effectiveUnit,
            true
          ),
        };
      });
      const resp = await window.waferScopeApi.copyImagesAsFiles(items);
      if (resp.ok) {
        showToast(`已复制 ${resp.count} 张独立高清 PNG 到系统剪贴板，可在 PPT / 文件夹 / 微信中直接 Ctrl+V 粘贴`);
      } else {
        showToast(`批量复制图片文件失败：${resp.error || "未知错误"}`);
      }
    } catch (err) {
      showToast(`批量复制失败：${(err as Error).message}`);
    } finally {
      setCopyingBatch(false);
    }
  };

  const handleBatchCopySummaryTsv = async () => {
    if (!window.waferScopeApi || targetWafers.length === 0) return;
    setShowCopyMenu(false);
    const tsv = buildSummaryTsv(targetWafers, snapshot.diameterMm, effectiveUnit, decimals);
    await window.waferScopeApi.copyText(tsv);
    showToast(`已复制 ${targetWafers.length} 组统计汇总表（TSV），切到 Excel 或 PPT 表格按 Ctrl+V 即可分列粘贴`);
  };

  const autoTableWidth = useMemo(() => {
    const maxAuto = Math.max(360, Math.round(windowWidth * 0.56));
    return Math.max(300, Math.min(maxAuto, Math.round(tableNaturalWidth)));
  }, [tableNaturalWidth, windowWidth]);

  const effectiveTableWidth = customTableWidth ?? autoTableWidth;

  const handleStartTableResize = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      e.preventDefault();
      const startX = e.clientX;
      const startW = effectiveTableWidth;
      setIsResizingTable(true);
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";

      const onMove = (ev: MouseEvent) => {
        const maxW = Math.max(360, Math.round(window.innerWidth * 0.78));
        const nextW = Math.max(260, Math.min(maxW, Math.round(startW + (ev.clientX - startX))));
        setCustomTableWidth(nextW);
      };
      const onUp = () => {
        setIsResizingTable(false);
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    },
    [effectiveTableWidth]
  );

  const handleResetTableWidth = useCallback(() => {
    setCustomTableWidth(null);
    showToast("已恢复数据表自动适配宽度");
  }, [showToast]);

  const nominalEdgeMm = useMemo(
    () => estimateNominalEdgeFromRows(snapshot.rows, snapshot.diameterMm),
    [snapshot.rows, snapshot.diameterMm]
  );

  const gridTemplateStyle =
    gridCols > 0
      ? { gridTemplateColumns: `repeat(${gridCols}, minmax(215px, 1fr))` }
      : { gridTemplateColumns: "repeat(auto-fill, minmax(228px, 1fr))" };

  return (
    <div className="app-shell">
      <header className="toolbar">
        <div className="brand">
          <span>WaferScope</span>
        </div>

        <div className="mode-switch" role="tablist" aria-label="工作模式">
          <button
            className={`mode-tab ${workMode === "single" ? "active" : ""}`}
            onClick={() => switchWorkMode("single")}
            title="单片模式：每个实验 1 列数据直接绘图"
          >
            单片模式
          </button>
          <button
            className={`mode-tab ${workMode === "diff" ? "active" : ""}`}
            onClick={() => switchWorkMode("diff")}
            title="差值模式：每个实验含 Pre / Post 两列，默认按 Post − Pre 绘图"
          >
            差值模式
          </button>
        </div>

        {workMode === "diff" && (
          <div className="diff-rate-bar">
            <select
              className="diff-formula-select"
              value={diffFormula}
              onChange={(e) => handleChangeDiffFormula(e.target.value as DiffFormula)}
              title="选择差值或速率计算公式"
            >
              <option value="post_minus_pre">Post − Pre</option>
              <option value="pre_minus_post">Pre − Post</option>
              <option value="er_pre_minus_post">ER: (Pre−Post)/t</option>
              <option value="dr_post_minus_pre">DR: (Post−Pre)/t</option>
            </select>
            {isRateFormula(diffFormula) && (
              <>
                <select
                  value={rateInputUnit}
                  onChange={(e) => setRateInputUnit(e.target.value as RateCalcConfig["inputUnit"])}
                  title="Pre / Post 原始厚度单位"
                >
                  <option value="nm">nm</option>
                  <option value="A">Å</option>
                  <option value="um">μm</option>
                </select>
                <input
                  className={`num-small ${!Number.isFinite(Number(rateTimeStr)) || Number(rateTimeStr) <= 0 ? "invalid" : ""}`}
                  style={{ width: 52 }}
                  type="number"
                  step="any"
                  min={0}
                  value={rateTimeStr}
                  onChange={(e) => setRateTimeStr(e.target.value)}
                  title="默认工艺时长（表格表头可为单片单独覆盖）"
                />
                <select
                  value={rateTimeUnit}
                  onChange={(e) => setRateTimeUnit(e.target.value as RateCalcConfig["timeUnit"])}
                  title="时间单位"
                >
                  <option value="s">s</option>
                  <option value="min">min</option>
                </select>
                <span style={{ fontSize: 11, color: "#64748b" }}>→</span>
                <select
                  value={rateOutputUnit}
                  onChange={(e) => setRateOutputUnit(e.target.value as RateCalcConfig["outputUnit"])}
                  title="速率输出单位"
                >
                  <option value="nm/min">nm/min</option>
                  <option value="nm/s">nm/s</option>
                  <option value="Å/min">Å/min</option>
                  <option value="Å/s">Å/s</option>
                  <option value="μm/min">μm/min</option>
                </select>
              </>
            )}
          </div>
        )}

        <div className="ctrl-group">
          <select
            value={snapshot.diameterMm}
            onChange={(e) => pushSnapshot({ ...snapshot, diameterMm: Number(e.target.value) })}
            title="晶圆直径"
          >
            <option value={100}>100 mm</option>
            <option value={150}>150 mm</option>
            <option value={200}>200 mm</option>
            <option value={300}>300 mm</option>
          </select>
          <span
            className="edge-readout-pill"
            title="当前最外圈测点标称距边距离（已自动过滤 wafer flat/notch 内缩点）；如需按距边裁切边缘可在「绘图设置」中开启边缘裁切"
          >
            外圈距边 {nominalEdgeMm !== null ? `${nominalEdgeMm.toFixed(1)} mm` : "—"}
          </span>
          {!isRateMode && (
            <>
              <label>单位</label>
              <select value={unit} onChange={(e) => setUnit(e.target.value)} title="显示单位">
                <option value="">None</option>
                <option value="nm">nm</option>
                <option value="Å">Å</option>
                <option value="μm">μm</option>
                <option value="nm/min">nm/min</option>
                <option value="nm/s">nm/s</option>
                <option value="Å/min">Å/min</option>
                <option value="Å/s">Å/s</option>
                <option value="μm/min">μm/min</option>
              </select>
            </>
          )}
        </div>

        <div className="ctrl-group">
          <select value={scaleMode} onChange={(e) => setScaleMode(e.target.value as ScaleMode)} title="全局色阶模式">
            <option value="independent">各片独立</option>
            <option value="unified">统一色阶</option>
            <option value="manual">全局锁限</option>
          </select>
          {scaleMode === "manual" && (
            <>
              <input className="num-small" style={{ width: 62 }} type="number" step="any" value={manualMin} onChange={(e) => setManualMin(e.target.value)} />
              <span>~</span>
              <input className="num-small" style={{ width: 62 }} type="number" step="any" value={manualMax} onChange={(e) => setManualMax(e.target.value)} />
            </>
          )}

          <div className="popover-anchor" onClick={(e) => e.stopPropagation()}>
            <button
              className={showSettingsMenu ? "active-btn" : ""}
              onClick={() => {
                setShowSettingsMenu((v) => !v);
                setShowCopyMenu(false);
                setShowToolsMenu(false);
              }}
              title="调整插值算法、网格密度、视图模式、配色、小数位与可选边缘裁切"
            >
              绘图设置 ({formatMethodLabel(method)}{method === "directional_idw" ? `·${density}` : ""} · {decimals}位{(snapshot.edgeExclusionMm ?? 0) > 0 ? ` · 裁边${snapshot.edgeExclusionMm}mm` : ""}) ▾
            </button>
            {showSettingsMenu && (
              <div className="settings-popover">
                <div className="settings-grid">
                  <label>插值算法</label>
                  <select value={method} onChange={(e) => setMethod(e.target.value as InterpMethod)}>
                    <option value="directional_idw">定向IDW</option>
                    <option value="rbf_tps">TPS 光滑 (仿射精确)</option>
                    <option value="linear">分片线性 (仅凸包)</option>
                    <option value="cubic">三次平滑 (仅凸包)</option>
                  </select>

                  {method === "directional_idw" && (
                    <>
                      <label>网格密度</label>
                      <select value={density} onChange={(e) => setDensity(e.target.value as GridDensity)}>
                        <option value="Low">Low (5mm)</option>
                        <option value="Normal">Normal (2.5mm)</option>
                        <option value="High">High (1mm)</option>
                      </select>
                    </>
                  )}

                  <label>视图模式</label>
                  <select value={viewMode} onChange={(e) => setViewMode(e.target.value as ViewMode)}>
                    <option value="Color Contour">Color Contour</option>
                    <option value="Color Gradient">Color Gradient</option>
                    <option value="Sites Value">Sites Value</option>
                  </select>

                  <label>配色方案</label>
                  <select value={paletteMode} onChange={(e) => setPaletteMode(e.target.value as PaletteMode)}>
                    <option value="classic9">经典 9 色</option>
                    <option value="viridis">科学 Viridis</option>
                  </select>

                  <label>小数位数</label>
                  <select value={decimals} onChange={(e) => setDecimals(Number(e.target.value))}>
                    <option value={1}>1 位小数</option>
                    <option value={2}>2 位小数</option>
                    <option value={3}>3 位小数</option>
                  </select>

                  <label title="可选边缘裁切（默认 0 关闭，不影响完整出图；设大于 0 将裁掉外环并排除带内点重算统计）">边缘裁切</label>
                  <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                    <input
                      className="num-small"
                      style={{ width: 66 }}
                      type="number"
                      min={0}
                      max={Math.max(0, snapshot.diameterMm / 2 - 1)}
                      step={1}
                      value={snapshot.edgeExclusionMm ?? 0}
                      onChange={(e) => {
                        const v = Number(e.target.value);
                        const clamped = Number.isFinite(v) ? Math.max(0, Math.min(snapshot.diameterMm / 2 - 1, v)) : 0;
                        pushSnapshot({ ...snapshot, edgeExclusionMm: clamped });
                      }}
                    />
                    <span style={{ fontSize: 11.5, color: "#64748b" }}>mm</span>
                    {(snapshot.edgeExclusionMm ?? 0) > 0 ? (
                      <button
                        className="mini-btn"
                        onClick={() => pushSnapshot({ ...snapshot, edgeExclusionMm: 0 })}
                        title="关闭边缘裁切，恢复全片显示"
                      >
                        关闭
                      </button>
                    ) : (
                      <span style={{ fontSize: 11, color: "#94a3b8" }}>(0=关闭)</span>
                    )}
                  </div>

                  <label>生成方式</label>
                  <label style={{ display: "flex", alignItems: "center", gap: 5, cursor: "pointer", color: "#0f172a" }}>
                    <input
                      type="checkbox"
                      checked={autoGenerate}
                      onChange={(e) => setAutoGenerate(e.target.checked)}
                    />
                    实时自动生成（默认手动）
                  </label>
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="toolbar-right">
          <button
            className={`btn-generate ${hasPendingChanges ? "dirty" : ""}`}
            onClick={handleManualGenerate}
            disabled={isComputing}
            title="根据当前表格数据与参数手动生成/刷新全部晶圆图（快捷键 F5）"
          >
            {isComputing ? "生成中..." : hasPendingChanges ? "生成晶圆图 ●" : "生成晶圆图"}
          </button>

          <div className="popover-anchor" onClick={(e) => e.stopPropagation()}>
            <button
              onClick={() => {
                setShowToolsMenu((v) => !v);
                setShowCopyMenu(false);
                setShowSettingsMenu(false);
              }}
              disabled={snapshot.experiments.length < 2}
              title="高级对比分析工具"
            >
              分析工具 ▾
            </button>
            {showToolsMenu && (
              <div className="dropdown-menu" style={{ minWidth: 210 }}>
                <button
                  className="ctx-menu-item"
                  onClick={() => {
                    setShowToolsMenu(false);
                    setShowDiffModal(true);
                  }}
                >
                  双片差值对比 (A − B)
                </button>
                {workMode === "single" && (
                  <button
                    className="ctx-menu-item"
                    onClick={() => {
                      setShowToolsMenu(false);
                      setShowProcessModal(true);
                    }}
                  >
                    工艺派生列 (Removal / ER)
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="split-btn" onClick={(e) => e.stopPropagation()}>
            <button
              className="primary split-main"
              onClick={() => handleBatchCopyContactSheet(true)}
              disabled={copyingBatch || wafers.length === 0}
              title="一键将全部或勾选晶圆拼版复制进剪贴板，切到 PPT 直接 Ctrl+V"
            >
              {copyingBatch
                ? "复制中..."
                : checkedIds.length > 0
                  ? `复制 PPT 拼版 (${checkedIds.length}片)`
                  : "复制 PPT 拼版"}
            </button>
            <button
              className="primary split-caret"
              onClick={() => {
                setShowCopyMenu((v) => !v);
                setShowSettingsMenu(false);
                setShowToolsMenu(false);
              }}
              disabled={copyingBatch || wafers.length === 0}
              title="更多批量复制方式（独立多图 / 纯图拼版 / 统计表）"
            >
              ▾
            </button>
            {showCopyMenu && (
              <div className="dropdown-menu">
                <button className="ctx-menu-item" onClick={() => handleBatchCopyContactSheet(true)}>
                  复制 PPT 拼版图（含统计，推荐）
                </button>
                <button className="ctx-menu-item" onClick={() => handleBatchCopyContactSheet(false)}>
                  复制 PPT 拼版图（纯图紧凑版）
                </button>
                <button className="ctx-menu-item" onClick={handleBatchCopyMultiFiles}>
                  复制为多张独立 PNG 文件（PPT 可分开拖动排版）
                </button>
                <button className="ctx-menu-item" onClick={handleBatchCopySummaryTsv}>
                  复制统计汇总表 TSV（直接贴 Excel / PPT 表格）
                </button>
              </div>
            )}
          </div>

          <button onClick={handleExportBatch} disabled={exportingBatch || wafers.length === 0}>
            {exportingBatch ? "导出中..." : "批量导出"}
          </button>

          <span
            className={`status-dot ${bridgeStatus.ok ? "ok" : "err"}`}
            title={bridgeStatus.text}
            aria-label={bridgeStatus.text}
          />
        </div>
      </header>

      <div className="workspace">
        {showTable && (
          <>
            <DataTablePanel
              workMode={workMode}
              diffFormula={diffFormula}
              rateConfig={rateConfig}
              snapshot={snapshot}
              widthPx={effectiveTableWidth}
              transposed={tableTransposed}
              onToggleTransposed={() => setTableTransposed((v) => !v)}
              onNaturalWidthChange={setTableNaturalWidth}
              onResetPanelWidth={handleResetTableWidth}
              canUndo={histIdx > 0}
              canRedo={histIdx < history.length - 1}
              onChange={pushSnapshot}
              onUndo={undo}
              onRedo={redo}
              onToggleExcludePoint={handleToggleExcludePoint}
              onRestoreAllExcluded={handleRestoreAllExcluded}
              onClearData={handleClearExperimentData}
              onImportTabular={handleImportTabular}
              onExportTabular={() => { void handleExportTabular(); }}
              customTemplates={customTemplates}
              onLoadTemplateRecord={handleLoadCustomTemplate}
              onSaveCustomTemplate={handleSaveCustomTemplate}
              onDeleteCustomTemplate={handleDeleteCustomTemplate}
              onCollapse={() => setShowTable(false)}
            />
            <div
              className={`pane-resizer ${isResizingTable ? "dragging" : ""}`}
              onMouseDown={handleStartTableResize}
              onDoubleClick={handleResetTableWidth}
              title="按住左右拖动调整表格宽度；双击恢复自动适配宽度"
            />
          </>
        )}

        <main className="gallery-pane">
          <div className="gallery-bar">
            {!showTable && (
              <button className="mini-btn" onClick={() => setShowTable(true)}>
                » 展开数据表
              </button>
            )}
            <strong>
              {workMode === "diff"
                ? `差值 (${getDiffFormulaLabel(diffFormula)}) · ${wafers.length} 组`
                : `单片 · ${wafers.length} 组`}
            </strong>
            {hasPendingChanges && (
              <span className="pending-hint">数据已更新，点击「生成晶圆图」刷新</span>
            )}
            <span>值域 {globalScale.vmin.toFixed(decimals)} ~ {globalScale.vmax.toFixed(decimals)}{effectiveUnit ? ` ${effectiveUnit}` : ""}</span>
            {computeMs !== null && <span>{computeMs.toFixed(0)} ms</span>}
            {wafers.length > 0 && (
              <span className="sel-bar">
                {checkedIds.length > 0 ? (
                  <>
                    <strong>已选 {checkedIds.length}</strong>
                    <button className="mini-btn" onClick={() => setCheckedIds(wafers.map((w) => w.id))}>全选</button>
                    <button className="mini-btn" onClick={() => setCheckedIds([])}>清空</button>
                  </>
                ) : (
                  <button className="mini-btn" onClick={() => setCheckedIds(wafers.map((w) => w.id))}>全选</button>
                )}
              </span>
            )}
            <div className="gallery-bar-right">
              <label><input type="checkbox" checked={showPoints} onChange={(e) => setShowPoints(e.target.checked)} /> 点</label>
              <label><input type="checkbox" checked={showValues} onChange={(e) => setShowValues(e.target.checked)} /> 值</label>
              <select className="mini-select" value={gridCols} onChange={(e) => setGridCols(Number(e.target.value))} title="画廊列数">
                <option value={0}>自动列</option>
                <option value={3}>3列</option>
                <option value={4}>4列</option>
                <option value={5}>5列</option>
              </select>
            </div>
          </div>

          <div className="gallery-grid" style={gridTemplateStyle}>
            {wafers.length === 0 ? (
              <div className="gallery-empty-state">
                <div style={{ fontSize: 15, fontWeight: 600, color: "#334155", marginBottom: 6 }}>
                  {hasPendingChanges ? "数据已就绪，点击顶栏「生成晶圆图」开始绘图" : "等待录入实验数据"}
                </div>
                <div style={{ fontSize: 12.5, color: "#64748b", marginBottom: 14 }}>
                  {workMode === "diff"
                    ? "在左侧表格粘贴或导入 Pre / Post 数据后，点击「生成晶圆图」(F5) 即可批量生成差值或速率图。"
                    : "在左侧表格直接从 Excel Ctrl+V 粘贴数据（或导入 Excel/CSV），点击「生成晶圆图」(F5) 即可批量绘图。"}
                </div>
                <button className="btn-generate dirty" onClick={handleManualGenerate} disabled={isComputing}>
                  {isComputing ? "生成中..." : "立即生成晶圆图 (F5)"}
                </button>
              </div>
            ) : (
              wafers.map((w) => {
                const sc = resolveScale(w);
                return (
                  <WaferCard
                    key={w.id}
                    wafer={w}
                    diameterMm={snapshot.diameterMm}
                    edgeExclusionMm={snapshot.edgeExclusionMm ?? 0}
                    viewMode={viewMode}
                    paletteMode={paletteMode}
                    vmin={sc.vmin}
                    vmax={sc.vmax}
                    showPoints={showPoints}
                    showValues={showValues}
                    decimals={decimals}
                    unit={effectiveUnit}
                    checked={checkedSet.has(w.id)}
                    onToggleCheck={() => toggleCheckWafer(w.id)}
                    onQuickCopy={() => handleQuickCopyCard(w)}
                    onSelect={() => setSelectedId(w.id)}
                  />
                );
              })
            )}
          </div>
        </main>
      </div>

      {selectedWafer && (
        <WaferInspectorModal
          wafer={selectedWafer}
          workMode={workMode}
          diffFormula={diffFormula}
          diameterMm={snapshot.diameterMm}
          edgeExclusionMm={snapshot.edgeExclusionMm ?? 0}
          method={method}
          density={density}
          viewMode={viewMode}
          paletteMode={paletteMode}
          vmin={resolveScale(selectedWafer).vmin}
          vmax={resolveScale(selectedWafer).vmax}
          showPoints={showPoints}
          showValues={showValues}
          decimals={decimals}
          unit={effectiveUnit}
          onSetManualScale={handleSetWaferScale}
          onToggleExcludePoint={handleToggleExcludePoint}
          onRestoreAllExcluded={handleRestoreAllExcluded}
          onClose={() => setSelectedId(null)}
          onToast={showToast}
        />
      )}

      {showProcessModal && (
        <ProcessModal
          snapshot={snapshot}
          onAddDerivedColumn={handleAddDerivedColumn}
          onClose={() => setShowProcessModal(false)}
        />
      )}

      {showDiffModal && (
        <DiffCompareModal
          snapshot={snapshot}
          workMode={workMode}
          diffFormula={diffFormula}
          rateConfig={rateConfig}
          method={method}
          density={density}
          viewMode={viewMode}
          decimals={decimals}
          unit={effectiveUnit}
          onClose={() => setShowDiffModal(false)}
          onToast={showToast}
        />
      )}

      {toast && <div className="toast">{toast}</div>}
    </div>
  );
};
