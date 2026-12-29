import type { CoordRow, CustomTemplateRecord, TableSnapshot } from "./types";

/** 开源洁净版默认不内置特定机台坐标，使用者可粘贴坐标后随时通过「存模板」自定义保存。 */
export const BUILTIN_DEFAULT_TEMPLATES: CustomTemplateRecord[] = [];

function makeEmptyCoordRows(count = 5): CoordRow[] {
  return Array.from({ length: count }, (_, i) => ({
    pointId: `P${i + 1}`,
    xStr: "",
    yStr: "",
  }));
}

export function makeDefaultStartupSnapshot(): TableSnapshot {
  const rows = makeEmptyCoordRows(5);
  const empty = rows.map(() => "");
  return {
    workMode: "single",
    diameterMm: 200,
    edgeExclusionMm: 0,
    rows,
    experiments: [
      { id: "exp_1", name: "Exp 1", values: [...empty] },
      { id: "exp_2", name: "Exp 2", values: [...empty] },
    ],
  };
}

export function makeDefaultDiffStartupSnapshot(): TableSnapshot {
  const rows = makeEmptyCoordRows(5);
  const empty = rows.map(() => "");
  return {
    workMode: "diff",
    diameterMm: 200,
    edgeExclusionMm: 0,
    rows,
    experiments: [
      { id: "diff_exp_1", name: "Exp 1", values: [], preValues: [...empty], postValues: [...empty] },
      { id: "diff_exp_2", name: "Exp 2", values: [], preValues: [...empty], postValues: [...empty] },
    ],
  };
}

/** 解析 Excel / WPS 剪贴板多行多列制表符文本 */
export function parseExcelClipboard(text: string): string[][] {
  const normalized = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const lines = normalized.split("\n");
  if (lines.length > 1 && lines[lines.length - 1] === "") {
    lines.pop();
  }
  return lines.map((line) => line.split("\t").map((cell) => cell.trim()));
}
