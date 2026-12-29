"""WaferScope Phase 01 离线科学计算与参考绘图核心。"""

from .directional_idw import (
    CLASSIC_9_HEX,
    DIRECTIONAL_IDW_VERSION,
    ClassicRenderResult,
    build_directional_idw_grid_axes,
    evaluate_directional_idw_grid,
    query_directional_idw_grid,
    render_batch_contact_sheet,
    render_wafer_classic_style,
)
from .geometry import build_grid_axes, build_triangulation, classify_domain, validate_geometry, validate_point_set
from .interpolation import ALGORITHM_VERSION, WaferInterpolator
from .io_excel import parse_tabular_file, read_xlsx_first_sheet
from .models import (
    DiagnosticIssue,
    DomainCode,
    GridResult,
    MeasurementPoint,
    PointStats,
    PointStatus,
    QueryResult,
    SupportCode,
    ValidationError,
    WaferGeometry,
)
from .process import (
    ProcessDerivationResult,
    ProcessExtendedStats,
    compute_extended_process_stats,
    convert_rate_from_nm_per_s,
    convert_thickness,
    derive_removal_or_etch_rate,
    derive_wafer_difference,
)
from .rendering import RenderResult, render_wafer_2d
from .stats import compute_point_stats
from .templates import TEMPLATE_IDS, TemplatePoint, WaferTemplate, generate_template

__all__ = [
    "ALGORITHM_VERSION",
    "CLASSIC_9_HEX",
    "DIRECTIONAL_IDW_VERSION",
    "ClassicRenderResult",
    "DiagnosticIssue",
    "DomainCode",
    "GridResult",
    "MeasurementPoint",
    "PointStats",
    "PointStatus",
    "ProcessDerivationResult",
    "ProcessExtendedStats",
    "QueryResult",
    "RenderResult",
    "SupportCode",
    "TEMPLATE_IDS",
    "TemplatePoint",
    "ValidationError",
    "WaferGeometry",
    "WaferInterpolator",
    "WaferTemplate",
    "build_directional_idw_grid_axes",
    "build_grid_axes",
    "build_triangulation",
    "classify_domain",
    "compute_extended_process_stats",
    "compute_point_stats",
    "convert_rate_from_nm_per_s",
    "convert_thickness",
    "derive_removal_or_etch_rate",
    "derive_wafer_difference",
    "evaluate_directional_idw_grid",
    "generate_template",
    "parse_tabular_file",
    "query_directional_idw_grid",
    "read_xlsx_first_sheet",
    "render_batch_contact_sheet",
    "render_wafer_2d",
    "render_wafer_classic_style",
    "validate_geometry",
    "validate_point_set",
]
