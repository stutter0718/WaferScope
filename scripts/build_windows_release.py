"""Phase 08 Windows x64 离线独立发行包构建与干净环境断网自检脚本。

输出产物（位于 D:/WaferScope/release/，不进入 Git 追踪）：
1. release/WaferScope-win32-x64/        —— 免安装绿色独立目录，双击 WaferScope.exe 直接运行
   - WaferScope.exe                     —— Electron 35 桌面主程序
   - resources/app/                     —— 生产前端包 (dist) + Electron 主进程 (electron)
   - resources/python/                  —— 独立隔离的 Python 3.14 运行时 + 精简科学计算依赖 + python314._pth
   - resources/waferscope_src/          —— waferscope_core 净室科学计算核心
   - THIRD_PARTY_NOTICES.md             —— 第三方许可声明
   - README_使用说明.txt / 创建桌面快捷方式.cmd / 卸载清理数据.cmd
2. release/WaferScope-v1.0.0-win64-offline.zip —— 单文件离线分发压缩包（附 SHA-256）

内置验收：
- 自动以空 PATH / 空 PYTHONHOME / 空 PYTHONPATH 调用内置 python.exe 跑通 bridge 协议全流程，
  验证目标 Windows 电脑无需安装 Python/Node/Git 且完全断网即可运行。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_ROOT = REPO_ROOT / "release"
APP_DIR = RELEASE_ROOT / "WaferScope-win32-x64"
ZIP_PATH = RELEASE_ROOT / "WaferScope-v1.0.0-win64-offline.zip"

EXCLUDED_STDLIB_DIRS = {
    "__pycache__",
    "test",
    "tests",
    "tkinter",
    "idlelib",
    "ensurepip",
    "turtledemo",
    "venv",
    "lib2to3",
    "pydoc_data",
}

# 随发行版打包的 site-packages 目录/文件前缀（严格排除 pytest / pip / wheel 等开发工具）
ALLOWED_SITE_PREFIXES = (
    "numpy",
    "scipy",
    "matplotlib",
    "mpl_toolkits",
    "pylab.py",
    "PIL",
    "pillow",
    "contourpy",
    "cycler",
    "fontTools",
    "fonttools",
    "kiwisolver",
    "packaging",
    "pyparsing",
    "dateutil",
    "python_dateutil",
    "tzdata",
)


def _ignore_junk(_dir: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for n in names:
        if n in ("__pycache__", "tests", "test", ".pytest_cache"):
            ignored.add(n)
        elif n.endswith((".pyc", ".pyo", ".pdb")):
            ignored.add(n)
    return ignored


def copy_electron_shell(dest: Path) -> None:
    elec_dist = REPO_ROOT / "desktop" / "node_modules" / "electron" / "dist"
    if not (elec_dist / "electron.exe").is_file():
        raise FileNotFoundError(f"未找到 Electron 运行时目录: {elec_dist}")
    shutil.copytree(elec_dist, dest)

    # 重命名主程序为 WaferScope.exe，并移除 Electron 默认示例 app
    (dest / "electron.exe").rename(dest / "WaferScope.exe")
    default_asar = dest / "resources" / "default_app.asar"
    if default_asar.exists():
        default_asar.unlink()

    app_dest = dest / "resources" / "app"
    app_dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT / "desktop" / "dist", app_dest / "dist")
    shutil.copytree(REPO_ROOT / "desktop" / "electron", app_dest / "electron")
    shutil.copy2(REPO_ROOT / "desktop" / "package.json", app_dest / "package.json")


def copy_isolated_python(dest: Path) -> None:
    base_py = Path(sys.base_prefix)
    venv_site = REPO_ROOT / ".venv" / "Lib" / "site-packages"
    if not venv_site.is_dir():
        raise FileNotFoundError(f"未找到项目虚拟环境 site-packages: {venv_site}")

    py_dest = dest / "resources" / "python"
    py_dest.mkdir(parents=True, exist_ok=True)

    # 1. 复制 Python 可执行文件与核心 DLL
    for pattern in ("python.exe", "pythonw.exe", "python*.dll", "vcruntime*.dll", "libffi*.dll", "LICENSE.txt"):
        for src_file in base_py.glob(pattern):
            if src_file.is_file():
                shutil.copy2(src_file, py_dest / src_file.name)

    # 2. 复制 DLLs（排除 tcl/tk GUI 扩展减小包体）
    dlls_src = base_py / "DLLs"
    dlls_dest = py_dest / "DLLs"
    dlls_dest.mkdir(parents=True, exist_ok=True)
    for item in dlls_src.iterdir():
        lname = item.name.lower()
        if any(k in lname for k in ("tcl", "tk", "_tkinter", "winsound")):
            continue
        if item.is_file() and not item.name.endswith(".pdb"):
            shutil.copy2(item, dlls_dest / item.name)

    # 3. 复制精简标准库 Lib
    lib_src = base_py / "Lib"
    lib_dest = py_dest / "Lib"
    lib_dest.mkdir(parents=True, exist_ok=True)
    for item in lib_src.iterdir():
        if item.name in EXCLUDED_STDLIB_DIRS or item.name == "site-packages":
            continue
        if item.is_dir():
            shutil.copytree(item, lib_dest / item.name, ignore=_ignore_junk)
        elif item.is_file() and not item.name.endswith((".pyc", ".pyo")):
            shutil.copy2(item, lib_dest / item.name)

    # 4. 复制精简科学计算运行时 site-packages
    site_dest = lib_dest / "site-packages"
    site_dest.mkdir(parents=True, exist_ok=True)
    for item in venv_site.iterdir():
        if not item.name.startswith(ALLOWED_SITE_PREFIXES):
            continue
        if item.is_dir():
            shutil.copytree(item, site_dest / item.name, ignore=_ignore_junk)
        elif item.is_file() and not item.name.endswith((".pyc", ".pyo")):
            shutil.copy2(item, site_dest / item.name)

    # 5. 写入 ._pth 隔离文件（完全屏蔽宿主系统 Python 与注册表路径）
    py_ver_tag = f"python{sys.version_info.major}{sys.version_info.minor}"
    pth_file = py_dest / f"{py_ver_tag}._pth"
    pth_file.write_text(
        "Lib\nDLLs\nLib/site-packages\n../waferscope_src\nimport site\n",
        encoding="utf-8",
    )

    # 6. 复制 waferscope_core 源码
    src_dest = dest / "resources" / "waferscope_src"
    src_dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT / "src" / "waferscope_core", src_dest / "waferscope_core", ignore=_ignore_junk)


def write_release_helpers(dest: Path) -> None:
    notices = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
    if notices.is_file():
        shutil.copy2(notices, dest / "THIRD_PARTY_NOTICES.md")

    (dest / "README_使用说明.txt").write_text(
        """WaferScope v1.0.0 Windows 离线独立版
========================================

1. 启动方式
   直接双击本目录中的 WaferScope.exe 即可使用，无需安装 Python / Node.js，无需联网。

2. 核心功能
   - 双工作模式：单片模式 & 差值模式（Pre/Post 成对表，支持 Post-Pre、Pre-Post、ER 刻蚀速率、DR 沉积速率）
   - 定向IDW 算法与经典 9 色样式（默认），支持一键切换 TPS / 分片线性 / 三次平滑
   - 支持自定义点位模板保存、调用与删除管理
   - 异常点交互式软剔除（大图双击剔除/恢复、表格右键联动、>3σ 提示）
   - 距边(mm)实时列、虚线参考圈与悬停读数；单片手动锁定上下限
   - 面向 PPT 的大字号一键批量拼版复制、多张独立 PNG 复制、TSV 统计表复制、批量导出文件夹
   - .waferscope 项目文件保存/打开（Ctrl+S / Ctrl+O，原子防断写）、自定义点位模板库、离线单文件 HTML 审计报告

3. 快捷方式与卸载
   - 双击「创建桌面快捷方式.cmd」可在桌面生成快捷图标。
   - 卸载时直接删除本文件夹即可；如需一并清除用户自定义模板，可先运行「卸载清理用户数据.cmd」。
""",
        encoding="utf-8",
    )

    (dest / "创建桌面快捷方式.cmd").write_text(
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; '
        '$sc = $ws.CreateShortcut([Environment]::GetFolderPath(\'Desktop\') + \'\\WaferScope.lnk\'); '
        '$sc.TargetPath = \'%~dp0WaferScope.exe\'; '
        '$sc.WorkingDirectory = \'%~dp0\'; '
        '$sc.Description = \'WaferScope 离线晶圆数据分析工作站\'; '
        '$sc.Save()"\r\n'
        'echo 已在桌面创建 WaferScope 快捷方式。\r\n'
        'pause\r\n',
        encoding="utf-8",
    )

    (dest / "卸载清理用户数据.cmd").write_text(
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'if exist "%APPDATA%\\WaferScope" (\r\n'
        '  rmdir /s /q "%APPDATA%\\WaferScope"\r\n'
        '  echo 已清理用户模板与本地缓存：%APPDATA%\\WaferScope\r\n'
        ') else (\r\n'
        '  echo 未发现残留用户数据目录。\r\n'
        ')\r\n'
        'echo 现在可直接删除 WaferScope 程序文件夹完成完全卸载。\r\n'
        'pause\r\n',
        encoding="utf-8",
    )


def verify_clean_environment_bridge(dest: Path) -> None:
    """模拟无 Python / 无 Node / 断网干净 Windows 环境，验证内嵌桥接核心端到端可用。"""
    bundled_py = dest / "resources" / "python" / "python.exe"
    clean_env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "TEMP": os.environ.get("TEMP", r"C:\Windows\Temp"),
        "TMP": os.environ.get("TMP", r"C:\Windows\Temp"),
        "PATH": "",  # 刻意清空 PATH，证明零外部依赖
        "PYTHONUTF8": "1",
    }

    proc = subprocess.Popen(
        [str(bundled_py), "-X", "utf8", "-B", "-m", "waferscope_core.bridge"],
        cwd=str(dest / "resources"),
        env=clean_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr

    def send_req(cmd: str, payload: dict) -> dict:
        raw = json.dumps({"request_id": f"clean_{cmd}", "revision": 1, "command": cmd, "payload": payload}).encode("utf-8")
        proc.stdin.write(struct.pack(">I", len(raw)) + raw)
        proc.stdin.flush()
        hdr = proc.stdout.read(4)
        if len(hdr) < 4:
            err_txt = proc.stderr.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"内置 Python 桥接异常退出: {err_txt}")
        (length,) = struct.unpack(">I", hdr)
        body = proc.stdout.read(length)
        return json.loads(body.decode("utf-8"))

    try:
        r_ping = send_req("ping", {})
        assert r_ping["ok"] is True and r_ping["data"]["status"] == "ready", r_ping

        r_tpl = send_req("get_template", {"template_id": "9pt", "diameter_mm": 200.0, "edge_exclusion_mm": 3.0})
        assert r_tpl["ok"] is True and len(r_tpl["data"]["rows"]) == 9

        pts = [
            {"point_id": r["pointId"], "order": i + 1, "x_mm": float(r["xStr"]), "y_mm": float(r["yStr"]), "value": 100.0 + i * 0.5}
            for i, r in enumerate(r_tpl["data"]["rows"])
        ]
        r_batch = send_req(
            "compute_batch",
            {
                "geometry": {"diameter_mm": 200.0, "edge_exclusion_mm": 3.0},
                "method": "directional_idw",
                "density": "Normal",
                "experiments": [{"id": "E1", "name": "CleanTest", "points": pts}],
            },
        )
        assert r_batch["ok"] is True and r_batch["data"]["results"][0]["ok"] is True
        assert r_batch["data"]["results"][0]["stats"]["n"] == 9
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
    print("CLEAN-ENV BRIDGE VERIFICATION PASSED (empty PATH / empty PYTHONPATH)")


def create_zip_archive(src_dir: Path, zip_path: Path) -> str:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_file():
                arcname = Path(src_dir.name) / file_path.relative_to(src_dir)
                zf.write(file_path, arcname=arcname)
    h = hashlib.sha256()
    with zip_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_size_mb(path: Path) -> float:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) / (1024 * 1024)


def main() -> int:
    RELEASE_ROOT.mkdir(parents=True, exist_ok=True)
    if APP_DIR.exists():
        shutil.rmtree(APP_DIR)

    print("[1/5] Copying Electron 35 shell & built React app...")
    copy_electron_shell(APP_DIR)

    print("[2/5] Bundling isolated Python 3.14 runtime & scientific stack...")
    copy_isolated_python(APP_DIR)

    print("[3/5] Writing release notices & helper scripts...")
    write_release_helpers(APP_DIR)

    print("[4/5] Running clean-environment offline bridge verification...")
    verify_clean_environment_bridge(APP_DIR)

    unpacked_mb = dir_size_mb(APP_DIR)
    print(f"[5/5] Creating portable offline ZIP ({unpacked_mb:.1f} MB unpacked)...")
    sha256 = create_zip_archive(APP_DIR, ZIP_PATH)
    zip_mb = ZIP_PATH.stat().st_size / (1024 * 1024)

    manifest = {
        "version": "1.0.0",
        "platform": "win32-x64",
        "app_dir": str(APP_DIR),
        "zip_path": str(ZIP_PATH),
        "unpacked_mb": round(unpacked_mb, 2),
        "zip_mb": round(zip_mb, 2),
        "zip_sha256": sha256,
        "clean_env_verified": True,
    }
    (RELEASE_ROOT / "release_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
