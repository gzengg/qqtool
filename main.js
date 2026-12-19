'use strict'

const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron')
const { spawn, spawnSync } = require('child_process')
const fs = require('fs')
const path = require('path')
const readline = require('readline')

const ROOT = __dirname
const BACKEND = path.join(ROOT, 'backend', 'main.py')

let win = null
let backend = null
let seq = 0
const pending = new Map()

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

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload)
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

  win.webContents.on('console-message', (event) => {
    if (event.level === 'error' || event.level === 'warning') console.error('[renderer]', event.message)
  })

  // 自检入口：QQTOOL_SMOKE=1 时校验 preload / IPC / 渲染层是否真的接上
  if (process.env.QQTOOL_SMOKE) {
    win.webContents.once('did-finish-load', async () => {
      try {
        const report = await win.webContents.executeJavaScript(`(async () => {
          const pong = await window.api.call('ping', {})
          const deadline = Date.now() + 4000
          while (Date.now() < deadline && document.getElementById('backend-status').textContent === '连接中…') {
            await new Promise((r) => setTimeout(r, 100))
          }
          // 主题按钮不能把页签内容切走：点 3 次后必须始终恰好 1 个 pane 可见
          const panesVisible = []
          for (let i = 0; i < 3; i += 1) {
            document.getElementById('theme').click()
            await new Promise((r) => setTimeout(r, 30))
            panesVisible.push(document.querySelectorAll('.pane:not(.hidden)').length)
          }
          return {
            pong: Boolean(pong.pong),
            panes: document.querySelectorAll('.pane').length,
            panesVisible,
            drops: document.querySelectorAll('.dropzone').length,
            tabs: document.querySelectorAll('.tab[data-tab]').length,
            status: document.getElementById('backend-status').textContent,
            pathFor: typeof window.api.pathFor,
          }
        })()`)
        console.log('SMOKE', JSON.stringify(report))
        if (process.env.QQTOOL_SHOT) {
          const feature = process.env.QQTOOL_SHOT_FEATURE || 'decrypt'
          if (process.env.QQTOOL_SHOT_DIR) {
            await win.webContents.executeJavaScript(`document.querySelector('.tab[data-tab="${feature}"]').click()`)
            await win.webContents.executeJavaScript(`loadPaths(panes.${feature}, [${JSON.stringify(process.env.QQTOOL_SHOT_DIR)}])`)
            await new Promise((r) => setTimeout(r, 600))
            if (process.env.QQTOOL_SHOT_RUN) {
              await win.webContents.executeJavaScript(`begin(panes.${feature}, '${feature === 'tag' ? 'preview' : 'run'}')`)
              await new Promise((r) => setTimeout(r, 3000))
            }
          }
          if (process.env.QQTOOL_SHOT_THEME) {
            await win.webContents.executeJavaScript(`document.documentElement.dataset.theme = ${JSON.stringify(process.env.QQTOOL_SHOT_THEME)}`)
            await new Promise((r) => setTimeout(r, 200))
          }
          const image = await win.webContents.capturePage()
          require('fs').writeFileSync(process.env.QQTOOL_SHOT, image.toPNG())
        }
        const ok = report.pong && report.panes === 2 && report.drops === 2 && report.tabs === 2 &&
          report.pathFor === 'function' && report.panesVisible.every((n) => n === 1)
        app.exit(ok ? 0 : 1)
      } catch (err) {
        console.error('SMOKE FAIL', err)
        app.exit(1)
      }
    })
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

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow()
  })
})

app.on('window-all-closed', () => {
  app.quit()
})

app.on('before-quit', () => {
  try {
    backend?.kill()
  } catch {
    /* 已退出 */
  }
})
