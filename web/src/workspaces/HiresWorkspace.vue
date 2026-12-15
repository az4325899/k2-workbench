<script setup lang="ts">
// 二采放大：对已完成作品做后置二采（放大后重新采样），不重跑首采、不改提示词
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import SearchSelect from '../components/SearchSelect.vue'
import Icon from '../components/Icon.vue'
import { api, ApiError, type ImageRow } from '../api'
import { S, say, openBatchTasks, refresh } from '../stores/useApp'
import { P } from '../stores/useProgress'

const rows = ref<ImageRow[]>([])
const loading = ref(false)
const listError = ref('')
const sourceBatch = ref(0)
const source = ref<ImageRow | null>(null)
const busy = ref(false)
const showAdv = ref(false)
const notice = ref<{ kind: 'ok' | 'err'; text: string; batch?: number } | null>(null)

const form = reactive({
  scale: 1.35,
  rounds: 1,
  denoise: 0.42,
  steps: '' as string,
  cfg: '' as string,
  sampler: '',
  scheduler: '',
  seedMode: 'keep' as 'keep' | 'new' | 'fixed',
  seed: '',
  mode: 'latent' as 'latent' | 'pixel',
  large: 'safe' as 'safe' | 'full',
  batch: 0,
})

const batchOptions = computed(() => S.batches.filter(b => !b.archived))
const targetBatches = computed(() => S.batches.filter(b => !b.archived || b.id === form.batch))
const snap = computed(() => readSnapshot(source.value))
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
const fromGallery = computed(() => !sourceBatch.value && !!galleryIds.length)
const multi = computed(() => fromGallery.value && galleryIds.length > 1)
const selected = ref(new Set<number>())
const readCount = ref(0)
let galleryLoaded = false
const selection = computed(() => multi.value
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

function readSnapshot(row: ImageRow | null) {
  try { return JSON.parse(row?.snapshot || '{}') || {} } catch { return {} }
}
function sourceDenoise(row: ImageRow) {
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
  return String(t.name || '').startsWith('后置二采')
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
      if (!fromGallery.value && rows.value.length <= 50 && sourceBatch.value === batch && !loading.value && !busy.value) {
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
const activeGraph = computed<Record<string, any>>(() => {
  try { return JSON.parse(activeTask.value?.snapshot || '{}').workflow || {} } catch { return {} }
})
const progressMatch = computed(() => !!(S.stat.prompt_id && P.pid === S.stat.prompt_id))
const stepTotal = computed(() => progressMatch.value && P.total > 0 ? P.total : 0)
const stepValue = computed(() => stepTotal.value ? Math.min(P.step, stepTotal.value) : 0)
const stepPct = computed<number | null>(() => stepTotal.value ? Math.round(stepValue.value / stepTotal.value * 100) : null)
const activeClass = computed(() => String(activeGraph.value[P.node]?.class_type || ''))
const stageText = computed(() => {
  const ct = activeClass.value
  const step = stepTotal.value ? `采样 ${stepValue.value}/${stepTotal.value}` : ''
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
const blocked = computed(() => selection.value.filter(item => planErrors.value.has(item.id)))
const canSubmit = computed(() => !loading.value && !planning.value && !busy.value
  && batchOptions.value.some(batch => batch.id === form.batch)
  && selection.value.length > 0 && selection.value.every(row => plans.value.has(row.id)))
const effectiveSafe = computed(() => !!planned.value?.safe)
const anySafe = computed(() => selection.value.some(row => plans.value.get(row.id)?.safe))
const bigOutFull = computed(() => {
  const size = planned.value?.size
  return !!size && form.large === 'full' && (Math.max(...size) > 2880 || size[0] * size[1] > 4200000)
})
const replan = ref(0)
const candidates = computed(() => multi.value ? rows.value : source.value ? [source.value] : [])
watch([candidates, () => form.scale, () => form.rounds, () => form.mode, () => form.large, replan],
  async (_, __, onCleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    onCleanup(() => controller.abort())
    plans.value.clear()
    planErrors.value.clear()
    planning.value = !!candidates.value.length
    if (!planning.value) return
    const requests = new Map<string, Promise<Plan>>()
    const { scale, rounds, mode, large } = form
    const results = await mapLimited(candidates.value, async row => {
      const input = { width: row.w, height: row.h, scale, rounds, mode, large, upMax: Number(readSnapshot(row).upPassMax) || 4096 }
      const key = JSON.stringify(input)
      if (!requests.has(key)) requests.set(key, api.hiresPlan(input, signal))
      try {
        const plan = await requests.get(key)!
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
  if (form.large === 'safe' && form.rounds === 2 &&
      items.some(row => planErrors.value.get(row.id)?.includes('安全分辨率'))) {
    autoRound.value = true
    form.rounds = 1
  }
})
watch([() => form.scale, () => form.mode, () => form.large], () => { autoRound.value = false })

/* ---------------- 来源：独立选择或画廊指定作品列表 ---------------- */
async function loadGalleryRow(id: number): Promise<ImageRow> {
  const [detail, snap] = await Promise.all([api.imageDetail(id), api.imageSnapshot(id)])
  if (detail.image?.id !== id) throw new Error('作品编号不匹配')
  return { ...detail.image, name: detail.task?.name || '', prompt: detail.prompts?.final || '',
           snapshot: snap.snapshot, loras: JSON.stringify(detail.loras || []) }
}

async function loadSources(append = false) {
  const epoch = ++listRequest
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
      const previous = source.value
      const current = rows.value.find(row => row.id === previous?.id) || rows.value[0]
      // 刷新或切回画廊时保留勾选状态，防止重新选中已跳过或已提交的作品。
      selected.value = new Set(rows.value.filter(row => !galleryLoaded || selected.value.has(row.id)).map(row => row.id))
      if (rows.value.length) galleryLoaded = true
      if (current && !previous) pickSource(current, true)
      else source.value = current || null
      return
    }
    if (!batch) return
    const res = await api.images(batch, { limit: 50, offset: append ? rows.value.length : 0 })
    if (stale()) return
    const old = new Set(rows.value.map(row => row.id))
    rows.value = append ? [...rows.value, ...res.items.filter(row => !old.has(row.id))] : res.items
    more.value = !!res.has_more
    if (source.value) source.value = rows.value.find(row => row.id === source.value?.id) || null
  } catch (e) {
    if (!stale()) listError.value = (e as Error).message || '读取作品失败'
  } finally {
    if (!stale()) loading.value = false
  }
}

function thumbOf(id: number) { return `/api/thumb?id=${id}&w=240` }

function pickSource(row: ImageRow, reset = false) {
  if (busy.value || (!reset && (loading.value || source.value?.id === row.id))) return
  source.value = row
  if (multi.value && !reset) return
  form.scale = 1.35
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
  form.mode = 'latent'
  form.large = 'safe'
  const valid = (id: number) => batchOptions.value.some(b => b.id === id)
  const same = !multi.value || rows.value.every(item => item.batch_id === row.batch_id)
  form.batch = same && row.batch_id && valid(row.batch_id)
    ? row.batch_id
    : valid(S.batch) ? S.batch : batchOptions.value[0]?.id || 0
}
function changeBatch() {
  source.value = null
  rows.value = []
  more.value = false
  void loadSources()
}
function dropInvalid() {
  for (const row of blocked.value) selected.value.delete(row.id)
  const next = selection.value[0]
  if (next) pickSource(next)
}

function setStrength(event: Event) {
  inheritStrength.value = false
  form.denoise = Number((event.target as HTMLInputElement).value)
}

async function submit() {
  if (!canSubmit.value) return
  const payload: Parameters<typeof api.hires>[1] = {
    scale: form.scale, rounds: form.rounds,
    mode: form.mode, large: form.large, seedMode: form.seedMode, batch: form.batch,
  }
  if (String(form.steps).trim() !== '') {
    const v = Number(form.steps)
    if (!Number.isInteger(v) || v < 4 || v > 40) { notice.value = { kind: 'err', text: '步数需为 4–40 的整数，留空沿用原图' }; return }
    payload.steps = v
  }
  if (String(form.cfg).trim() !== '') {
    const v = Number(form.cfg)
    if (!Number.isFinite(v) || v < 0 || v > 30) { notice.value = { kind: 'err', text: 'CFG 需为 0–30，留空沿用原图' }; return }
    payload.cfg = v
  }
  if (form.sampler.trim()) payload.sampler = form.sampler.trim()
  if (form.scheduler.trim()) payload.scheduler = form.scheduler.trim()
  if (form.seedMode === 'fixed') {
    const v = Number(String(form.seed).trim())
    if (String(form.seed).trim() === '' || !Number.isSafeInteger(v) || v < 0) {
      notice.value = { kind: 'err', text: '固定种子应为 0 至 9007199254740991 的整数' }; return
    }
    payload.seed = v
  }
  // 固定本次选择和参数。每张图只生成一次，只把真正新增的任务一次性加入队列。
  const batch = form.batch
  const jobs = selection.value.map(row => ({
    id: row.id, payload: { ...payload, denoise: inheritStrength.value ? sourceDenoise(row) : Number(form.denoise) },
  }))
  busy.value = true
  stopTracking()
  notice.value = null
  failures.value = []
  const created = new Set<number>()
  const existing = new Set<number>()
  const errors: string[] = []
  const failedIds = new Set<number>()
  try {
    for (const [index, job] of jobs.entries()) {
      submitProgress.value = `提交中 ${index + 1}/${jobs.length}`
      try {
        const result = await api.hires(job.id, job.payload)
        if (!result.tasks.length && !result.existing.length) throw new Error('未返回任务编号')
        for (const id of result.tasks) created.add(id)
        for (const id of result.existing) existing.add(id)
      } catch (err) {
        failedIds.add(job.id)
        errors.push(`作品 #${job.id} · ${(err as Error).message}`)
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

onUnmounted(() => { disposed = true; stopTracking() })

onMounted(() => {
  sourceBatch.value = galleryIds.length ? 0 : batchOptions.value.find(b => b.id === S.batch)?.id || batchOptions.value[0]?.id || 0
  void loadSources()
})
</script>

<template>
  <section class="hs">
    <header class="hsbar">
      <h1 class="ttl">二采放大</h1>
      <span class="hint">对已完成作品做后置二采，放大后重新采样，保留首采结果和提示词。</span>
      <div class="grow"></div>
      <label class="mono dim">源图批次</label>
      <select v-model.number="sourceBatch" class="batchsel" aria-label="源图批次" :disabled="busy" @change="changeBatch">
        <option v-if="galleryIds.length" :value="0">画廊选中 · {{ galleryIds.length }} 张</option>
        <option v-for="b in batchOptions" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <button class="ghost tiny" :disabled="loading || busy || (!sourceBatch && !fromGallery)" @click="loadSources()">刷新</button>
    </header>

    <div class="hsbody">
      <aside class="sources" aria-label="选择源图">
        <div class="sh">
          <b>作品</b>
          <span class="mono dim">{{ multi ? `已选 ${selection.length}/${rows.length}` : `${rows.length} 张` }}</span>
        </div>
        <div v-if="multi" class="sh">
          <button class="ghost tiny" :disabled="busy || loading" @click="selected = new Set(rows.map(row => row.id))">全选</button>
          <button class="ghost tiny" :disabled="busy || loading" @click="selected.clear()">清空</button>
        </div>
        <div v-if="listError" class="listmsg" role="alert">{{ listError }} <button class="ghost tiny" :disabled="busy || loading" @click="loadSources()">重试</button></div>
        <div v-else-if="loading && !rows.length" class="listmsg">读取中 <span v-if="fromGallery">{{ readCount }}/{{ galleryIds.length }}</span></div>
        <div v-else-if="!rows.length" class="listmsg">当前批次还没有作品</div>
        <div class="thumbs scroll">
          <div v-for="im in rows" :key="im.id" class="source-item">
            <button class="thumb" :class="{ on: source?.id === im.id }" :title="`作品 #${im.id} · ${im.w}×${im.h}`"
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
            <img :src="`/api/full?id=${source.id}`" alt="源图预览" draggable="false" />
            <div class="chips">
              <span class="chip mono">#{{ source.id }} · {{ source.w }}×{{ source.h }}</span>
              <span v-if="multi && !selected.has(source.id)" class="chip">仅预览 · 未勾选</span>
              <span v-if="planned" class="chip mono out">→ {{ planned.size[0] }}×{{ planned.size[1] }}</span>
              <span class="chip mono">×{{ form.scale }} · {{ form.rounds }} 轮</span>
              <span v-if="effectiveSafe" class="chip out">安全放大</span>
            </div>
          </template>
          <div v-else class="empty">
            <Icon n="expand" :s="30" />
            <b>从左侧选择一张成品开始二采</b>
            <span class="hint">放大成品图并重新采样，保留原图和新作品。</span>
          </div>
        </div>
        <div v-if="source" class="srcmeta">
          <span class="chip mono">原图 upSteps {{ srcSteps || '—' }}</span>
          <span class="chip mono">upCfg {{ srcCfg || '—' }}</span>
          <span class="chip mono">{{ srcSampler || '—' }} / {{ srcScheduler || '—' }}</span>
          <span class="hint prompt" :title="srcPrompt">提示词沿用：{{ srcPrompt }}</span>
        </div>
      </main>

      <aside class="params" aria-label="二采参数">
        <div class="pbody scroll" :inert="busy">
          <div v-if="source" class="srcinfo">
            <b>{{ multi ? `已勾选 ${selection.length} 张 · 预览` : '作品' }} #{{ source.id }}</b>
            <span class="mono">{{ source.w }} × {{ source.h }}<template v-if="planned"> → {{ planned.size[0] }} × {{ planned.size[1] }}</template></span>
            <small v-if="multi" class="hint">点缩略图预览，勾选后才提交。各图沿用自己的模型、LoRA 和提示词，修改的参数应用到所有勾选作品。</small>
            <small v-else class="hint">后置二采会在成品图上重新编码一次，建议重绘强度 ≥ 0.3，避免细节被固化。</small>
          </div>
          <div v-else class="srcinfo empty-info">尚未选择源图</div>

          <div class="grid2">
            <label class="field">每轮倍率
              <select v-model.number="form.scale" :disabled="!source">
                <option :value="1.25">×1.25</option>
                <option :value="1.35">×1.35</option>
                <option :value="1.5">×1.5</option>
                <option :value="1.75">×1.75</option>
                <option :value="2">×2.0</option>
              </select>
            </label>
            <label class="field">轮次
              <select v-model.number="form.rounds" :disabled="!source" @change="autoRound = false">
                <option :value="1">1 轮（推荐）</option>
                <option :value="2" :disabled="anySafe">2 轮（更慢）</option>
              </select>
            </label>
          </div>

          <label v-if="multi" class="row hint">
            <input v-model="inheritStrength" type="checkbox" /> 逐图沿用重绘强度，缺省用 0.42
          </label>
          <label class="field">首轮重绘强度 <span class="mono val">{{ currentStrength.toFixed(2) }}{{ inheritStrength ? '（预览图）' : '' }}</span>
            <input :value="currentStrength" @input="setStrength" type="range" min="0.2" max="0.6" step="0.01" aria-label="首轮重绘强度" :disabled="!source" />
            <small class="hint">{{ multi ? '拖动后统一设置。' : '建议 0.40–0.50。' }}<template v-if="form.rounds === 2">二轮自动用 {{ secondDenoise.toFixed(2) }}。</template></small>
          </label>

          <div class="estimate" :class="{ warn: blocked.length }">
            <span>{{ multi ? '预览图输出' : '预计输出' }}</span>
            <b class="mono">{{ planned ? `${planned.size[0]} × ${planned.size[1]}` : planning ? '计算中…' : '—' }}</b>
            <small v-if="autoRound && form.rounds === 1" class="hint warnline">安全分辨率放大只支持 1 轮，已自动切回 1 轮。</small>
            <template v-if="planned">
              <small v-if="planned.targets.length > 1" class="hint">{{ planned.targets.map(t => `${t.w}×${t.h}`).join(' → ') }}</small>
              <small v-if="bigOutFull" class="hint warnline">整幅重采样需要更多显存，建议使用安全分辨率放大。</small>
              <small v-else-if="effectiveSafe" class="hint warnline">先按 {{ planned.sample[0] }}×{{ planned.sample[1] }} 重采样，再用 Lanczos 放大到目标尺寸（固定 1 轮）。</small>
            </template>
            <small v-else-if="source && planErrors.has(source.id)" class="hint warnline">{{ planErrors.get(source.id) }}</small>
          </div>

          <button class="advtoggle" :aria-expanded="showAdv" @click="showAdv = !showAdv">{{ showAdv ? '收起高级选项' : '高级选项（步数、CFG、采样器、种子、模式）' }}</button>

          <template v-if="showAdv">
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
            <div class="grid2">
              <label class="field">放大模式
                <select v-model="form.mode" :disabled="!source">
                  <option value="latent">latent（推荐）</option>
                  <option value="pixel">像素放大</option>
                </select>
              </label>
              <div class="field">种子
                <div class="row">
                  <button class="ghost tiny" :class="{ on: form.seedMode === 'keep' }" :aria-pressed="form.seedMode === 'keep'" @click="form.seedMode = 'keep'">沿用</button>
                  <button class="ghost tiny" :class="{ on: form.seedMode === 'new' }" :aria-pressed="form.seedMode === 'new'" @click="form.seedMode = 'new'">随机</button>
                  <button class="ghost tiny" :class="{ on: form.seedMode === 'fixed' }" :aria-pressed="form.seedMode === 'fixed'" @click="form.seedMode = 'fixed'">固定</button>
                  <input v-model="form.seed" class="seedin" type="number" min="0" step="1" placeholder="种子" :disabled="form.seedMode !== 'fixed'" />
                </div>
              </div>
            </div>
          </template>

          <label class="field">目标批次（二采结果存放处）
            <select v-model.number="form.batch" :disabled="!source">
              <option v-for="b in targetBatches" :key="b.id" :value="b.id">{{ b.name }}</option>
            </select>
          </label>
        </div>

        <div class="pfoot scroll">
          <div v-if="blocked.length && !planning" class="notice err" role="alert">
            <span>{{ blocked.length }} 张无法提交 · #{{ blocked[0]?.id }} {{ planErrors.get(blocked[0]!.id) }}</span>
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
            {{ busy ? submitProgress : multi ? `开始二采 · ${selection.length} 张` : '开始二采' }}
          </button>
          <p v-if="!notice" class="hint foot-hint">保留原图并生成新作品。模型、LoRA 和提示词沿用原图。</p>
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
.batchsel{width:170px;flex:none}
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
.empty{display:flex;flex-direction:column;align-items:center;gap:var(--sp2);color:var(--text-group);text-align:center;padding:var(--sp6)}
.empty b{color:var(--text-secondary);font-size:var(--fs-section);font-weight:600}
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
