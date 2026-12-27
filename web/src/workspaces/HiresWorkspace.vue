<script setup lang="ts">
// 对已完成作品做图片放大，不重跑首采，保留原图。
import { computed, onMounted, onUnmounted, reactive, ref, shallowRef, watch } from 'vue'
import SearchSelect from '../components/SearchSelect.vue'
import UpscaleStatus from '../components/UpscaleStatus.vue'
import SeedVR2Color from '../components/SeedVR2Color.vue'
import { hiresModel, aiName, seedColors, upscaleModels, localPaint, paintZones,
  type SeedColors, type HiresModel, type PaintSettings } from '../upscale'
import Icon from '../components/Icon.vue'
import ImageDropArea from '../components/ImageDropArea.vue'
import { api, ApiError, type ImageRow } from '../api'
import { S, say, openBatchTasks, refresh } from '../stores/useApp'
import { P, onProgress } from '../stores/useProgress'

const rows = ref<ImageRow[]>([])
const loading = ref(false)
const listError = ref('')
// -1 为画廊带入的选图，0 为全部批次，正数为具体批次。浏览不回写全局生成批次。
const sourceBatch = ref(0)
const total = ref(0)
let nextOffset = 0
let retryAppend = false
let targetPinned = false
type SourceRow = Pick<ImageRow, 'id' | 'w' | 'h' | 'snapshot' | 'prompt'>
const picked = ref<ImageRow | null>(null)
const external = shallowRef<(SourceRow & { file: File; url: string }) | null>(null)
const source = computed<SourceRow | null>(() => external.value ?? picked.value)
const busy = ref(false)
const showAdv = ref(false)
const notice = ref<{ kind: 'ok' | 'err'; text: string; batch?: number } | null>(null)

const form = reactive({
  scale: 1.35,
  longEdge: 0,
  rounds: 1,
  denoise: 0.42,
  steps: '' as string,
  cfg: '' as string,
  sampler: '',
  scheduler: '',
  seedMode: 'keep' as 'keep' | 'new' | 'fixed',
  seed: '',
  mode: 'seedvr2' as HiresModel | 'latent' | 'pixel',
  large: 'safe' as 'safe' | 'full',
  batch: 0,
})

const ai = computed(() => hiresModel(form.mode))
const modelStatus = ref<InstanceType<typeof UpscaleStatus>>()
const paintStatus = ref<InstanceType<typeof UpscaleStatus>>()
const painting = computed(() => form.mode === 'localpaint')
const defaults: PaintSettings = { strength: 32, color: 90, micro: 78, face: true, eyes: true, hair: true,
  fabric: true, protect: true, loraMode: 'source', hint: '' }
const paint = reactive<PaintSettings>({ ...defaults })
const paintParts = ['face', 'eyes', 'hair', 'fabric'] as const
const validParts = computed(() => !paint.protect || paintParts.some(k => paint[k]))
const paintLoras = computed({
  get: () => external.value && paint.loraMode === 'source' ? 'none' : paint.loraMode,
  set: (mode: PaintSettings['loraMode']) => { paint.loraMode = mode },
})

// 图片放大独立记住各批次上次调色，不写回工作台或源作品；上游更改后跟随新的有效设置。
const colorBatch = computed(() => form.batch || S.batch)
const colorKey = computed(() => 'ks_hires_color_' + colorBatch.value)
const colorDefaults = computed(() => JSON.stringify(seedColors(S.scopeData?.effective ?? S.settings)))
const colors = ref(seedColors())
const loadingColors = ref(false)
let inherited = ''
watch([colorBatch, colorDefaults, () => form.mode === 'seedvr2'], async ([batch, defaults, active], _, cleanup) => {
  if (!active) return
  let stale = false
  cleanup(() => { stale = true })
  let base = defaults
  loadingColors.value = true
  if (batch && batch !== S.batch) {
    try { base = JSON.stringify(seedColors((await api.scope(batch, [])).effective)) }
    catch { if (!stale) say('无法读取目标批次的校色设置，已沿用工作台设置') }
  }
  if (stale) return
  inherited = base
  colors.value = JSON.parse(base)
  try {
    const saved = JSON.parse(localStorage.getItem(colorKey.value) || 'null')
    if (saved?.base === base) colors.value = seedColors(saved)
  } catch { /* 旧偏好无法读取时使用有效设置 */ }
  loadingColors.value = false
}, { immediate: true })
function saveColor(key: keyof SeedColors, value: SeedColors[keyof SeedColors]) {
  colors.value = seedColors({ ...colors.value, [key]: value })
  try { localStorage.setItem(colorKey.value, JSON.stringify({ ...colors.value, base: inherited })) }
  catch { say('当前校色设置仅本次有效，浏览器未能保存偏好') }
}

// 8K 是日常上限。更高分辨率必须逐次明确选择，不记入工作台或批次设置。
const over8K = ref(false)
watch([source, () => form.mode], () => {
  over8K.value = false
  if (form.longEdge > 8192) form.longEdge = 8192
  if (painting.value && !form.longEdge && form.scale === 1.35 && source.value) form.longEdge = 8192
})
watch(over8K, enabled => {
  if (!enabled && form.longEdge > 8192) form.longEdge = 8192
}, { flush: 'sync' })
watch(() => form.mode, mode => {
  if (!hiresModel(mode)) form.longEdge = 0
  // 其它模式的上限是 ×2，避免切回后还用隐藏的 ×4 提交。
  if (mode !== 'kandinsky' && mode !== 'localpaint' && form.scale > 2) form.scale = 2
}, { flush: 'sync' })
const outputChoice = computed({
  get: () => form.longEdge || form.scale,
  set: (value: number) => {
    form.longEdge = ai.value && value >= 4096 ? value : 0
    if (!form.longEdge) form.scale = value
  },
})
// 预览和提交使用同一组实际参数。旧模式的多轮及安全缩放设置不影响 AI 放大。
const scalePlan = computed(() => ({
  scale: form.longEdge ? 1.35 : form.scale,
  ...(ai.value && form.longEdge ? { longEdge: form.longEdge } : {}),
  mode: form.mode, rounds: ai.value ? 1 : form.rounds,
  large: ai.value ? 'full' as const : form.large,
}))
const batchOptions = computed(() => S.batches.filter(b => !b.archived))
const targetBatches = computed(() => S.batches.filter(b => !b.archived || b.id === form.batch))
const snap = computed(() => readSnapshot(source.value))
const sourceLoraCount = computed(() => /krea/i.test(snap.value?.clipType || '') && Array.isArray(snap.value?.loras)
  ? snap.value.loras.length : 0)
const srcSteps = computed(() => {
  const v = Number(snap.value?.upSteps ?? snap.value?.steps)
  return Number.isFinite(v) && v > 0 ? v : 0
})
const srcCfg = computed(() => {
  const v = snap.value?.upCfg ?? snap.value?.cfg
  return v === undefined || v === null || v === '' ? '' : String(v)
})
const srcSampler = computed(() => String(snap.value?.upSampler || snap.value?.sampler || ''))
const srcScheduler = computed(() => String(snap.value?.upScheduler || snap.value?.scheduler || ''))
const srcPrompt = computed(() => String(snap.value?.finalPrompt || snap.value?.rawPrompt || source.value?.prompt || ''))

const galleryIds = [...new Set(S.hiresTarget?.ids || [])]
S.hiresTarget = null
const fromGallery = computed(() => sourceBatch.value === -1 && !!galleryIds.length)
const batchNames = computed(() => new Map(S.batches.map(b => [b.id, b.name])))
const sourceTitle = computed(() => fromGallery.value ? '画廊选中' : batchNames.value.get(sourceBatch.value) || '全部批次')
const multi = computed(() => !external.value && fromGallery.value && galleryIds.length > 1)
const selected = ref(new Set<number>())
const readCount = ref(0)
let galleryLoaded = false
let galleryPreview = 0
const selection = computed<SourceRow[]>(() => multi.value
  ? rows.value.filter(row => selected.value.has(row.id))
  : source.value ? [source.value] : [])
const inheritStrength = ref(false)
const more = ref(false)
const submitProgress = ref('')
const samplerOptions = computed(() => S.caps.samplers?.length ? S.caps.samplers : S.caps.samplers_advanced || [])
const schedulerOptions = computed(() => S.caps.schedulers?.length ? S.caps.schedulers : S.caps.schedulers_advanced || [])
const inheritLabel = (value: string) => multi.value ? '逐图沿用' : value ? `沿用 ${value}` : '沿用原图'
let disposed = false
let listRequest = 0
let listController: AbortController | undefined

// 大批量交接时限制并发，结果仍按画廊勾选顺序呈现。
async function mapLimited<T, U>(items: T[], run: (item: T) => Promise<U>, stale: () => boolean) {
  let next = 0
  const values: U[] = []
  async function worker() {
    while (next < items.length && !stale()) {
      const index = next++
      values[index] = await run(items[index]!)
    }
  }
  await Promise.all(Array.from({ length: Math.min(4, items.length) }, worker))
  return values
}

function readSnapshot(row: SourceRow | null) {
  try { return JSON.parse(row?.snapshot || '{}') || {} } catch { return {} }
}
function sourceDenoise(row: SourceRow) {
  const den = Number(readSnapshot(row).upDen)
  return den >= 0.2 && den <= 0.6 ? Math.round(den * 100) / 100 : 0.42
}
const currentStrength = computed(() => inheritStrength.value && source.value ? sourceDenoise(source.value) : Number(form.denoise))
const secondDenoise = computed(() => Math.max(0.2, Math.round(currentStrength.value * 0.72 * 1000) / 1000))

/* ---------------- 运行进度：当前任务、提交排队、逐 step 读数 ---------------- */
type TrackTask = {
  id: number; name?: string; status?: string; error?: string | null; save_error?: string | null; recovery_reason?: string | null
  batch_id?: number; snapshot?: string | null; creation_source?: string
}
const tracked = ref<TrackTask | null>(null)
const currentTask = ref<TrackTask | null>(null)
const trackedIds = ref(new Set<number>())
const progress = ref('')
const failures = ref<string[]>([])
let trackTimer: number | undefined
let trackRequest = 0
function terminalStatus(s: unknown) {
  return ['completed', 'failed', 'interrupted', 'cancelled', 'save_failed', 'recovery_required'].includes(String(s || ''))
}
function isHiresTask(t: TrackTask | null = null) {
  if (!t) return false
  try { if (JSON.parse(t.creation_source || '{}')?.origin === 'hires') return true } catch { /* 旧数据按名称回退 */ }
  return /^(后置二采|SeedVR2 放大|Kandinsky 放大|原画级精绘)/.test(String(t.name || ''))
}
async function fetchTask(id: number): Promise<TrackTask | null> {
  try { return (await api.taskDetail(id)).task } catch { return null }
}
function stopTracking() {
  ++trackRequest
  window.clearTimeout(trackTimer)
  trackedIds.value.clear()
  tracked.value = null
  progress.value = ''
}

function track(ids: number[], batch: number, submissionErrors: string[]) {
  const epoch = ++trackRequest
  trackedIds.value = new Set(ids)
  const stale = () => disposed || epoch !== trackRequest
  async function poll() {
    let tasks: TrackTask[]
    try {
      // 批量只取一份状态摘要，避免每两秒为每个任务下载完整工作流。
      tasks = ids.length === 1
        ? [(await api.taskDetail(ids[0]!)).task]
        : (await api.tasks(batch, true, true)).items.filter(t => trackedIds.value.has(t.id))
    } catch (err) {
      if (stale()) return
      if (err instanceof ApiError && err.status === 404) {
        tracked.value = null
        progress.value = '任务已不存在，停止跟踪'
        return
      }
      progress.value = `进度读取失败，正在重试 · ${(err as Error).message}`
      trackTimer = window.setTimeout(poll, 5000)
      return
    }
    if (stale()) return
    const pending = tasks.filter(t => !terminalStatus(t.status))
    const completed = tasks.filter(t => t.status === 'completed').length
    const errors = tasks.filter(t => terminalStatus(t.status) && t.status !== 'completed')
      .map(t => `任务 #${t.id} · ${t.error || t.save_error || t.recovery_reason || t.status}`)
    if (tasks.length < ids.length) errors.push(`有 ${ids.length - tasks.length} 个任务已移出当前批次`)
    failures.value = [...submissionErrors, ...errors]
    tracked.value = pending[0] || null
    progress.value = `已完成 ${completed}/${ids.length}` + (errors.length ? ` · 异常 ${ids.length - pending.length - completed}` : '')
    if (pending.length) {
      trackTimer = window.setTimeout(poll, 2500)
    } else {
      void refresh().catch(() => {})
      if (!errors.length && !submissionErrors.length) say(`二采完成 · ${completed} 张`)
      // 保留用户翻到 50 张以外的页面和正在查看的源图。
      if (!fromGallery.value && rows.value.length <= 50 && (!sourceBatch.value || sourceBatch.value === batch) && !loading.value && !busy.value) {
        void loadSources()
      }
    }
  }
  void poll()
}

watch(() => S.stat.current, async (id, _, onCleanup) => {
  let alive = true
  onCleanup(() => { alive = false })
  currentTask.value = null
  if (!id) return
  const t = await fetchTask(id)
  if (alive && S.stat.current === id) currentTask.value = t
}, { immediate: true })

const statLive = computed(() => ['running', 'paused', 'draining', 'stopping'].includes(String(S.stat.mode || '')))
const activeTask = computed<TrackTask | null>(() => {
  if (!statLive.value || !S.stat.current) return null
  const cur = currentTask.value && currentTask.value.id === S.stat.current ? currentTask.value : null
  if (trackedIds.value.has(S.stat.current)) {
    if (cur) return cur
    if (tracked.value?.id === S.stat.current) return tracked.value
    return { id: S.stat.current, name: '后置二采' }
  }
  // 自己刚提交的任务还在排队时，先展示排队；否则展示其它正在跑的二采任务
  if (tracked.value) return null
  return cur && isHiresTask(cur) ? cur : null
})
const queuedTracked = computed(() => {
  if (statLive.value && S.stat.current && trackedIds.value.has(S.stat.current)) return null
  return tracked.value
})
const activeSnapshot = computed<Record<string, any>>(() => {
  try { return JSON.parse(activeTask.value?.snapshot || '{}') || {} } catch { return {} }
})
const activeGraph = computed(() => activeSnapshot.value.workflow || {})
// ComfyUI can save rows out of order. Count unique completed output nodes
// instead of treating a row number (or the step of a single tile) as a percent.
const rowsSeen = ref(new Set<string>())
watch(() => S.stat.prompt_id, () => rowsSeen.value.clear(), { flush: 'sync' })
const offPaint = onProgress(({ type, data }) => {
  if (!data?.prompt_id || data.prompt_id !== S.stat.prompt_id) return
  if (type === 'executed' && data.node != null) rowsSeen.value.add(String(data.node))
  if (type === 'execution_cached' && Array.isArray(data.nodes)) {
    for (const node of data.nodes) rowsSeen.value.add(String(node))
  }
})
onUnmounted(() => { offPaint() })
const tileProgress = computed(() => {
  const meta = activeSnapshot.value.hires
  const t = meta?.tileLayout
  if (!meta?.paint || !t?.count) return ''
  const done = [...rowsSeen.value].filter(id => ['SaveImage','PreviewImage'].includes(activeGraph.value[id]?.class_type))
  const count = Math.min(t.count, done.length*t.cols)
  return count ? (count === t.count ? '正在合成并保存' : '本页已收到 ' + count + ' / ' + t.count + ' 块') : ''
})
const progressMatch = computed(() => !!(S.stat.prompt_id && P.pid === S.stat.prompt_id))
const stepTotal = computed(() => progressMatch.value && P.total > 0 ? P.total : 0)
const stepValue = computed(() => stepTotal.value ? Math.min(P.step, stepTotal.value) : 0)
const stepPct = computed<number | null>(() => stepTotal.value ? Math.round(stepValue.value / stepTotal.value * 100) : null)
const activeClass = computed(() => String(activeGraph.value[P.node]?.class_type || ''))
const stageText = computed(() => {
  const ct = activeClass.value
  const step = stepTotal.value ? `采样 ${stepValue.value}/${stepTotal.value}` : ''
  const zones = activeSnapshot.value.hires?.paint?.regions
  if (Array.isArray(zones)) {
    const idx = zones.findIndex(r => String(r.samplerNode) === String(P.node))
    if (idx >= 0) return (paintZones[zones[idx].kind] || '局部') + '精绘 · ' + (idx + 1) + '/' +
      zones.length + ' 区' + (step ? ' · ' + step : '')
    if (ct === 'SeedVR2PostProcessing') return '小波校色'
    if (tileProgress.value) return tileProgress.value
    if (ct.startsWith('Kandinsky')) return Number(P.node) < 1000 ? '构建精绘底图' : '精绘合成 · 分块放大'
    if (!ct) return '本机精绘 · ' + zones.length + ' 区' +
      (activeSnapshot.value.hires.tileLayout ? ' · ' + activeSnapshot.value.hires.tileLayout.count + ' 块' : '')
  }
  if (ct.startsWith('Kandinsky')) return 'Kandinsky 图片放大'
  if (ct.startsWith('SeedVR2')) return ct === 'SeedVR2PostProcessing' ? 'SeedVR2 后处理' : 'SeedVR2 准备图像'
  if (ct === 'KSampler' || ct.startsWith('KSampler')) return step ? `采样中 ${stepValue.value}/${stepTotal.value}` : '采样准备中'
  if (ct.includes('Encode')) return step ? `潜空间编码（采样已 ${stepValue.value}/${stepTotal.value}）` : '潜空间编码'
  if (ct.includes('Decode')) return 'VAE 解码'
  if (ct.includes('Scale')) return '图像缩放 / 放大'
  if (ct === 'SaveImage') return '保存文件'
  if (ct) return `${ct}${step ? ' · ' + step : ''}`
  return step || '加载模型 / 准备中…'
})

/* ---------------- 统一由后端规划尺寸，避免两端 8 像素取整差异 ---------------- */
type Plan = Awaited<ReturnType<typeof api.hiresPlan>>
const plans = ref(new Map<number, Plan>())
const planning = ref(false)
const planErrors = ref(new Map<number, string>())
const autoRound = ref(false)
const planned = computed(() => source.value && plans.value.get(source.value.id))
const scaleText = computed(() => {
  if (!form.longEdge) return '×' + form.scale
  if (!planned.value || !source.value) return '长边 ' + form.longEdge + ' px'
  const scale = planned.value.scale ?? form.longEdge / Math.max(source.value.w, source.value.h)
  return '×' + Number(scale.toFixed(3))
})
const blocked = computed(() => selection.value.filter(item => planErrors.value.has(item.id)))
const canSubmit = computed(() => !reading.value && !fileError.value && !planning.value && !busy.value
  && (external.value ? !!ai.value : !loading.value)
  && (!ai.value || modelStatus.value?.ready)
  && (!painting.value || (paintStatus.value?.ready && validParts.value))
  && (ai.value !== 'seedvr2' || !loadingColors.value)
  && batchOptions.value.some(batch => batch.id === form.batch)
  && selection.value.length > 0 && selection.value.every(row => plans.value.has(row.id)))
const effectiveSafe = computed(() => !!planned.value?.safe)
const anySafe = computed(() => selection.value.some(row => plans.value.get(row.id)?.safe))
const bigOutFull = computed(() => {
  const size = planned.value?.size
  return !!size && scalePlan.value.large === 'full' && (Math.max(...size) > 2880 || size[0] * size[1] > 4200000)
})
const replan = ref(0)
const candidates = computed(() => multi.value ? rows.value : source.value ? [source.value] : [])
watch([candidates, scalePlan, replan, over8K],
  async (_, __, onCleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    plans.value.clear()
    planErrors.value.clear()
    planning.value = !!candidates.value.length
    if (!planning.value) return
    const requests = new Map<string, Promise<Plan>>()
    const params = scalePlan.value
    const limit = !!hiresModel(params.mode) && !over8K.value
    const results = await mapLimited(candidates.value, async row => {
      if (limit && Math.max(row.w, row.h) >= 8192) {
        return { id: row.id, error: '原图长边已达 8K，无需再放大。请换用更小的原图。' }
      }
      const input = { width: row.w, height: row.h, ...params,
        upMax: hiresModel(params.mode) ? 16384 : Number(readSnapshot(row).upPassMax) || 4096 }
      const key = JSON.stringify(input)
      if (!requests.has(key)) requests.set(key, api.hiresPlan(input, signal))
      try {
        const plan = await requests.get(key)!
        if (limit && Math.max(...plan.size) > 8192) {
          throw new Error('此倍率将超过 8K，请选择「长边 8192 px」或降低倍率。')
        }
        if (params.longEdge && Math.max(...plan.size) !== params.longEdge) {
          throw new Error('返回尺寸与指定长边不符，请检查工作台后端版本。')
        }
        return { id: row.id, plan }
      } catch (e) {
        return { id: row.id, error: (e as Error).message }
      }
    }, () => signal.aborted)
    if (signal.aborted) return
    for (const result of results) {
      if (result.plan) plans.value.set(result.id, result.plan)
      else planErrors.value.set(result.id, result.error || '尺寸规划失败')
    }
    planning.value = false
  })

// 只有勾选的作品要求安全放大时才回退，轮次变化由上方监听器统一重算一次。
watch(blocked, items => {
  if (!ai.value && form.large === 'safe' && form.rounds === 2 &&
      items.some(row => planErrors.value.get(row.id)?.includes('安全分辨率'))) {
    autoRound.value = true
    form.rounds = 1
  }
})
watch([() => form.scale, () => form.mode, () => form.large], () => { autoRound.value = false })

// 外部图与已有作品分开保存；预览仅使用 blob URL，直到提交才发送文件。
const picker = ref<HTMLInputElement>()
const reading = ref(false)
const dragging = ref(false)
const fileError = ref('')
let fileVersion = 0
let pendingUrl = ''
let previous: Pick<typeof form, 'mode' | 'scale' | 'longEdge' | 'seedMode' | 'seed'> | undefined
function cancelRead() {
  ++fileVersion
  if (pendingUrl) URL.revokeObjectURL(pendingUrl)
  pendingUrl = ''
  reading.value = false
  fileError.value = ''
}
function removeFile() {
  cancelRead()
  if (!external.value) return
  URL.revokeObjectURL(external.value.url)
  external.value = null
  if (previous) Object.assign(form, previous)
  previous = undefined
}

async function checkFormat(file: File, version: number) {
  // 只读头部与必要的 PNG 块头，避免把整个 256 MiB 文件再复制到 JS。
  const data = await file.slice(0, 65536).arrayBuffer()
  let view = new DataView(data)
  const header = String.fromCharCode(...new Uint8Array(data, 0, Math.min(data.byteLength, 21)))
  if (header.startsWith('\xff\xd8\xff')) return
  if (header.startsWith('\x89PNG\r\n\x1a\n')) {
    // APNG 的 acTL 在首个 IDAT 前；按块跳过其他元数据，不误判普通 PNG。
    let start = 0
    for (let i = 8; i + 12 <= file.size; i += view.getUint32(i - start) + 12) {
      if (version !== fileVersion) return
      if (i + 12 > start + view.byteLength) {
        start = i
        view = new DataView(await file.slice(start, start + 65536).arrayBuffer())
      }
      const tag = view.getUint32(i - start + 4)
      if (tag === 0x49444154) return
      if (tag === 0x6163544c) throw new Error('不支持动图，请选择静态 PNG。')
    }
  }
  if (header.startsWith('RIFF') && header.slice(8, 12) === 'WEBP') {
    if (header.slice(12, 16) === 'VP8X' && (header.charCodeAt(20) & 2)) throw new Error('不支持动图，请选择静态 WebP。')
    return
  }
  throw new Error('请使用静态 PNG、JPEG 或 WebP 图片。')
}
// 大图仅在本地生成预览，提交仍使用用户选择的原始 File。
async function largePreview(file: File, w: number, h: number) {
  const ratio = 1600 / Math.max(w, h)
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(w * ratio)
  canvas.height = Math.round(h * ratio)
  const context = canvas.getContext('2d')
  if (!context || !window.createImageBitmap) return null
  const bitmap = await createImageBitmap(file, { resizeWidth: canvas.width, resizeHeight: canvas.height })
  try { context.drawImage(bitmap, 0, 0) } finally { bitmap.close() }
  return new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/webp', 0.92))
}
const previewUrl = computed(() => {
  if (external.value) return external.value.url
  const row = picked.value
  if (!row) return ''
  return Math.max(row.w, row.h) > 4096 ? '/api/thumb?id=' + row.id + '&w=1600' : '/api/full?id=' + row.id
})
async function useFile(file: File) {
  if (busy.value || disposed) return
  cancelRead()
  const version = fileVersion
  reading.value = true
  try {
    if (file.size > 256 * 1024 ** 2) throw new Error('图片不能超过 256 MiB。')
    await checkFormat(file, version)
    if (version !== fileVersion) return
    const image = new Image()
    pendingUrl = URL.createObjectURL(file)
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve()
      image.onerror = () => reject(new Error('无法读取图片，请检查文件是否完整。'))
      image.src = pendingUrl
    })
    if (version !== fileVersion) return
    const w = image.naturalWidth, h = image.naturalHeight
    if (Math.min(w, h) < 64 || Math.max(w, h) > 16384) throw new Error('图片宽高需在 64–16384 px 之间。')
    if (Math.max(w, h) > 4096) {
      const thumb = await largePreview(file, w, h).catch(() => null)
      if (version !== fileVersion) return
      if (thumb) {
        URL.revokeObjectURL(pendingUrl)
        pendingUrl = URL.createObjectURL(thumb)
      }
    }

    if (external.value) URL.revokeObjectURL(external.value.url)
    else {
      previous = { mode: form.mode, scale: form.scale, longEdge: form.longEdge, seedMode: form.seedMode, seed: form.seed }
      if (!ai.value) form.mode = 'seedvr2'
      form.seedMode = 'keep'
      form.seed = ''
    }
    if (!batchOptions.value.some(b => b.id === form.batch)) {
      form.batch = batchOptions.value.find(b => b.id === S.batch)?.id || batchOptions.value[0]?.id || 0
    }
    // 负数只用作本地尺寸计划的键，不作为作品编号展示或提交。
    external.value = { id: -2, file, url: pendingUrl, w, h }
    pendingUrl = ''
    reading.value = false
  } catch (e) {
    if (version !== fileVersion) return
    cancelRead()
    fileError.value = (e as Error).message
  }
}
function chooseFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void useFile(file)
}
function inputBlocked() {
  return busy.value || S.ws !== 'hires' || S.drawer || S.picker || S.settingsOpen || S.shortcutsOpen ||
    document.querySelector('dialog[open], [role=dialog], .card-mask, .vw')
}
function pasteImage(e: ClipboardEvent) {
  const data = e.clipboardData
  if (!data || e.defaultPrevented || inputBlocked()) return
  if (data.types.includes('text/plain') && e.target instanceof Element && e.target.closest('input, textarea, [contenteditable]')) return
  const file = Array.from(data.files).find(f => f.type.startsWith('image/') || /\.(png|jpe?g|webp)$/i.test(f.name))
  if (!file) return
  e.preventDefault()
  void useFile(file)
}
function dragOver(e: DragEvent) {
  dragging.value = !!e.dataTransfer?.types.includes('Files') && !inputBlocked()
}
function dragLeave(e: DragEvent) {
  if (!(e.relatedTarget instanceof Node && (e.currentTarget as Element).contains(e.relatedTarget))) dragging.value = false
}
function dropImage(e: DragEvent) {
  dragging.value = false
  const file = e.dataTransfer?.files[0]
  if (file && !inputBlocked()) void useFile(file)
}

/* ---------------- 来源：独立选择或画廊指定作品列表 ---------------- */
async function loadGalleryRow(id: number): Promise<ImageRow> {
  const [detail, snap] = await Promise.all([api.imageDetail(id), api.imageSnapshot(id).catch(err => {
    // AI 放大只使用已有像素，原工作流丢失不影响放大。连接错误仍需提示。
    if (err instanceof ApiError && err.status === 404) return { snapshot: '{}' }
    throw err
  })])
  if (detail.image?.id !== id) throw new Error('作品编号不匹配')
  return { ...detail.image, name: detail.task?.name || '', prompt: detail.prompts?.final || '',
           snapshot: snap.snapshot, loras: JSON.stringify(detail.loras || []) }
}

async function loadSources(append = false, previewFirst = false) {
  const epoch = ++listRequest
  listController?.abort()
  listController = undefined
  retryAppend = append
  const stale = () => disposed || epoch !== listRequest
  const batch = sourceBatch.value
  loading.value = true
  listError.value = ''
  try {
    if (fromGallery.value) {
      readCount.value = 0
      const missing: string[] = []
      const incoming = await mapLimited(galleryIds, async id => {
        try { return await loadGalleryRow(id) }
        catch (err) { missing.push(`#${id} · ${(err as Error).message}`); return null }
        finally { if (!stale()) readCount.value++ }
      }, stale)
      if (stale()) return
      rows.value = incoming.filter((item): item is ImageRow => !!item)
      if (missing.length) listError.value = `${missing.length} 张无法载入 · ${missing[0]}`
      const previous = picked.value
      const current = rows.value.find(row => row.id === (previous?.id ?? galleryPreview)) || rows.value[0]
      // 刷新或切回画廊时保留勾选状态，防止重新选中已跳过或已提交的作品。
      selected.value = new Set(rows.value.filter(row => !galleryLoaded || selected.value.has(row.id)).map(row => row.id))
      if (rows.value.length) galleryLoaded = true
      if (current && !previous) pickSource(current, true)
      else picked.value = current || null
      return
    }
    listController = new AbortController()
    const res = await api.images(batch, {
      scope: batch ? 'batch' : 'all', limit: 50, offset: append ? nextOffset : 0,
    }, listController.signal)
    if (stale()) return
    const old = new Set(rows.value.map(row => row.id))
    rows.value = append ? [...rows.value, ...res.items.filter(row => !old.has(row.id))] : res.items
    nextOffset = res.offset + res.items.length
    total.value = res.total
    more.value = !!res.has_more && !!res.items.length
    if (picked.value) picked.value = rows.value.find(row => row.id === picked.value?.id) || null
    else if (previewFirst && rows.value.length) pickSource(rows.value[0], true)
  } catch (e) {
    if (!stale()) listError.value = (e as Error).message || '读取作品失败'
  } finally {
    if (!stale()) loading.value = false
  }
}

function thumbOf(id: number) { return `/api/thumb?id=${id}&w=240` }

function pickSource(row: ImageRow, reset = false) {
  if (!reset) {
    if (busy.value || loading.value) return
    removeFile()
    if (picked.value?.id === row.id) return
  }
  picked.value = row
  // 列表的自动预览可能晚于粘贴完成，不能覆盖外部图和它的参数。
  if (external.value || busy.value) return
  if (fromGallery.value) galleryPreview = row.id
  if (multi.value && !reset) return
  form.scale = 1.35
  form.longEdge = 0
  form.rounds = 1
  form.denoise = sourceDenoise(row)
  inheritStrength.value = multi.value
  autoRound.value = false
  form.steps = ''
  form.cfg = ''
  form.sampler = ''
  form.scheduler = ''
  form.seedMode = 'keep'
  form.seed = ''
  form.large = 'safe'
  const valid = (id: number) => batchOptions.value.some(b => b.id === id)
  if (targetPinned && valid(form.batch)) return
  targetPinned = false
  const same = !multi.value || rows.value.every(item => item.batch_id === row.batch_id)
  form.batch = same && row.batch_id && valid(row.batch_id)
    ? row.batch_id
    : valid(S.batch) ? S.batch : batchOptions.value[0]?.id || 0
}
function changeBatch() {
  removeFile()
  picked.value = null
  rows.value = []
  more.value = false
  total.value = 0
  nextOffset = 0
  void loadSources(false, true)
}

// 仅在顶部批次发生变化时跟随。提交中暂存最后一次切换，不打断当前选图。
let pendingBatch = 0
watch([() => S.batch, busy], ([id, submitting], [previous]) => {
  if (id !== previous) pendingBatch = id
  if (submitting || !pendingBatch) return
  const batch = pendingBatch
  pendingBatch = 0
  if (sourceBatch.value === batch) return
  sourceBatch.value = batch
  changeBatch()
})

function dropInvalid() {
  for (const row of blocked.value) selected.value.delete(row.id)
  const next = rows.value.find(row => selected.value.has(row.id))
  if (next) pickSource(next)
}

function setStrength(event: Event) {
  inheritStrength.value = false
  form.denoise = Number((event.target as HTMLInputElement).value)
}

async function submit() {
  if (!canSubmit.value) return
  const payload: Parameters<typeof api.hires>[1] = {
    ...scalePlan.value, batch: form.batch,
    ...(ai.value === 'seedvr2' ? colors.value : {}),
    ...(painting.value ? { paint: { ...paint, loraMode: paintLoras.value, hint: paint.hint.trim() } } : {}),
  }
  if (!ai.value && String(form.steps).trim() !== '') {
    const v = Number(form.steps)
    if (!Number.isInteger(v) || v < 4 || v > 40) { notice.value = { kind: 'err', text: '步数需为 4–40 的整数，留空沿用原图' }; return }
    payload.steps = v
  }
  if (!ai.value && String(form.cfg).trim() !== '') {
    const v = Number(form.cfg)
    if (!Number.isFinite(v) || v < 0 || v > 30) { notice.value = { kind: 'err', text: 'CFG 需为 0–30，留空沿用原图' }; return }
    payload.cfg = v
  }
  if (!ai.value && form.sampler.trim()) payload.sampler = form.sampler.trim()
  if (!ai.value && form.scheduler.trim()) payload.scheduler = form.scheduler.trim()
  if (ai.value !== 'kandinsky') payload.seedMode = form.seedMode
  if (payload.seedMode === 'fixed') {
    const v = Number(String(form.seed).trim())
    if (String(form.seed).trim() === '' || !Number.isSafeInteger(v) || v < 0) {
      notice.value = { kind: 'err', text: '固定种子应为 0 至 9007199254740991 的整数' }; return
    }
    payload.seed = v
  }
  // 固定本次选择和参数。每张图只生成一次，只把真正新增的任务一次性加入队列。
  const batch = form.batch
  const jobs = selection.value.map(row => ({
    id: row.id, file: external.value?.file, payload: ai.value ? payload : {
      ...payload, denoise: inheritStrength.value ? sourceDenoise(row) : Number(form.denoise),
    },
  }))
  busy.value = true
  stopTracking()
  notice.value = null
  failures.value = []
  const created = new Set<number>()
  const existing = new Set<number>()
  const errors: string[] = []
  const failedIds = new Set<number>()
  let paintSummary = ''
  try {
    for (const [index, job] of jobs.entries()) {
      submitProgress.value = `提交中 ${index + 1}/${jobs.length}`
      try {
        const result = await api.hires(job.file ?? job.id, job.payload)
        if (result.paint && jobs.length === 1) {
          const p = result.paint
          paintSummary = p.regions + ' 个区域 · ' + p.faces + ' 张脸 · ' + p.loras + ' 个 LoRA'
        }
        if (!result.tasks.length && !result.existing.length) throw new Error('未返回任务编号')
        for (const id of result.tasks) created.add(id)
        for (const id of result.existing) existing.add(id)
      } catch (err) {
        failedIds.add(job.id)
        errors.push((job.file ? '外部图片' : `作品 #${job.id}`) + ' · ' + (err as Error).message)
      }
    }
    if (created.size) {
      submitProgress.value = '加入队列…'
      try {
        const run = await api.run(batch, [...created], 'append')
        if (!run.ok) errors.push(`未能自动开始 · ${run.error || '队列未就绪'}`)
      } catch (err) {
        errors.push(`未能自动开始 · ${(err as Error).message}`)
      }
    }
    const ids = [...new Set([...created, ...existing])]
    const summary = [
      paintSummary,
      created.size ? (jobs.length === 1 ? `已提交 · 任务 #${ids[0]}` : `已提交 ${created.size} 张`) : '',
      existing.size ? (jobs.length === 1 ? `相同参数的任务 #${ids[0]} 已存在` : `已存在 ${existing.size} 张`) : '',
      failedIds.size ? `提交失败 ${failedIds.size} 张` : '',
      errors.length > failedIds.size ? '未自动开始，请到任务中心检查' : '',
    ].filter(Boolean)
    if (multi.value && failedIds.size && ids.length) {
      selected.value = failedIds
      summary.push('仅勾选提交失败的作品')
    }
    const text = summary.join(' · ')
    notice.value = { kind: errors.length ? 'err' : 'ok', batch: ids.length ? batch : undefined, text }
    failures.value = errors
    if (ids.length && !failedIds.size) over8K.value = false
    say(text)
    if (!disposed && ids.length) track(ids, batch, errors)
    void refresh().catch(() => {})
  } finally {
    busy.value = false
    submitProgress.value = ''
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

onUnmounted(() => {
  disposed = true
  window.removeEventListener('paste', pasteImage)
  removeFile()
  listController?.abort()
  stopTracking()
})

onMounted(() => {
  window.addEventListener('paste', pasteImage)
  sourceBatch.value = galleryIds.length ? -1 : S.batch || batchOptions.value[0]?.id || 0
  void loadSources()
})
</script>

<template>
  <section class="hs" @drop.prevent.stop="dropImage" @dragover.prevent.stop="dragOver" @dragleave="dragLeave">
    <header class="hsbar">
      <h1 class="ttl">图片放大</h1>
      <span class="hint">从左侧选择作品，或拖入图片、按 Ctrl + V 粘贴。结果另存为新作品。</span>
      <input ref="picker" type="file" hidden accept="image/png,image/jpeg,image/webp" aria-label="选择外部图片"
             :disabled="busy" @change="chooseFile" />
      <div class="grow"></div>
      <button class="file-pick" :disabled="busy" @click="picker?.click()"><Icon n="upload" />{{ source ? '更换图片' : '上传图片' }}</button>
      <button class="ghost tiny" :disabled="loading || busy" @click="loadSources()">刷新</button>
    </header>

    <div class="hsbody">
      <aside class="sources" aria-label="选择源图">
        <div class="sh">
          <b>作品</b>
          <span class="mono dim">{{ multi ? `已选 ${selection.length}/${rows.length}` : more ? `${rows.length}/${total} 张` : `${rows.length} 张` }}</span>
        </div>
        <label class="source-filter">
          <span>源图批次</span>
          <select v-model.number="sourceBatch" class="batchsel" aria-label="源图批次"
                  :title="sourceTitle + ' · 仅切换浏览范围'" :disabled="busy" @change="changeBatch">
            <option v-if="galleryIds.length" :value="-1">画廊选中 · {{ galleryIds.length }} 张</option>
            <option :value="0">全部批次</option>
            <option v-for="b in S.batches" :key="b.id" :value="b.id">{{ b.name }}{{ b.archived ? '（已归档）' : '' }}</option>
          </select>
        </label>
        <div v-if="multi" class="sh">
          <button class="ghost tiny" :disabled="busy || loading" @click="selected = new Set(rows.map(row => row.id))">全选</button>
          <button class="ghost tiny" :disabled="busy || loading" @click="selected.clear()">清空</button>
        </div>
        <div v-if="listError" class="listmsg" role="alert">{{ listError }} <button class="ghost tiny" :disabled="busy || loading" @click="loadSources(retryAppend, true)">重试</button></div>
        <div v-else-if="loading && !rows.length" class="listmsg">读取中 <span v-if="fromGallery">{{ readCount }}/{{ galleryIds.length }}</span></div>
        <div v-else-if="!rows.length" class="listmsg">当前批次还没有作品</div>
        <div :key="sourceBatch" class="thumbs scroll">
          <div v-for="im in rows" :key="im.id" class="source-item">
            <button class="thumb" :class="{ on: source?.id === im.id }" :title="`作品 #${im.id} · ${im.w}×${im.h} · ${batchNames.get(im.batch_id ?? 0) || sourceTitle}`"
                    :style="{ aspectRatio: `${im.w || 16} / ${im.h || 9}` }" :disabled="busy || loading"
                    :aria-label="`选择作品 ${im.id}`" :aria-pressed="source?.id === im.id" @click="pickSource(im)">
              <img :src="thumbOf(im.id)" loading="lazy" alt="" />
              <span class="mono">{{ im.id }}</span>
            </button>
            <input v-if="multi" v-model="selected" :value="im.id" type="checkbox" :disabled="busy || loading"
                   :aria-label="`加入二采 ${im.id}`" />
          </div>
          <button v-if="more" class="ghost tiny more" :disabled="loading || busy" @click="loadSources(true)">{{ loading ? '读取中…' : '加载更多' }}</button>
        </div>
      </aside>

      <main class="center">
        <div class="preview">
          <template v-if="source">
            <img :src="previewUrl" :class="{ local: external }" alt="源图预览" draggable="false" />
            <div class="chips">
              <span class="chip mono">{{ external ? '外部图片' : '#' + source.id }} · {{ source.w }}×{{ source.h }}</span>
              <span v-if="multi && !selected.has(source.id)" class="chip">仅预览 · 未勾选</span>
              <span v-if="planned" class="chip mono out">→ {{ planned.size[0] }}×{{ planned.size[1] }}</span>
              <span class="chip mono">{{ scaleText }} · {{ ai ? aiName(ai) : form.rounds + ' 轮' }}</span>
              <span v-if="effectiveSafe" class="chip out">安全放大</span>
            </div>
          </template>
          <div v-else-if="reading" role="status">正在读取源图…</div>
          <ImageDropArea v-else :max-mib="256" :disabled="busy" @click="picker?.click()" />
          <div v-if="dragging || (reading && source)" class="drop-cover">{{ dragging ? '松开以使用这张图片' : '正在读取源图…' }}</div>
        </div>
        <div v-if="fileError" class="srcmeta file-error" role="alert">
          <span>{{ fileError }}</span><button class="ghost tiny" @click="fileError = ''">关闭</button>
        </div>
        <div v-if="external" class="srcmeta local-info">
          <b :title="external.file.name">{{ external.file.name || '粘贴的图片' }}</b>
          <small>本机预览，提交时才上传</small>
          <button class="tiny" :disabled="busy" @click="removeFile">移除</button>
        </div>
        <div v-if="source && !ai" class="srcmeta">
          <span class="chip mono">原图 upSteps {{ srcSteps || '—' }}</span>
          <span class="chip mono">upCfg {{ srcCfg || '—' }}</span>
          <span class="chip mono">{{ srcSampler || '—' }} / {{ srcScheduler || '—' }}</span>
          <span class="hint prompt" :title="srcPrompt">提示词沿用：{{ srcPrompt }}</span>
        </div>
      </main>

      <aside class="params" aria-label="二采参数">
        <div class="pbody scroll" :inert="busy">
          <div v-if="source" class="srcinfo">
            <b v-if="external">外部图片</b>
            <b v-else>{{ multi ? `已勾选 ${selection.length} 张 · 预览` : '作品' }} #{{ source.id }}</b>
            <span class="mono">{{ source.w }} × {{ source.h }}<template v-if="planned"> → {{ planned.size[0] }} × {{ planned.size[1] }}</template></span>
            <small v-if="painting" class="hint">本机识别区域，用 Krea 2 重绘细节，再用 Kandinsky 放大。{{ external ? '不读取外部配方。' : '保留原作品。' }}</small>
            <small v-else-if="external" class="hint">仅使用外部图片的像素，不读取原图配方。</small>
            <small v-else-if="ai" class="hint">{{ multi ? '只放大勾选的图片。' : '' }}仅使用原图像素，不加载原模型、LoRA 或提示词。</small>
            <small v-else-if="multi" class="hint">点缩略图预览，勾选后才提交。各图沿用自己的模型、LoRA 和提示词，修改的参数应用到所有勾选作品。</small>
            <small v-else class="hint">后置二采会在成品图上重新编码一次，建议重绘强度 ≥ 0.3，避免细节被固化。</small>
          </div>
          <div v-else class="srcinfo empty-info">尚未选择源图</div>

          <label class="field">放大模型
            <select v-model="form.mode" aria-label="放大模型">
              <option v-for="(model, key) in upscaleModels" :key="key" :value="key">{{ model.label }}</option>
              <option value="localpaint">{{ localPaint.label }}</option>
              <option v-if="!external" value="latent">潜空间放大重绘</option>
              <option v-if="!external" value="pixel">像素放大重绘</option>
            </select>
          </label>
          <UpscaleStatus v-if="ai" :key="ai" :mode="ai === 'localpaint' ? 'kandinsky' : ai" ref="modelStatus" />
          <UpscaleStatus v-if="painting" mode="localpaint" ref="paintStatus" />
          <div :class="{ grid2: !ai }">
            <label class="field">{{ ai ? '放大倍率或长边' : '每轮倍率' }}
              <select v-model.number="outputChoice" :aria-label="ai ? '放大倍率或长边' : '每轮倍率'" :disabled="!source">
                <option :value="1.25">×1.25</option>
                <option :value="1.35">×1.35</option>
                <option :value="1.5">×1.5</option>
                <option :value="1.75">×1.75</option>
                <option :value="2">×2.0</option>
                <option v-if="ai === 'kandinsky' || painting" :value="4">×4.0</option>
                <optgroup v-if="ai" label="按长边 · 保持比例">
                  <option :value="4096">长边 4096 px · 4K</option>
                  <option :value="8192">长边 8192 px · 8K</option>
                  <option v-if="over8K" :value="15360">长边 15360 px · 16K UHD</option>
                  <option v-if="over8K" :value="16384">长边 16384 px · 16K</option>
                </optgroup>
              </select>
            </label>
            <label v-if="!ai" class="field">轮次
              <select v-model.number="form.rounds" :disabled="!source" @change="autoRound = false">
                <option :value="1">1 轮（推荐）</option>
                <option :value="2" :disabled="anySafe">2 轮（更慢）</option>
              </select>
            </label>
          </div>

          <label v-if="ai && source" class="row hint">
            <input v-model="over8K" type="checkbox" />允许本次超过 8K（耗时较长）
          </label>
          <section v-if="painting" class="paint-box" aria-label="本地精绘设置">
            <div class="row"><strong>精绘区域</strong><div class="grow"></div>
              <button type="button" class="ghost tiny" @click="Object.assign(paint, defaults)">恢复默认</button>
            </div>
            <div class="paint-parts">
              <label v-for="k in paintParts" :key="k"><input v-model="paint[k]" type="checkbox" />{{ paintZones[k] }}</label>
            </div>
            <label class="row"><input v-model="paint.protect" type="checkbox" />保护背景和虚化区域</label>
            <small v-if="!validParts" role="alert">至少勾选一个区域，或关闭保护以精绘场景。</small>
            <div class="grid2">
              <label class="field"><span>精绘强度 <b class="mono">{{ paint.strength }}%</b></span>
                <input v-model.number="paint.strength" type="range" min="10" max="50" aria-label="精绘强度" />
              </label>
              <label class="field"><span>小波校色 <b class="mono">{{ paint.color }}%</b></span>
                <input v-model.number="paint.color" type="range" min="0" max="100" aria-label="小波校色" />
              </label>
            </div>
            <label v-if="paint.eyes" class="field">
              <span>虹膜微距 <b class="mono">{{ paint.micro ? paint.micro + '%' : '关闭' }}</b></span>
              <input v-model.number="paint.micro" type="range" min="0" max="100" aria-label="虹膜微距"
                :disabled="!multi && !!planned && Math.max(...planned.size) < 4096" />
              <small class="hint">长边 ≥ 4096 时在原寸补绘虹膜纤维，瞳孔不清晰的眼睛会跳过。</small>
            </label>
            <label class="field">精绘 LoRA
              <select v-model="paintLoras" aria-label="精绘 LoRA">
                <option v-if="!external" value="source">{{ multi ? '逐图沿用实际挂载' : '沿用原图 · ' + sourceLoraCount + ' 个' }}</option>
                <option value="batch">使用目标批次的固定挂载</option>
                <option value="none">不使用 LoRA</option>
              </select>
            </label>
            <label v-if="showAdv" class="field">补充细节（可选）
              <input v-model="paint.hint" maxlength="400" placeholder="如：fine jade engravings" />
            </label>
          </section>
          <SeedVR2Color v-if="ai === 'seedvr2'" :key="colorBatch" :settings="colors"
                        :save="saveColor" :disabled="loadingColors" />
          <label v-if="multi && !ai" class="row hint">
            <input v-model="inheritStrength" type="checkbox" /> 逐图沿用重绘强度，缺省用 0.42
          </label>
          <label v-if="!ai" class="field">首轮重绘强度 <span class="mono val">{{ currentStrength.toFixed(2) }}{{ inheritStrength ? '（预览图）' : '' }}</span>
            <input :value="currentStrength" @input="setStrength" type="range" min="0.2" max="0.6" step="0.01" aria-label="首轮重绘强度" :disabled="!source" />
            <small class="hint">{{ multi ? '拖动后统一设置。' : '建议 0.40–0.50。' }}<template v-if="form.rounds === 2">二轮自动用 {{ secondDenoise.toFixed(2) }}。</template></small>
          </label>

          <div class="estimate" :class="{ warn: blocked.length }">
            <span>{{ multi ? '预览图输出' : '预计输出' }}</span>
            <b class="mono">{{ planned ? `${planned.size[0]} × ${planned.size[1]}` : planning ? '计算中…' : '—' }}</b>
            <small v-if="autoRound && form.rounds === 1" class="hint warnline">安全分辨率放大只支持 1 轮，已自动切回 1 轮。</small>
            <template v-if="planned">
              <small v-if="ai && (form.longEdge || (planned.tiles ?? 0) > 1)" class="hint scale-info">
                {{ multi ? '预览图' : '实际倍率' }} {{ scaleText }}<template v-if="(planned.tiles ?? 0) > 1"> · AI 分块 {{ planned.tiles }} 块</template>
              </small>
              <small v-else-if="ai === 'kandinsky'" class="hint">原生 ×{{ form.scale > 2 ? 4 : 2 }} 放大{{ form.scale < 2 ? '，再缩放到目标尺寸' : '' }}。</small>
              <small v-if="planned.targets.length > 1" class="hint">{{ planned.targets.map(t => `${t.w}×${t.h}`).join(' → ') }}</small>
              <small v-if="ai && (planned.tiles ?? 0) > 1" class="hint warnline">超大图需逐块处理，耗时更长，请预留足够的磁盘空间。</small>
              <small v-else-if="bigOutFull" class="hint warnline">{{ ai ? '大尺寸放大需要更多显存，显存不足时请降低倍率。' : '整幅重采样需要更多显存，建议使用安全分辨率放大。' }}</small>
              <small v-else-if="effectiveSafe" class="hint warnline">先按 {{ planned.sample[0] }}×{{ planned.sample[1] }} 重采样，再用 Lanczos 放大到目标尺寸（固定 1 轮）。</small>
            </template>
            <small v-else-if="source && planErrors.has(source.id)" class="hint warnline">{{ planErrors.get(source.id) }}</small>
          </div>

          <button v-if="ai !== 'kandinsky'" class="advtoggle" :aria-expanded="showAdv" @click="showAdv = !showAdv">{{ showAdv ? '收起高级选项' : painting ? '高级选项（补充细节、种子）' : ai ? '高级选项（种子）' : '高级选项（步数、CFG、采样器、种子）' }}</button>

          <template v-if="showAdv && !ai">
            <div class="grid2">
              <label class="field">步数
                <input v-model="form.steps" type="number" min="4" max="40" step="1" :disabled="!source"
                       :placeholder="inheritLabel(String(srcSteps || ''))" />
              </label>
              <label class="field">CFG
                <input v-model="form.cfg" type="number" min="0" max="30" step="0.1" :disabled="!source"
                       :placeholder="inheritLabel(srcCfg)" />
              </label>
            </div>
            <SearchSelect v-model="form.sampler" label="采样器" ckey="upSampler" :disabled="!source"
                          :options="['', ...samplerOptions]" :stale="S.caps.stale" :labels="{ '': inheritLabel(srcSampler) }" />
            <SearchSelect v-model="form.scheduler" label="调度器" ckey="upScheduler" :disabled="!source"
                          :options="['', ...schedulerOptions]" :stale="S.caps.stale" :labels="{ '': inheritLabel(srcScheduler) }" />
            <label class="field">大图处理
              <select v-model="form.large" :disabled="!source">
                <option value="safe">安全分辨率放大（推荐）</option>
                <option value="full">原尺寸重采样（显存占用较高）</option>
              </select>
            </label>
          </template>
          <div v-if="showAdv && ai !== 'kandinsky'" class="field">种子
            <div class="row">
              <button class="ghost tiny" :class="{ on: form.seedMode === 'keep' }" :aria-pressed="form.seedMode === 'keep'" @click="form.seedMode = 'keep'">{{ external ? '默认 0' : '沿用' }}</button>
              <button class="ghost tiny" :class="{ on: form.seedMode === 'new' }" :aria-pressed="form.seedMode === 'new'" @click="form.seedMode = 'new'">随机</button>
              <button class="ghost tiny" :class="{ on: form.seedMode === 'fixed' }" :aria-pressed="form.seedMode === 'fixed'" @click="form.seedMode = 'fixed'">固定</button>
              <input v-model="form.seed" class="seedin" type="number" min="0" step="1" placeholder="种子" :disabled="form.seedMode !== 'fixed'" />
            </div>
          </div>

          <label class="field">目标批次（二采结果存放处）
            <select v-model.number="form.batch" aria-label="放大目标批次" :disabled="!source || busy" @change="targetPinned = true">
              <option v-for="b in targetBatches" :key="b.id" :value="b.id">{{ b.name }}</option>
            </select>
          </label>
        </div>

        <div class="pfoot scroll">
          <div v-if="blocked.length && !planning" class="notice err" role="alert">
            <span>{{ external ? '外部图片无法提交' : blocked.length + ' 张无法提交 · #' + blocked[0]?.id }} {{ planErrors.get(blocked[0]!.id) }}</span>
            <div class="row">
              <button class="ghost tiny" @click="replan++">重新计算</button>
              <button v-if="multi" class="ghost tiny" @click="dropInvalid">取消勾选异常作品</button>
            </div>
          </div>
          <div v-if="activeTask || queuedTracked" class="liveprog" role="status" aria-live="polite">
            <div class="lp-head">
              <span class="lp-dot" aria-hidden="true"></span>
              <b>{{ queuedTracked ? '排队中' : '正在生成' }}</b>
              <span class="mono lp-id">#{{ (activeTask || queuedTracked)?.id }}</span>
              <span v-if="activeTask && !queuedTracked" class="lp-name">{{ activeTask.name }}</span>
            </div>
            <div class="lp-bar" :class="{ indet: !queuedTracked && stepPct === null }" role="progressbar"
                 :aria-valuenow="stepPct ?? undefined" aria-valuemin="0" aria-valuemax="100">
              <i v-if="queuedTracked || stepPct === null"></i><i v-else :style="{ width: stepPct + '%' }"></i>
            </div>
            <div class="lp-foot mono">
              <template v-if="queuedTracked">
                <span>{{ S.stat.current ? `前方 #${S.stat.current} 正在生成，轮到后自动开始` : '等待调度…' }}</span>
              </template>
              <template v-else>
                <span>{{ stageText }}</span>
                <span class="lp-num">{{ stepPct !== null ? stepPct + '% · ' : '' }}{{ S.stat.elapsed }}s</span>
              </template>
            </div>
          </div>
          <div v-if="notice" class="notice" :class="notice.kind" role="status">
            <span>{{ notice.text }}</span>
            <div class="row">
              <button v-if="notice.batch" class="ghost tiny" @click="gotoQueue">去任务中心</button>
              <button v-if="notice.batch" class="ghost tiny" @click="gotoGallery">去作品画廊</button>
            </div>
          </div>
          <div v-if="progress" role="status" class="hint mono">{{ progress }}</div>
          <details v-if="failures.length" class="failures">
            <summary>查看异常详情（{{ failures.length }}）</summary>
            <div v-for="(failure, index) in failures" :key="index">{{ failure }}</div>
          </details>
          <span v-if="source && !batchOptions.length" class="hint">请先创建可用的目标批次。</span>
          <button class="primary submit" :disabled="!canSubmit" @click="$event.detail < 2 && submit()">
            {{ busy ? submitProgress : (painting ? '开始原画精绘' : ai ? aiName(ai) + ' 放大' : '开始二采') + (multi ? ` · ${selection.length} 张` : '') }}
          </button>
          <p v-if="!notice" class="hint foot-hint">{{ painting ? '全程本机处理。强度越高，五官和纹理变化越大。结果另存为新作品。' : ai ? '保留原图，放大结果按目标批次的配方混淆设置保存。' : '保留原图并生成新作品。模型、LoRA 和提示词沿用原图。' }}</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.hs{grid-column:2;grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas);font-size:var(--fs-body)}
.hsbar{display:flex;align-items:center;gap:var(--sp3);padding:var(--sp2) var(--sp3);background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:none;min-width:0}
.hsbar .ttl{margin:0;font-size:var(--fs-section);font-weight:600;color:var(--text-primary);white-space:nowrap}
.hsbar .hint{font-size:var(--fs-card);color:var(--text-secondary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hsbar .grow{flex:1}
.source-filter{display:grid;gap:var(--sp1);padding:var(--sp2) var(--sp2) 0;flex:none;
  font-size:var(--fs-hint);color:var(--text-secondary);grid-template-columns:minmax(0,1fr)}
.batchsel{width:100%;min-width:0;text-overflow:ellipsis;font-size:var(--fs-card)}
.hsbar button{flex:none;white-space:nowrap}
.hsbody{flex:1;min-height:0;display:grid;grid-template-columns:clamp(150px,11vw,200px) minmax(0,1fr) clamp(286px,21vw,330px)}

.sources{display:flex;flex-direction:column;min-height:0;min-width:0;background:var(--bg-surface);border-right:1px solid var(--border-subtle)}
.sh{display:flex;align-items:center;justify-content:space-between;padding:var(--sp2) var(--sp3);font-size:var(--fs-card);
  color:var(--text-secondary);border-bottom:1px solid var(--border-subtle);flex:none}
.listmsg{padding:var(--sp4) var(--sp3);color:var(--text-secondary);font-size:var(--fs-card);display:flex;flex-wrap:wrap;gap:var(--sp2);align-items:center}
.thumbs{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:var(--sp2);align-items:stretch;padding:var(--sp2)}
.thumb{position:relative;display:block;flex:none;width:100%;height:auto;aspect-ratio:16/9;padding:0;border:1px solid var(--border-subtle);
  background:var(--bg-app);border-radius:var(--r-sm);overflow:hidden;cursor:pointer;min-width:0;line-height:0}
.thumb img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
.thumb span{line-height:1.5;position:absolute;left:4px;bottom:4px;font-size:var(--fs-hint);padding:0 4px;border-radius:2px;background:#000000b0;color:#fff}
.source-item{position:relative;flex:none}
.source-item input{position:absolute;top:6px;left:6px;width:18px;height:18px;cursor:pointer;accent-color:var(--accent)}
.more,.pbody>:deep(.ss),.submit{flex:none}
.listmsg,.notice,.failures{overflow-wrap:anywhere}
.listmsg{max-height:30%;overflow:auto}
.failures{font-size:var(--fs-card);color:var(--danger)}
.failures summary{cursor:pointer}
.thumb:hover{border-color:var(--border-selected)}
.thumb.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}

.center{display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.preview{position:relative;flex:1;min-height:0;display:flex;align-items:center;justify-content:center;padding:14px;overflow:hidden}
.preview img{max-width:100%;max-height:100%;display:block;box-shadow:0 0 0 1px var(--border-subtle);-webkit-user-drag:none}
.preview .chips{position:absolute;left:18px;bottom:18px;display:flex;gap:var(--sp1);flex-wrap:wrap}
.chip{padding:1px 6px;border:1px solid var(--border-subtle);border-radius:3px;color:var(--text-secondary);
  background:color-mix(in srgb, var(--bg-surface) 78%, transparent);white-space:nowrap;font-size:var(--fs-hint)}
.chip.out{color:var(--text-primary);border-color:var(--border-selected)}
.drop-cover{position:absolute;inset:var(--sp3);pointer-events:none;display:flex;align-items:center;justify-content:center;
  color:var(--text-primary);background:color-mix(in srgb,var(--bg-app) 91%,transparent);
  border:1px dashed var(--accent);border-radius:var(--r-md)}
.preview img.local{background:white}
.local-info b{font-size:var(--fs-card);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.local-info small{color:var(--text-secondary);font-size:var(--fs-hint)}
.file-error{font-size:var(--fs-card);color:var(--warning)}
.srcmeta button{margin-left:auto}
.srcmeta{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap;padding:var(--sp2) var(--sp3);flex:none;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);min-width:0}
.srcmeta .prompt{color:var(--text-group);font-size:var(--fs-hint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:42ch}

.params{display:flex;flex-direction:column;min-height:0;overflow:hidden;
  background:var(--bg-surface);border-left:1px solid var(--border-subtle);min-width:0}
.pbody{flex:1;min-height:0;overflow:auto;padding:var(--sp3);display:flex;flex-direction:column;gap:var(--sp3)}
.pfoot{flex:none;max-height:50%;overflow:auto;padding:var(--sp2) var(--sp3) var(--sp3);border-top:1px solid var(--border-subtle);background:var(--bg-surface);
  display:flex;flex-direction:column;gap:var(--sp2)}
.srcinfo{display:flex;flex-direction:column;gap:2px;padding:var(--sp2);background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--r-sm)}
.srcinfo b{font-weight:600;color:var(--text-primary);font-size:var(--fs-card)}
.srcinfo .mono{font-size:var(--fs-hint);color:var(--text-secondary)}
.srcinfo .hint{font-size:var(--fs-hint);color:var(--text-group);overflow-wrap:anywhere;line-height:1.45}
.srcinfo.empty-info{color:var(--text-group)}
.paint-box{display:grid;gap:var(--sp2);padding:var(--sp2);border-radius:var(--r-sm);border:1px solid var(--border-subtle);background:var(--bg-elevated);font-size:var(--fs-card)}
.paint-box b,.paint-box small{color:var(--accent)}
.paint-parts{display:grid;grid-template-columns:repeat(4,1fr);gap:4px}
.paint-parts label{display:flex;gap:4px;align-items:center;cursor:pointer;white-space:nowrap}
.paint-box input[type=range],.paint-box input[type=checkbox]{margin:0;accent-color:var(--accent)}
.field{display:flex;flex-direction:column;gap:4px;font-size:var(--fs-label);color:var(--text-secondary);min-width:0}
.field input,.field select{width:100%;min-width:0}
.field .hint{font-size:var(--fs-hint);color:var(--text-group);line-height:1.45}
.field .val{color:var(--text-primary);font-size:var(--fs-hint);margin-left:6px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp2)}
.row{display:flex;align-items:center;gap:var(--sp1);flex-wrap:wrap}
.row .on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.seedin{width:96px;flex:1 1 72px;min-width:0}
.advtoggle{align-self:flex-start;background:transparent;border:0;box-shadow:none;color:var(--text-secondary);
  padding:0;height:auto;font-size:var(--fs-card);text-decoration:underline;text-underline-offset:2px}
.advtoggle:hover{color:var(--text-primary);background:transparent}
.estimate{display:grid;grid-template-columns:auto 1fr;gap:2px var(--sp2);align-items:baseline;padding:var(--sp2);
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);background:var(--bg-app);font-size:var(--fs-card);color:var(--text-secondary)}
.estimate b{color:var(--text-primary);font-weight:600}
.estimate .hint{grid-column:1/-1;font-size:var(--fs-hint);color:var(--text-group)}
.estimate .hint.warnline{color:var(--warning)}
.estimate.warn{border-color:var(--danger)}
.estimate.warn b{color:var(--danger)}
.liveprog{display:flex;flex-direction:column;gap:6px;padding:8px;border:1px solid var(--border-subtle);
  border-radius:var(--r-sm);background:var(--bg-app);min-width:0}
.lp-head{display:flex;align-items:center;gap:6px;min-width:0;font-size:var(--fs-card);color:var(--text-primary)}
.lp-head b{font-weight:600;flex:none}
.lp-dot{width:6px;height:6px;border-radius:50%;background:var(--accent);flex:none;animation:lpd 1.6s ease-in-out infinite}
.lp-id{flex:none;font-size:var(--fs-hint);color:var(--text-secondary)}
.lp-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-group);font-size:var(--fs-hint)}
.lp-bar{position:relative;height:4px;border-radius:2px;background:var(--bg-input);overflow:hidden}
.lp-bar i{display:block;height:100%;background:var(--accent);transition:width .25s var(--ease)}
.lp-bar.indet i{position:absolute;top:0;left:0;width:35%;animation:lpindet 1.25s ease-in-out infinite}
.lp-foot{display:flex;justify-content:space-between;gap:8px;min-width:0;font-size:var(--fs-hint);color:var(--text-secondary)}
.lp-foot>span:first-child{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lp-num{flex:none;color:var(--text-primary)}
@keyframes lpindet{0%{left:-35%}100%{left:100%}}
@keyframes lpd{0%,100%{opacity:1}50%{opacity:.35}}
.notice{display:flex;flex-direction:column;gap:var(--sp1);padding:var(--sp2);border-radius:var(--r-sm);font-size:var(--fs-card);
  border:1px solid var(--border-default);background:var(--bg-app);color:var(--text-secondary);overflow-wrap:anywhere}
.notice.ok{border-left:2px solid var(--accent);color:var(--text-primary)}
.notice.err{border-left:2px solid var(--danger);color:var(--danger)}
.submit{width:100%;height:calc(36px * var(--ui-scale));font-size:var(--fs-body);font-weight:600;flex:none}
.foot-hint{font-size:var(--fs-hint);color:var(--text-group);line-height:1.5;margin:0}
@media(max-height:700px){.hsbar .hint{display:none}}
</style>
