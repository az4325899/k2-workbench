<script setup lang="ts">
import { aiName } from '../upscale'
// 单变量与双轴实验共用预览、任务和结果网格。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say, refresh, pullState } from '../stores/useApp'
import { draftForBatch } from '../stores/useDraft'
import Viewer from './Viewer.vue'
import { api, type ImageRow, type LoraPresetItem, type Matrix, type MatrixInput, type MatrixPreview } from '../api'

type Axis = { key: string; values: string; lora: string }
const AXES = [
  { k: 'cfg', t: 'CFG' },
  { k: 'steps', t: '步数' },
  { k: 'upDen', t: '二段 denoise' },
  { k: 'seed', t: 'Seed' },
  { k: 'ratio', t: '画幅比例' },
  { k: 'sampler', t: '采样器' },
  { k: 'loraWeight', t: 'LoRA 模型权重' },
]

const axisX = ref<Axis>({ key: 'cfg', values: '1,2,3', lora: '' })
const axisY = ref<Axis>({ key: 'loraWeight', values: '0.4,0.6,0.8', lora: '' })
const promptId = ref<number | null>(null)
const imageId = ref<number | undefined>()
const single = ref(false)
const source = ref<{ finalPrompt: string; seed: number; loras: LoraPresetItem[]; upMode: string; up: number;
                     cfg: number; steps: number; sampler: string; ratio: string; upDen: number }>()
const fromImage = computed(() => single.value && !!imageId.value)
const sourceLoras = computed(() => source.value?.loras?.map(item => item.name) || [])
const loraNames = computed(() => fromImage.value ? sourceLoras.value : [...new Set([...sourceLoras.value, ...S.lib])])
const toggleAxis = { k: 'loraToggle', t: 'LoRA 开关' }
const batchAxes = computed(() => aiName((S.scopeData?.effective || S.settings).upMode)
  ? AXES.filter(axis => axis.k !== 'upDen') : AXES)
const xOptions = computed(() => {
  if (!fromImage.value) return batchAxes.value
  const canUpscale = source.value?.upMode === 'latent' && Number(source.value?.up) > 1
  return [...AXES, toggleAxis].filter(a => (a.k !== 'upDen' || canUpscale)
    && (!a.k.startsWith('lora') || sourceLoras.value.length))
})
const custom = ref('')
const negative = ref('')
const negDisabled = ref(false)
const draftLoaded = ref(false)
const seedText = ref('')
const preview = ref<MatrixPreview | null>(null)
const busy = ref(false)
const restoring = ref(false)
const stateLoading = ref(false)
const loadError = ref('')
const actionError = ref('')
const result = ref('')
const matrix = ref<Matrix | null>(null)
const statusByTask = ref<Record<number, string>>({})
const savedCell = Number(localStorage.getItem('ks_mx_cell') || 0)
const cellSize = ref(savedCell ? Math.min(320, Math.max(110, savedCell)) : 160)
watch(cellSize, value => localStorage.setItem('ks_mx_cell', String(value)))
const imgRows = ref<ImageRow[]>([])
const imgMap = computed(() => Object.fromEntries(imgRows.value.map(img => [img.task_id, img.id])))
const viewing = ref(-1)
const viewingImages = ref<ImageRow[]>([])
const selected = ref<{ x: number; y: number } | null>(null)
const reuseBusy = ref(false)
const selectedTask = computed(() => selected.value ? cellOf(selected.value.x, selected.value.y)?.task : undefined)
const selectedImage = computed(() => selectedTask.value ? imgMap.value[selectedTask.value] : undefined)
const activeStatuses = new Set(['submitting', 'submitted', 'running', 'saving'])
let version = 0
let stateRequest = 0
let timer: number | undefined

const xVals = computed(() => split(axisX.value.values))
const yVals = computed(() => single.value ? ['固定'] : split(axisY.value.values))
const count = computed(() => xVals.value.length * yVals.value.length)
const draftAvailable = computed(() => !!draftForBatch(S.batch)?.prompt?.trim())
const axisTitle = (key: string) => [...AXES, toggleAxis].find(axis => axis.k === key)?.t || key
const variableKeys = computed(() => new Set([axisX.value.key, single.value ? 'fixed' : axisY.value.key]))
const seedVaries = computed(() => variableKeys.value.has('seed'))
const axesTitle = computed(() => single.value ? axisTitle(axisX.value.key) :
  `${axisTitle(axisY.value.key)} ↓ / ${axisTitle(axisX.value.key)} →`)
const negativeSummary = computed(() => {
  if (!preview.value || preview.value.negativeDisabled) return '反向已禁用'
  const b = preview.value.base
  const stage = (cfg: number) => Number(cfg) > 1.01 ? '使用反向' : '不使用反向'
  const main = variableKeys.value.has('cfg') ? 'CFG > 1.01 时使用反向' : stage(b.cfg)
  if (aiName(b.upMode)) return '主采' + main + ' · ' + aiName(b.upMode) + ' 不使用反向'
  return '主采' + main + (b.upMode !== 'direct' && b.up > 1 ? ' · 二采' + stage(b.upCfg) : '')
})
const fixedSummary = computed(() => {
  if (!preview.value) return []
  const { base, baseSize } = preview.value
  const fields = [
    ['unet', '底模', String(base.unet || '未配置').split(/[\\/]/).pop()],
    ['cfg', 'CFG', base.cfg], ['steps', 'Steps', base.steps],
    ['sampler', '采样器', base.sampler], ['scheduler', '调度器', base.scheduler],
    aiName(base.upMode) ? ['upMode', '放大方式', aiName(base.upMode)] :
      ['upDen', '二段 denoise', base.upMode === 'direct' ? '直出' : base.upDen],
    ['ratio', '输出尺寸', baseSize.join(' × ')],
  ]
  return fields.filter(([key, , value]) => !variableKeys.value.has(key) && value != null)
})
watch([single, axisX, axisY, promptId, imageId, custom, negative, negDisabled, seedText], () => { preview.value = null }, { deep: true, flush: 'sync' })

function changeAxis(key: string, axis: 'x' | 'y' = 'x') {
  const snap = source.value
  const defaults: Record<string, (number | string | undefined)[]> = {
    cfg: [snap?.cfg, 1, 1.5, 2], steps: [snap?.steps, 8, 12, 16], upDen: [snap?.upDen, 0.25, 0.4, 0.55],
    seed: [snap?.seed, 42, 123], ratio: [snap?.ratio, '3:2', '4:3', '1:1'],
    sampler: [snap?.sampler, ...(S.caps.samplers.length ? S.caps.samplers.slice(0, 3) : ['euler', 'er_sde'])],
    loraWeight: [snap?.loras?.[0]?.weight, 0, 0.6, 1], loraToggle: ['开启', '关闭'],
  }
  const values = [...new Set((defaults[key] || []).filter(v => v != null))].join(',')
  const target = axis === 'x' ? axisX : axisY
  target.value = { key, values, lora: key.startsWith('lora') ? loraNames.value[0] || '' : '' }
}
function changeMode(value: boolean) {
  single.value = value
  if (!xOptions.value.some(a => a.k === axisX.value.key)) changeAxis('cfg')
  if (fromImage.value && axisX.value.key === 'loraWeight' && !loraNames.value.includes(axisX.value.lora)) {
    changeAxis('loraWeight')
  }
}
function useBatch() {
  imageId.value = undefined
  source.value = undefined
  changeMode(single.value)
  loadError.value = ''
}
function usePreset() {
  changeMode(false)
  axisX.value = { key: 'cfg', values: '1.5,1.6,1.7,1.8', lora: '' }
  axisY.value = { key: 'steps', values: '8,12,16', lora: '' }
}

function loadWorkDraft() {
  const draft = draftForBatch(S.batch)
  if (!draft?.prompt?.trim()) return
  imageId.value = undefined
  promptId.value = null
  custom.value = draft.prompt
  negative.value = draft.negMode === 'custom' ? draft.neg : ''
  negDisabled.value = draft.negMode === 'off'
  seedText.value = draft.seedMode === 'fixed' && draft.seed !== '' && Number.isSafeInteger(draft.seed) ? String(draft.seed) : ''
  draftLoaded.value = true
}

function split(s: string) {
  return s.split(/[,，\s]+/).map(x => x.trim()).filter(Boolean)
}
const cols = computed(() => matrix.value?.axisX.values.length || 0)
const rows = computed(() => matrix.value?.axisY.values.length || 0)
const pending = computed(() => Object.values(statusByTask.value).filter(status => status === 'pending').length)

function clearTimer() {
  window.clearTimeout(timer)
  timer = undefined
}

function queueRefresh(force = false) {
  clearTimer()
  const statuses = Object.values(statusByTask.value)
  const working = statuses.some(status => activeStatuses.has(status)) ||
    (S.stat.mode !== 'idle' && pending.value > 0)
  if (matrix.value && (force || working)) timer = window.setTimeout(loadState, 3000)
}

async function restore() {
  const batch = S.batch
  const epoch = ++version
  clearTimer()
  matrix.value = null
  statusByTask.value = {}
  imgRows.value = []
  viewing.value = -1
  selected.value = null
  promptId.value = null
  const incoming = S.matrixSource
  S.matrixSource = null
  imageId.value = incoming?.batch === batch ? incoming.imageId : undefined
  source.value = undefined
  single.value = !!imageId.value
  custom.value = ''
  negative.value = ''
  negDisabled.value = false
  draftLoaded.value = false
  seedText.value = ''
  preview.value = null
  busy.value = false
  stateLoading.value = false
  loadError.value = ''
  actionError.value = ''
  result.value = ''
  const first = S.lib.find(n => n.includes('krea2')) || S.lib[0] || ''
  axisX.value = { key: 'cfg', values: '1,2,3', lora: '' }
  axisY.value = { key: 'loraWeight', values: '0.4,0.6,0.8', lora: first }
  restoring.value = !!batch
  if (!batch) return
  try {
    if (imageId.value) {
      const detail = await api.imageSnapshot(imageId.value)
      if (epoch !== version || S.batch !== batch || !imageId.value) return
      source.value = JSON.parse(detail.snapshot)
      changeAxis('cfg')
      axisY.value = { key: 'steps', values: '8,12,16', lora: '' }
      return
    }
    const r = await api.matrixLatest(batch)
    if (epoch !== version || S.batch !== batch) return
    matrix.value = r.items
    if (!r.items) return
    const { axisX: x, axisY: y } = r.items
    single.value = y.key === 'fixed'
    // 最近一次实验仅恢复布局与结果，不把上次的作品当成当前输入。
    if (x.key !== 'loraToggle') axisX.value = { key: x.key, values: x.values.join(','), lora: x.lora || '' }
    if (!single.value) axisY.value = { key: y.key, values: y.values.join(','), lora: y.lora || '' }
    await loadState()
  } catch (e) {
    if (epoch === version) loadError.value = (e as Error).message
  } finally {
    if (epoch === version) restoring.value = false
  }
}

watch(() => S.batch, restore, { immediate: true })
watch(() => S.stat.mode, () => { if (!stateLoading.value && !busy.value) void loadState() })
onMounted(() => { window.addEventListener('ks:matrix-generate', gen) })
onUnmounted(() => {
  version++
  clearTimer()
  window.removeEventListener('ks:matrix-generate', gen)
})

async function act(label: string, work: (epoch: number, batch: number) => Promise<string>) {
  if (busy.value || restoring.value || !S.batch) return
  const epoch = version
  const batch = S.batch
  busy.value = true
  actionError.value = ''
  result.value = ''
  try {
    const message = await work(epoch, batch)
    if (epoch === version) result.value = message
    say(message)
  } catch (e) {
    const message = `${label}失败：${(e as Error).message}`
    if (epoch === version) actionError.value = message
    say(message)
  } finally {
    if (epoch === version) busy.value = false
  }
}

function input(batch: number): MatrixInput {
  if (!count.value || count.value > 64) throw new Error('矩阵需要 1–64 格')
  const x = { key: axisX.value.key, values: xVals.value, lora: axisX.value.lora }
  const y = single.value ? { key: 'fixed', values: yVals.value, lora: '' }
    : { key: axisY.value.key, values: yVals.value, lora: axisY.value.lora }
  if ([x, y].some(axis => axis.key.startsWith('lora') && !axis.lora)) throw new Error('每个 LoRA 权重轴都需要选择 LoRA')
  const seed = !fromImage.value && seedText.value.trim() ? Number(seedText.value) : undefined
  if (seed !== undefined && (!Number.isSafeInteger(seed) || seed < 0)) throw new Error('固定 Seed 必须为非负安全整数')
  const fromDraft = !imageId.value && promptId.value === null
  return { batch, promptId: imageId.value ? null : promptId.value, imageId: imageId.value, prompt: custom.value,
           neg: fromDraft ? negative.value : undefined, negDisabled: fromDraft ? negDisabled.value : undefined,
           seed, axisX: x, axisY: y }
}

function previewMatrix() {
  void act('预览矩阵', async (epoch, batch) => {
    const request = input(batch)
    preview.value = null
    const plan = await api.matrixPreview(request)
    if (epoch === version && JSON.stringify(request) === JSON.stringify(input(batch))) preview.value = plan
    return `已预览 ${plan.count} 格，可检查实验轴和固定条件。`
  })
}

function run() {
  void act('创建矩阵', async (epoch, batch) => {
    const request = input(batch)
    const plan = preview.value || await api.matrixPreview(request)
    if (epoch !== version || JSON.stringify(request) !== JSON.stringify(input(batch))) throw new Error('实验输入已变化，请重新预览')
    const r = await api.matrixCreate({ ...request, seed: plan.seed, expectedPlan: plan.planHash })
    if (!r.ok) throw new Error(r.error || '服务未创建矩阵')
    if (epoch === version && batch === S.batch) {
      clearTimer()
      matrix.value = { id: r.id, axisX: request.axisX, axisY: request.axisY, cells: r.cells }
      statusByTask.value = Object.fromEntries(r.cells.map(c => [c.task, 'pending']))
      imgRows.value = []
      viewing.value = -1
      selected.value = null
      await loadState()
      void refresh().catch(() => {})
    }
    return `已创建 ${r.count} 个矩阵任务。点击「生成当前矩阵」开始。`
  })
}

async function loadState(forcePoll = false) {
  const id = matrix.value?.id
  if (!id) return
  const batch = S.batch
  const epoch = version
  const rid = ++stateRequest
  const current = () => epoch === version && batch === S.batch && id === matrix.value?.id && rid === stateRequest
  stateLoading.value = true
  try {
    const r = await api.matrixState(batch, id)
    if (!current()) return
    statusByTask.value = Object.fromEntries(r.tasks.map(t => [t.id, t.status]))
    const latestImages = new Map<number, ImageRow>()
    for (const img of r.images) if (!latestImages.has(img.task_id)) latestImages.set(img.task_id, img)
    imgRows.value = [...latestImages.values()]
    loadError.value = ''
  } catch (e) {
    if (current()) loadError.value = (e as Error).message
  } finally {
    if (current()) {
      stateLoading.value = false
      queueRefresh(forcePoll)
    }
  }
}

function gen() {
  const id = matrix.value?.id
  if (!id || !pending.value || loadError.value) return
  void act('生成矩阵', async (epoch, batch) => {
    const r = await api.matrixExecute(batch, id)
    if (epoch === version) {
      await pullState()
      await loadState(r.ok)
    }
    if (!r.ok) throw new Error(r.error || '服务未接受矩阵任务')
    return `已提交当前矩阵 ${r.count ?? 0} 个可生成任务`
  })
}

function retryCell(id?: number) {
  if (!id) return
  const status = st(id)
  if (!['failed', 'interrupted', 'save_failed'].includes(status)) return
  const resave = status === 'save_failed'
  const label = resave ? '补存' : '重试'
  void act(label, async (epoch, batch) => {
    const r = await (resave ? api.resave(id, batch) : api.retry(id, batch))
    if (epoch === version) {
      await pullState()
      await loadState(r.ok && !resave)
    }
    if (!r.ok) throw new Error(r.error || '服务未接受操作')
    return resave ? `已补存任务 #${id}` : `已提交任务 #${id} 重试`
  })
}

function selectCell(x: number, y: number) {
  selected.value = { x, y }
}
function openSelected() {
  openCell(selectedTask.value)
}
/** 只准备交接，正式批次等工作台确认后再写入。 */
async function reuseSelected() {
  const imageId = selectedImage.value
  const task = selectedTask.value
  const batch = S.batch
  const epoch = version
  if (!imageId || reuseBusy.value) return say('该单元格还没有成图')
  if (!batch) return say('先选择批次')
  reuseBusy.value = true
  try {
    const detail = await api.imageDetail(imageId)
    if (epoch !== version || batch !== S.batch) return
    S.handoff = {
      prompt: detail.prompts?.raw || detail.prompts?.final || '',
      neg: detail.prompts?.negative || '',
      seed: detail.image?.seed ?? null,
      negDisabled: detail.disableNeg,
      label: `矩阵 #${task} · 提示词、参数、LoRA 与 Seed`,
      batch,
      source: 'matrix',
      applyParams: async target => {
        const outcome = await api.reuse(imageId, 'batch', target, ['params', 'loras'])
        if (!Object.keys(outcome.applied || {}).length) throw new Error('该作品没有可复用的参数')
      },
    }
    S.ws = 'work'
  } catch (e: any) {
    say('读取矩阵参数失败：' + e.message)
  } finally {
    reuseBusy.value = false
  }
}
function openCell(taskId?: number) {
  if (!taskId) return
  const idx = imgRows.value.findIndex(x => x.task_id === taskId)
  if (idx >= 0) {
    viewingImages.value = imgRows.value
    viewing.value = idx
  } else say('该单元格暂无作品')
}

/** 单元格键盘：方向键移动焦点，Enter 打开大图，R 重试 */
function onCellKey(x: number, y: number, e: KeyboardEvent) {
  const move = (dx: number, dy: number) => {
    e.preventDefault()
    const nx = Math.max(0, Math.min(cols.value - 1, x + dx))
    const ny = Math.max(0, Math.min(rows.value - 1, y + dy))
    const el = document.querySelector(`.cell[data-x="${nx}"][data-y="${ny}"]`) as HTMLElement | null
    el?.focus()
  }
  if (e.key === 'ArrowRight') move(1, 0)
  else if (e.key === 'ArrowLeft') move(-1, 0)
  else if (e.key === 'ArrowDown') move(0, 1)
  else if (e.key === 'ArrowUp') move(0, -1)
  else if (e.key === 'Enter') { e.preventDefault(); openCell(cellOf(x, y)?.task) }
  else if (e.key.toLowerCase() === 'r') { e.preventDefault(); retryCell(cellOf(x, y)?.task) }
}

const cellOf = (x: number, y: number) => matrix.value?.cells.find(c => c.x === x && c.y === y)
const st = (id?: number) => (id && statusByTask.value[id]) || 'missing'
const statusText: Record<string, string> = {
  pending: '等待', submitting: '提交中', submitted: '已提交', running: '生成中', saving: '保存中',
  completed: '已完成', failed: '失败', interrupted: '中断', save_failed: '待补存',
  recovery_required: '需人工确认', cancelled: '已取消', draft: '草稿', missing: '任务已不存在',
}
function refreshMatrix() {
  if (matrix.value) void loadState()
  else {
    if (imageId.value) S.matrixSource = { batch: S.batch, imageId: imageId.value }
    void restore()
  }
}
</script>

<template>
  <main class="mx">
    <div class="bar">
      <b class="ttl">矩阵实验室</b>
      <span class="mono">{{ S.batches.find(b => b.id === S.batch)?.name || '—' }}</span>
      <div class="grow"></div>
      <label class="zoom">缩放
        <input v-model.number="cellSize" type="range" min="110" max="320" step="10" />
      </label>
      <span class="mono">新矩阵 {{ count }} 格</span>
      <button class="ghost" :disabled="busy || restoring || !S.batch" @click="usePreset">Krea 2 画质参数对照</button>
      <button class="ghost" :disabled="busy || restoring || stateLoading || !S.batch" @click="refreshMatrix">刷新</button>
      <button :disabled="busy || restoring || !!loadError || !pending" @click="gen">
        <Icon n="play" :s="14" /> 生成当前矩阵<span v-if="pending">（{{ pending }}）</span>
      </button>
      <button class="ghost" :disabled="busy || restoring || !S.batch || !count || count > 64" @click="previewMatrix">预览矩阵</button>
      <button class="primary" :disabled="busy || restoring || !S.batch || !count || count > 64" @click="run">创建矩阵</button>
    </div>
    <p v-if="loadError" class="notice bad" role="alert">读取矩阵失败：{{ loadError }}</p>
    <p v-if="actionError" class="notice bad" role="alert">{{ actionError }}</p>
    <p v-if="result" class="notice" role="status">{{ result }}</p>

    <div class="experiment">
    <div class="form scroll">
      <div class="axis-label">
        <div role="group" aria-label="实验方式">
          <button class="ghost tiny" :aria-pressed="single" :disabled="restoring" @click="changeMode(true)">只改一项</button>
          <button class="ghost tiny" :aria-pressed="!single" :disabled="restoring" @click="changeMode(false)">双轴矩阵</button>
        </div>
        <span class="mono">{{ count }} 格</span>
      </div>
      <div class="col" :class="{ 'single-axis': single }">
        <label class="lbl" for="axis-x">{{ single ? '实验变量' : 'X 轴变量' }}</label>
        <select id="axis-x" :value="axisX.key" @change="changeAxis(($event.target as HTMLSelectElement).value)">
          <option v-for="a in xOptions" :key="a.k" :value="a.k">{{ a.t }}</option>
        </select>
        <input v-if="axisX.key !== 'loraToggle'" v-model="axisX.values" aria-label="实验取值" placeholder="取值，逗号分隔，如 1,2,3" />
        <select v-if="axisX.key.startsWith('lora')" v-model="axisX.lora" aria-label="实验 LoRA">
          <option value="">选择 LoRA…</option>
          <option v-for="n in loraNames" :key="n" :value="n">{{ S.notes[n]?.zh || n }}</option>
        </select>
        <span v-if="axisX.key === 'loraToggle'" class="hint">关闭时同时移除模型和 CLIP 挂载，保留原图触发词。</span>
        <span v-if="axisX.key === 'loraWeight'" class="hint">模型权重设为 0 时仍保留 CLIP 权重。</span>
      </div>
      <div v-if="!single" class="col">
        <label class="lbl" for="axis-y">Y 轴变量</label>
        <select id="axis-y" :value="axisY.key" @change="changeAxis(($event.target as HTMLSelectElement).value, 'y')">
          <option v-for="a in batchAxes" :key="a.k" :value="a.k">{{ a.t }}</option>
        </select>
        <input v-model="axisY.values" placeholder="取值，逗号分隔" />
        <select v-if="axisY.key === 'loraWeight'" v-model="axisY.lora">
          <option value="">选择 LoRA…</option>
          <option v-for="n in loraNames" :key="n" :value="n">{{ S.notes[n]?.zh || n }}</option>
        </select>
      </div>
      <div class="col wide">
        <label class="lbl" for="matrix-prompt-source">基础提示词与参数</label>
        <div v-if="imageId" class="base-actions">
          <span>作品 #{{ imageId }} · 冻结快照</span>
          <span v-if="source && single" class="mono">原图 Seed {{ source.seed }}</span>
          <button class="ghost tiny" :disabled="restoring" @click="useBatch">换用当前批次配置</button>
        </div>
        <template v-else>
          <select id="matrix-prompt-source" v-model.number="promptId">
            <option :value="null">{{ draftLoaded ? '工作台草稿 · 当前批次参数' : '手写 · 当前批次参数' }}</option>
            <option v-for="t in S.tasks.slice(0, 200)" :key="t.id" :value="t.id">#{{ t.idx + 1 }} {{ t.name }}</option>
          </select>
          <div class="base-actions">
            <button class="ghost tiny" :disabled="!draftAvailable" @click="loadWorkDraft">载入工作台草稿</button>
            <label v-if="promptId === null"><input v-model="negDisabled" type="checkbox" /> 禁用反向</label>
          </div>
        </template>
        <textarea v-if="imageId" :value="source?.finalPrompt" aria-label="原图最终提示词" readonly rows="2" />
        <textarea v-else v-model="custom" rows="2" aria-label="实验正向提示词" placeholder="输入基础提示词"
                  :disabled="promptId !== null || !!imageId" />
        <textarea v-if="!imageId && promptId === null && !negDisabled" v-model="negative" rows="1"
                  aria-label="实验反向提示词" placeholder="反向提示词（留空继承）" />
        <label v-if="!seedVaries && !fromImage" class="seed-field">固定 Seed
          <input v-model="seedText" inputmode="numeric" placeholder="留空优先用来源 Seed" />
        </label>
      </div>
    </div>

    <div class="experiment-results" :class="{ 'only-preview': preview && !matrix }">
    <section v-if="preview" class="plan" aria-label="矩阵布局预览">
      <div class="base-actions">
        <b>{{ preview.count }} 格 · {{ axesTitle }}</b>
        <span v-if="!seedVaries" class="mono">固定 Seed {{ preview.seed }}</span>
        <span v-else>采样 Seed 按实验轴变化，提示词展开使用同一个 Seed</span>
        <button class="ghost tiny" @click="preview = null">关闭预览</button>
      </div>
      <div class="base-actions">
        <span v-for="[key, label, value] in fixedSummary" :key="key">{{ label }} {{ value }}</span>
        <span>{{ negativeSummary }}</span>
        <span :title="preview.baseLoras.map(lora => `${lora.name} ${lora.weight} / CLIP ${lora.clipWeight}`).join('\n')">
          基础 LoRA {{ preview.baseLoras.length }} 个{{ variableKeys.has('loraToggle') ? ' · 开关对照' : variableKeys.has('loraWeight') ? ' · 指定权重按轴变化' : ' · 固定' }}
        </span>
      </div>
      <div class="plan-scroll">
        <table class="plan-grid">
          <thead><tr><th scope="col">{{ single ? axisTitle(axisX.key) : 'Y / X' }}</th><th v-for="(x, index) in xVals" :key="index" scope="col">{{ x }}</th></tr></thead>
          <tbody>
            <tr v-for="(y, yi) in yVals" :key="yi">
              <th scope="row">{{ y }}</th>
              <td v-for="cell in preview.cells.filter(item => item.y === yi)" :key="cell.x">
                {{ cell.w }}×{{ cell.h }}<span v-if="seedVaries"> · {{ cell.seed }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <div v-if="selected" class="picked">
      <span class="mono">选中 #{{ selectedTask || '—' }}</span>
      <span class="dim">{{ statusText[st(selectedTask)] }}</span>
      <div class="grow"></div>
      <span class="dim">{{ selectedImage ? '可回工作台继续调试' : '该格还没有成图' }}</span>
      <button class="ghost tiny" :disabled="!selectedImage" @click="openSelected">看大图</button>
      <button class="primary tiny" :disabled="!selectedImage || reuseBusy" @click="reuseSelected">
        {{ reuseBusy ? '读取中…' : '用此格参数回工作台' }}
      </button>
    </div>

    <div class="gridwrap scroll" :aria-busy="restoring || stateLoading">
      <div v-if="!S.batch" class="empty">请选择批次</div>
      <div v-else-if="restoring || (stateLoading && !Object.keys(statusByTask).length)" class="empty" role="status">正在读取矩阵…</div>
      <table v-else-if="matrix" class="mx-table">
        <thead>
          <tr>
            <th class="corner"><template v-if="matrix.axisY.key !== 'fixed'">{{ axisTitle(matrix.axisY.key) }} ↓ / </template>{{ axisTitle(matrix.axisX.key) }} →</th>
            <th v-for="(vx, xi) in matrix.axisX.values" :key="'x' + xi" class="axis mono">{{ vx }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(vy, yi) in matrix.axisY.values" :key="'y' + yi">
            <th class="axis mono">{{ vy }}</th>
            <td v-for="(_, xi) in matrix.axisX.values" :key="xi">
              <div class="cell" :class="[st(cellOf(xi, yi)?.task), { on: selected?.x === xi && selected?.y === yi }]"
                   tabindex="0" :data-x="xi" :data-y="yi"
                   :style="{ width: cellSize + 'px', height: cellSize + 'px' }"
                   @click="selectCell(xi, yi)"
                   @dblclick="openCell(cellOf(xi, yi)?.task)"
                   @keydown.self="onCellKey(xi, yi, $event)"
                   :title="'单击选中 · 双击查看大图 · #' + (cellOf(xi, yi)?.task || '')">
                <img v-if="imgMap[cellOf(xi, yi)?.task || 0]" :src="`/api/thumb?id=${imgMap[cellOf(xi, yi)?.task || 0]}`" alt="矩阵单元格成图" />
                <div v-else class="ph mono">{{ loadError && !Object.keys(statusByTask).length ? '状态未读取' : statusText[st(cellOf(xi, yi)?.task)] }}</div>
                <span class="lb mono">#{{ cellOf(xi, yi)?.task }}</span>
                <button v-if="['failed', 'interrupted', 'save_failed'].includes(st(cellOf(xi, yi)?.task))"
                        class="retry mono" :disabled="busy || !!loadError" @dblclick.stop @click.stop="retryCell(cellOf(xi, yi)?.task)">
                  {{ st(cellOf(xi, yi)?.task) === 'save_failed' ? '补存' : '重试' }}
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else-if="!loadError && !preview" class="draft-grid">
        <b>实验布局 · {{ count }} 格</b>
        <span v-if="count > 64" role="alert">超过 64 格，请减少变量取值。</span>
        <span v-else-if="!count">请填写实验变量的取值。</span>
        <template v-else>
          <span>修改左侧取值可即时查看排列。预览可检查参数，创建后再开始生成。</span>
          <table aria-label="待创建实验布局">
            <thead><tr><th>{{ axesTitle }}</th>
              <th v-for="(x, i) in xVals" :key="i">{{ x }}</th></tr></thead>
            <tbody><tr v-for="(y, i) in yVals" :key="i"><th>{{ y }}</th>
              <td v-for="(x, j) in xVals" :key="j" :title="single ? `${axesTitle} ${x}` : `${axisTitle(axisX.key)} ${x} · ${axisTitle(axisY.key)} ${y}`">{{ i * xVals.length + j + 1 }}</td>
            </tr></tbody>
          </table>
        </template>
      </div>
    </div>

    </div>
    </div>
    <Viewer v-if="viewing >= 0 && viewingImages.length" read-only :images="viewingImages" :start="viewing"
            @close="viewing = -1; viewingImages = []" />
  </main>
</template>

<style scoped>
.mx{grid-row:2;grid-column:2/-1;background:var(--bg-canvas);display:flex;flex-direction:column;min-height:0}
.bar{display:flex;align-items:center;gap:10px;padding:8px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.notice{margin:0;padding:6px 12px;color:var(--text-secondary)}
.notice.bad{color:var(--danger)}
.picked{display:flex;align-items:center;gap:10px;padding:6px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);font-size:var(--fs-11-5);white-space:nowrap}
.picked .dim,.picked .grow{color:var(--text-group)}
.picked .grow{flex:1}
.picked .tiny{height:24px;padding:0 8px}
.cell.on{box-shadow:inset 0 0 0 2px var(--border-selected)}
.ttl{font-size:var(--fs-page);font-weight:600;letter-spacing:-.015em;color:var(--text-primary)}
.form{display:grid;grid-template-columns:minmax(190px,240px) minmax(190px,240px) minmax(320px,1fr);
  gap:var(--sp3);padding:var(--sp3) var(--sp4);border-bottom:1px solid var(--border-subtle);align-items:start}
.col{display:flex;flex-direction:column;gap:var(--sp2);min-width:0}
.lbl{font-size:var(--fs-label);color:var(--text-secondary);font-weight:500}
.base-actions{display:flex;gap:var(--sp2) var(--sp3);align-items:center;flex-wrap:wrap;
  color:var(--text-secondary);font-size:var(--fs-card)}
.seed-field{display:flex;align-items:center;gap:var(--sp2)}
.seed-field .lbl{margin:0;white-space:nowrap;flex:none}
.seed-field input{flex:1;min-width:0}
.plan{padding:8px 12px;display:grid;gap:6px;border-bottom:1px solid var(--border-subtle);background:var(--bg-surface)}
.plan-scroll{overflow:auto;max-height:160px}
.plan-grid{border-collapse:collapse;font-size:var(--fs-card);white-space:nowrap}
.plan-grid th,.plan-grid td{padding:3px 8px;text-align:center;border:1px solid var(--border-subtle)}
.gridwrap{flex:1;overflow:auto;padding:16px}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:60px 0;color:var(--text-group)}
.empty b{color:var(--text-secondary);font-size:var(--fs-section)}
.mx-table{border-collapse:separate;border-spacing:6px}
.axis{font-size:var(--fs-12-5);color:var(--text-primary);font-weight:500;text-align:center;padding:3px 8px;
  background:var(--bg-input);border-radius:3px;box-shadow:var(--highlight-top)}
.corner{color:var(--text-group);font-size:var(--fs-10-5);font-weight:400;letter-spacing:.04em}
.zoom{display:flex;align-items:center;gap:var(--sp2);font-size:var(--fs-card);color:var(--text-secondary)}
.zoom input{width:92px}
.cell{position:relative;background:var(--bg-surface);border-radius:4px;cursor:zoom-in;outline:none;
  box-shadow:inset 0 0 0 1px var(--border-subtle);overflow:hidden}
.cell:focus-visible{box-shadow:inset 0 0 0 2px var(--accent)}
.cell img{width:100%;height:100%;object-fit:cover;display:block}
.cell .ph{display:grid;place-items:center;height:100%;color:var(--text-group);font-size:var(--fs-hint)}
.cell.running,.cell.saving{box-shadow:inset 0 0 0 1px rgba(210,245,120,.35)}
.cell.failed{box-shadow:inset 0 0 0 1px rgba(215,124,124,.4)}
.retry{position:absolute;right:5px;top:5px;font-size:var(--fs-hint);padding:1px 5px;background:#000000b0;
  border:1px solid rgba(215,124,124,.5);color:#E9A5A5;border-radius:2px}
.lb{position:absolute;left:5px;bottom:4px;font-size:var(--fs-hint);color:#fff;background:#000000a0;padding:0 4px;border-radius:2px}
.experiment{display:grid;grid-template-columns:clamp(340px,25vw,440px) minmax(0,1fr);flex:1;min-height:0}
.experiment .form{grid-template-columns:repeat(2,minmax(0,1fr));background:var(--bg-surface);border-right:1px solid var(--border-subtle);align-content:start;gap:var(--sp4) var(--sp2);min-width:0}
.axis-label,.wide,.single-axis{grid-column:1/-1}
.axis-label [aria-pressed=true]{background:var(--bg-selected);border-color:var(--border-selected);color:var(--text-primary)}
.col .hint{font-size:var(--fs-hint);color:var(--text-secondary);line-height:1.5}
.axis-label{display:flex;align-items:center;justify-content:space-between}
.wide{grid-row:1;gap:var(--sp3);padding-bottom:var(--sp4);border-bottom:1px solid var(--border-subtle)}
.wide textarea{resize:vertical;min-height:72px}
.wide textarea:first-of-type{min-height:clamp(128px,23vh,300px)}
.col input,.col select{min-width:0;text-overflow:ellipsis}
.seed-field{white-space:nowrap}
.experiment-results{display:flex;flex-direction:column;min-width:0;min-height:0;overflow:auto}
.experiment-results .gridwrap{min-height:180px;position:relative}
.draft-grid{display:flex;flex-direction:column;align-items:center;gap:var(--sp2);min-width:max-content;padding:clamp(12px,6vh,72px) var(--sp3);color:var(--text-secondary);font-size:var(--fs-card)}
.draft-grid b{color:var(--text-primary);font-size:var(--fs-section)}
.draft-grid table{margin-top:var(--sp3);border-spacing:5px;table-layout:fixed}
.draft-grid th,.draft-grid td{max-width:190px;text-align:center;font-weight:500;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.draft-grid td{background:var(--bg-surface);width:clamp(88px,10vw,168px);height:clamp(60px,12vh,120px);color:var(--text-group);font:var(--fs-hint) var(--mono)}
.draft-grid td:hover{background:var(--bg-selected);color:var(--text-primary)}
.experiment-results.only-preview .plan{max-height:none}
.experiment-results.only-preview .plan-scroll{max-height:none}
.experiment-results.only-preview .gridwrap{display:none}
.mx-table{margin-inline:auto}
.mx-table thead th{position:sticky;top:0;z-index:2;background:var(--bg-elevated)}
.mx-table tbody th{position:sticky;left:0;z-index:1}
.mx-table .cell img{object-fit:contain}
.plan{grid-template-columns:minmax(0,1fr);padding:var(--sp3);max-height:44%;overflow:auto;flex:none}
.picked,.bar{flex-wrap:wrap;flex:none}
.empty{height:100%;justify-content:center;padding:var(--sp3);text-align:center}
@media(max-width:1450px){.bar>.mono:first-of-type{display:none}.bar{gap:6px}.bar button{padding-inline:8px}}
</style>
