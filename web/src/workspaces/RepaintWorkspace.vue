<script setup lang="ts">
// 图片重绘：在作品上涂抹遮罩，只重绘涂抹区域（局部裁剪 → 遮罩采样 → 回贴原图）
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { api, type ImageRow } from '../api'
import { S, say, openBatchTasks, refresh } from '../stores/useApp'

const rows = ref<ImageRow[]>([])
const loading = ref(false)
const listError = ref('')
const sourceBatch = ref(0)

const source = ref<ImageRow | null>(null)
const natW = ref(0)
const natH = ref(0)
const imgReady = ref(false)
const imgFailed = ref(false)

const stageEl = ref<HTMLElement>()
const canvasEl = ref<HTMLCanvasElement>()
const imgEl = ref<HTMLImageElement>()
const vp = reactive({ w: 0, h: 0 })
// 与工作台 CanvasStage 相同的缩放模型：fit=适应窗口；free 时 zoom=1 表示原图 1:1 像素
const viewMode = ref<'fit' | 'free'>('fit')
const viewZoom = ref(1)
const panX = ref(0)
const panY = ref(0)
const spaceHeld = ref(false)
const panning = ref(false)

const tool = ref<'brush' | 'eraser'>('brush')
const brushPx = ref(64)
const brushAlpha = ref(35)   // 遮罩显示透明度（%），作用于整层，橡皮不受影响
const coverage = ref(0)
const ink = ref(false)
const hover = ref<{ x: number; y: number } | null>(null)
const drawing = ref(false)

const busy = ref(false)
const notice = ref<{ kind: 'ok' | 'err'; text: string; task?: number; batch?: number } | null>(null)
const showAdv = ref(false)

const form = reactive({
  prompt: '',
  negative: '',
  denoise: 0.6,
  steps: '' as string,
  seedMode: 'random' as 'random' | 'fixed',
  seed: '',
  feather: 12,
  mode: 'auto' as 'auto' | 'full',
  edge: 1024,
  batch: 0,
})

const dims = computed(() => {
  const s = source.value
  if (!s) return { w: 0, h: 0 }
  return { w: natW.value || s.w || 0, h: natH.value || s.h || 0 }
})
const fitScale = computed(() => {
  const { w, h } = dims.value
  if (!w || !h || !vp.w || !vp.h) return 1
  return Math.max(0.02, Math.min((vp.w - 28) / w, (vp.h - 28) / h))
})
const viewScale = computed(() => (viewMode.value === 'fit' ? fitScale.value : viewZoom.value))
const zoomPct = computed(() => Math.round(viewZoom.value * 100))
const zoomLabel = computed(() => (viewMode.value === 'fit' ? '适应' : `${zoomPct.value}%`))
const boardStyle = computed(() => {
  const { w, h } = dims.value
  const s = viewScale.value
  return {
    width: `${Math.max(1, w * s)}px`, height: `${Math.max(1, h * s)}px`,
    transform: viewMode.value === 'free' ? `translate(${panX.value}px, ${panY.value}px)` : 'none',
  }
})
const snap = computed<any>(() => {
  try { return JSON.parse(source.value?.snapshot || '{}') || {} } catch { return {} }
})
// 两个入口都展示已经展开的实际文本。原始模板只供查看和复制，不送入局部编码节点。
const resolvedPrompt = computed(() => String(snap.value.finalPrompt || source.value?.prompt || snap.value.rawPrompt || ''))
const resolvedNegative = computed(() => String(snap.value.disableNeg ? '' :
  (snap.value.finalNegative ?? snap.value.negative ?? source.value?.neg ?? '')))
const originalTemplate = computed(() => String(snap.value.rawPrompt || ''))
async function copyTemplate() {
  try {
    await navigator.clipboard.writeText(originalTemplate.value)
    say('已复制原始模板')
  } catch { say('请选中原始模板文本后复制') }
}
const srcSteps = computed<number | null>(() => {
  const v = Number(snap.value?.steps)
  return Number.isFinite(v) && v > 0 ? v : null
})
const srcCfg = computed<string>(() => {
  const v = snap.value?.cfg
  return v === undefined || v === null || v === '' ? '—' : String(v)
})
const batchOptions = computed(() => S.batches.filter(b => !b.archived))
const targetBatches = computed(() => S.batches.filter(b => !b.archived || b.id === form.batch))

const cursorStyle = computed(() => {
  if (!hover.value || !dims.value.w) return {}
  const { w, h } = dims.value
  const d = brushPx.value
  return { left: `${(hover.value.x / w) * 100}%`, top: `${(hover.value.y / h) * 100}%`, width: `${(d / w) * 100}%`, height: `${(d / h) * 100}%` }
})
const coverageText = computed(() => (coverage.value > 0 && coverage.value < 0.1 ? '<0.1%' : `${coverage.value.toFixed(1)}%`))

/* ---------------- 源图列表 ---------------- */
async function loadSources() {
  const batch = sourceBatch.value
  if (!batch) { rows.value = []; return }
  loading.value = true
  listError.value = ''
  try {
    const res = await api.images(batch, { limit: 50 })
    if (batch !== sourceBatch.value) return
    rows.value = res.items
  } catch (e: any) {
    listError.value = e?.message || '读取作品失败'
    rows.value = []
  } finally {
    if (batch === sourceBatch.value) loading.value = false
  }
}

function thumbOf(id: number) { return `/api/thumb?id=${id}&w=240` }

function pickSource(row: ImageRow) {
  if (source.value?.id === row.id) return
  source.value = row
  natW.value = 0
  natH.value = 0
  imgReady.value = false
  imgFailed.value = false
  resetView()
  notice.value = null
  resetMask()
  form.prompt = resolvedPrompt.value
  form.negative = resolvedNegative.value
  form.steps = ''
  form.seedMode = 'random'
  form.seed = ''
  form.denoise = 0.6
  form.feather = 12
  form.mode = 'auto'
  const ownBatch = row.batch_id && S.batches.some(b => b.id === row.batch_id && !b.archived)
  form.batch = ownBatch ? Number(row.batch_id) : (S.batch || row.batch_id || 0)
}

/** 从作品画廊右键「送去图片重绘」进入：载入该作品并直接选中。 */
async function applyTarget() {
  const target = S.repaintTarget
  if (!target) return
  S.repaintTarget = null
  try {
    const d = await api.imageDetail(target.id)
    const img = d.image || {}
    const row: ImageRow = {
      id: target.id, task_id: img.task_id || 0, batch_id: img.batch_id || 0, name: d.task?.name || '',
      path: img.path || '', thumb: img.thumb || '', w: img.w || 0, h: img.h || 0, seed: img.seed || 0,
      loras: '', rating: img.rating || 0, fav: img.fav || 0, meta_ok: img.meta_ok || 0, created_at: img.created_at || 0,
      prompt: d.prompts?.final || d.prompts?.raw || '', neg: d.prompts?.finalNegative ?? d.prompts?.negative ?? '',
      snapshot: JSON.stringify({ ...d.params, rawPrompt: d.prompts?.raw, disableNeg: d.disableNeg }),
    }
    const batchId = Number(row.batch_id || 0)
    if (batchId && batchId !== sourceBatch.value && batchOptions.value.some(b => b.id === batchId)) {
      sourceBatch.value = batchId
      await loadSources()
    }
    if (!rows.value.some(r => r.id === row.id)) rows.value = [row, ...rows.value]
    pickSource(row)
    say(`已载入作品 #${row.id}，涂抹要重绘的区域`)
  } catch (e: any) {
    notice.value = { kind: 'err', text: `载入作品失败：${e?.message || '请重试'}` }
  }
}

/* ---------------- 画布 ---------------- */
let ctx: CanvasRenderingContext2D | null = null
const undoStack = ref<string[]>([])
const redoStack = ref<string[]>([])
let lastPoint: { x: number; y: number } | null = null
let activePointer = -1

function onImageLoad() {
  const el = canvasEl.value
  const img = imgEl.value
  natW.value = img?.naturalWidth || source.value?.w || 0
  natH.value = img?.naturalHeight || source.value?.h || 0
  if (el) {
    el.width = natW.value
    el.height = natH.value
    ctx = el.getContext('2d')
    if (ctx) ctx.clearRect(0, 0, el.width, el.height)
  }
  imgReady.value = true
  resetMask()
}
function onImageFail() { imgReady.value = false; imgFailed.value = true }

function resetMask() {
  undoStack.value = []
  redoStack.value = []
  lastPoint = null
  drawing.value = false
  ink.value = false
  coverage.value = 0
  hover.value = null
  if (ctx && canvasEl.value) ctx.clearRect(0, 0, canvasEl.value.width, canvasEl.value.height)
}

function pushUndo() {
  const cv = canvasEl.value
  if (!cv) return
  try {
    undoStack.value.push(cv.toDataURL('image/png'))
    if (undoStack.value.length > 14) undoStack.value.shift()
    redoStack.value = []
  } catch { /* 内存不足时放弃撤销，不影响绘制 */ }
}

function pointOf(e: PointerEvent) {
  const cv = canvasEl.value!
  const r = cv.getBoundingClientRect()
  return { x: (e.clientX - r.left) / r.width * cv.width, y: (e.clientY - r.top) / r.height * cv.height }
}

function styleBrush(c: CanvasRenderingContext2D) {
  c.lineCap = 'round'
  c.lineJoin = 'round'
  c.lineWidth = brushPx.value
  if (tool.value === 'eraser') {
    c.globalCompositeOperation = 'destination-out'
    c.strokeStyle = '#000'
    c.fillStyle = '#000'
  } else {
    c.globalCompositeOperation = 'source-over'
    // 画布内始终用不透明色绘制遮罩几何，显示透明度交给 canvas 的 CSS opacity，
    // 这样调透明度会整体变淡，反复描画也不会越叠越实把底图压死。
    c.strokeStyle = 'rgb(255,72,92)'
    c.fillStyle = 'rgb(255,72,92)'
  }
}

/* ---------------- 缩放 / 平移（与工作台画布一致） ---------------- */
function resetView() {
  viewMode.value = 'fit'
  viewZoom.value = 1
  panX.value = 0
  panY.value = 0
}
function zoomActual() {
  viewMode.value = 'free'
  viewZoom.value = 1
  panX.value = 0
  panY.value = 0
}
function zoomAt(factor: number, event?: MouseEvent) {
  const vpEl = stageEl.value
  if (!vpEl || !source.value) return
  const before = viewScale.value
  if (!(before > 0)) return
  const after = Math.min(6, Math.max(0.02, before * factor))
  if (after === before) return
  const bounds = vpEl.getBoundingClientRect()
  const dx = event ? event.clientX - bounds.left - bounds.width / 2 : 0
  const dy = event ? event.clientY - bounds.top - bounds.height / 2 : 0
  panX.value = dx - (dx - panX.value) * after / before
  panY.value = dy - (dy - panY.value) * after / before
  viewMode.value = 'free'
  viewZoom.value = after
}
function onWheel(e: WheelEvent) {
  if (!source.value) return
  e.preventDefault()
  if (e.deltaY) zoomAt(e.deltaY < 0 ? 1.12 : 1 / 1.12, e)
}
/** 画布用手涂抹，平移单独占用：右键拖动、按住空格 + 左键拖动，或鼠标中键拖动（仅自由缩放时） */
function stageDown(e: PointerEvent) {
  if (!source.value || viewMode.value !== 'free') return
  if (!(e.button === 2 || e.button === 1 || (e.button === 0 && spaceHeld.value))) return
  e.preventDefault()
  panning.value = true
  const sx = e.clientX - panX.value
  const sy = e.clientY - panY.value
  const move = (ev: PointerEvent) => { panX.value = ev.clientX - sx; panY.value = ev.clientY - sy }
  const up = () => {
    panning.value = false
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', up)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  window.addEventListener('pointercancel', up)
}

function down(e: PointerEvent) {
  if (!ctx || !imgReady.value || e.button !== 0 || spaceHeld.value) return
  e.preventDefault()
  canvasEl.value?.setPointerCapture(e.pointerId)
  activePointer = e.pointerId
  pushUndo()
  drawing.value = true
  lastPoint = pointOf(e)
  hover.value = lastPoint
  styleBrush(ctx)
  ctx.beginPath()
  ctx.arc(lastPoint.x, lastPoint.y, brushPx.value / 2, 0, Math.PI * 2)
  ctx.fill()
}

function move(e: PointerEvent) {
  if (!canvasEl.value || !imgReady.value) return
  const p = pointOf(e)
  hover.value = p
  if (!drawing.value || !ctx || e.pointerId !== activePointer || !lastPoint) return
  e.preventDefault()
  styleBrush(ctx)
  ctx.beginPath()
  ctx.moveTo(lastPoint.x, lastPoint.y)
  ctx.lineTo(p.x, p.y)
  ctx.stroke()
  lastPoint = p
}

function up(e: PointerEvent) {
  if (e.pointerId !== activePointer) return
  activePointer = -1
  if (!drawing.value) return
  drawing.value = false
  lastPoint = null
  recalcCoverage()
}

function leave() { if (!drawing.value) hover.value = null }

function recalcCoverage() {
  const cv = canvasEl.value
  if (!cv) { coverage.value = 0; ink.value = false; return }
  const c = cv.getContext('2d', { willReadFrequently: true })
  if (!c) return
  const data = c.getImageData(0, 0, cv.width, cv.height).data
  const step = cv.width * cv.height > 2400000 ? 11 : 1
  let hit = 0, total = 0
  for (let p = 0; p < cv.width * cv.height; p += step) {
    total += 1
    if (data[p * 4 + 3] > 8) hit += 1
  }
  ink.value = hit > 0
  coverage.value = total ? (hit * step) / (cv.width * cv.height) * 100 : 0
}

function restoreSnapshot(url: string) {
  const cv = canvasEl.value
  if (!cv || !ctx) return
  const img = new Image()
  img.onload = () => {
    ctx!.globalCompositeOperation = 'source-over'
    ctx!.clearRect(0, 0, cv.width, cv.height)
    ctx!.drawImage(img, 0, 0)
    recalcCoverage()
  }
  img.src = url
}

function doUndo() {
  const cv = canvasEl.value
  if (!cv || !undoStack.value.length) return
  try { redoStack.value.push(cv.toDataURL('image/png')) } catch { /* ignore */ }
  const prev = undoStack.value.pop()!
  restoreSnapshot(prev)
}
function doRedo() {
  const cv = canvasEl.value
  if (!cv || !redoStack.value.length) return
  try { undoStack.value.push(cv.toDataURL('image/png')) } catch { /* ignore */ }
  const next = redoStack.value.pop()!
  restoreSnapshot(next)
}
function clearMask() {
  const cv = canvasEl.value
  if (!cv || !ctx) return
  if (ink.value) pushUndo()
  ctx.globalCompositeOperation = 'source-over'
  ctx.clearRect(0, 0, cv.width, cv.height)
  ink.value = false
  coverage.value = 0
  redoStack.value = []
}

function exportMask(): string | null {
  const cv = canvasEl.value
  if (!cv) return null
  const W = cv.width, H = cv.height
  const c = cv.getContext('2d', { willReadFrequently: true })
  if (!c) return null
  const src = c.getImageData(0, 0, W, H).data
  const out = document.createElement('canvas')
  out.width = W
  out.height = H
  const octx = out.getContext('2d')!
  const img = octx.createImageData(W, H)
  const d = img.data
  for (let i = 0, j = 0; i < src.length; i += 4, j += 4) {
    const on = src[i + 3] > 8
    d[j] = d[j + 1] = d[j + 2] = on ? 255 : 0
    d[j + 3] = 255
  }
  octx.putImageData(img, 0, 0)
  return out.toDataURL('image/png')
}

function onSpaceKey(e: KeyboardEvent) {
  if (S.ws !== 'repaint' || e.code !== 'Space') return
  const t = e.target as HTMLElement | null
  if (t && (['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable)) return
  if (document.querySelector('dialog[open], .vw, .card-mask')) return
  if (e.type === 'keydown') { e.preventDefault(); spaceHeld.value = true }
  else spaceHeld.value = false
}
function clearSpace() { spaceHeld.value = false }

/* ---------------- 提交 ---------------- */
async function submit() {
  if (!source.value || !imgReady.value || busy.value) return
  if (!ink.value) { notice.value = { kind: 'err', text: '请先在图上涂抹要重绘的区域' }; return }
  let steps: number | null = null
  if (String(form.steps).trim() !== '') {
    const v = Number(form.steps)
    if (!Number.isInteger(v) || v < 1 || v > 80) { notice.value = { kind: 'err', text: '步数需为 1–80 的整数，留空沿用原图' }; return }
    steps = v
  }
  let seed: number | null = null
  if (form.seedMode === 'fixed') {
    const v = Number(String(form.seed).trim())
    if (String(form.seed).trim() === '' || !Number.isInteger(v) || v < 0) { notice.value = { kind: 'err', text: '固定种子需为非负整数' }; return }
    seed = v
  }
  const mask = exportMask()
  if (!mask) { notice.value = { kind: 'err', text: '遮罩导出失败' }; return }
  busy.value = true
  notice.value = null
  try {
    const r = await api.inpaint(source.value.id, {
      mask,
      prompt: form.prompt.trim(),
      negative: form.negative,
      denoise: Number(form.denoise),
      steps,
      seed,
      feather: Number(form.feather),
      mode: form.mode,
      edge: Number(form.edge),
      batch: Number(form.batch) || undefined,
    })
    const tid = r.tasks[0] || r.existing[0]
    const existed = !r.tasks.length
    let runMsg = ''
    if (!existed) {
      try {
        const run = await api.run(r.batch, [tid], 'append')
        if (!run.ok) runMsg = `（未能自动开始：${run.error || '队列未就绪'}）`
      } catch (e: any) { runMsg = `（未能自动开始：${e?.message || '队列未就绪'}）` }
    }
    const text = existed ? `相同参数的任务 #${tid} 已存在，未重复创建` : `已加入队列并开始 · 任务 #${tid}${runMsg}`
    notice.value = { kind: 'ok', text, task: tid, batch: r.batch }
    say(existed ? `任务 #${tid} 已存在` : `局部重绘已提交 · 任务 #${tid}`)
    if (!existed) clearMask()
    void refresh().catch(() => {})
  } catch (e: any) {
    notice.value = { kind: 'err', text: e?.message || '提交失败' }
  } finally {
    busy.value = false
  }
}

function gotoQueue() {
  if (notice.value?.batch) openBatchTasks(notice.value.batch, 'all')
  else S.ws = 'queue'
}
function gotoGallery() {
  if (notice.value?.batch) S.galleryBatch = notice.value.batch
  S.ws = 'gallery'
}

/* ---------------- 生命周期 ---------------- */
let ro: ResizeObserver | undefined
let persistTimer: number | undefined
let restoring = true

function measure() {
  const el = stageEl.value
  if (!el) return
  vp.w = el.clientWidth
  vp.h = el.clientHeight
}

function saveSettings() {
  if (restoring) return
  window.clearTimeout(persistTimer)
  persistTimer = window.setTimeout(() => {
    try {
      localStorage.setItem('ks_repaint', JSON.stringify({
        tool: tool.value, brush: brushPx.value, alpha: brushAlpha.value, denoise: form.denoise, feather: form.feather,
        edge: form.edge, mode: form.mode, sourceBatch: sourceBatch.value,
      }))
    } catch { /* ignore */ }
  }, 300)
}

function onKey(e: KeyboardEvent) {
  if (S.ws !== 'repaint' || e.defaultPrevented || e.isComposing) return
  const t = e.target as HTMLElement | null
  const k = e.key.toLowerCase()
  const meta = e.ctrlKey || e.metaKey
  const input = t && t.tagName === 'INPUT' ? t as HTMLInputElement : null
  // 滑块 / 复选或按钮型输入不占用文本撤销，Ctrl+Z 仍撤销遮罩；文本域内保留系统撤销
  const sliderOrToggle = !!input && ['range', 'checkbox', 'radio', 'button'].includes(input.type)
  const editingText = !!t && (t.isContentEditable || t.tagName === 'TEXTAREA'
    || (!!input && !sliderOrToggle))
  if (meta && (k === 'z' || k === 'y') && !editingText) {
    if (document.querySelector('dialog[open], .vw, .card-mask, .task-mask, .batch-mask')) return
    e.preventDefault()
    if (k === 'y' || e.shiftKey) doRedo()
    else doUndo()
    return
  }
  if (t && (['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable)) return
  if (document.querySelector('dialog[open], .vw, .card-mask, .task-mask, .batch-mask')) return
  if (meta || e.altKey) return
  if (k === 'b') tool.value = 'brush'
  else if (k === 'e') tool.value = 'eraser'
  else if (e.key === '[') brushPx.value = Math.max(8, Math.round(brushPx.value / 1.25))
  else if (e.key === ']') brushPx.value = Math.min(400, Math.round(brushPx.value * 1.25))
}

onMounted(() => {
  try {
    const saved = JSON.parse(localStorage.getItem('ks_repaint') || '{}') || {}
    if (saved.tool === 'brush' || saved.tool === 'eraser') tool.value = saved.tool
    if (Number.isFinite(saved.brush)) brushPx.value = Math.max(8, Math.min(400, Math.round(saved.brush)))
    if (Number.isFinite(saved.alpha)) brushAlpha.value = Math.max(10, Math.min(100, Math.round(saved.alpha)))
    if (Number.isFinite(saved.denoise)) form.denoise = Math.max(0.2, Math.min(0.95, saved.denoise))
    if (Number.isFinite(saved.feather)) form.feather = Math.max(0, Math.min(48, Math.round(saved.feather)))
    if ([768, 1024, 1280, 1536].includes(saved.edge)) form.edge = saved.edge
    if (saved.mode === 'auto' || saved.mode === 'full') form.mode = saved.mode
    if (Number.isFinite(saved.sourceBatch)) sourceBatch.value = saved.sourceBatch
  } catch { /* ignore */ }
  restoring = false
  if (!sourceBatch.value) sourceBatch.value = S.batch || batchOptions.value[0]?.id || 0
  if (!batchOptions.value.some(b => b.id === sourceBatch.value) && batchOptions.value.length) {
    sourceBatch.value = batchOptions.value[0].id
  }
  if (S.repaintTarget) void applyTarget()
  else void loadSources()
  window.addEventListener('keydown', onKey)
  window.addEventListener('keydown', onSpaceKey)
  window.addEventListener('keyup', onSpaceKey)
  window.addEventListener('blur', clearSpace)
  nextTick(() => {
    measure()
    if (stageEl.value && 'ResizeObserver' in window) {
      ro = new ResizeObserver(() => measure())
      ro.observe(stageEl.value)
    }
  })
  watch(() => [tool.value, brushPx.value, brushAlpha.value, form.denoise, form.feather, form.edge, form.mode, sourceBatch.value], saveSettings)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('keydown', onSpaceKey)
  window.removeEventListener('keyup', onSpaceKey)
  window.removeEventListener('blur', clearSpace)
  ro?.disconnect()
  window.clearTimeout(persistTimer)
})

watch(sourceBatch, (value, old) => {
  if (value === old) return
  if (source.value && source.value.batch_id !== value) source.value = null
  void loadSources()
})

watch(() => S.repaintTarget, target => { if (target) void applyTarget() })

// 批次被上层切换时，源图批次默认跟随（仅当用户没手动选过或原本跟随）
watch(() => S.batch, v => {
  if (!sourceBatch.value || sourceBatch.value === 0) sourceBatch.value = v
})
</script>

<template>
  <section class="rp">
    <header class="rpbar">
      <h1 class="ttl">图片重绘</h1>
      <span class="hint">在作品上涂抹要替换的区域，只重绘涂抹处；未涂抹的像素保持原图。</span>
      <div class="grow"></div>
      <label class="mono dim">源图批次</label>
      <select v-model.number="sourceBatch" class="batchsel" aria-label="源图批次">
        <option v-for="b in batchOptions" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <button class="ghost tiny" :disabled="loading || !sourceBatch" @click="loadSources">刷新</button>
    </header>

    <div class="rpbody">
      <!-- 源图 -->
      <aside class="sources" aria-label="选择源图">
        <div class="sh"><b>作品</b><span class="mono dim" title="按最新生成排序，只列出最近 50 张">最近 {{ rows.length }} 张</span></div>
        <div v-if="listError" class="listmsg" role="alert">{{ listError }} <button class="ghost tiny" @click="loadSources">重试</button></div>
        <div v-else-if="loading && !rows.length" class="listmsg">读取中…</div>
        <div v-else-if="!rows.length" class="listmsg">当前批次还没有作品</div>
        <div class="thumbs scroll">
          <button v-for="im in rows" :key="im.id" class="thumb" :class="{ on: source?.id === im.id }" :title="`作品 #${im.id} · ${im.name || ''}`"
                  :style="{ aspectRatio: `${im.w || 16} / ${im.h || 9}` }"
                  :aria-label="`选择作品 ${im.id}`" :aria-pressed="source?.id === im.id" @click="pickSource(im)">
            <img :src="thumbOf(im.id)" loading="lazy" alt="" />
            <span class="mono">{{ im.id }}</span>
          </button>
        </div>
      </aside>

      <!-- 画布 -->
      <main class="center">
        <div class="tools" role="toolbar" aria-label="涂抹工具" title="滚轮以指针为中心缩放；自由缩放后右键拖动、按住空格拖动或鼠标中键拖动可平移画布；Ctrl+Z 撤销、Ctrl+Shift+Z 重做">
          <button class="ghost tiny" :aria-pressed="tool === 'brush'" :class="{ on: tool === 'brush' }" title="画笔 (B)" @click="tool = 'brush'"><Icon n="brush" :s="14" />画笔</button>
          <button class="ghost tiny" :aria-pressed="tool === 'eraser'" :class="{ on: tool === 'eraser' }" title="橡皮 (E)" @click="tool = 'eraser'">橡皮</button>
          <label class="bs"><span class="dim">笔刷</span>
            <input v-model.number="brushPx" type="range" min="8" max="300" step="2" aria-label="笔刷大小" />
            <span class="mono num">{{ brushPx }}px</span>
          </label>
          <label class="bs" title="遮罩显示透明度，调整后所有已涂区域一起变淡；橡皮不受影响">
            <span class="dim">遮罩</span>
            <input v-model.number="brushAlpha" type="range" min="10" max="100" step="5" aria-label="遮罩透明度" />
            <span class="mono num">{{ brushAlpha }}%</span>
          </label>
          <span class="sep"></span>
          <button class="ghost tiny" :disabled="!undoStack.length" title="撤销 (Ctrl+Z)" @click="doUndo">撤销</button>
          <button class="ghost tiny" :disabled="!redoStack.length" title="重做 (Ctrl+Shift+Z)" @click="doRedo">重做</button>
          <button class="ghost tiny" :disabled="!ink" title="清空遮罩" @click="clearMask">清空</button>
          <span class="sep"></span>
          <button class="ghost tiny" :aria-pressed="viewMode === 'fit'" :disabled="!source" title="适应窗口" @click="resetView">适应</button>
          <button class="ghost tiny" :aria-pressed="viewMode === 'free' && viewZoom === 1" :disabled="!source" title="原图 100% 像素" @click="zoomActual">100%</button>
          <button class="ghost tiny" :disabled="!source" title="缩小（也可滚轮）" @click="zoomAt(1 / 1.2)">−</button>
          <span class="mono dim zoomlbl">{{ zoomLabel }}</span>
          <button class="ghost tiny" :disabled="!source" title="放大（也可滚轮）" @click="zoomAt(1.2)">＋</button>
          <div class="grow"></div>
          <span class="mono dim" title="涂抹面积占整张图的比例">遮罩 {{ coverageText }}</span>
        </div>

        <div ref="stageEl" class="stage" :class="{ panready: spaceHeld && viewMode === 'free', panning }"
             @wheel="onWheel" @pointerdown="stageDown" @contextmenu.prevent>
          <div v-if="!source" class="empty">
            <Icon n="brush" :s="28" />
            <b>从左侧选一张作品开始重绘</b>
            <span class="hint">步骤：选图 → 涂抹要替换的区域 → 修改提示词 → 开始重绘</span>
          </div>
          <div v-else class="board" :style="boardStyle" @pointerleave="leave">
            <img ref="imgEl" class="src" :src="`/api/full?id=${source.id}`" alt="源图" draggable="false" @load="onImageLoad" @error="onImageFail" />
            <canvas v-show="imgReady" ref="canvasEl" :class="[tool, { grab: spaceHeld && viewMode === 'free' }]"
                    :style="{ opacity: Math.max(0.1, Math.min(1, brushAlpha / 100)) }" aria-label="涂抹遮罩画布"
                    @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="up" @pointerleave="leave" @contextmenu.prevent></canvas>
            <div v-if="imgReady && hover && !spaceHeld" class="cursor" :style="cursorStyle"></div>
            <div v-if="imgFailed" class="overlay">源图文件缺失或无法读取</div>
            <div v-else-if="!imgReady" class="overlay">正在载入源图…</div>
          </div>
        </div>
      </main>

      <!-- 参数 -->
      <aside class="params" aria-label="重绘参数">
        <div class="pbody scroll">
        <div v-if="source" class="srcinfo">
          <b>作品 #{{ source.id }}</b>
          <span class="mono">{{ dims.w }} × {{ dims.h }}</span>
          <small class="hint">原图：步数 {{ srcSteps ?? '—' }} · CFG {{ srcCfg }}<template v-if="snap.sampler"> · {{ snap.sampler }} / {{ snap.scheduler }}</template></small>
        </div>
        <div v-else class="srcinfo empty-info">尚未选择源图</div>

        <label class="field">涂抹区域要变成什么（提示词）
          <textarea v-model="form.prompt" rows="5" placeholder="描述涂抹区域的目标内容，例如：a red knitted scarf with fringe" :disabled="!source"></textarea>
          <small class="hint">沿用原图实际提示词，含已抽到的词和 LoRA 触发词。改写后按当前文本重绘，留空沿用原图。</small>
        </label>
        <button v-if="source && form.prompt !== resolvedPrompt" class="ghost tiny" @click="form.prompt = resolvedPrompt">恢复原图提示词</button>
        <details v-if="originalTemplate && originalTemplate !== resolvedPrompt" class="template-source">
          <summary>查看原始模板</summary>
          <p>{{ originalTemplate }}</p>
          <button class="ghost tiny" @click="copyTemplate">复制模板</button>
        </details>

        <label class="field">重绘强度 <span class="mono val">{{ Number(form.denoise).toFixed(2) }}</span>
          <input v-model.number="form.denoise" type="range" min="0.2" max="0.95" step="0.05" aria-label="重绘强度" />
          <small class="hint">越大改动越多；局部换物建议 0.55–0.75，微调 0.35–0.5。</small>
        </label>

        <button class="advtoggle" :aria-expanded="showAdv" @click="showAdv = !showAdv">{{ showAdv ? '收起高级选项' : '高级选项（步数、种子、羽化、批次）' }}</button>

        <template v-if="showAdv">
          <div class="grid2">
            <label class="field">步数
              <input v-model="form.steps" type="number" min="1" max="80" step="1" :placeholder="srcSteps ? `沿用原图 ${srcSteps}` : '沿用原图'" />
            </label>
            <label class="field">采样长边
              <select v-model.number="form.edge">
                <option :value="768">768</option><option :value="1024">1024</option>
                <option :value="1280">1280</option><option :value="1536">1536</option>
              </select>
            </label>
          </div>
          <div class="grid2">
            <label class="field">裁剪模式
              <select v-model="form.mode">
                <option value="auto">自动局部（推荐）</option>
                <option value="full">整张图参与</option>
              </select>
            </label>
            <div class="field">种子
              <div class="row">
                <button class="ghost tiny" :class="{ on: form.seedMode === 'random' }" :aria-pressed="form.seedMode === 'random'" @click="form.seedMode = 'random'">随机</button>
                <button class="ghost tiny" :class="{ on: form.seedMode === 'fixed' }" :aria-pressed="form.seedMode === 'fixed'" @click="form.seedMode = 'fixed'">固定</button>
                <input v-model="form.seed" class="seedin" type="number" min="0" step="1" placeholder="种子" :disabled="form.seedMode !== 'fixed'" />
              </div>
            </div>
          </div>
          <label class="field">羽化 <span class="mono val">{{ form.feather }}px</span>
            <input v-model.number="form.feather" type="range" min="0" max="48" step="2" aria-label="羽化像素" />
            <small class="hint">只在涂抹区域内侧做渐变过渡，区域外仍是原图像素。</small>
          </label>
          <label class="field">反向提示词
            <textarea v-model="form.negative" rows="2" :disabled="!source || snap.disableNeg"
                      :placeholder="snap.disableNeg ? '源图已禁用反向条件' : '留空不添加反向文本'"></textarea>
            <small v-if="source && !snap.disableNeg && Number(snap.cfg) <= 1.01" class="hint">当前重绘 CFG 为 {{ srcCfg }}，反向提示词不参与本次采样。</small>
          </label>
        </template>

        <label class="field">目标批次（重绘结果存放处）
          <select v-model.number="form.batch" :disabled="!source">
            <option v-for="b in targetBatches" :key="b.id" :value="b.id">{{ b.name }}</option>
          </select>
        </label>
        </div>

        <div class="pfoot">
          <div v-if="notice" class="notice" :class="notice.kind" role="status">
            <span>{{ notice.text }}</span>
            <div class="row">
              <button v-if="notice.kind === 'ok'" class="ghost tiny" @click="gotoQueue">去任务中心</button>
              <button v-if="notice.kind === 'ok'" class="ghost tiny" @click="gotoGallery">去作品画廊</button>
            </div>
          </div>
          <button class="primary submit" :disabled="!source || !imgReady || busy || !ink" @click="submit">
            {{ busy ? '提交中…' : ink ? '开始重绘' : '先在图上涂抹遮罩' }}
          </button>
          <p class="hint foot-hint">提交后自动开始该任务；结果为一张新作品，原图保留。每一步都可复现（快照含遮罩与参数）。</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.rp{grid-column:2;grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas);font-size:var(--fs-body)}
.rpbar{display:flex;align-items:center;gap:var(--sp3);padding:var(--sp2) var(--sp3);background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:none;min-width:0}
.rpbar .ttl{margin:0;font-size:var(--fs-section);font-weight:600;color:var(--text-primary);white-space:nowrap}
.rpbar .hint{font-size:var(--fs-card);color:var(--text-secondary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rpbar .grow{flex:1}
.batchsel{width:170px;flex:none}
.rpbar button{flex:none;white-space:nowrap}
.rpbody{flex:1;min-height:0;display:grid;grid-template-columns:clamp(150px,11vw,200px) minmax(0,1fr) clamp(286px,21vw,330px)}

.sources{display:flex;flex-direction:column;min-height:0;min-width:0;background:var(--bg-surface);border-right:1px solid var(--border-subtle)}
.sh{display:flex;align-items:center;justify-content:space-between;padding:var(--sp2) var(--sp3);font-size:var(--fs-card);
  color:var(--text-secondary);border-bottom:1px solid var(--border-subtle);flex:none}
.listmsg{padding:var(--sp4) var(--sp3);color:var(--text-secondary);font-size:var(--fs-card);display:flex;flex-wrap:wrap;gap:var(--sp2);align-items:center}
.thumbs{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:var(--sp2);
  align-items:stretch;padding:var(--sp2)}
.thumb{position:relative;display:block;flex:none;width:100%;height:auto;aspect-ratio:16/9;padding:0;border:1px solid var(--border-subtle);
  background:var(--bg-app);border-radius:var(--r-sm);overflow:hidden;cursor:pointer;min-width:0;line-height:0}
.thumb img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
.thumb span{position:absolute;left:4px;bottom:4px;font-size:var(--fs-hint);padding:0 4px;border-radius:2px;background:#000000b0;color:#fff}
.thumb:hover{border-color:var(--border-selected)}
.thumb.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}

.center{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.tools{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap;padding:var(--sp1) var(--sp3);flex:none;
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle);font-size:var(--fs-card)}
.tools button{white-space:nowrap}
.tools .on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.tools .sep{width:1px;height:16px;background:var(--border-default);margin:0 var(--sp1)}
.tools .grow{flex:1}
.bs{display:flex;align-items:center;gap:6px;font-size:var(--fs-card);color:var(--text-secondary);white-space:nowrap}
.bs input{width:110px}
.tools .num{width:44px;text-align:right;color:var(--text-secondary)}
.stage{position:relative;flex:1;min-height:0;overflow:hidden;padding:14px;display:flex;align-items:center;justify-content:center;user-select:none}
.stage.panready{cursor:grab}
.stage.panning{cursor:grabbing}
.stage.panready canvas{cursor:grab !important}
.stage.panning canvas{cursor:grabbing !important}
.tools .zoomlbl{min-width:4.2ch;text-align:right;color:var(--text-secondary);font-size:var(--fs-hint)}
.empty{display:flex;flex-direction:column;align-items:center;gap:var(--sp2);color:var(--text-group);text-align:center;padding:var(--sp6)}
.empty b{color:var(--text-secondary);font-size:var(--fs-section);font-weight:600}
.board{position:relative;flex:none;background:#000;box-shadow:0 0 0 1px var(--border-subtle);user-select:none;touch-action:none;transform-origin:center center}
.board img.src{display:block;width:100%;height:100%;-webkit-user-drag:none;pointer-events:none}
.board canvas{position:absolute;inset:0;width:100%;height:100%;cursor:crosshair;touch-action:none}
.board .cursor{position:absolute;border-radius:50%;border:1px solid #fff;box-shadow:0 0 0 1px #000a,inset 0 0 0 1px #0006;
  transform:translate(-50%,-50%);pointer-events:none}
.board .overlay{position:absolute;inset:0;display:grid;place-items:center;color:#e5e5e5;background:#000000a8;font-size:var(--fs-card)}

.params{display:flex;flex-direction:column;min-height:0;overflow:hidden;
  background:var(--bg-surface);border-left:1px solid var(--border-subtle);min-width:0}
.pbody{flex:1;min-height:0;overflow:auto;padding:var(--sp3);display:flex;flex-direction:column;gap:var(--sp3)}
.template-source{font-size:var(--fs-xs,12px);overflow-wrap:anywhere}
.template-source summary{cursor:pointer}
.template-source p{white-space:pre-wrap;user-select:text}
.pfoot{flex:none;padding:var(--sp2) var(--sp3) var(--sp3);border-top:1px solid var(--border-subtle);background:var(--bg-surface);
  display:flex;flex-direction:column;gap:var(--sp2)}
.srcinfo{display:flex;flex-direction:column;gap:2px;padding:var(--sp2);background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm)}
.srcinfo b{font-weight:600;color:var(--text-primary);font-size:var(--fs-card)}
.srcinfo .mono{font-size:var(--fs-hint);color:var(--text-secondary)}
.srcinfo .hint{font-size:var(--fs-hint);color:var(--text-group);overflow-wrap:anywhere}
.srcinfo.empty-info{color:var(--text-group)}
.field{display:flex;flex-direction:column;gap:4px;font-size:var(--fs-label);color:var(--text-secondary);min-width:0}
.field textarea,.field input,.field select{width:100%;min-width:0}
.field .hint{font-size:var(--fs-hint);color:var(--text-group);line-height:1.45}
.field .val,.field .mono.val{color:var(--text-primary);font-size:var(--fs-hint);margin-left:6px}
.advtoggle{align-self:flex-start;background:transparent;border:0;box-shadow:none;color:var(--text-secondary);
  padding:0;height:auto;font-size:var(--fs-card);text-decoration:underline;text-underline-offset:2px}
.advtoggle:hover{color:var(--text-primary);background:transparent}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp2)}
.row{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap}
.row .on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.seedin{width:96px;flex:1 1 72px;min-width:0}
.notice{display:flex;flex-direction:column;gap:var(--sp1);padding:var(--sp2);border-radius:var(--r-sm);font-size:var(--fs-card);
  border:1px solid var(--border-default);background:var(--bg-app);color:var(--text-secondary);overflow-wrap:anywhere}
.notice.ok{border-left:2px solid var(--accent);color:var(--text-primary)}
.notice.err{border-left:2px solid var(--danger);color:var(--danger)}
.notice .row{flex-wrap:wrap}
.submit{width:100%;height:calc(36px * var(--ui-scale));font-size:var(--fs-body);font-weight:600;flex:none}
.foot-hint{font-size:var(--fs-hint);color:var(--text-group);line-height:1.5;margin:0}
@media(max-height:700px){.rpbar .hint{display:none}}
</style>
