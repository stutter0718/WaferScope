"use strict";

const { app, BrowserWindow, Menu, clipboard, dialog, ipcMain, nativeImage } = require("electron");
const { execFile, spawn } = require("child_process");
const fs = require("fs");
const path = require("path");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const PY_VENV_WIN = path.join(REPO_ROOT, ".venv", "Scripts", "python.exe");
const PY_VENV_POSIX = path.join(REPO_ROOT, ".venv", "bin", "python");

function resolveBundledRuntime() {
  const resPath = process.resourcesPath || "";
  const bundledPy =
    process.platform === "win32"
      ? path.join(resPath, "python", "python.exe")
      : path.join(resPath, "python", "bin", "python3");
  const bundledSrc = path.join(resPath, "waferscope_src");
  if (fs.existsSync(bundledPy) && fs.existsSync(bundledSrc)) {
    return {
      pyExe: bundledPy,
      pyRoot: path.join(resPath, "python"),
      srcDir: bundledSrc,
      cwd: resPath,
      isolated: true,
    };
  }
  const pyExe = fs.existsSync(PY_VENV_WIN)
    ? PY_VENV_WIN
    : fs.existsSync(PY_VENV_POSIX)
      ? PY_VENV_POSIX
      : process.platform === "win32"
        ? "python"
        : "python3";
  return {
    pyExe,
    pyRoot: null,
    srcDir: path.join(REPO_ROOT, "src"),
    cwd: REPO_ROOT,
    isolated: false,
  };
}

class PythonBridgeClient {
  constructor() {
    this.proc = null;
    this.buffer = Buffer.alloc(0);
    this.pending = new Map();
    this.seq = 0;
  }

  start() {
    if (this.proc && !this.proc.killed) return;
    const rt = resolveBundledRuntime();
    const mplDir = path.join(app.getPath("userData"), "mplconfig");
    fs.mkdirSync(mplDir, { recursive: true });
    const env = {
      ...process.env,
      PYTHONPATH: rt.srcDir,
      PYTHONUTF8: "1",
      PYTHONNOUSERSITE: "1",
      MPLCONFIGDIR: mplDir,
    };
    if (rt.isolated) {
      if (process.platform === "darwin" && rt.pyRoot) {
        env.PYTHONHOME = rt.pyRoot;
      } else {
        delete env.PYTHONHOME;
      }
    }
    this.proc = spawn(rt.pyExe, ["-X", "utf8", "-B", "-m", "waferscope_core.bridge"], {
      cwd: rt.cwd,
      env,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });

    this.proc.stdout.on("data", (chunk) => this._onData(chunk));
    this.proc.stderr.on("data", (chunk) => {
      process.stderr.write(`[python-bridge] ${chunk.toString("utf8")}`);
    });
    this.proc.on("exit", (code, signal) => {
      const err = new Error(`Python 计算子进程已退出 (code=${code}, signal=${signal})`);
      for (const [, entry] of this.pending) {
        entry.reject(err);
      }
      this.pending.clear();
      this.proc = null;
    });
  }

  _onData(chunk) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    while (this.buffer.length >= 4) {
      const frameLen = this.buffer.readUInt32BE(0);
      if (this.buffer.length < 4 + frameLen) break;
      const body = this.buffer.subarray(4, 4 + frameLen).toString("utf8");
      this.buffer = this.buffer.subarray(4 + frameLen);
      try {
        const msg = JSON.parse(body);
        const entry = this.pending.get(msg.request_id);
        if (entry) {
          this.pending.delete(msg.request_id);
          entry.resolve(msg);
        }
      } catch (err) {
        process.stderr.write(`[python-bridge] 帧解析失败: ${err.message}\n`);
      }
    }
  }

  send(command, payload = {}, revision = 0) {
    this.start();
    const request_id = `req_${++this.seq}`;
    const raw = Buffer.from(
      JSON.stringify({ request_id, revision, command, payload }),
      "utf8"
    );
    const hdr = Buffer.alloc(4);
    hdr.writeUInt32BE(raw.length, 0);

    return new Promise((resolve, reject) => {
      this.pending.set(request_id, { resolve, reject });
      try {
        this.proc.stdin.write(Buffer.concat([hdr, raw]));
      } catch (err) {
        this.pending.delete(request_id);
        reject(err);
      }
    });
  }

  stop() {
    if (this.proc && !this.proc.killed) {
      try {
        this.proc.stdin.end();
      } catch {}
      this.proc.kill();
    }
    this.proc = null;
  }
}

const bridge = new PythonBridgeClient();
let mainWindow = null;

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1480,
    height: 920,
    minWidth: 1024,
    minHeight: 680,
    title: "WaferScope · 离线晶圆数据分析",
    backgroundColor: "#F4F6F9",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });

  // 严格禁止外部链接或弹窗跳转（完全离线）
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (!url.startsWith("file://") && !url.startsWith("http://localhost:5173")) {
      event.preventDefault();
    }
  });

  const devUrl = process.env.WAFERSCOPE_DEV_URL;
  if (devUrl) {
    mainWindow.loadURL(devUrl);
  } else {
    mainWindow.loadFile(path.join(__dirname, "..", "dist", "index.html"));
  }
}

function sendMenuAction(action) {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("waferscope:menuAction", action);
  }
}

function buildChineseAppMenu() {
  const isMac = process.platform === "darwin";
  const template = [
    ...(isMac
      ? [
          {
            label: app.name || "WaferScope",
            submenu: [
              { label: "关于 WaferScope", role: "about" },
              { type: "separator" },
              { label: "隐藏 WaferScope", role: "hide" },
              { label: "隐藏其他", role: "hideOthers" },
              { label: "全部显示", role: "unhide" },
              { type: "separator" },
              { label: "退出 WaferScope", accelerator: "Cmd+Q", role: "quit" },
            ],
          },
        ]
      : []),
    {
      label: isMac ? "文件" : "文件(&F)",
      submenu: [
        {
          label: "新建项目",
          accelerator: "CmdOrCtrl+N",
          click: () => sendMenuAction("new-project"),
        },
        {
          label: "打开项目...",
          accelerator: "CmdOrCtrl+O",
          click: () => sendMenuAction("open-project"),
        },
        {
          label: "保存项目 (.waferscope)",
          accelerator: "CmdOrCtrl+S",
          click: () => sendMenuAction("save-project"),
        },
        {
          label: "项目另存为...",
          accelerator: "CmdOrCtrl+Shift+S",
          click: () => sendMenuAction("save-project-as"),
        },
        { type: "separator" },
        {
          label: "导入 Excel / CSV...",
          click: () => sendMenuAction("import-tabular"),
        },
        {
          label: "导出 Excel / CSV...",
          click: () => sendMenuAction("export-tabular"),
        },
        {
          label: "导出离线 HTML 审计报告...",
          click: () => sendMenuAction("export-html-report"),
        },
        {
          label: "批量导出文件夹...",
          click: () => sendMenuAction("export-batch"),
        },
        { type: "separator" },
        {
          label: "退出",
          accelerator: "Alt+F4",
          role: "quit",
        },
      ],
    },
    {
      label: "编辑(&E)",
      submenu: [
        { label: "撤销", accelerator: "CmdOrCtrl+Z", click: () => sendMenuAction("undo") },
        { label: "重做", accelerator: "CmdOrCtrl+Y", click: () => sendMenuAction("redo") },
        { type: "separator" },
        { label: "剪切", accelerator: "CmdOrCtrl+X", role: "cut" },
        { label: "复制", accelerator: "CmdOrCtrl+C", role: "copy" },
        { label: "粘贴", accelerator: "CmdOrCtrl+V", role: "paste" },
        { label: "删除", role: "delete" },
        { type: "separator" },
        { label: "全选", accelerator: "CmdOrCtrl+A", role: "selectAll" },
      ],
    },
    {
      label: "视图(&V)",
      submenu: [
        {
          label: "生成 / 刷新晶圆图",
          accelerator: "F5",
          click: () => sendMenuAction("generate-maps"),
        },
        {
          label: "显示 / 隐藏左侧数据表",
          click: () => sendMenuAction("toggle-table"),
        },
        { type: "separator" },
        { label: "放大界面", accelerator: "CmdOrCtrl+=", role: "zoomIn" },
        { label: "缩小界面", accelerator: "CmdOrCtrl+-", role: "zoomOut" },
        { label: "重置缩放", accelerator: "CmdOrCtrl+0", role: "resetZoom" },
        { type: "separator" },
        { label: "切换全屏", accelerator: "F11", role: "togglefullscreen" },
      ],
    },
    {
      label: "窗口(&W)",
      submenu: [
        { label: "最小化", role: "minimize" },
        {
          label: "最大化 / 还原",
          click: () => {
            if (!mainWindow || mainWindow.isDestroyed()) return;
            if (mainWindow.isMaximized()) mainWindow.unmaximize();
            else mainWindow.maximize();
          },
        },
        { type: "separator" },
        { label: "关闭窗口", role: "close" },
      ],
    },
    {
      label: "帮助(&H)",
      submenu: [
        {
          label: "关于 WaferScope",
          click: () => {
            if (!mainWindow || mainWindow.isDestroyed()) return;
            dialog.showMessageBox(mainWindow, {
              type: "info",
              title: "关于 WaferScope",
              message: "WaferScope v1.0.0 · 离线晶圆数据分析工作站",
              detail:
                "纯本地离线运行，零网络外链。\n" +
                "• 支持单片模式与差值模式（Pre/Post、Post−Pre、Pre−Post、ER、DR）\n" +
                "• 内置定向IDW、TPS、分片线性与三次平滑算法\n" +
                "• 支持双击软剔除异常点、距边(mm)分析、单片锁限、PPT 批量拼版复制与离线 HTML 审计报告",
              buttons: ["确定"],
            });
          },
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

app.whenReady().then(() => {
  buildChineseAppMenu();
  bridge.start();
  createWindow();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("before-quit", () => {
  bridge.stop();
});

app.on("window-all-closed", () => {
  bridge.stop();
  if (process.platform !== "darwin") app.quit();
});

// Narrow IPC API
ipcMain.handle("waferscope:ping", async () => bridge.send("ping", {}));

ipcMain.handle("waferscope:computeBatch", async (_event, payload, revision) =>
  bridge.send("compute_batch", payload, revision)
);

ipcMain.handle("waferscope:queryPoint", async (_event, payload) =>
  bridge.send("query_point", payload)
);

ipcMain.handle("waferscope:openCsvDialog", async () => {
  const { canceled, filePaths } = await dialog.showOpenDialog(mainWindow, {
    title: "选择 CSV 数据文件",
    properties: ["openFile", "multiSelections"],
    filters: [{ name: "CSV 文件", extensions: ["csv"] }],
  });
  if (canceled || filePaths.length === 0) return { canceled: true, items: [] };
  const items = [];
  for (const fp of filePaths) {
    const resp = await bridge.send("parse_simple_header_csv", { file_path: fp });
    items.push(resp);
  }
  return { canceled: false, items };
});

ipcMain.handle("waferscope:exportPngDialog", async (_event, payload) => {
  const defaultName = `${(payload.title || "wafer_map").replace(/[^a-zA-Z0-9_\-\u4e00-\u9fa5]/g, "_")}.png`;
  const { canceled, filePath } = await dialog.showSaveDialog(mainWindow, {
    title: "导出高分辨率 PNG 晶圆图",
    defaultPath: defaultName,
    filters: [{ name: "PNG 图像", extensions: ["png"] }],
  });
  if (canceled || !filePath) return { canceled: true };
  const resp = await bridge.send("export_png", { ...payload, output_path: filePath });
  return { canceled: false, resp };
});

ipcMain.handle("waferscope:copyImageDataUrl", async (_event, dataUrl) => {
  const img = nativeImage.createFromDataURL(dataUrl);
  clipboard.writeImage(img);
  return { ok: true, size: img.getSize() };
});

ipcMain.handle("waferscope:copyText", async (_event, text) => {
  clipboard.writeText(String(text ?? ""));
  return { ok: true };
});

ipcMain.handle("waferscope:copyImagesAsFiles", async (_event, items) => {
  if (!Array.isArray(items) || items.length === 0) {
    return { ok: false, error: "没有可复制的图片" };
  }
  const baseDir = path.join(app.getPath("temp"), "WaferScope_Clipboard");
  const batchDir = path.join(baseDir, `batch_${Date.now()}`);
  fs.mkdirSync(batchDir, { recursive: true });

  // 清理旧批次目录，避免临时目录堆积（保留最近 2 批以防用户还在粘贴）
  try {
    const entries = fs
      .readdirSync(baseDir)
      .filter((n) => n.startsWith("batch_"))
      .sort();
    for (const old of entries.slice(0, Math.max(0, entries.length - 3))) {
      fs.rmSync(path.join(baseDir, old), { recursive: true, force: true });
    }
  } catch {}

  const savedPaths = [];
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    const safeName = String(it.name || `wafer_${i + 1}`)
      .replace(/[\\/:*?"<>|]/g, "_")
      .trim() || `wafer_${i + 1}`;
    const filePath = path.join(batchDir, `${String(i + 1).padStart(2, "0")}_${safeName}.png`);
    const base64 = String(it.dataUrl || "").replace(/^data:image\/png;base64,/, "");
    fs.writeFileSync(filePath, Buffer.from(base64, "base64"));
    savedPaths.push(filePath);
  }

  if (process.platform === "win32") {
    const psLines = [
      "Add-Type -AssemblyName System.Windows.Forms",
      "$sc = New-Object System.Collections.Specialized.StringCollection",
      ...savedPaths.map((fp) => `[void]$sc.Add('${fp.replace(/'/g, "''")}')`),
      "[System.Windows.Forms.Clipboard]::SetFileDropList($sc)",
    ];
    const encoded = Buffer.from(psLines.join("\r\n"), "utf16le").toString("base64");
    await new Promise((resolve, reject) => {
      execFile(
        "powershell.exe",
        ["-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand", encoded],
        { windowsHide: true, timeout: 10000 },
        (err, _stdout, stderr) => {
          if (err) reject(new Error(stderr || err.message));
          else resolve();
        }
      );
    });
    return { ok: true, count: savedPaths.length, dir: batchDir };
  }

  if (process.platform === "darwin") {
    if (savedPaths.length === 1) {
      const firstImg = nativeImage.createFromPath(savedPaths[0]);
      clipboard.writeImage(firstImg);
      return { ok: true, count: 1, dir: batchDir };
    }
    const jxaScript =
      "ObjC.import('AppKit');" +
      "const pb = $.NSPasteboard.generalPasteboard;" +
      "pb.clearContents();" +
      "const urls = $.NSMutableArray.alloc.init;" +
      savedPaths
        .map((fp) => `urls.addObject($.NSURL.fileURLWithPath(${JSON.stringify(fp)}));`)
        .join("") +
      "pb.writeObjects(urls);";
    await new Promise((resolve, reject) => {
      execFile(
        "osascript",
        ["-l", "JavaScript", "-e", jxaScript],
        { timeout: 10000 },
        (err, _stdout, stderr) => {
          if (err) reject(new Error(stderr || err.message));
          else resolve();
        }
      );
    });
    return { ok: true, count: savedPaths.length, dir: batchDir };
  }

  // 其他平台回退复制第一张位图
  const firstImg = nativeImage.createFromPath(savedPaths[0]);
  clipboard.writeImage(firstImg);
  return { ok: true, count: 1, dir: batchDir };
});

ipcMain.handle("waferscope:getTemplate", async (_event, payload) =>
  bridge.send("get_template", payload)
);

ipcMain.handle("waferscope:deriveProcess", async (_event, payload) =>
  bridge.send("derive_process", payload)
);

ipcMain.handle("waferscope:computeDiff", async (_event, payload) =>
  bridge.send("compute_diff", payload)
);

ipcMain.handle("waferscope:importTabularDialog", async () => {
  const { canceled, filePaths } = await dialog.showOpenDialog(mainWindow, {
    title: "导入 Excel (.xlsx) 或 CSV 数据文件",
    properties: ["openFile", "multiSelections"],
    filters: [
      { name: "表格文件 (*.xlsx;*.csv;*.tsv)", extensions: ["xlsx", "csv", "tsv"] },
      { name: "所有文件", extensions: ["*"] },
    ],
  });
  if (canceled || filePaths.length === 0) return { canceled: true, items: [] };
  const items = [];
  for (const fp of filePaths) {
    const resp = await bridge.send("import_tabular", { file_path: fp });
    items.push(resp);
  }
  return { canceled: false, items };
});

ipcMain.handle("waferscope:exportTabularDialog", async (_event, payload) => {
  const defaultBase = payload.work_mode === "diff" ? "WaferScope_Diff_Data" : "WaferScope_Data";
  const { canceled, filePath } = await dialog.showSaveDialog(mainWindow, {
    title: "导出数据与统计至 Excel (.xlsx) 或 CSV",
    defaultPath: `${defaultBase}.xlsx`,
    filters: [
      { name: "Excel 工作簿 (*.xlsx)", extensions: ["xlsx"] },
      { name: "CSV 逗号分隔文件 (*.csv)", extensions: ["csv"] },
    ],
  });
  if (canceled || !filePath) return { canceled: true };
  const resp = await bridge.send("export_tabular", { ...payload, output_path: filePath });
  return { canceled: false, resp };
});

ipcMain.handle("waferscope:exportBatchDialog", async (_event, payload) => {
  const { canceled, filePaths } = await dialog.showOpenDialog(mainWindow, {
    title: "选择批量导出目标文件夹（将生成全部单图 PNG + 拼版总图 + 统计 CSV）",
    properties: ["openDirectory", "createDirectory"],
  });
  if (canceled || filePaths.length === 0) return { canceled: true };
  const resp = await bridge.send("export_batch", { ...payload, output_dir: filePaths[0] });
  return { canceled: false, resp };
});

ipcMain.handle("waferscope:saveProjectDialog", async (_event, { state, currentPath }) => {
  let targetPath = currentPath;
  if (!targetPath) {
    const { canceled, filePath } = await dialog.showSaveDialog(mainWindow, {
      title: "保存 WaferScope 项目文件",
      defaultPath: "WaferScope_Project.waferscope",
      filters: [
        { name: "WaferScope 项目 (*.waferscope)", extensions: ["waferscope"] },
        { name: "JSON 文件 (*.json)", extensions: ["json"] },
      ],
    });
    if (canceled || !filePath) return { canceled: true };
    targetPath = filePath;
  }
  const resp = await bridge.send("save_project", { file_path: targetPath, state });
  return { canceled: false, resp };
});

ipcMain.handle("waferscope:openProjectDialog", async () => {
  const { canceled, filePaths } = await dialog.showOpenDialog(mainWindow, {
    title: "打开 WaferScope 项目文件",
    properties: ["openFile"],
    filters: [
      { name: "WaferScope 项目 (*.waferscope;*.json)", extensions: ["waferscope", "json"] },
      { name: "所有文件", extensions: ["*"] },
    ],
  });
  if (canceled || filePaths.length === 0) return { canceled: true };
  const resp = await bridge.send("load_project", { file_path: filePaths[0] });
  return { canceled: false, resp };
});

ipcMain.handle("waferscope:exportHtmlReportDialog", async (_event, payload) => {
  const { canceled, filePath } = await dialog.showSaveDialog(mainWindow, {
    title: "导出离线自含 HTML 审计报告（单文件无外链，浏览器直接查看）",
    defaultPath: "WaferScope_Report.html",
    filters: [{ name: "离线 HTML 报告 (*.html)", extensions: ["html"] }],
  });
  if (canceled || !filePath) return { canceled: true };
  const resp = await bridge.send("export_html_report", { ...payload, output_path: filePath });
  return { canceled: false, resp };
});

ipcMain.handle("waferscope:listCustomTemplates", async () =>
  bridge.send("list_custom_templates", {})
);

ipcMain.handle("waferscope:saveCustomTemplate", async (_event, payload) =>
  bridge.send("save_custom_template", payload)
);

ipcMain.handle("waferscope:deleteCustomTemplate", async (_event, templateId) =>
  bridge.send("delete_custom_template", { template_id: templateId })
);
