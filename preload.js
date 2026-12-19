'use strict'

const { contextBridge, ipcRenderer, webUtils } = require('electron')

contextBridge.exposeInMainWorld('api', {
  // 拖入的 File 对象 → 真实磁盘路径（目录也能拿到它自己的路径）
  pathFor: (file) => {
    try {
      return webUtils.getPathForFile(file) || ''
    } catch {
      return ''
    }
  },
  call: (cmd, args) => ipcRenderer.invoke('backend:call', cmd, args),
  pickFolders: () => ipcRenderer.invoke('dialog:folder'),
  pickFiles: () => ipcRenderer.invoke('dialog:files'),
  pickOut: () => ipcRenderer.invoke('dialog:out'),
  openPath: (target) => ipcRenderer.invoke('shell:open', target),
  onEvent: (cb) => ipcRenderer.on('backend:event', (_event, payload) => cb(payload)),
})
