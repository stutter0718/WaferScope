# WaferScope

**WaferScope** 是一款 100% 本地离线运行的跨平台半导体晶圆量测数据分析与批量对比桌面软件（Electron + React/TypeScript + Python 科学计算内核），面向日常工艺工程（刻蚀 / 薄膜沉积 / CMP / 光刻）的多片 DOE 对比与汇报场景。

## 界面预览

> 以下演示均基于 100% 合成数学测试数据（300 mm 晶圆、49 点规则方阵）生成。

### 1. 单片模式（类 Excel 数据表 + 批量晶圆图对比）
![单片模式工作区](docs/screenshots/single-mode.png)

### 2. 差值模式（Pre / Post 成对录入与刻蚀速率 ER / 沉积速率 DR）
![差值与速率模式](docs/screenshots/diff-mode.png)

### 3. 单图详情、统计面板与交互式异常点软剔除
![单图详情与异常点管理](docs/screenshots/inspector-modal.png)

### 4. 一键 PPT 汇报拼版总图导出
![多片 DOE 拼版总图](docs/screenshots/batch-contact-sheet.png)

## 核心特性

- **双工作模式（各自独立数据与 40 步撤销历史）**
  - **单片模式**：类 Excel 电子表格，支持纵表 / 转置横表直接 `Ctrl+V` 多行多列粘贴、逐列自动适配与拖动调宽。
  - **差值模式（Pre / Post）**：每个实验成对录入 `Pre` 与 `Post`，一键切换 `Post − Pre`、`Pre − Post`、刻蚀速率 `ER = (Pre − Post) / Time` 与沉积速率 `DR = (Post − Pre) / Time`（支持 `Å / nm / μm` 与 `s / min` 物理换算及单片独立工艺时长覆盖）。
- **多算法精确插值与确定性渲染**
  - 默认 **定向 IDW**（四方向半平面最近点 $1/d$ 加权 + 四邻平均 + 经典 9 色等高 / 渐变 / 站点值视图），支持一键切换 **TPS 薄板样条**、**Delaunay 分片线性**与 **Clough-Tocher 三次平滑**。
  - 严格恒定场安全兜底、精确圆弦测点标签防溢出裁切、100% 确定性渲染。
- **工程级异常处理与统计口径**
  - **非破坏性异常点软剔除**：晶圆大图双击任意测点（或表格右键）即可软剔除/原位恢复，保留原始实测值且自动贯通插值、统计、工艺派生与导出；支持 `|x − Mean| > 3σ` 离群点视觉提示（绝不自动删点）。
  - **严格点级统计**：所有统计（`Mean`、`3-sigma`、`3σ/Mean`、`NU%` 半极差/MinMax/3σ 三口径、`Center − Edge`）严格基于有效实测点计算（样本标准差 $n-1$），绝不从插值网格反算，缺测点绝不静默填 0。
  - **距边分析**：顶栏自动展示过滤 wafer flat / notch 内缩点后的最外圈标称距边；`绘图设置` 内可选开启真·边缘裁切（默认 `0 mm` 关闭，不误伤默认全片出图）。
- **高效 PPT 汇报与全离线交付**
  - **面向 PPT 的批量复制**：支持一键复制大字号高清拼版总图（含统计 / 紧凑纯图）、批量复制多张独立 PNG 文件至系统剪贴板（Windows `FileDropList` / macOS `NSPasteboard`）以及 TSV 汇总表直贴 Excel/PPT。
  - **多格式离线导出与导入**：纯 Python 标准库原生读写 `.xlsx`（多工作表：原始数据 / 计算结果 / 统计汇总）与 `.csv`，无需额外第三方 Excel 库；支持原子防断写 `.waferscope` 项目文件保存/打开、自定义点位模板库持久化与单文件无外链离线 HTML 审计报告。

## 技术架构

- **桌面前端**：Electron 35 + React 19 + TypeScript + Vite（启用 `contextIsolation`、`sandbox`、关闭 `nodeIntegration`，零外部网络请求）。
- **本地科学计算内核**：Python 3.12+（NumPy / SciPy / Matplotlib / Pillow），通过 `stdin/stdout` 长度前缀二进制 JSON 协议与 Electron 主进程通信，**零本地 HTTP 端口监听**。

## 本地开发与运行

### 1. 安装 Python 核心环境
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS / Linux: source .venv/bin/activate
pip install -r requirements.txt
pytest -q tests/
```

### 2. 启动桌面端
```bash
cd desktop
npm install
npm run build:web
npm start
```

## 一键构建独立离线安装包

- **Windows x64**：
  ```bash
  python scripts/build_windows_release.py
  ```
  产出位于 `release/WaferScope-win32-x64/`（双击 `WaferScope.exe` 免装环境运行）与 `release/WaferScope-v1.0.0-win64-offline.zip`。
- **macOS（Apple Silicon M1–M4 / Intel）**：
  在 macOS 上直接执行：
  ```bash
  chmod +x build_macos.command
  ./build_macos.command
  ```
  详见 [docs/MACOS_BUILD_GUIDE.md](docs/MACOS_BUILD_GUIDE.md)。

## 开源许可

本项目采用 [MIT License](LICENSE) 开源；随发行版捆绑的第三方开源组件许可清单详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 致谢

本项目由 [@stutter0718](https://github.com/stutter0718) 主导需求设计、工艺验收与全流程打磨，并与 **Google Antigravity**（powered by Gemini，[`antigravity-for-github[bot]`](https://github.com/apps/antigravity-for-github)）深度协作完成架构实现、科学计算内核开发与跨平台离线打包。
