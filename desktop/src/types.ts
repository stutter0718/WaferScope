export type InterpMethod = "directional_idw" | "rbf_tps" | "linear" | "cubic";
export type GridDensity = "Low" | "Normal" | "High";
export type ViewMode = "Color Contour" | "Color Gradient" | "Sites Value";
export type ScaleMode = "independent" | "unified" | "manual";
export type PaletteMode = "classic9" | "viridis" | "diverging";
export type WorkMode = "single" | "diff";
export type DiffFormula =
  | "post_minus_pre"
  | "pre_minus_post"
  | "er_pre_minus_post"
  | "dr_post_minus_pre";

export interface RateCalcConfig {
  inputUnit: "A" | "nm" | "um";
  timeValue: number;
  timeUnit: "s" | "min";
  outputUnit: "nm/min" | "nm/s" | "Å/min" | "Å/s" | "μm/min";
}

export interface CoordRow {
  pointId: string;
  xStr: string;
  yStr: string;
}

export interface ManualScaleLimit {
  min: number;
  max: number;
}

export interface ExperimentColumn {
  id: string;
  name: string;
  values: string[]; // 单片模式：与 rows 等长，空字符串表示缺失（绝不静默填 0）
  preValues?: string[]; // 差值模式：Pre 测量列
  postValues?: string[]; // 差值模式：Post 测量列
  processTimeStr?: string; // 差值模式 ER/DR 可选单实验覆盖工艺时长（留空沿用全局时长）
  excludedPointIds?: string[]; // 仅对该实验生效的非破坏性软剔除点号列表
  manualScale?: ManualScaleLimit | null; // 单片手动锁定上下限（优先于全局色阶模式）
}

export interface TableSnapshot {
  workMode?: WorkMode;
  diameterMm: number;
  edgeExclusionMm?: number;
  rows: CoordRow[];
  experiments: ExperimentColumn[];
}

export interface PointStatsDto {
  n: number;
  mean: number | null;
  vmin: number | null;
  vmax: number | null;
  range_val: number | null;
  sd_sample: number | null;
  sigma3: number | null;
  sigma3_pct: number | null;
  range_pct: number | null;
  nu_minmax_sum_pct?: number | null;
  center_mean?: number | null;
  edge_mean?: number | null;
  center_minus_edge?: number | null;
  center_n?: number;
  edge_n?: number;
  ddof: number;
  formula_version: string;
  excluded_count: number;
}

export interface GridDto {
  shape: [number, number]; // [ny, nx]
  dtype: "float64";
  endian: "little";
  x_min: number;
  x_max: number;
  y_min: number;
  y_max: number;
  method: InterpMethod;
  density: GridDensity | null;
  algorithm_version: string;
  z_b64: string;
  domain_mask_b64: string;
  support_mask_b64: string;
}

export interface DecodedGrid {
  ny: number;
  nx: number;
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
  z: Float64Array;
  domainMask: Uint8Array;
  supportMask: Uint8Array;
  method: InterpMethod;
  density: GridDensity | null;
}

export interface WaferResultDto {
  id: string;
  name: string;
  ok: boolean;
  error: string | null;
  stats: PointStatsDto;
  grid: GridDto | null;
}

export interface WaferPointItem {
  pointId: string;
  x: number;
  y: number;
  value: number;
  preValue?: number;
  postValue?: number;
}

export interface ExcludedPointItem {
  pointId: string;
  x: number;
  y: number;
  value: number | null;
  preValue?: number | null;
  postValue?: number | null;
}

export interface DecodedWaferResult {
  id: string;
  name: string;
  ok: boolean;
  error: string | null;
  stats: PointStatsDto;
  grid: DecodedGrid | null;
  points: WaferPointItem[];
  excludedPoints?: ExcludedPointItem[];
  manualScale?: ManualScaleLimit | null;
}

export interface BridgeResponse<T = unknown> {
  request_id: string;
  revision: number;
  protocol_version: string;
  ok: boolean;
  data?: T;
  error?: string;
}

export interface ComputeBatchData {
  geometry: {
    diameter_mm: number;
    radius_mm: number;
    edge_exclusion_mm: number;
    notch_deg: number;
  };
  global_vmin: number | null;
  global_vmax: number | null;
  results: WaferResultDto[];
}

export interface TabularImportData {
  format: string;
  diameter_mm: number;
  rows: CoordRow[];
  experiments: ExperimentColumn[];
  warnings: string[];
}

export interface DiffResultData {
  left_name: string;
  right_name: string;
  direction: string;
  unit: string;
  unmatched_ids: string[];
  symmetric_limit: number;
  stats: PointStatsDto;
  points: Array<{ pointId: string; x: number; y: number; value: number }>;
  grid: GridDto;
}

export interface CustomTemplateRecord {
  template_id: string;
  name: string;
  diameter_mm: number;
  edge_exclusion_mm: number;
  point_count: number;
  created_at_utc?: string;
  rows: CoordRow[];
}

export interface WaferScopeApi {
  ping: () => Promise<BridgeResponse<{ status: string; methods: string[]; templates?: string[]; directional_idw_version: string }>>;
  computeBatch: (payload: Record<string, unknown>, revision: number) => Promise<BridgeResponse<ComputeBatchData>>;
  queryPoint: (payload: Record<string, unknown>) => Promise<BridgeResponse<{ x_mm: number; y_mm: number; grid_x_mm: number; grid_y_mm: number; value: number | null; source: string }>>;
  openCsvDialog: () => Promise<{ canceled: boolean; items: Array<BridgeResponse<{ file_name: string; diameter_mm: number; declared_count: number; points: Array<{ point_id: string; order: number; x_mm: number; y_mm: number; value: number | null; status: string }>; warnings: string[] }>> }>;
  importTabularDialog: () => Promise<{ canceled: boolean; items: Array<BridgeResponse<TabularImportData>> }>;
  exportTabularDialog: (payload: Record<string, unknown>) => Promise<{ canceled: boolean; resp?: BridgeResponse<{ output_path: string; format: string; sheet_names: string[]; row_count: number; experiment_count: number }> }>;
  getTemplate: (payload: Record<string, unknown>) => Promise<BridgeResponse<{ template_id: string; name: string; diameter_mm: number; edge_exclusion_mm: number; rows: CoordRow[] }>>;
  deriveProcess: (payload: Record<string, unknown>) => Promise<BridgeResponse<{ mode: string; output_unit: string; negative_removal_ids: string[]; unmatched_ids: string[]; diagnostics: Array<{ code: string; point_id: string | null; message: string }>; points: Array<{ point_id: string; order: number; x_mm: number; y_mm: number; value: number | null; status: string }> }>>;
  computeDiff: (payload: Record<string, unknown>) => Promise<BridgeResponse<DiffResultData>>;
  exportPngDialog: (payload: Record<string, unknown>) => Promise<{ canceled: boolean; resp?: BridgeResponse<{ output_path: string }> }>;
  exportBatchDialog: (payload: Record<string, unknown>) => Promise<{ canceled: boolean; resp?: BridgeResponse<{ output_dir: string; exported_count: number; contact_sheet_path: string; summary_csv_path: string }> }>;
  copyImageDataUrl: (dataUrl: string) => Promise<{ ok: boolean; size: { width: number; height: number } }>;
  copyText: (text: string) => Promise<{ ok: boolean }>;
  copyImagesAsFiles: (items: Array<{ name: string; dataUrl: string }>) => Promise<{ ok: boolean; count?: number; dir?: string; error?: string }>;
  saveProjectDialog: (args: { state: Record<string, unknown>; currentPath?: string | null }) => Promise<{ canceled: boolean; resp?: BridgeResponse<{ file_path: string; schema_version: string; saved_at_utc: string; content_sha256: string }> }>;
  openProjectDialog: () => Promise<{ canceled: boolean; resp?: BridgeResponse<{ file_path: string; project_name: string; schema_version: string; warnings: string[]; state: Record<string, unknown> }> }>;
  exportHtmlReportDialog: (payload: Record<string, unknown>) => Promise<{ canceled: boolean; resp?: BridgeResponse<{ output_path: string; wafer_count: number }> }>;
  listCustomTemplates: () => Promise<BridgeResponse<{ templates: CustomTemplateRecord[] }>>;
  saveCustomTemplate: (payload: { name: string; diameter_mm: number; edge_exclusion_mm: number; rows: CoordRow[] }) => Promise<BridgeResponse<{ template: CustomTemplateRecord; templates: CustomTemplateRecord[] }>>;
  deleteCustomTemplate: (templateId: string) => Promise<BridgeResponse<{ deleted: boolean; templates: CustomTemplateRecord[] }>>;
  onMenuAction?: (handler: (action: string) => void) => () => void;
}

declare global {
  interface Window {
    waferScopeApi?: WaferScopeApi;
  }
}
