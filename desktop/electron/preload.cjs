"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("waferScopeApi", {
  ping: () => ipcRenderer.invoke("waferscope:ping"),
  computeBatch: (payload, revision) => ipcRenderer.invoke("waferscope:computeBatch", payload, revision),
  queryPoint: (payload) => ipcRenderer.invoke("waferscope:queryPoint", payload),
  openCsvDialog: () => ipcRenderer.invoke("waferscope:openCsvDialog"),
  importTabularDialog: () => ipcRenderer.invoke("waferscope:importTabularDialog"),
  exportTabularDialog: (payload) => ipcRenderer.invoke("waferscope:exportTabularDialog", payload),
  getTemplate: (payload) => ipcRenderer.invoke("waferscope:getTemplate", payload),
  deriveProcess: (payload) => ipcRenderer.invoke("waferscope:deriveProcess", payload),
  computeDiff: (payload) => ipcRenderer.invoke("waferscope:computeDiff", payload),
  exportPngDialog: (payload) => ipcRenderer.invoke("waferscope:exportPngDialog", payload),
  exportBatchDialog: (payload) => ipcRenderer.invoke("waferscope:exportBatchDialog", payload),
  copyImageDataUrl: (dataUrl) => ipcRenderer.invoke("waferscope:copyImageDataUrl", dataUrl),
  copyText: (text) => ipcRenderer.invoke("waferscope:copyText", text),
  copyImagesAsFiles: (items) => ipcRenderer.invoke("waferscope:copyImagesAsFiles", items),
  saveProjectDialog: (args) => ipcRenderer.invoke("waferscope:saveProjectDialog", args),
  openProjectDialog: () => ipcRenderer.invoke("waferscope:openProjectDialog"),
  exportHtmlReportDialog: (payload) => ipcRenderer.invoke("waferscope:exportHtmlReportDialog", payload),
  listCustomTemplates: () => ipcRenderer.invoke("waferscope:listCustomTemplates"),
  saveCustomTemplate: (payload) => ipcRenderer.invoke("waferscope:saveCustomTemplate", payload),
  deleteCustomTemplate: (templateId) => ipcRenderer.invoke("waferscope:deleteCustomTemplate", templateId),
  onMenuAction: (handler) => {
    const listener = (_event, action) => handler(action);
    ipcRenderer.on("waferscope:menuAction", listener);
    return () => ipcRenderer.removeListener("waferscope:menuAction", listener);
  },
});
