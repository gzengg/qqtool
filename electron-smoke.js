'use strict'

// 渲染层自检：QQTOOL_SMOKE=1 时跑一次，校验 preload / IPC / 页签行为后退出。
// 只有主进程 import 它，渲染层的 scrub 不会碰到。

async function runSmoke(win, ROOT) {
  const script = `(async () => {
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
  })()`

  try {
    const report = await win.webContents.executeJavaScript(script)
    console.log('SMOKE', JSON.stringify(report))

    if (process.env.QQTOOL_SHOT) await screenshot(win, report)

    const ok = report.pong && report.panes === 2 && report.drops === 2 && report.tabs === 2 &&
      report.pathFor === 'function' && report.panesVisible.every((n) => n === 1)
    require('electron').app.exit(ok ? 0 : 1)
  } catch (err) {
    console.error('SMOKE FAIL', err)
    require('electron').app.exit(1)
  }
  return ROOT
}

// 目检截图：QQTOOL_SHOT=<png>，可选 SHOT_DIR / SHOT_FEATURE / SHOT_RUN / SHOT_THEME
async function screenshot(win, _report) {
  const feature = process.env.QQTOOL_SHOT_FEATURE || 'decrypt'
  if (process.env.QQTOOL_SHOT_DIR) {
    const dir = JSON.stringify(process.env.QQTOOL_SHOT_DIR)
    await win.webContents.executeJavaScript(`document.querySelector('.tab[data-tab="${feature}"]').click()`)
    await win.webContents.executeJavaScript(`loadPaths(panes.${feature}, [${dir}])`)
    await new Promise((r) => setTimeout(r, 600))
    if (process.env.QQTOOL_SHOT_RUN) {
      const mode = feature === 'tag' ? 'preview' : 'run'
      await win.webContents.executeJavaScript(`begin(panes.${feature}, '${mode}')`)
      await new Promise((r) => setTimeout(r, 3000))
    }
  }
  if (process.env.QQTOOL_SHOT_THEME) {
    const theme = JSON.stringify(process.env.QQTOOL_SHOT_THEME)
    // localStorage 是主题的唯一真相，直接改 dataset 会被渲染覆盖
    await win.webContents.executeJavaScript(`localStorage.setItem('theme', ${theme}); applyTheme()`)
    await new Promise((r) => setTimeout(r, 200))
  }
  const image = await win.webContents.capturePage()
  require('fs').writeFileSync(process.env.QQTOOL_SHOT, image.toPNG())
}

module.exports = { runSmoke }
