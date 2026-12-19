'use strict'

const bridge = window.api
const MAX_ROWS = 300
const FEATURES = ['decrypt', 'tag']

const CONFIG = {
  decrypt: {
    startLabel: '开始解密',
    dropSub: '支持 QQ / 酷狗 / 酷我 / 网易云等加密格式（.mflac .mgg .qmc* .kgm .ncm .kwm …）',
    optionsHtml: `
      <label>并发 <input type="number" min="1" max="32" value="4" data-opt="workers"></label>
      <label class="grow">输出目录 <input type="text" readonly data-opt="out"><button class="btn small" data-role="pick-out">选择</button></label>
      <label class="check"><input type="checkbox" data-opt="overwrite"> 覆盖已有产物</label>
      <label class="check"><input type="checkbox" data-opt="remove_source"> 成功后移除源文件</label>`,
  },
  tag: {
    startLabel: '预览',
    dropSub: '支持 FLAC / MP3；先预览将改动的标签、封面与歌词，确认后再写入',
    optionsHtml: `
      <fieldset class="checks">
        <label class="check"><input type="checkbox" data-step="normalize" checked> 规范化标签</label>
        <label class="check"><input type="checkbox" data-step="fetch" checked> 补封面 / 歌词</label>
        <label class="check"><input type="checkbox" data-step="sync" checked> 纠错标题 / 歌手</label>
      </fieldset>
      <label>匹配源
        <select data-opt="source">
          <option value="auto">自动（QQ 优先）</option>
          <option value="qq">仅 QQ 音乐</option>
          <option value="netease">仅网易云</option>
        </select>
      </label>
      <label>并发 <input type="number" min="1" max="16" value="6" data-opt="workers"></label>`,
  },
}

const panes = {}
let toastTimer = null

// ---- 小工具 ---------------------------------------------------------------
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]))

function fmtBytes(bytes) {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  let n = bytes
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++ }
  return `${n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)} ${units[i]}`
}

function fmtDur(ms) {
  const total = Math.max(0, Math.round(ms / 1000))
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

function toast(text) {
  const node = document.getElementById('toast')
  node.textContent = text
  node.hidden = false
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { node.hidden = true }, 3200)
}

function errorsText(err) {
  const msg = String(err?.message || err)
  return msg.replace(/^Error invoking remote method '[^']+':\s*/, '').replace(/^Error:\s*/, '')
}

// ---- 面板构建 -------------------------------------------------------------
function buildPane(feature) {
  const root = document.getElementById(`pane-${feature}`)
  const cfg = CONFIG[feature]
  const extra = feature === 'tag'
    ? '<button class="btn primary" data-role="apply">写入</button><button class="btn" data-role="rollback">回滚本次</button>'
    : '<button class="btn" data-role="pause" hidden>暂停</button><button class="btn danger" data-role="cancel" hidden>取消</button>'

  root.innerHTML = `
    <div class="banner" data-role="banner" hidden>
      <span class="grow" data-role="banner-text"></span>
      <button class="btn small" data-role="resume">继续</button>
      <button class="btn small danger" data-role="forget">删除</button>
    </div>
    <div class="dropzone" data-role="drop">
      <div class="dz-title">拖入文件夹或文件</div>
      <div class="dz-sub">${esc(cfg.dropSub)}</div>
      <div class="dz-actions">
        <button class="btn" data-role="pick-folder">选择文件夹</button>
        <button class="btn" data-role="pick-files">选择文件</button>
      </div>
    </div>
    <div class="options" data-role="options">${cfg.optionsHtml}</div>
    <div class="bar">
      <button class="btn primary" data-role="start">${esc(cfg.startLabel)}</button>
      ${extra}
      <span class="hint" data-role="hint"></span>
    </div>
    <div class="progress">
      <div class="track"><div class="fill" data-role="fill"></div></div>
      <div class="stats" data-role="stats"></div>
    </div>
    <div class="list" data-role="list"></div>`

  const node = {}
  root.querySelectorAll('[data-role]').forEach((n) => { node[n.dataset.role] = n })

  const pane = {
    feature,
    root,
    node,
    batchId: null,
    mode: feature === 'tag' ? 'preview' : 'run',
    state: 'idle',
    items: [],
    running: false,
    busy: false,
    startedAt: 0,
    endedAt: 0,
    pendingRender: false,
  }
  panes[feature] = pane

  // 拖放
  const zone = node.drop
  root.addEventListener('dragover', (evt) => { evt.preventDefault(); zone.classList.add('dragover') })
  root.addEventListener('dragleave', (evt) => { if (!root.contains(evt.relatedTarget)) zone.classList.remove('dragover') })
  root.addEventListener('drop', async (evt) => {
    evt.preventDefault()
    zone.classList.remove('dragover')
    const files = [...(evt.dataTransfer?.files || [])]
    const paths = files.map((file) => bridge.pathFor(file)).filter(Boolean)
    if (!paths.length) { toast('没有拿到文件路径，请改用「选择文件夹」'); return }
    if (paths.length < files.length) toast(`有 ${files.length - paths.length} 项未取到路径，已忽略`)
    await loadPaths(pane, paths)
  })

  node['pick-folder'].addEventListener('click', async () => {
    const paths = await bridge.pickFolders()
    if (paths?.length) await loadPaths(pane, paths)
  })
  node['pick-files'].addEventListener('click', async () => {
    const paths = await bridge.pickFiles()
    if (paths?.length) await loadPaths(pane, paths)
  })
  if (node['pick-out']) {
    node['pick-out'].addEventListener('click', async () => {
      const out = await bridge.pickOut()
      if (out) { node.options.querySelector('[data-opt="out"]').value = out }
    })
  }
  node.start.addEventListener('click', () => begin(pane, pane.feature === 'tag' ? 'preview' : 'run'))
  if (node.apply) node.apply.addEventListener('click', () => begin(pane, 'apply'))
  if (node.rollback) node.rollback.addEventListener('click', () => rollback(pane))
  if (node.pause) node.pause.addEventListener('click', () => bridge.call('pause', { id: pane.batchId }).catch((e) => toast(errorsText(e))))
  if (node.cancel) node.cancel.addEventListener('click', () => bridge.call('cancel', { id: pane.batchId }).catch((e) => toast(errorsText(e))))
  node.resume.addEventListener('click', () => resume(pane))
  node.forget.addEventListener('click', async () => {
    if (!pane.candidate) return
    try { await bridge.call('drop', { id: pane.candidate.id }); await refreshResumable() } catch (e) { toast(errorsText(e)) }
  })

  return pane
}

// ---- 选项读写 -------------------------------------------------------------
function collectOptions(pane) {
  const out = {}
  pane.node.options.querySelectorAll('[data-opt]').forEach((n) => {
    const key = n.dataset.opt
    if (n.type === 'checkbox') out[key] = n.checked
    else if (n.type === 'number') out[key] = Math.max(1, parseInt(n.value || '1', 10) || 1)
    else out[key] = n.value
  })
  if (pane.feature === 'tag') {
    out.steps = [...pane.node.options.querySelectorAll('[data-step]')].filter((n) => n.checked).map((n) => n.dataset.step)
    out.cover = true
    out.lyrics = true
  }
  return out
}

function applyOptions(pane, options) {
  if (!options) return
  pane.node.options.querySelectorAll('[data-opt]').forEach((n) => {
    const key = n.dataset.opt
    if (!(key in options)) return
    if (n.type === 'checkbox') n.checked = Boolean(options[key])
    else n.value = options[key]
  })
  if (pane.feature === 'tag' && Array.isArray(options.steps)) {
    pane.node.options.querySelectorAll('[data-step]').forEach((n) => { n.checked = options.steps.includes(n.dataset.step) })
  }
}

// ---- 载入与运行 -----------------------------------------------------------
async function loadPaths(pane, paths) {
  pane.node.options.classList.remove('hidden')
  try {
    const res = await bridge.call('scan', { feature: pane.feature, paths })
    if (!res.items.length) {
      toast(`未找到可处理的文件${res.skipped ? `（跳过 ${res.skipped} 项）` : ''}`)
      return
    }
    pane.batchId = null
    pane.state = 'idle'
    pane.startedAt = 0
    pane.endedAt = 0
    pane.items = res.items.map((it, idx) => ({
      i: idx + 1, src: it.src, rel: it.rel, bytes: it.bytes || 0,
      state: 'pending', note: '', ms: 0, out: '', summary: [], match: '',
    }))
    if (pane.feature === 'decrypt' && res.out) pane.node.options.querySelector('[data-opt="out"]').value = res.out
    toast(`已载入 ${res.items.length} 个文件${res.skipped ? `，忽略 ${res.skipped} 项不支持的` : ''}`)
    render(pane)
  } catch (err) {
    toast(errorsText(err))
  }
}

async function begin(pane, mode) {
  if (pane.running || pane.busy) return
  if (!pane.items.length) { toast('先拖入文件夹或文件'); return }
  const options = collectOptions(pane)
  if (pane.feature === 'tag' && !options.steps.length) { toast('至少勾选一个步骤'); return }
  if (pane.feature === 'decrypt' && !options.out) { toast('请选择输出目录'); return }

  pane.busy = true
  try {
    if (!pane.batchId) {
      const payload = pane.items.map((it) => ({ src: it.src, rel: it.rel, bytes: it.bytes }))
      const created = await bridge.call('create', { feature: pane.feature, mode, items: payload, options })
      pane.batchId = created.id
      pane.items = created.batch.items
    } else {
      const prepared = await bridge.call('prepare', { id: pane.batchId, mode, options, reset: true })
      pane.items = prepared.batch.items
    }
    pane.mode = mode
    pane.state = 'running'
    pane.running = true
    pane.startedAt = Date.now()
    pane.endedAt = 0
    await bridge.call('start', { id: pane.batchId })
    render(pane)
  } catch (err) {
    toast(errorsText(err))
  } finally {
    pane.busy = false
    render(pane)
  }
}

async function resume(pane) {
  if (!pane.candidate || pane.running) return
  try {
    const { batch } = await bridge.call('load', { id: pane.candidate.id })
    pane.batchId = batch.id
    pane.mode = batch.mode
    pane.items = batch.items
    pane.state = 'running'
    pane.running = true
    pane.startedAt = Date.now()
    pane.endedAt = 0
    pane.candidate = null
    pane.node.banner.hidden = true
    applyOptions(pane, batch.options)
    await bridge.call('start', { id: batch.id })
    render(pane)
  } catch (err) {
    toast(errorsText(err))
  }
}

async function rollback(pane) {
  if (!pane.batchId) { toast('还没有可回滚的写入'); return }
  if (pane.running) { toast('批次正在运行，先等它结束'); return }
  try {
    const res = await bridge.call('rollback', { id: pane.batchId })
    if (!res.ok) { toast(res.error || '没有可回滚的记录'); return }
    toast(`已回滚 ${res.restored} 个文件${res.failed ? `，失败 ${res.failed} 个` : ''}`)
  } catch (err) {
    toast(errorsText(err))
  }
}

async function refreshResumable() {
  try {
    const { batches } = await bridge.call('list', {})
    for (const feature of FEATURES) {
      const pane = panes[feature]
      const cand = batches.find((b) => b.feature === feature && b.resumable && b.id !== pane.batchId)
      pane.candidate = cand || null
      if (cand) {
        const c = cand.counts
        const label = cand.feature === 'decrypt' ? '解密' : (cand.mode === 'apply' ? '标签写入' : '标签预览')
        pane.node['banner-text'].textContent =
          `上次${label}批次未完成：已完成 ${c.done + c.skipped + c.failed}/${c.total}，剩余 ${c.pending + c.running} 项`
        pane.node.banner.hidden = false
      } else {
        pane.node.banner.hidden = true
      }
    }
  } catch { /* 后端还没就绪，忽略 */ }
}

// ---- 渲染 -----------------------------------------------------------------
function schedule(pane) {
  if (pane.pendingRender) return
  pane.pendingRender = true
  requestAnimationFrame(() => { pane.pendingRender = false; render(pane) })
}

function counts(pane) {
  const c = { total: pane.items.length, pending: 0, running: 0, done: 0, skipped: 0, failed: 0, cancelled: 0, bytesDone: 0 }
  for (const it of pane.items) {
    c[it.state] = (c[it.state] || 0) + 1
    if (it.state !== 'pending' && it.state !== 'running') c.bytesDone += it.bytes || 0
  }
  return c
}

function render(pane) {
  const c = counts(pane)
  const node = pane.node
  const tagMode = pane.feature === 'tag'
  const processed = c.done + c.skipped + c.failed + c.cancelled

  // 按钮可用性
  const hasItems = c.total > 0
  node.start.disabled = !hasItems || pane.running || pane.busy
  node.start.textContent = tagMode ? (pane.state === 'done' && pane.mode === 'preview' ? '重新预览' : '预览') : '开始解密'
  if (node.apply) {
    const previewed = tagMode && pane.mode === 'preview' && pane.state === 'done' && c.done > 0
    node.apply.disabled = !hasItems || pane.running || pane.busy || !previewed
    node.apply.textContent = previewed ? `写入 ${c.done} 项` : '写入'
  }
  if (node.rollback) {
    node.rollback.disabled = !pane.batchId || pane.running
    node.rollback.hidden = !pane.batchId || pane.mode !== 'apply'
  }
  if (node.pause) {
    node.pause.hidden = !pane.running
    node.pause.disabled = pane.state !== 'running'
  }
  if (node.cancel) node.cancel.hidden = !pane.running

  // 提示语
  let hint = ''
  if (!hasItems) hint = ''
  else if (pane.running) hint = '运行中…'
  else if (tagMode) {
    if (pane.state === 'done' && pane.mode === 'preview') {
      hint = c.done > 0 ? `预览完成：${c.done} 项将改动，${c.skipped} 项无需处理` : `预览完成：无需改动（${c.skipped} 项）`
    } else if (pane.state === 'done' && pane.mode === 'apply') {
      hint = `写入完成：${c.done} 项已改动${c.failed ? `，${c.failed} 项失败` : ''}`
    } else if (pane.state === 'paused') hint = `已暂停：剩余 ${c.pending} 项`
    else if (pane.state === 'cancelled') hint = `已取消：剩余 ${c.pending} 项未处理`
    else hint = `${c.total} 个文件就绪`
  } else {
    if (pane.state === 'done') hint = `完成：成功 ${c.done}，跳过 ${c.skipped}，失败 ${c.failed}`
    else if (pane.state === 'paused') hint = `已暂停：剩余 ${c.pending} 项`
    else if (pane.state === 'cancelled') hint = `已取消：剩余 ${c.pending} 项未处理`
    else hint = `${c.total} 个文件就绪`
  }
  node.hint.textContent = hint

  // 进度条与统计
  node.fill.style.width = c.total ? `${Math.round((processed / c.total) * 100)}%` : '0%'
  const elapsed = pane.startedAt ? (pane.endedAt || Date.now()) - pane.startedAt : 0
  const speed = elapsed > 300 ? (c.bytesDone / (elapsed / 1000)) : 0
  const parts = [`已处理 <b>${processed}/${c.total}</b>`]
  if (c.done) parts.push(`成功 <b>${c.done}</b>`)
  if (c.skipped) parts.push(`跳过 <b>${c.skipped}</b>`)
  if (c.failed) parts.push(`失败 <b>${c.failed}</b>`)
  if (speed) parts.push(`${fmtBytes(speed)}/s`)
  if (elapsed) parts.push(`${fmtDur(elapsed)}`)
  node.stats.innerHTML = c.total ? parts.join(' · ') : '等待拖入文件'

  // 列表
  const list = node.list
  const top = list.scrollTop
  if (!c.total) {
    list.innerHTML = '<div class="empty">还没有文件</div>'
    return
  }
  const visible = pane.items.filter((it) => {
    if (it.state === 'pending') return false
    if (!tagMode && it.state === 'done') return false
    return true
  })
  const rank = (it) => (it.state === 'running' ? 0 : it.state === 'failed' ? 1 : 2)
  visible.sort((a, b) => rank(a) - rank(b) || a.i - b.i)
  const shown = visible.slice(0, MAX_ROWS)
  const rows = shown.map((it) => {
    let meta = ''
    if (it.state === 'running') meta = '处理中…'
    else if (it.state === 'failed') meta = it.note || '失败'
    else if (it.state === 'skipped') meta = it.note || '跳过'
    else if (tagMode) meta = [...(it.summary || []), it.match ? `· ${it.match}` : ''].filter(Boolean).join('；')
    else meta = it.note || '完成'
    return `<div class="row ${it.state}">
        <span class="dot"></span>
        <span class="name" title="${esc(it.src)}">${esc(it.rel)}</span>
        <span class="meta" title="${esc(meta)}">${esc(meta)}</span>
      </div>`
  })
  if (visible.length > shown.length) rows.push(`<div class="more">还有 ${visible.length - shown.length} 项未展开</div>`)
  if (!visible.length) {
    let text
    if (c.pending === c.total) text = tagMode ? '已就绪，点击「预览」查看将改动的标签' : '已就绪，点击「开始解密」'
    else if (pane.running) text = '处理中…'
    else text = `全部完成：成功 ${c.done}，跳过 ${c.skipped}，失败 ${c.failed}`
    rows.push(`<div class="empty">${text}</div>`)
  }
  list.innerHTML = rows.join('')
  list.scrollTop = top
}

// ---- 后端事件 -------------------------------------------------------------
function paneByBatch(batchId) {
  for (const feature of FEATURES) {
    if (panes[feature].batchId === batchId) return panes[feature]
  }
  return null
}

bridge.onEvent((evt) => {
  if (evt.event === 'ready') {
    const chip = document.getElementById('backend-status')
    const caps = evt.caps || {}
    if (caps.um && caps.mutagen && caps.requests) {
      chip.textContent = '就绪'
      chip.className = 'chip ok'
    } else {
      const missing = []
      if (!caps.um) missing.push('bin/um.exe')
      if (!caps.mutagen || !caps.requests) missing.push('Python 依赖 mutagen/requests')
      chip.textContent = `缺少：${missing.join('、')}`
      chip.className = 'chip bad'
    }
    refreshResumable()
    return
  }
  if (evt.event === 'fatal') {
    const chip = document.getElementById('backend-status')
    chip.textContent = evt.error || '后端不可用'
    chip.className = 'chip bad'
    toast(evt.error || '后端不可用')
    return
  }
  if (evt.event === 'log') {
    console.error('[backend]', evt.line)
    return
  }
  if (evt.event === 'item') {
    const pane = paneByBatch(evt.batch)
    if (!pane) return
    const index = evt.item.i - 1
    if (index >= 0 && index < pane.items.length) pane.items[index] = evt.item
    schedule(pane)
    return
  }
  if (evt.event === 'progress') {
    const pane = paneByBatch(evt.batch)
    if (!pane) return
    pane.state = evt.state
    if (evt.state === 'running') {
      pane.running = true
      if (!pane.startedAt) pane.startedAt = Date.now()
    } else {
      pane.running = false
      pane.endedAt = Date.now()
      schedule(pane)
      refreshResumable()
    }
    schedule(pane)
  }
})

// 防止整窗口拖放触发导航
window.addEventListener('dragover', (evt) => evt.preventDefault())
window.addEventListener('drop', (evt) => evt.preventDefault())

// ---- 主题 -----------------------------------------------------------------
const THEMES = ['auto', 'light', 'dark']
const THEME_LABEL = { auto: '自动', light: '亮色', dark: '深色' }
const lightQuery = window.matchMedia('(prefers-color-scheme: light)')

function applyTheme() {
  const mode = localStorage.getItem('theme') || 'auto'
  const resolved = mode === 'auto' ? (lightQuery.matches ? 'light' : 'dark') : mode
  document.documentElement.dataset.theme = resolved
  const button = document.getElementById('theme')
  button.textContent = THEME_LABEL[mode]
}

document.getElementById('theme').addEventListener('click', () => {
  const mode = localStorage.getItem('theme') || 'auto'
  localStorage.setItem('theme', THEMES[(THEMES.indexOf(mode) + 1) % THEMES.length])
  applyTheme()
})
lightQuery.addEventListener('change', () => {
  if ((localStorage.getItem('theme') || 'auto') === 'auto') applyTheme()
})
applyTheme()

// ---- 初始化 ---------------------------------------------------------------
FEATURES.forEach((feature) => buildPane(feature))
FEATURES.forEach((feature) => render(panes[feature]))

const tabButtons = [...document.querySelectorAll('.tab[data-tab]')]
tabButtons.forEach((tab) => {
  tab.addEventListener('click', () => {
    tabButtons.forEach((t) => t.classList.toggle('active', t === tab))
    FEATURES.forEach((feature) => {
      document.getElementById(`pane-${feature}`).classList.toggle('hidden', feature !== tab.dataset.tab)
    })
  })
})
