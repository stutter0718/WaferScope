#!/usr/bin/env python3
"""WaferScope macOS (Apple Silicon M1/M2/M3/M4 & Intel) 独立离线版一键打包脚本。

在 macOS 上运行本脚本，产出位于 release/ 目录：
1. release/WaferScope-darwin-<arch>/WaferScope.app       —— 双击即用的独立 App（内嵌可重定位 Python + 科学计算库）
2. release/WaferScope-v1.0.0-macOS-<arch>.dmg            —— 拖拽安装镜像（含 Applications 快捷方式）
3. release/WaferScope-v1.0.0-macOS-<arch>.zip            —— 离线分发压缩包（附 SHA-256）

特性：
- 自动下载（并本地缓存）Astral 官方可重定位 python-build-standalone（无需目标 Mac 安装 Python/Homebrew）。
- 自动安装 numpy / scipy / matplotlib / pillow 至 App 内部 site-packages。
- 自动更新 Info.plist、移除 default_app.asar、执行 Apple Silicon 必需的 Ad-hoc codesign 签名。
- 自动在清空 PATH / PYTHONPATH 的隔离环境下验证内嵌 Python 桥接端到端可用。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from xml.parsers.expat import ExpatError

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_ROOT = REPO_ROOT / "release"
CACHE_DIR = RELEASE_ROOT / "cache"
APP_VERSION = "1.0.0"

RUNTIME_PIP_PACKAGES = [
    "numpy",
    "scipy",
    "matplotlib",
    "pillow",
]

# 仅保留运行所需文件，清理体积庞大的测试/缓存目录
STRIP_DIR_NAMES = {"__pycache__", "tests", "test", ".pytest_cache", "idlelib", "tkinter", "turtledemo"}


def run_cmd(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print("  $", " ".join(cmd))
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True)


def detect_arch() -> tuple[str, str]:
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64", "aarch64-apple-darwin"
    if machine in ("x86_64", "amd64"):
        return "x64", "x86_64-apple-darwin"
    raise RuntimeError(f"不支持的 macOS 架构: {machine}")


def select_python_archive(names: list[str], triple: str) -> str | None:
    """缓存和下载使用同一规则，仅接受稳定标准版，排除 freethreaded 等变体。"""
    preferred = ("3.13", "3.12", "3.14")
    pattern = re.compile(
        rf"cpython-(3\.\d+)\.(\d+)\+(\d+)-{re.escape(triple)}-install_only(_stripped)?\.tar\.gz"
    )
    candidates = []
    for name in names:
        match = pattern.fullmatch(name)
        if match and match[1] in preferred:
            candidates.append((preferred.index(match[1]), -int(match[2]), -int(match[3]),
                               match[4] is None, name))
    return min(candidates)[-1] if candidates else None


def download_relocatable_python(triple: str) -> Path:
    """优先使用可重定位的标准版 CPython 3.13。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = select_python_archive([p.name for p in CACHE_DIR.iterdir() if p.is_file()], triple)
    if cached:
        print(f"  使用本地缓存的可重定位 Python: {cached}")
        return CACHE_DIR / cached

    api_url = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest"
    print(f"  正在查询最新可重定位 Python ({triple})...")
    req = urllib.request.Request(api_url, headers={"User-Agent": "WaferScope-Builder/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        rel = json.loads(resp.read().decode("utf-8"))

    assets = {asset["name"]: asset for asset in rel.get("assets", [])}
    name = select_python_archive(list(assets), triple)
    if not name:
        raise RuntimeError(f"未找到 {triple} 的标准版 CPython 3.13、3.12 或 3.14 安装包")
    chosen_asset = assets[name]
    dl_url = chosen_asset["browser_download_url"]
    dest_tar = CACHE_DIR / chosen_asset["name"]
    tmp_tar = dest_tar.with_suffix(".part")
    print(f"  正在下载 {chosen_asset['name']} ({chosen_asset.get('size', 0) / 1024 / 1024:.1f} MB)...")
    dl_req = urllib.request.Request(dl_url, headers={"User-Agent": "WaferScope-Builder/1.0"})
    with urllib.request.urlopen(dl_req, timeout=180) as resp, tmp_tar.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    tmp_tar.replace(dest_tar)
    return dest_tar


ELECTRON_BIN = "Electron.app/Contents/MacOS/Electron"


def check_electron(dist: Path, version: str, arch: str) -> None:
    contents = dist / "Electron.app" / "Contents"
    with (contents / "Info.plist").open("rb") as f:
        info = plistlib.load(f)
    if (not isinstance(info, dict) or info.get("CFBundleExecutable") != "Electron"
            or info.get("CFBundleShortVersionString") != version):
        raise ValueError(f"Info.plist 与 Electron {version} 不匹配")
    renderer = "Electron Helper (Renderer)"
    framework = contents / "Frameworks" / "Electron Framework.framework"
    for path in (
        contents / "Resources" / "electron.icns",
        contents / "Frameworks" / f"{renderer}.app" / "Contents" / "MacOS" / renderer,
        framework / "Electron Framework",
        framework / "Resources" / "icudtl.dat",
        framework / "Resources" / "resources.pak",
    ):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"缺少或损坏的文件: {path}")
    result = subprocess.run(
        [str(dist / ELECTRON_BIN), "-p", "process.versions.electron + '/' + process.arch"],
        env={**os.environ, "ELECTRON_RUN_AS_NODE": "1"},
        capture_output=True, text=True, timeout=20,
    )
    if result.returncode or result.stdout.strip() != f"{version}/{arch}":
        raise ValueError(f"Electron 运行检查失败，预期 {version}/{arch}: {result.stdout} {result.stderr}")


def download_electron(package: Path, arch: str) -> Path:
    # 复用 Electron 自带的下载器、镜像配置和 SHA-256 校验清单。
    script = """
        const { downloadArtifact } = require('@electron/get');
        downloadArtifact({
            version: require('./package.json').version, artifactName: 'electron',
            platform: 'darwin', arch: process.argv[1],
            cacheRoot: process.env.electron_config_cache,
            checksums: require('./checksums.json')
        }).then(file => console.log(file)).catch(err => {
            console.error(err.message);
            process.exitCode = 1;
        });
    """
    result = subprocess.run(["node", "-e", script, arch], cwd=package, text=True,
                            stdout=subprocess.PIPE, timeout=300)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Electron 下载或校验失败，请检查网络和 Electron 镜像配置后重试")
    return Path(result.stdout.strip().splitlines()[-1])


def ensure_electron(package: Path, arch: str) -> Path:
    metadata = package / "package.json"
    if not metadata.is_file():
        raise FileNotFoundError("缺少 Electron npm 包，请先在 desktop/ 执行 npm install")
    version = json.loads(metadata.read_text(encoding="utf-8"))["version"]
    dist = package / "dist"
    marker = package / "path.txt"
    try:
        check_electron(dist, version, arch)
    except (OSError, ValueError, ExpatError, subprocess.TimeoutExpired) as exc:
        print(f"  Electron 未安装或不完整 ({exc})，正在自动修复 {version}/{arch}...", flush=True)
        archive = download_electron(package, arch)
        # 同一文件系统内暂存，验证成功前不动旧依赖和发布目录。
        with tempfile.TemporaryDirectory(dir=package, prefix=".electron-") as tmp:
            staged = Path(tmp) / "dist"
            run_cmd(["ditto", "-x", "-k", str(archive), str(staged)])
            check_electron(staged, version, arch)
            backup = Path(tmp) / "previous"
            if dist.exists() or dist.is_symlink():
                dist.rename(backup)
            try:
                staged.rename(dist)
            except OSError:
                if backup.exists() or backup.is_symlink():
                    backup.rename(dist)
                raise
        print("  Electron 修复成功")
    if not marker.is_file() or marker.read_bytes() != ELECTRON_BIN.encode():
        with tempfile.TemporaryDirectory(dir=package) as tmp:
            new_marker = Path(tmp) / "path.txt"
            new_marker.write_text(ELECTRON_BIN, encoding="utf-8")
            new_marker.replace(marker)
    return dist / "Electron.app"


def build_electron_app_bundle(app_bundle: Path) -> None:
    package = REPO_ROOT / "desktop" / "node_modules" / "electron"
    elec_app = ensure_electron(package, detect_arch()[0])
    if app_bundle.exists():
        shutil.rmtree(app_bundle)
    app_bundle.parent.mkdir(parents=True, exist_ok=True)

    # 使用 macOS 原生 ditto 完整保留 .app 内所有 Frameworks 符号链接与权限
    run_cmd(["ditto", str(elec_app), str(app_bundle)])

    # 重命名主二进制与更新 Info.plist
    macos_dir = app_bundle / "Contents" / "MacOS"
    old_bin = macos_dir / "Electron"
    new_bin = macos_dir / "WaferScope"
    if old_bin.exists():
        old_bin.rename(new_bin)

    plist_path = app_bundle / "Contents" / "Info.plist"
    with plist_path.open("rb") as f:
        plist = plistlib.load(f)
    plist["CFBundleDisplayName"] = "WaferScope"
    plist["CFBundleName"] = "WaferScope"
    plist["CFBundleExecutable"] = "WaferScope"
    plist["CFBundleIdentifier"] = "com.waferscope.desktop"
    plist["CFBundleShortVersionString"] = APP_VERSION
    plist["CFBundleVersion"] = APP_VERSION
    plist["NSHighResolutionCapable"] = True
    with plist_path.open("wb") as f:
        plistlib.dump(plist, f)

    res_dir = app_bundle / "Contents" / "Resources"
    default_asar = res_dir / "default_app.asar"
    if default_asar.exists():
        default_asar.unlink()

    app_dest = res_dir / "app"
    app_dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT / "desktop" / "dist", app_dest / "dist")
    shutil.copytree(REPO_ROOT / "desktop" / "electron", app_dest / "electron")
    shutil.copy2(REPO_ROOT / "desktop" / "package.json", app_dest / "package.json")


def bundle_python_into_app(app_bundle: Path, triple: str) -> None:
    res_dir = app_bundle / "Contents" / "Resources"
    py_dest = res_dir / "python"
    if py_dest.exists():
        shutil.rmtree(py_dest)

    tar_path = download_relocatable_python(triple)
    with tempfile.TemporaryDirectory(prefix="waferscope_py_") as tmp:
        tmp_dir = Path(tmp)
        with tarfile.open(tar_path, "r:gz") as tf:
            tf.extractall(tmp_dir)
        extracted_py = tmp_dir / "python"
        if not extracted_py.is_dir():
            raise RuntimeError(f"解压后的目录缺少 python/: {list(tmp_dir.iterdir())}")
        run_cmd(["ditto", str(extracted_py), str(py_dest)])

    py_bin = py_dest / "bin" / "python3"
    if not py_bin.is_file():
        raise FileNotFoundError(f"内置 Python 缺失可执行文件: {py_bin}")

    # 安装纯运行时科学计算依赖至内置 Python 的 site-packages
    pip_env = {
        **os.environ,
        "PYTHONHOME": str(py_dest),
        "PYTHONNOUSERSITE": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    }
    run_cmd([str(py_bin), "-m", "pip", "install", "--no-cache-dir", "--prefer-binary", *RUNTIME_PIP_PACKAGES], env=pip_env)

    # 裁剪不必要的测试/缓存文件（保留 numpy/testing，供 scipy array_api_compat 导入）
    for root, dirs, files in os.walk(py_dest, topdown=True):
        root_p = Path(root)
        for d in list(dirs):
            if d in STRIP_DIR_NAMES:
                shutil.rmtree(root_p / d, ignore_errors=True)
                dirs.remove(d)
        for fn in files:
            if fn.endswith((".pyc", ".pyo", ".a")):
                try:
                    (root_p / fn).unlink()
                except OSError:
                    pass

    # 复制 waferscope_core 源码
    src_dest = res_dir / "waferscope_src"
    if src_dest.exists():
        shutil.rmtree(src_dest)
    src_dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        REPO_ROOT / "src" / "waferscope_core",
        src_dest / "waferscope_core",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )

    notices = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
    if notices.is_file():
        shutil.copy2(notices, res_dir / "THIRD_PARTY_NOTICES.md")


def verify_clean_environment_bridge(app_bundle: Path) -> None:
    res_dir = app_bundle / "Contents" / "Resources"
    py_bin = res_dir / "python" / "bin" / "python3"
    clean_env = {
        "PATH": "",
        "HOME": str(Path.home()),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONHOME": str(res_dir / "python"),
        "PYTHONPATH": str(res_dir / "waferscope_src"),
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
    }
    proc = subprocess.Popen(
        [str(py_bin), "-X", "utf8", "-B", "-m", "waferscope_core.bridge"],
        cwd=str(res_dir),
        env=clean_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr

    def send_req(cmd: str, payload: dict) -> dict:
        raw = json.dumps({"request_id": f"mac_{cmd}", "revision": 1, "command": cmd, "payload": payload}).encode("utf-8")
        proc.stdin.write(struct.pack(">I", len(raw)) + raw)
        proc.stdin.flush()
        hdr = proc.stdout.read(4)
        if len(hdr) < 4:
            err_txt = proc.stderr.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"内置 Python 桥接异常退出:\n{err_txt}")
        (length,) = struct.unpack(">I", hdr)
        return json.loads(proc.stdout.read(length).decode("utf-8"))

    try:
        r_ping = send_req("ping", {})
        assert r_ping["ok"] is True and r_ping["data"]["status"] == "ready", r_ping

        r_tpl = send_req("get_template", {"template_id": "9pt", "diameter_mm": 200.0, "edge_exclusion_mm": 0.0})
        assert r_tpl["ok"] is True and len(r_tpl["data"]["rows"]) == 9
        pts = [
            {"point_id": r["pointId"], "order": i + 1, "x_mm": float(r["xStr"]), "y_mm": float(r["yStr"]), "value": 500.0 + i}
            for i, r in enumerate(r_tpl["data"]["rows"])
        ]
        r_batch = send_req(
            "compute_batch",
            {
                "geometry": {"diameter_mm": 200.0, "edge_exclusion_mm": 0.0},
                "method": "directional_idw",
                "density": "Normal",
                "experiments": [{"id": "E1", "name": "MacCheck", "points": pts}],
            },
        )
        assert r_batch["ok"] is True and r_batch["data"]["results"][0]["ok"] is True
        assert r_batch["data"]["results"][0]["stats"]["n"] == 9
    finally:
        proc.stdin.close()
        proc.wait(timeout=15)
    print("  CLEAN-ENV MACOS BRIDGE VERIFICATION PASSED (empty PATH)")


def adhoc_codesign(app_bundle: Path) -> None:
    """Apple Silicon (M1/M2/M3/M4) 必须对修改后的 .app 执行 Ad-hoc 签名才能正常运行。"""
    run_cmd(["codesign", "--force", "--deep", "--sign", "-", str(app_bundle)])


def package_dmg_and_zip(app_bundle: Path, arch: str) -> tuple[Path, Path, str]:
    dmg_path = RELEASE_ROOT / f"WaferScope-v{APP_VERSION}-macOS-{arch}.dmg"
    zip_path = RELEASE_ROOT / f"WaferScope-v{APP_VERSION}-macOS-{arch}.zip"
    if dmg_path.exists():
        dmg_path.unlink()
    if zip_path.exists():
        zip_path.unlink()

    # 1. 创建可拖拽安装的 DMG（含 Applications 软链接）
    with tempfile.TemporaryDirectory(prefix="waferscope_dmg_") as stage_str:
        stage = Path(stage_str)
        run_cmd(["ditto", str(app_bundle), str(stage / "WaferScope.app")])
        os.symlink("/Applications", stage / "Applications")
        notices = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
        if notices.is_file():
            shutil.copy2(notices, stage / "THIRD_PARTY_NOTICES.md")
        run_cmd(
            [
                "hdiutil",
                "create",
                "-volname",
                f"WaferScope {APP_VERSION}",
                "-srcfolder",
                str(stage),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ]
        )

    # 2. 创建保留符号链接的 macOS ZIP（使用 ditto）
    run_cmd(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app_bundle), str(zip_path)])

    h = hashlib.sha256()
    with dmg_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return dmg_path, zip_path, h.hexdigest()


def main() -> int:
    if sys.platform != "darwin":
        print("错误：本脚本必须在 macOS（如 Apple Silicon M1 Pro）上执行。", file=sys.stderr)
        return 1

    arch, triple = detect_arch()
    out_dir = RELEASE_ROOT / f"WaferScope-darwin-{arch}"
    app_bundle = out_dir / "WaferScope.app"

    print(f"[1/6] 构建 WaferScope.app (macOS {arch})...")
    build_electron_app_bundle(app_bundle)

    print(f"[2/6] 打包独立可重定位 Python + NumPy/SciPy/Matplotlib/Pillow ({triple})...")
    bundle_python_into_app(app_bundle, triple)

    print("[3/6] 执行无环境隔离桥接自检...")
    verify_clean_environment_bridge(app_bundle)

    print("[4/6] 执行 Apple Silicon Ad-hoc 签名...")
    adhoc_codesign(app_bundle)

    print("[5/6] 生成离线安装镜像 (.dmg) 与分发压缩包 (.zip)...")
    dmg_path, zip_path, dmg_sha256 = package_dmg_and_zip(app_bundle, arch)

    print("[6/6] 写入发布清单...")
    manifest = {
        "version": APP_VERSION,
        "platform": f"darwin-{arch}",
        "app_bundle": str(app_bundle),
        "dmg_path": str(dmg_path),
        "dmg_mb": round(dmg_path.stat().st_size / (1024 * 1024), 2),
        "dmg_sha256": dmg_sha256,
        "zip_path": str(zip_path),
        "zip_mb": round(zip_path.stat().st_size / (1024 * 1024), 2),
        "clean_env_verified": True,
    }
    (RELEASE_ROOT / f"release_manifest_macos_{arch}.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print("\n=== macOS 离线独立版构建完成 ===")
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
