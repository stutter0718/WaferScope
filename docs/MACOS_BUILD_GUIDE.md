# WaferScope macOS（Apple Silicon M1 Pro / M 系列）一键打包指南

本指南用于在 **macOS（M1 Pro / M2 / M3 / M4 或 Intel）** 上构建 **100% 离线可独立运行的 `WaferScope.app` 与 `.dmg` 安装镜像**。打包完成后，目标 Mac **无需安装 Python、Node.js 或 Homebrew**，完全断网即可双击运行。

---

## 一、拷贝到 Mac 时需要带哪些文件？

将本仓库 `WaferScope` 目录克隆或拷贝到你的 Apple Silicon Mac 上（若从 Windows 开发机拷贝，以下构建缓存目录**可以不拷**）：
- 可跳过不拷：`.venv/`、`desktop/node_modules/`、`release/`
- 必须保留：`src/`、`desktop/`（含 `electron/`、`src/`、`package.json`）、`scripts/`、`build_macos.command`、`THIRD_PARTY_NOTICES.md`

---

## 二、Mac 上构建前提（仅首次构建需要联网）

确保你的 M1 Pro Mac 已安装 **Node.js (v18+)** 与 **Python 3**（macOS 自带或 Homebrew 均可）：
```bash
# 如未安装 Node.js，可执行：
brew install node
```

---

## 三、一键编译打包（约 2–3 分钟）

在 Mac 上打开 **终端（Terminal）**，进入拷贝后的 `WaferScope` 目录执行：

```bash
chmod +x build_macos.command
./build_macos.command
```

> 之后也可直接在 Finder 中双击 `build_macos.command` 重新打包。

脚本会自动完成全部 6 个步骤：
1. 若检测到 Windows 版 `desktop/node_modules`，自动清理并安装 macOS `arm64` 原生 Electron 35 与前端依赖；
2. 执行 `npm run typecheck` 与 `npm run build:web` 编译生产前端；
3. 自动拉取（并缓存至 `release/cache/`）Astral 官方可重定位 Apple Silicon `cpython` 运行时，并在 App 内部安装 `numpy / scipy / matplotlib / pillow`；
4. 在**空 `PATH` 隔离环境**下自动验证内置 Python 科学计算桥接；
5. 自动执行 Apple Silicon 必需的 Ad-hoc 代码签名（`codesign --force --deep --sign -`）；
6. 自动生成：
   - `release/WaferScope-darwin-arm64/WaferScope.app`（双击直接运行）
   - `release/WaferScope-v1.0.0-macOS-arm64.dmg`（打开后拖入 `Applications` 安装）
   - `release/WaferScope-v1.0.0-macOS-arm64.zip`（直接离线发给其他 M 系列 Mac 同事）

---

## 四、首次在另一台 Mac 上打开时的提示说明

因采用免费本地 Ad-hoc 签名（未购 Apple Developer 年费证书），若将 `.dmg` / `.zip` 拷到**另一台** Mac 首次双击时系统提示“无法验证开发者 / 已损坏”：
- 方法 1：右键 `WaferScope.app` → 点击 **打开** → 再次确认 **打开**；
- 方法 2：终端执行一行去除下载隔离属性即可永久畅通：
  ```bash
  xattr -cr /Applications/WaferScope.app
  ```
