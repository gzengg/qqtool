'use strict'

const { app, BrowserWindow, dialog, ipcMain, shell, Tray, Menu, Notification, nativeImage } = require('electron')
const { spawn, spawnSync } = require('child_process')
const fs = require('fs')
const path = require('path')
const readline = require('readline')

const ROOT = __dirname
const BACKEND = path.join(ROOT, 'backend', 'main.py')

let win = null
let tray = null
let backend = null
let seq = 0
let quitting = false
const pending = new Map()

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload)
}

function findPython() {
  for (const [cmd, args] of [['py', ['-3', '-V']], ['python', ['-V']], ['python3', ['-V']]]) {
    const probe = spawnSync(cmd, args, { windowsHide: true, encoding: 'utf8' })
    if (probe.status === 0) return { cmd, prefix: args.slice(0, -1) }
  }
  return null
}

// 打包态跑 resources/backend 里的独立后端；开发态直接跑 Python 脚本
function backendSpec() {
  if (app.isPackaged) {
    const dir = path.join(process.resourcesPath, 'backend')
    const exe = path.join(dir, process.platform === 'win32' ? 'qqtool-backend.exe' : 'qqtool-backend')
    return { cmd: exe, args: [], cwd: dir, um: path.join(process.resourcesPath, 'bin', 'um.exe') }
  }
  const python = findPython()
  if (!python) return null
  return {
    cmd: python.cmd,
    args: [...python.prefix, BACKEND],
    cwd: path.join(ROOT, 'backend'),
    um: path.join(ROOT, 'bin', 'um.exe'),
  }
}

function startBackend() {
  const spec = backendSpec()
  if (!spec) {
    send('backend:event', { event: 'fatal', error: '找不到 Python（需要 3.10+，安装时勾选 py 启动器）' })
    return
  }
  if (path.isAbsolute(spec.cmd) && !fs.existsSync(spec.cmd)) {
    send('backend:event', { event: 'fatal', error: `后端程序缺失：${spec.cmd}` })
    return
  }
  backend = spawn(spec.cmd, spec.args, {
    cwd: spec.cwd,
    windowsHide: true,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUNBUFFERED: '1', QQTOOL_UM: spec.um },
  })

  readline.createInterface({ input: backend.stdout }).on('line', (line) => {
    let msg
    try {
      msg = JSON.parse(line)
    } catch {
      return
    }
    if (msg.id !== undefined && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id)
      pending.delete(msg.id)
      msg.ok ? resolve(msg.data) : reject(new Error(msg.error || '后端错误'))
      return
    }
    send('backend:event', msg)
  })

  backend.stderr.on('data', (chunk) => console.error('[backend]', chunk.toString().trim()))
  backend.on('exit', (code) => send('backend:event', { event: 'fatal', error: `后端已退出（${code}）` }))
}

function call(cmd, args = {}) {
  return new Promise((resolve, reject) => {
    if (!backend?.stdin?.writable) {
      reject(new Error('后端未就绪'))
      return
    }
    const id = ++seq
    pending.set(id, { resolve, reject })
    backend.stdin.write(JSON.stringify({ id, cmd, args }) + '\n')
  })
}

function showWindow() {
  if (!win || win.isDestroyed()) {
    createWindow()
    return
  }
  if (win.isMinimized()) win.restore()
  win.show()
  win.focus()
}

// 托盘：关窗口只隐藏，后台批次继续跑；右键菜单里才是真正的退出
function createTray() {
  tray = new Tray(nativeImage.createFromPath(path.join(ROOT, 'renderer', 'tray.png')))
  tray.setToolTip('qqtool')
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: '显示主窗口', click: showWindow },
    { type: 'separator' },
    { label: '退出 qqtool', click: () => { quitting = true; app.quit() } },
  ]))
  tray.on('click', showWindow)
  tray.on('double-click', showWindow)
}

function createWindow() {
  win = new BrowserWindow({
    width: 1080,
    height: 760,
    minWidth: 860,
    minHeight: 560,
    backgroundColor: '#0f1115',
    title: 'qqtool',
    icon: path.join(ROOT, 'renderer', 'icon.png'),
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(ROOT, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
    },
  })
  win.loadFile(path.join(ROOT, 'renderer', 'index.html'))

  win.on('close', (event) => {
    if (quitting) return
    event.preventDefault()
    win.hide()
    if (!createTray.notified && Notification.isSupported()) {
      createTray.notified = true
      new Notification({ title: 'qqtool 仍在后台运行', body: '点击托盘图标恢复窗口；右键可退出。' }).show()
    }
  })

  win.webContents.on('console-message', (event) => {
    if (event.level === 'error' || event.level === 'warning') console.error('[renderer]', event.message)
  })

  if (process.env.QQTOOL_SMOKE) {
    win.webContents.once('did-finish-load', () => require('./electron-smoke.js').runSmoke(win, ROOT))
  }
}

app.whenReady().then(() => {
  ipcMain.handle('backend:call', (_event, cmd, args) => call(cmd, args))

  ipcMain.handle('dialog:folder', async () => {
    const result = await dialog.showOpenDialog(win, { properties: ['openDirectory', 'multiSelections'] })
    return result.canceled ? [] : result.filePaths
  })

  ipcMain.handle('dialog:files', async () => {
    const result = await dialog.showOpenDialog(win, { properties: ['openFile', 'multiSelections'] })
    return result.canceled ? [] : result.filePaths
  })

  ipcMain.handle('dialog:out', async () => {
    const result = await dialog.showOpenDialog(win, { properties: ['openDirectory', 'createDirectory'] })
    return result.canceled ? '' : result.filePaths[0]
  })

  ipcMain.handle('shell:open', (_event, target) => (target ? shell.openPath(target) : ''))

  startBackend()
  createWindow()
  if (!process.env.QQTOOL_SMOKE) createTray()

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow()
    else showWindow()
  })
})

app.on('window-all-closed', () => {
  // 有托盘时窗口关闭＝隐藏，不会走到这里；无托盘（smoke 等）时正常退出
  if (!tray) app.quit()
})

app.on('before-quit', () => {
  quitting = true
  try {
    backend?.kill()
  } catch {
    // 后端已退出
  }
})
