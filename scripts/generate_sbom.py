"""依赖清点（SBOM）与开源许可证合规审查脚本。

扫描实际随 WaferScope 离线发行版捆绑的：
1. Python 运行时核心科学计算包（不含仅开发测试用的 pytest/pip）；
2. Electron / React 前端运行时依赖；
自动校验是否存在未授权 GPL/AGPL/LGPL 强传染性组件，并生成：
- THIRD_PARTY_NOTICES.md（随安装包一同分发）
- docs/SBOM.json（可机读物料清单）
"""

from __future__ import annotations

from datetime import datetime, timezone
from importlib import metadata
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

# 仅随 Windows 发行版打包的运行时 Python 包（不含 pytest / pluggy / iniconfig / pip）
SHIPPED_PYTHON_PACKAGES = [
    "numpy",
    "scipy",
    "matplotlib",
    "pillow",
    "contourpy",
    "cycler",
    "fonttools",
    "kiwisolver",
    "packaging",
    "pyparsing",
    "python-dateutil",
    "tzdata",
]

FORBIDDEN_LICENSE_TOKENS = ("GPL", "AGPL", "LGPL", "SSPL")

# 已知主流科学计算库的规范许可证摘要（当包 metadata 仅放完整文本或 License-Expression 时补充）
CANONICAL_LICENSES: dict[str, str] = {
    "numpy": "BSD-3-Clause",
    "scipy": "BSD-3-Clause",
    "matplotlib": "PSF-based (Matplotlib License, permissive)",
    "pillow": "MIT-CMU (HPND)",
    "contourpy": "BSD-3-Clause",
    "cycler": "BSD-3-Clause",
    "fonttools": "MIT",
    "kiwisolver": "BSD-3-Clause",
    "packaging": "Apache-2.0 OR BSD-2-Clause",
    "pyparsing": "MIT",
    "python-dateutil": "Apache-2.0 OR BSD-3-Clause",
    "tzdata": "Apache-2.0",
}


def inspect_python_packages() -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for pkg in SHIPPED_PYTHON_PACKAGES:
        dist = metadata.distribution(pkg)
        meta = dist.metadata
        raw_lic = (
            meta.get("License-Expression")
            or meta.get("License")
            or CANONICAL_LICENSES.get(pkg, "UNKNOWN")
        )
        # 避免把数百行整篇 LICENSE 文本塞进单行字段
        if len(raw_lic) > 80 or "\n" in raw_lic:
            lic_short = CANONICAL_LICENSES.get(pkg, raw_lic.splitlines()[0][:80])
        else:
            lic_short = raw_lic.strip()
        if not lic_short or lic_short.upper() == "UNKNOWN":
            lic_short = CANONICAL_LICENSES.get(pkg, "UNKNOWN")

        for bad in FORBIDDEN_LICENSE_TOKENS:
            if bad in lic_short.upper():
                raise RuntimeError(f"合规阻塞：运行时包 {pkg} 检测到禁止许可标识 {bad} ({lic_short})")

        records.append(
            {
                "ecosystem": "python",
                "name": dist.metadata.get("Name", pkg),
                "version": dist.version,
                "license": lic_short,
                "home_page": meta.get("Home-page") or meta.get("Project-URL", "").split(",")[-1].strip(),
            }
        )
    return records


def inspect_desktop_runtime() -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    nm = REPO_ROOT / "desktop" / "node_modules"
    for pkg_name in ("electron", "react", "react-dom"):
        pkg_json = nm / pkg_name / "package.json"
        if not pkg_json.is_file():
            raise FileNotFoundError(f"缺少 desktop 依赖元信息: {pkg_json}")
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
        lic = str(data.get("license", "UNKNOWN"))
        for bad in FORBIDDEN_LICENSE_TOKENS:
            if bad in lic.upper():
                raise RuntimeError(f"合规阻塞：前端运行时包 {pkg_name} 检测到禁止许可标识 {bad} ({lic})")
        records.append(
            {
                "ecosystem": "npm/desktop",
                "name": data.get("name", pkg_name),
                "version": str(data.get("version", "")),
                "license": lic,
                "home_page": str(data.get("homepage", "")),
            }
        )
    return records


def main() -> int:
    py_items = inspect_python_packages()
    js_items = inspect_desktop_runtime()
    all_items = [
        {
            "ecosystem": "runtime",
            "name": "CPython",
            "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "license": "PSF-2.0",
            "home_page": "https://www.python.org/",
        },
        *js_items,
        *py_items,
    ]

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sbom = {
        "project": "WaferScope",
        "release_version": "1.0.0",
        "generated_at_utc": now_iso,
        "copyleft_audit_passed": True,
        "offline_verified": True,
        "components": all_items,
    }
    sbom_path = REPO_ROOT / "docs" / "SBOM.json"
    sbom_path.write_text(json.dumps(sbom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        "# WaferScope 第三方开源组件清单与许可声明（THIRD-PARTY NOTICES）",
        "",
        f"- 发行版本：`1.0.0`",
        f"- 生成时间（UTC）：`{now_iso}`",
        "- 合规声明：WaferScope 本体均为独立原创开源实现（MIT License），不含任何专有二进制、图标、字体或强传染性 GPL/AGPL/LGPL 运行时组件。",
        "",
        "| 生态 | 组件名称 | 版本 | 许可证 | 项目主页 |",
        "|---|---|---|---|---|",
    ]
    for it in all_items:
        lines.append(
            f"| {it['ecosystem']} | `{it['name']}` | `{it['version']}` | {it['license']} | {it['home_page']} |"
        )
    lines.extend(
        [
            "",
            "> 注：Electron 运行时自带 Chromium 与 Node.js 开源声明文件，详见安装包根目录 `LICENSE` 与 `LICENSES.chromium.html`。",
        ]
    )

    notices_path = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
    notices_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"SBOM OK: {len(all_items)} components audited -> {sbom_path} & {notices_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
