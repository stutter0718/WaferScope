"""Phase 07 自定义点位模板持久化存储（原子写入本地 JSON）。"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Sequence

from .models import DiagnosticIssue, ValidationError
from .project_io import atomic_write_text

CUSTOM_TEMPLATES_SCHEMA = "1.0"


def default_templates_store_path() -> Path:
    """默认存储位置：Windows=%APPDATA%/WaferScope，macOS=~/Library/Application Support/WaferScope。"""
    env_override = os.environ.get("WAFERSCOPE_TEMPLATES_PATH")
    if env_override:
        return Path(env_override)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "WaferScope" / "custom_templates.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "WaferScope" / "custom_templates.json"
    return Path.home() / ".waferscope" / "custom_templates.json"


def _read_store(store_path: Path) -> list[dict[str, Any]]:
    if not store_path.is_file():
        return []
    try:
        data = json.loads(store_path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("templates"), list):
            return list(data["templates"])
    except (OSError, json.JSONDecodeError):
        return []
    return []


def _write_store(store_path: Path, templates: Sequence[dict[str, Any]]) -> None:
    payload = {
        "schema_version": CUSTOM_TEMPLATES_SCHEMA,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "templates": list(templates),
    }
    atomic_write_text(store_path, json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def list_custom_templates(store_path: str | Path | None = None) -> list[dict[str, Any]]:
    path = Path(store_path) if store_path else default_templates_store_path()
    return _read_store(path)


def save_custom_template(
    name: str,
    diameter_mm: float,
    edge_exclusion_mm: float,
    rows: Sequence[dict[str, Any]],
    *,
    store_path: str | Path | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()
    if not clean_name:
        raise ValidationError([DiagnosticIssue(code="EMPTY_TEMPLATE_NAME", message="模板名称不能为空")])
    if not rows:
        raise ValidationError([DiagnosticIssue(code="EMPTY_TEMPLATE_ROWS", message="模板至少需包含 1 个测点坐标")])

    clean_rows: list[dict[str, str]] = []
    for idx, r in enumerate(rows, start=1):
        try:
            x = float(r.get("xStr", r.get("x_mm", "")))
            y = float(r.get("yStr", r.get("y_mm", "")))
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                [DiagnosticIssue(code="INVALID_TEMPLATE_COORD", message=f"第 {idx} 行坐标非有效数字")]
            ) from exc
        clean_rows.append(
            {
                "pointId": str(r.get("pointId", r.get("point_id", f"P{idx}"))),
                "xStr": str(x),
                "yStr": str(y),
            }
        )

    path = Path(store_path) if store_path else default_templates_store_path()
    templates = _read_store(path)
    tpl_id = f"custom_{int(datetime.now(timezone.utc).timestamp() * 1000)}"
    record = {
        "template_id": tpl_id,
        "name": clean_name,
        "diameter_mm": float(diameter_mm),
        "edge_exclusion_mm": float(edge_exclusion_mm),
        "point_count": len(clean_rows),
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": clean_rows,
    }
    # 同名覆盖更新，保持列表整洁
    templates = [t for t in templates if t.get("name") != clean_name]
    templates.append(record)
    _write_store(path, templates)
    return record


def delete_custom_template(template_id: str, *, store_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(store_path) if store_path else default_templates_store_path()
    templates = _read_store(path)
    next_templates = [t for t in templates if t.get("template_id") != template_id]
    deleted = len(next_templates) != len(templates)
    _write_store(path, next_templates)
    return {"deleted": deleted, "template_id": template_id, "remaining": len(next_templates)}
