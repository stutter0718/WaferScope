#!/bin/bash
set -euo pipefail

# WaferScope macOS (M1 Pro / Apple Silicon & Intel) 一键打包入口
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "=========================================="
echo "  WaferScope v1.0.0 macOS 独立版一键构建"
echo "=========================================="
echo "架构检测: $(uname -m)"

if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  echo "[错误] 未检测到 Node.js / npm。请先执行: brew install node"
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未检测到 python3。请先执行: xcode-select --install 或 brew install python"
  exit 1
fi

echo ""
echo "[Step 1/3] 清理跨平台残留并安装 macOS Electron 前端依赖..."
cd "$SCRIPT_DIR/desktop"
# 如果是从 Windows 直接拷过来的，先移除 Windows 版 node_modules 避免平台二进制冲突
if [ -f "node_modules/electron/dist/electron.exe" ]; then
  echo "  检测到 Windows 版 node_modules，自动清理后重新安装 macOS 版依赖..."
  rm -rf node_modules
fi

# 由打包脚本统一校验 Electron 并用 ditto 解压，避免 npm 安装阶段留下残缺的 .app。
ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm install
npm run typecheck
npm run build:web

echo ""
echo "[Step 2/3] 组装 WaferScope.app、内嵌可重定位 Python、自检并生成 DMG/ZIP..."
cd "$SCRIPT_DIR"
python3 -X utf8 -B scripts/build_macos_release.py

echo ""
echo "[Step 3/3] 全部完成！正在 Finder 中打开发布目录..."
open "$SCRIPT_DIR/release"
