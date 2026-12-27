<script setup lang="ts">
// 属性检查器：模型感知参数控件 / 可搜索采样器 / LoRA 栈 / 三层作用域
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Seg from '../components/Seg.vue'
import ParamField from '../components/ParamField.vue'
import RangeField from '../components/RangeField.vue'
import SearchSelect from '../components/SearchSelect.vue'
import LoraStack from './LoraStack.vue'
import SizeField from './SizeField.vue'
import UpscaleStatus from '../components/UpscaleStatus.vue'
import SeedVR2Color from '../components/SeedVR2Color.vue'
import { aiModel, aiName, seedColors, upscaleModels, type UpscaleMode } from '../upscale'
import LoraGroups from './LoraGroups.vue'
import WorkflowPanel from '../components/WorkflowPanel.vue'
import { S, say, loadScope } from '../stores/useApp'
import { useDialogFocus } from '../stores/useDialog'
import { D, draftBlockReason as draftReason, fixedLoras, paramWrite, primaryAction, queueMode, saveParam, settleParams, submit } from '../stores/useDraft'
import { api, type OutputSizePatch } from '../api'

defineProps<{ taskRepair?: boolean }>()

const scopeOpts = computed(() => [
  { v: 'global', t: '全局' },
  { v: 'batch', t: '批次' },
  { v: 'task', t: `任务${S.selTasks.size ? '(' + S.selTasks.size + ')' : ''}` },
])

const wfOpen = ref(false)
const advOpen = ref(false)
const twoOpen = ref(false)
/* 分组编辑器要标出与当前底模不兼容的成员，避免配了却挂不上 */
const compatibleNames = ref<string[]>([])
async function loadCompat() {
  try {
    const r = await api.loraCompat(String(eff('unet') || ''))
    compatibleNames.value = (r.items || [])
      .filter((x: any) => ['verified', 'preliminary', 'compatible'].includes(x.status))
      .map((x: any) => x.name)
  } catch { compatibleNames.value = [] }
}
const modelOpen = ref(false)
/** 顶部卡片：LoRA 挂载 / 后处理 / 输出，点按钮打开浮层，不改变页面高度 */
const paramTab = ref<'lora' | 'post' | 'out'>('lora')
const cardOpen = ref(false)
const cardPanel = ref<HTMLElement>()
useDialogFocus(cardOpen, cardPanel, () => { cardOpen.value = false })
const sections = [
  { id: 'sampling', label: '采样' }, { id: 'size', label: '尺寸' },
  { id: 'lora', label: 'LoRA' }, { id: 'model', label: '模型' },
] as const
const section = ref<string>('sampling')
const fields = ref<HTMLElement>()
function switchSection(id: string) {
  section.value = id
  if (fields.value) fields.value.scrollTop = 0
}
function openCard(v: string) {
  paramTab.value = v as 'lora' | 'post' | 'out'
  cardOpen.value = true
}
// 挂载后的打开请求只消费一次，切回生成配置时不重放。
watch([() => S.loraOpen, () => S.picker], ([requested, pickerOpen]) => {
  if (!requested || pickerOpen) return
  S.loraOpen = false
  openCard('lora')
}, { immediate: true, flush: 'post' })
const cardTitle = computed(() => ({ lora: 'LoRA 挂载', post: '后处理', out: '输出' }[paramTab.value]))
const eff = (k: string) => {
  const d = S.scopeData
  if (d && d.effective && k in d.effective) return d.effective[k]
  return (S.settings as any)[k]
}
// watch 创建时会立即求值 getter，必须放在 eff 定义之后
onMounted(loadCompat)
watch(() => eff('unet'), loadCompat)
const taskLocked = computed<string[]>(() => {
  if (S.scope !== 'task' || !S.scopeData?.tasks?.length) return []
  return S.scopeData.tasks[0]?.locked || []
})
const isLocked = (k: string) => taskLocked.value.includes(k)

function setScope(v: string) {
  if (v === 'task' && !S.selTasks.size) {
    S.ws = 'queue'
    say('在任务中心勾选任务，再打开参数修正')
    return
  }
  if (v === S.scope) return
  S.scope = v as any
  S.scopeData = null
  paramWrite.failed = []
  paramWrite.error = ''
  loadScope()
}

async function followUp(k: string) {
  await api.unlock([...S.selTasks], [k])
  await loadScope()
  say(`「${k}」已恢复跟随上级`)
}

/* ---------------- 参数来源与写入口径 ---------------- */
/** 全=继承全局；批=本批次覆盖；锁=单任务锁定 */
function layerOf(k: string): 'global' | 'batch' | 'task' {
  const view = S.scopeData
  if (!view) return 'global'
  if (S.scope === 'task' && view.tasks.length) {
    const t = view.tasks[0]
    if ((t.locked || []).includes(k)) return 'task'
    // 任务的有效值来自「任务自己的批次」，不能拿当前工作台批次的覆盖来判断
    if (t.batchOverrides && t.batchOverrides[k] !== undefined) return 'batch'
    return 'global'
  }
  if (view.batch && (view.batch as any)[k] !== undefined) return 'batch'
  return 'global'
}
/** 恢复继承：任务锁定→解锁；批次覆盖→删覆盖。全局默认没有上层可恢复。 */
async function restoreInherit(k: string) {
  if (S.scope === 'global') {
    say(`「${k}」当前是全局默认值，没有可恢复的上层`)
    return
  }
  try {
    if (S.scope === 'task' && S.selTasks.size) {
      const t = S.scopeData?.tasks?.[0]
      if (t && (t.locked || []).includes(k)) await api.unlock([...S.selTasks], [k])
      else if (t?.batchId) await api.batchOverrides(t.batchId, { [k]: null } as any)
    } else if (S.batch) {
      await api.batchOverrides(S.batch, { [k]: null } as any)
    }
    await loadScope()
    say(`「${k}」已恢复继承${S.scope === 'task' ? '上级' : '全局'}`)
  } catch (e: any) { say('恢复继承失败：' + e.message) }
}

/** 全局作用域下不改批次覆盖值：明确说明，而不是悄悄写批次层 */
async function put(k: string, v: any, success?: string) {
  if (S.scope === 'global' && layerOf(k) === 'batch') {
    say(`「${k}」当前由本批次覆盖（显示的值来自批次）。要改这个批次请切到「批次」作用域；改全局默认不影响它`)
    return
  }
  await saveParam(k, v, success)
}

const privacyHelp = '工作台 PNG 无损移除工作流、LoRA 和提示词，本机画廊仍可复用。已入队快照不变。请分享工作台原图，不要分享 ComfyUI 缓存。'
const privacyMixed = computed(() => S.scopeData?.mixed?.includes('stripMetadata'))
// 前端静态文件可先于常驻 Python 服务更新。旧后端不能执行混淆，不能让旧接口误显示为已开启。
const privacySupported = computed(() => typeof S.scopeData?.global?.stripMetadata === 'boolean')
const privacyOn = computed(() => privacySupported.value && !privacyMixed.value && eff('stripMetadata') === true)
const privacyCovered = computed(() => S.scope === 'global' && layerOf('stripMetadata') === 'batch')
const privacyOverride = computed(() => S.scope === 'task'
  ? S.scopeData?.tasks.some(t => t.overrides.stripMetadata !== undefined)
  : S.scope === 'batch' && layerOf('stripMetadata') === 'batch')
const privacyBusy = computed(() => D.busy || !S.batch || !privacySupported.value || paramWrite.saving === 'stripMetadata')
const privacyHint = computed(() => {
  if (!S.scopeData) return '读取参数中…'
  if (!privacySupported.value) return '请重启工作台后刷新'
  if (paramWrite.saving === 'stripMetadata') return '保存中…'
  if (privacyMixed.value) return '混合 · 点击统一开启'
  if (privacyCovered.value) return '本批次已覆盖'
  if (S.scope === 'task') return '重新冻结后生效'
  return privacyOn.value ? '已开启 · 无损去参数' : '已关闭 · 保留生成参数'
})
function togglePrivacy() {
  const next = !privacyOn.value
  void put('stripMetadata', next, S.scope === 'task'
    ? '请点击「重新冻结选中」应用配方混淆设置'
    : next ? '配方混淆已开启。' + privacyHelp : '混淆已关闭，新生成的 PNG 将保留生成参数')
}

async function openLoraPicker() {
  // 快选会从服务端重新取整组，不能让它读到刚删除之前的版本。
  const { batch, scope } = S
  if (paramWrite.saving) await settleParams()
  if (!fields.value || batch !== S.batch || scope !== S.scope) return
  if (!S.scopeData) return say('请先重新读取当前挂载配置')
  S.picker = true
}

async function runPending() {
  if (!S.batch) return
  try {
    const r = await api.run(S.batch)
    say(r.ok ? '已开始派发待生成任务' : '无法开始：' + r.error)
  } catch (e: any) { say('运行失败：' + e.message) }
}

/* ---------------- 模型感知参数配置 ---------------- */
const family = computed(() => {
  const u = String(eff('unet') || '').toLowerCase()
  if (u.includes('krea2')) return 'krea2'
  if (u.includes('qwen')) return 'qwen'
  return 'generic'
})

const CFG: Record<string, any> = {
  krea2: {
    cfg: { min: 0, max: 8, step: 0.05, precision: 2, common: [0.8, 1.6], def: 1, recommended: 1 },
    steps: { min: 1, max: 40, step: 1, precision: 0, common: [2, 12], def: 8, recommended: 8 },
    denoise: { min: 0.05, max: 1, step: 0.01, precision: 2, common: [0.8, 1], def: 1 },
    upCfg: { min: 0, max: 8, step: 0.05, precision: 2, common: [0.8, 1.6], def: 1, recommended: 1 },
    upSteps: { min: 4, max: 30, step: 1, precision: 0, common: [8, 12], def: 8 },
    upDen: { min: 0.05, max: 0.9, step: 0.01, precision: 2, common: [0.3, 0.55], def: 0.42 },
    pxScale: { min: 0.5, max: 1.6, step: 0.05, precision: 2, common: [0.7, 1.2], def: 1 },
  },
  qwen: {
    cfg: { min: 0, max: 12, step: 0.1, precision: 1, common: [1, 4], def: 2.5 },
    steps: { min: 1, max: 50, step: 1, precision: 0, common: [4, 20], def: 10 },
    denoise: { min: 0.05, max: 1, step: 0.01, precision: 2, common: [0.6, 1], def: 0.85 },
    upCfg: { min: 0, max: 12, step: 0.1, precision: 1, common: [1, 4], def: 2.5 },
    upSteps: { min: 4, max: 30, step: 1, precision: 0, common: [8, 12], def: 8 },
    upDen: { min: 0.05, max: 0.9, step: 0.01, precision: 2, common: [0.3, 0.55], def: 0.42 },
    pxScale: { min: 0.5, max: 1.6, step: 0.05, precision: 2, common: [0.7, 1.2], def: 1 },
  },
  generic: {
    cfg: { min: 0, max: 20, step: 0.1, precision: 1, common: [1, 8], def: 5 },
    steps: { min: 1, max: 80, step: 1, precision: 0, common: [10, 30], def: 20 },
    denoise: { min: 0.05, max: 1, step: 0.01, precision: 2, common: [0.5, 1], def: 1 },
    upCfg: { min: 0, max: 20, step: 0.1, precision: 1, common: [1, 8], def: 5 },
    upSteps: { min: 4, max: 40, step: 1, precision: 0, common: [8, 20], def: 12 },
    upDen: { min: 0.05, max: 0.9, step: 0.01, precision: 2, common: [0.3, 0.6], def: 0.45 },
    pxScale: { min: 0.5, max: 1.6, step: 0.05, precision: 2, common: [0.7, 1.2], def: 1 },
  },
}
const cfgOf = (k: string) => (CFG[family.value] || CFG.generic)[k]

/* ---------------- 采样器 ---------------- */
const samplers = computed(() => (S.caps.samplers?.length ? S.caps.samplers : []))
const schedulers = computed(() => (S.caps.schedulers?.length ? S.caps.schedulers : []))
const samplersAdv = computed(() => (S.caps.samplers_advanced?.length ? S.caps.samplers_advanced : samplers.value))
const schedAdv = computed(() => (S.caps.schedulers_advanced?.length ? S.caps.schedulers_advanced : schedulers.value))

async function refreshCaps() {
  const c = await api.caps(1)
  S.caps = c as any
  say(c.stale ? '已读缓存（ComfyUI 离线）' : `已刷新能力：${c.samplers.length}/${c.schedulers.length}`)
}

const sharpenCfg = { min: 0, max: 200, step: 5, precision: 0, common: [0, 60] as [number, number], def: 30 }

/* ---------------- 尺寸读数 ---------------- */
const RATIOS = [
  { v: '1:1', w: 1536, h: 1536 },
  { v: '4:5', w: 1152, h: 1440 },
  { v: '2:3', w: 1280, h: 1920 },
  { v: '3:4', w: 1152, h: 1536 },
  { v: '3:2', w: 1536, h: 1024 },
  { v: '4:3', w: 1536, h: 1152 },
  { v: '16:9', w: 1920, h: 1080 },
  { v: '9:16', w: 1080, h: 1920 },
]
/** 分辨率档位按长边定义，与批量导入的 2K/3K/4K 口径一致（1K 1024 / 2K 2560 / 3K 3072 / 4K 3840） */
const RES_TIERS = [
  { label: '1K', edge: 1024 },
  { label: '2K', edge: 2560 },
  { label: '3K', edge: 3072 },
  { label: '4K', edge: 3840 },
] as const
const r8 = (n: number) => Math.max(8, Math.round(n / 8) * 8)
/** 按当前比例与长边档位计算默认宽高，8px 对齐并限制在 4096 内 */
function sizeAtEdge(ratio: string, edge: number): { w: number; h: number } {
  const parts = String(ratio || '2:3').replace('×', ':').replace('x', ':').replace('：', ':').split(':').map(Number)
  const a = Number.isFinite(parts[0]) && parts[0] > 0 ? parts[0] : 2
  const b = Number.isFinite(parts[1]) && parts[1] > 0 ? parts[1] : 3
  const scale = edge / Math.max(a, b)
  const clamp = (v: number) => Math.max(64, Math.min(4096, r8(v)))
  return { w: clamp(a * scale), h: clamp(b * scale) }
}
// 按住时只预览；放开后也保留最后一帧，直到对应的宽高一起回读成功。
const sizeEdit = shallowRef<OutputSizePatch>()
const ratioNow = computed(() => sizeEdit.value?.ratio ?? String(eff('ratio') || '2:3'))
const outW = computed(() => sizeEdit.value?.outW ?? Number(eff('outW') || 0))
const outH = computed(() => sizeEdit.value?.outH ?? Number(eff('outH') || 0))
const upNum = computed(() => Number(eff('up') || 1))
const upModeNow = computed(() => String(eff('upMode') || 'latent'))
const ai = computed(() => aiModel(upModeNow.value))
const modelStatus = ref<InstanceType<typeof UpscaleStatus>>()
const colors = computed(() => seedColors({ seedvrColor: eff('seedvrColor'), seedvrStrength: eff('seedvrStrength') }))
const draftBlockReason = computed(() => {
  if (draftReason.value || !ai.value) return draftReason.value
  if (upNum.value <= 1) return '请在「尺寸」选择放大倍率'
  if (!modelStatus.value || modelStatus.value.checking) return `正在检查 ${aiName(ai.value)}…`
  return modelStatus.value.ready ? '' : `${aiName(ai.value)} 未就绪，请在「尺寸」重新检测或切换出图方式`
})
const upFactors = computed(() => {
  const values = [1.5, 2, 3]
  if (ai.value === 'kandinsky' || upNum.value === 4) values.push(4)
  return values.map(n => ({ v: String(n), t: '×' + n }))
})
const upPassesNow = computed(() => ai.value ? 2 : Math.min(4, Math.max(2, Number(eff('upPasses') || 2))))
const passFactor = computed(() => Math.min(2, Math.max(1.05, Number(eff('upPassFactor') || 1.35))))
/** 直出只有一次采样，轮次设置不参与；避免界面暗示会跑多轮 */
const passExtra = computed(() => upModeNow.value === 'direct' ? 0 : upPassesNow.value - 2)
const negativeStages = computed(() => {
  if (D.negMode === 'off' || eff('disableNeg')) return '负面提示词已手动关闭，所有阶段均不使用。'
  const cfg = Number(eff('cfg') ?? 1)
  const stage = (name: string, value: number) => `${name} CFG ${value} · ${value > 1.01 ? '使用' : '不使用'}负面提示词`
  const parts = [stage('主采', cfg)]
  if (ai.value) parts.push(aiName(ai.value) + ' 仅根据首采图像放大')
  else if (upModeNow.value !== 'direct' && upNum.value > 1) parts.push(stage('二采', Number(eff('upCfg') ?? cfg)))
  if (passExtra.value) parts.push('追加采样跟随主采 CFG')
  return parts.join('。') + '。'
})
/** 超上限时给出仍可行的每轮倍数（长边压到上限内） */
const suggestFactor = computed(() => {
  const extra = passExtra.value
  const cap = Number(eff('upPassMax') || 4096)
  const up = Math.max(1, upNum.value)
  const long = upModeNow.value === 'direct' ? 0 : Math.round(Number(eff('outW') || 0) || 0)
  const baseLong = long >= 64 ? long : Math.round(Math.max(
    Math.sqrt((1024 * 1024 * Number(eff('pxScale') || 1)) * Math.max(1, Number(String(ratioNow.value).split(':')[1] || 1))
      / Math.max(1, Number(String(ratioNow.value).split(':')[0] || 1))), 256) * (upModeNow.value === 'direct' ? 1 : up))
  if (!extra || !baseLong) return 1.35
  const f = Math.pow(cap / baseLong, 1 / extra)
  return Math.max(1.05, Math.min(2, Math.floor(f * 100) / 100)).toFixed(2)
})

function localPlan() {
  const up = Math.max(1, upNum.value)
  const direct = upModeNow.value === 'direct'
  const extra = passExtra.value
  const grow = (w: number, h: number) => extra
    ? [r8(w * passFactor.value ** extra), r8(h * passFactor.value ** extra)] : [w, h]
  const capP = ai.value ? 4096 : Number(eff('upPassMax') || 4096)
  const finish = (s2w: number, s2h: number, bw: number, bh: number, capped: boolean, manual: boolean) => {
    const [fw, fh] = grow(s2w, s2h)
    return { fw, fh, bw, bh, stageW: s2w, stageH: s2h, up, direct, passes: upPassesNow.value,
             mp: (fw * fh) / 1e6, capped, manual, blocked: Math.max(fw, fh) > capP, capP,
             serverError: '' }
  }
  if (outW.value >= 64 && outH.value >= 64) {
    const sw = r8(outW.value), sh = r8(outH.value)
    return finish(sw, sh, direct ? sw : r8(sw / up), direct ? sh : r8(sh / up), false, true)
  }
  const [a, b] = ratioNow.value.split(':').map(Number)
  const area = 1024 * 1024 * Number(eff('pxScale') || 1)
  const bw = Math.max(256, Math.round(Math.sqrt((area * a) / b) / 16) * 16)
  const bh = Math.max(256, Math.round(((bw * b) / a) / 16) * 16)
  let sw = direct ? bw : Math.round(bw * up)
  let sh = direct ? bh : Math.round(bh * up)
  const cap = Number(eff('upMax') || 2816)
  const long = Math.max(sw, sh)
  const capped = long > cap
  if (capped) { const k = cap / long; sw = r8(sw * k); sh = r8(sh * k) }
  return finish(sw, sh, direct ? sw : bw, direct ? sh : bh, capped, false)
}

/** 以后端冻结用的同一套尺寸公式为准；本地公式只作为接口未返回时的兜底 */
const plan = computed(() => {
  const local = localPlan()
  const sp = S.scopeData?.plan
  if (sizeEdit.value || !sp) return local
  if (sp.fw && sp.fh) {
    return {
      ...local,
      bw: sp.bw ?? local.bw,
      bh: sp.bh ?? local.bh,
      stageW: sp.stageW ?? local.stageW,
      stageH: sp.stageH ?? local.stageH,
      fw: sp.fw,
      fh: sp.fh,
      mp: (sp.fw * sp.fh) / 1e6,
      blocked: Math.max(sp.fw, sp.fh) > local.capP,
      serverError: '',
    }
  }
  return { ...local, serverError: sp.error || '' }
})

const sizeW = computed(() => outW.value >= 64 ? outW.value : plan.value.stageW)
const sizeH = computed(() => outH.value >= 64 ? outH.value : plan.value.stageH)
/** 界面按实际宽高识别比例，兼容手填与历史快照，不再只认默认档位的精确尺寸 */
const displayRatio = computed(() => ratioLabel(sizeW.value, sizeH.value, ratioNow.value))
const tierDims = (edge: number) => sizeAtEdge(displayRatio.value, edge)
/** 当前宽高正好等于某档默认分辨率时高亮；手填其他尺寸则四档均不高亮 */
const activeTier = computed(() => {
  if (!(outW.value >= 64 && outH.value >= 64)) return null
  const w = r8(outW.value), h = r8(outH.value)
  return RES_TIERS.find(t => {
    const d = sizeAtEdge(displayRatio.value, t.edge)
    return d.w === w && d.h === h
  }) || null
})
const presetSaving = ref(false)
const sizeSaving = computed(() => presetSaving.value || !!sizeEdit.value)
// 短按不切换底栏文案；长按或回读较慢时才显示状态，不影响提交拦截。
const showSizeProgress = ref(false)
watch(() => !!sizeEdit.value, (active, _, cleanup) => {
  if (!active) { showSizeProgress.value = false; return }
  const id = window.setTimeout(() => { showSizeProgress.value = true }, 250)
  cleanup(() => window.clearTimeout(id))
})
function submitShortcut(e: KeyboardEvent) {
  if (S.ws !== 'work' || e.key !== 'Enter' || (!e.ctrlKey && !e.metaKey) || e.altKey || e.repeat || e.isComposing || e.defaultPrevented) return
  if (!(e.target instanceof HTMLTextAreaElement) || !e.target.matches('.promptwrap textarea') ||
      document.querySelector('dialog[open], [role=dialog], .card-mask, .vw')) return
  e.preventDefault()
  if (!D.busy && !sizeSaving.value && !draftBlockReason.value && (e.shiftKey || !S.stateError)) void submit(false, !e.shiftKey)
}
onMounted(() => window.addEventListener('keydown', submitShortcut))
onUnmounted(() => window.removeEventListener('keydown', submitShortcut))
const ratioLocked = ref(localStorage.getItem('ks_outputRatioLock') === '1')
const sizeContext = computed(() => `${S.scope}:${S.batch}:${S.scope === 'task' ? [...S.selTasks].join(',') : ''}`)
const lockedRatio = ref<number>()
watch(sizeContext, () => {
  lockedRatio.value = undefined
  sizeEdit.value = undefined
})

function toggleRatioLock() {
  ratioLocked.value = !ratioLocked.value
  localStorage.setItem('ks_outputRatioLock', ratioLocked.value ? '1' : '0')
  lockedRatio.value = ratioLocked.value ? r8(sizeW.value) / r8(sizeH.value) : undefined
}

async function saveOutputSize(patch: OutputSizePatch) {
  const manual = patch === sizeEdit.value
  if ((!manual && sizeSaving.value) || !S.scopeData) return false
  const scope = S.scope
  if (!manual) presetSaving.value = true
  try {
    const r = await api.setOutputSize(patch, { scope, batch: S.batch, ids: [...S.selTasks] })
    if (!Object.entries(patch).every(([key, value]) => r.effective[key as keyof OutputSizePatch] === value)) {
      throw new Error('服务端未应用完整尺寸')
    }
    // 选全局就必须写全局：退回批次会让「全局」变成静默改写当前批次
    if (scope === 'global' && r.layer !== 'global') {
      throw new Error('服务端没有把尺寸写入全局默认，请刷新后重试')
    }
    if (r.layer === 'global') Object.assign(S.settings, patch)
    await loadScope()
    return true
  } catch (e) {
    say('写入尺寸失败：' + (e as Error).message)
    return false
  } finally {
    if (!manual) presetSaving.value = false
    else if (sizeEdit.value === patch) sizeEdit.value = undefined
  }
}

function chooseMode(mode: string) {
  if (sizeSaving.value || !S.scopeData) return
  if (mode === 'ai') mode = ai.value || 'seedvr2'
  if (mode === upModeNow.value) return
  if (aiModel(mode) && upNum.value <= 1) {
    // 某些直出快照记录 ×1。用同一次事务切换模式与倍率，自动尺寸仍为自动。
    const patch = { outW: outW.value, outH: outH.value, upMode: mode, up: 2 }
    return saveOutputSize(patch)
  }
  return put('upMode', mode)
}

// 只保存尺寸和出图方式。直出无需改写用户上一次的二采倍率和轮数。
type SizePreset = OutputSizePatch & ({ upMode: 'direct' } |
  { upMode: UpscaleMode; up: number; upPasses: 2 } |
  { upMode: 'latent'; up: number; upPasses: number; upPassFactor?: number })
const defaultLandscape: SizePreset = { outW: 1536, outH: 1024, upMode: 'direct' }
const sizeKey = 'ks_outputFavorites'
function validSize(p: SizePreset) {
  return p && [p.outW, p.outH].every(n => Number.isInteger(n) && n >= 64 && n <= 4096)
    && (p.upMode === 'direct' || ((p.upMode === 'seedvr2' || p.upMode === 'kandinsky') && p.upPasses === 2 && Number.isFinite(p.up) && p.up > 1 && p.up <= 8)
      || (p.upMode === 'latent' && Number.isFinite(p.up) && p.up >= 1 && p.up <= 8
      && [2, 3, 4].includes(p.upPasses) && (p.upPasses === 2 ||
        (typeof p.upPassFactor === 'number' && p.upPassFactor >= 1.05 && p.upPassFactor <= 2))))
}
function readSizes(): SizePreset[] {
  try { return JSON.parse(localStorage.getItem(sizeKey) || '[]').filter(validSize) }
  catch { return [] }
}
const favoriteSizes = ref<SizePreset[]>(readSizes())
const currentSize = computed<SizePreset>(() => {
  const size = { outW: plan.value.stageW, outH: plan.value.stageH }
  if (plan.value.direct) return { ...size, upMode: 'direct' }
  if (ai.value) return { ...size, upMode: ai.value, up: upNum.value, upPasses: 2 }
  return { ...size, upMode: 'latent', up: upNum.value, upPasses: upPassesNow.value,
           upPassFactor: passExtra.value ? passFactor.value : undefined }
})
function sizeLabel(p: SizePreset) {
  const mode = p.upMode === 'direct' ? '直出' : p.upMode !== 'latent' ? `${aiName(p.upMode)} ×${p.up}` :
    `${p.upPasses} 次 ×${p.up}` + (p.upPassFactor ? ` · 追加 ×${p.upPassFactor}` : '')
  return `${p.outW}×${p.outH} ${mode}`
}
const alreadySaved = computed(() => [defaultLandscape, ...favoriteSizes.value].some(
  p => sizeLabel(p) === sizeLabel(currentSize.value)))
function writeSizes(items: SizePreset[]) {
  try {
    localStorage.setItem(sizeKey, JSON.stringify(items))
    favoriteSizes.value = items
  } catch { say('无法保存尺寸，请检查浏览器存储权限和剩余空间') }
}
async function pickSize(p: SizePreset) {
  if (paramWrite.saving) return
  const context = sizeContext.value
  const patch = { ...p, ratio: ratioLabel(p.outW, p.outH, ratioNow.value) }
  if (await saveOutputSize(patch) && ratioLocked.value && context === sizeContext.value) {
    lockedRatio.value = p.outW / p.outH
  }
}

async function pickRatio(o: { v: string; w: number; h: number }) {
  const context = sizeContext.value
  // 已选分辨率档位时，切比例沿用该档位按新比例换算；否则保持原来的默认尺寸
  const d = activeTier.value ? sizeAtEdge(o.v, activeTier.value.edge) : { w: o.w, h: o.h }
  if (await saveOutputSize({ outW: d.w, outH: d.h, ratio: o.v }) && ratioLocked.value && context === sizeContext.value) {
    lockedRatio.value = d.w / d.h
  }
}
async function pickTier(t: { label: string; edge: number }) {
  if (sizeSaving.value || !S.scopeData) return
  const context = sizeContext.value
  const d = sizeAtEdge(displayRatio.value, t.edge)
  if (await saveOutputSize({ outW: d.w, outH: d.h, ratio: ratioLabel(d.w, d.h, displayRatio.value) })
      && ratioLocked.value && context === sizeContext.value) {
    lockedRatio.value = d.w / d.h
  }
}
const RATIO_PRESETS: [string, number][] = [
  ['1:1', 1], ['4:5', 0.8], ['2:3', 2 / 3], ['3:4', 0.75], ['16:9', 16 / 9], ['9:16', 9 / 16],
  ['3:2', 3 / 2], ['4:3', 4 / 3],
]
/** 按真实宽高给出比例名；与后端 core.ratio_label 同规则 */
function ratioLabel(w: number, h: number, fallback: string) {
  if (w < 8 || h < 8) return fallback
  const a = w / h
  for (const [name, v] of RATIO_PRESETS) if (Math.abs(a - v) <= v * 0.012) return name
  const gcd = (x: number, y: number): number => (y ? gcd(y, x % y) : x)
  const g = gcd(Math.round(w), Math.round(h))
  return `${Math.round(w) / g}:${Math.round(h) / g}`
}
const alignOutput = (n: number) => Math.max(64, Math.min(4096, r8(n)))
function previewOut(which: 'w' | 'h', raw: number) {
  if (!Number.isFinite(raw) || presetSaving.value || !S.scopeData) return
  const fromWidth = which === 'w'
  let edited = alignOutput(raw)
  let other = alignOutput(fromWidth ? sizeH.value : sizeW.value)
  if (ratioLocked.value) {
    lockedRatio.value ??= r8(sizeW.value) / r8(sizeH.value)
    const multiplier = fromWidth ? 1 / lockedRatio.value : lockedRatio.value
    const target = r8(edited * multiplier)
    other = alignOutput(target)
    if (target !== other) edited = alignOutput(other / multiplier)
  }
  const w = fromWidth ? edited : other
  const h = fromWidth ? other : edited
  if (w === sizeW.value && h === sizeH.value) return
  sizeEdit.value = { outW: w, outH: h, ratio: ratioLabel(w, h, ratioNow.value) }
}
let submittedSize: OutputSizePatch | undefined
function commitOut() {
  const patch = sizeEdit.value
  if (!patch || submittedSize === patch) return
  if (!S.scopeData) { sizeEdit.value = undefined; return }
  submittedSize = patch
  void saveOutputSize(patch)
}
async function clearOut() {
  if (await saveOutputSize({ outW: 0, outH: 0 })) lockedRatio.value = undefined
}


const KNOWN: Record<string, string> = {
  'krea2_turbo_int8_convrot.safetensors': 'Krea2 Turbo · int8',
  'krea2_turbo_nvfp4.safetensors': 'Krea2 Turbo · NVFP4',
  'krea2_turbo-Q4_K_M.gguf': 'Krea2 Turbo · GGUF Q4_K_M',
  'qwen3vl_4b_int8_convrot.safetensors': 'Qwen3-VL 4B · int8',
  'qwen3vl_4b_fp8_scaled.safetensors': 'Qwen3-VL 4B · FP8',
  'qwen_image_vae.safetensors': 'Qwen-Image VAE',
}

const isOverridden = (k: string) => {
  const d = S.scopeData
  if (!d) return false
  if (S.scope === 'task') return isLocked(k)
  if (S.scope === 'batch') return !!(d.batch as any)?.[k]
  return false
}
const loraModeView = computed(() => {
  const m = String(eff('loraMode') || 'none')
  return m === 'custom_pool' ? 'random' : m   // 旧数据兼容：自选池已并入随机
})
const legacyPool = computed(() =>
  String(eff('loraMode')) === 'custom_pool' || String(eff('loraPool')) === 'custom')
const legacyPicks = computed(() => ((eff('loraPicks') || []) as string[]))
async function migrateLegacyPool() {
  const picks = legacyPicks.value
  if (!picks.length) { await put('loraMode', 'none'); say('自选清单为空，已切到「无」'); return }
  const cur = ((eff('loraFixed') || []) as any[]).slice()
  const has = new Set(cur.map((x: any) => x.name))
  const next = cur.concat(picks.filter(n => !has.has(n)).map(n => ({ name: n, weight: 0.6, clipWeight: 0 })))
  await put('loraFixed', next)
  await put('loraMode', 'fixed')
  await put('loraPool', 'all_krea')
  say(`已把 ${picks.length} 个自选 LoRA 转为固定列表`)
}
const loraSummary = computed(() => {
  if (!S.scopeData) return '待读取'
  const m = String(eff('loraMode') || 'none')
  if (m === 'none') return '无'
  if (m === 'fixed') return `固定 · ${fixedLoras.value.length} 个`
  if (String(eff('loraPool')) === 'groups') {
    const gs = (eff('loraGroups') || []) as any[]
    const total = gs.reduce((n, g) => n + Math.max(0, Number(g.max) || 0), 0)
    return `分组 · ${gs.length} 类 / 最多 ${total} 个`
  }
  const lo = Number(eff('loraMin') ?? 0), hi = Number(eff('loraMax') ?? 0)
  return `随机 · ${lo}–${hi}`
})
const squeezed = computed(() => {
  const m = String(eff('loraMode') || 'none')
  if (!['random', 'custom_pool'].includes(m)) return false
  const groups = String(eff('loraPool')) === 'groups'
  const hi = groups
    ? ((eff('loraGroups') || []) as any[]).reduce((n, g) => n + Math.max(0, Number(g.max) || 0), 0)
    : Number(eff('loraMax') ?? 0)
  const w = Number(eff('loraWMax') ?? 0), cap = Number(eff('loraWSumMax') ?? 0)
  return hi > 0 && w > 0 && cap > 0 && hi * w > cap + 1e-9
})

const loraGroups = computed(() => (eff('loraGroups') || []) as any[])
function focusModel() {
  modelOpen.value = true
  switchSection('model')
}
function onPoolChange(v: string) {
  put('loraPool', v)
  // 首次切到分组时给一张空卡片，避免用户面对空白不知道从哪下手
  if (v === 'groups' && !loraGroups.value.length) {
    put('loraGroups', [{ category: '画师画风', members: [], min: 1, max: 1 }])
  }
}
const est = computed(() => S.tasks.filter(t => t.status === 'pending').length)

/* ---------------- 参数概览：高频项常驻可见 ---------------- */
const shortModel = (v: string) => String(v || '').split(/[\\/]/).pop()?.replace(/\.(safetensors|gguf|ckpt)$/i, '') || '未设置'
const readout = computed(() => ({
  model: shortModel(String(eff('unet') || '')),
  steps: Number(eff('steps') ?? 0),
  cfg: Number(eff('cfg') ?? 0),
  sampler: `${String(eff('sampler') || '—')} · ${String(eff('scheduler') || '—')}`,
  ratio: ratioNow.value,
  size: `${plan.value.fw} × ${plan.value.fh}`,
  lora: loraSummary.value,
  seed: D.seedMode === 'fixed' ? (D.seed === '' ? '固定（未填）' : `固定 ${D.seed}`) : '每张随机',
}))
const compositionSize = computed(() => {
  const p = S.scopeData?.plan
  return p?.canvasW && p.canvasH ? `${p.canvasW} × ${p.canvasH}` : ''
})
const passFlow = computed(() => {
  const p = plan.value
  const canvas = compositionSize.value
  if (p.direct && !canvas) return `单阶段直出 ${p.fw} × ${p.fh} · 一次采样`
  const stages = [`1 采 ${canvas || `${p.bw} × ${p.bh}`}`]
  if (canvas) stages.push('居中取景')
  if (p.up > 1 && !p.direct) stages.push(`${aiName(ai.value) || '2 采'} ${p.stageW} × ${p.stageH}`)
  if (canvas && (p.direct || p.up <= 1)) stages.push(`${p.stageW} × ${p.stageH}`)
  for (let i = 1; i <= passExtra.value; i++) {
    const multiplier = passFactor.value ** i
    const size = i === passExtra.value ? `${p.fw} × ${p.fh}` :
      `${r8(p.stageW * multiplier)} × ${r8(p.stageH * multiplier)}`
    stages.push(`${i + (p.up > 1 ? 2 : 1)} 采 ${size}`)
  }
  return stages.join(' → ') + '（最终）'
})
</script>

<template>
  <aside class="insp scroll" :class="{ 'adjusting-size': sizeEdit }">
    <div class="scopebar">
      <template v-if="taskRepair">
        <span class="repair-ttl">任务参数修正</span>
        <div class="grow"></div>
        <button class="ghost tiny" @click="setScope('batch')">退出修正</button>
      </template>
      <Seg v-if="!taskRepair" class="scopeseg" :model-value="S.scope" :options="scopeOpts" @update:model-value="setScope" />
    </div>
    <div class="scopehint mono">
      {{ S.scope === 'global' ? '全局默认值 · 作用于所有批次的新任务'
        : S.scope === 'batch' ? '只影响本批次的新任务'
        : `锁定 ${S.selTasks.size} 个任务 · 未覆盖项跟随批次` }}
      <span v-if="S.scopeData?.mixed?.length" class="mixed"> · 混合 {{ S.scopeData.mixed.length }} 项</span>
      <span class="legend" title="全＝继承全局；批＝本批次覆盖；锁＝单任务锁定">全 / 批 / 锁 = 来源</span>
    </div>

    <nav class="param-nav" aria-label="参数分区">
      <button v-for="item in sections" :key="item.id" :aria-pressed="section === item.id" :title="item.id === 'sampling' ? `${readout.sampler} · Seed ${readout.seed}` : item.id === 'model' ? readout.model : item.label"
              @click="item.id === 'model' ? focusModel() : switchSection(item.id)">{{ item.label }}</button>
    </nav>
    <div ref="fields" class="param-body scroll" :data-section="section">
    <div class="readoutbar" aria-label="当前生效参数概览">
      <button class="ro" :title="readout.model" @click="focusModel"><span>底模</span><b>{{ readout.model }}</b></button>
      <button class="ro" :title="`${readout.sampler} · ${readout.seed}`" @click="switchSection('sampling')"><b>{{ readout.steps }} 步 · CFG {{ readout.cfg }}</b></button>
      <button class="ro" :title="readout.ratio" @click="switchSection('size')"><b>{{ readout.size }}</b></button>
      <button class="ro" :title="readout.lora" @click="switchSection('lora')"><span>LoRA</span><b>{{ readout.lora }}</b></button>
    </div>

    <Teleport to="body">
      <div v-if="cardOpen" class="card-mask" @click.self="cardOpen = false">
        <div ref="cardPanel" class="card-box" role="dialog" aria-modal="true" :aria-label="cardTitle">
          <header>
            <b>{{ cardTitle }}</b>
            <span v-if="paramTab === 'lora'" class="hint mono">{{ loraSummary }}</span>
            <div class="grow"></div>
            <button class="ghost tiny" @click="cardOpen = false">关闭</button>
          </header>
          <div class="card-body">
    <section v-if="paramTab === 'lora'">
      <div class="tab-sum"><span class="gsum mono">{{ loraSummary }}</span></div>
      <div class="pad">
        <p v-if="!['random', 'custom_pool'].includes(String(eff('loraMode')))" class="hint" style="margin:0">
          当前不是随机模式。把上方「随机抽取」打开后，这里配置候选池、分组和权重区间。
        </p>
        <div v-else-if="['random', 'custom_pool'].includes(String(eff('loraMode')))">
          <div class="field">
            <label class="lbl">候选池</label>
            <select :value="eff('loraPool')" @change="onPoolChange(($event.target as HTMLSelectElement).value)">
              <option value="all_krea">全部 Krea LoRA</option>
              <option value="groups">按类型分组（可配数量）</option>
              <option value="category">按分类随机</option>
              <option value="all">全部 LoRA</option>
            </select>
          </div>
          <div v-if="eff('loraPool') === 'category'" class="field" style="margin-top:6px">
            <label class="lbl">分类</label>
            <select :value="eff('loraCategory')" @change="put('loraCategory', ($event.target as HTMLSelectElement).value)">
              <option v-for="c in ['官方风格', '画师画风', '光影画质', '角色', '其他']" :key="c" :value="c">{{ c }}</option>
            </select>
          </div>
          <div v-if="eff('loraPool') === 'groups'" style="margin-top:8px">
            <LoraGroups :groups="loraGroups" :lib="S.lib" :notes="S.notes" :compat="compatibleNames"
                        @commit="(v: any[]) => put('loraGroups', v)" />
          </div>
          <div v-if="eff('loraPool') !== 'groups'" class="two" style="margin-top:6px">
            <ParamField :model-value="eff('loraMin')" :cfg="{ min: 0, max: 6, step: 1, precision: 0, def: 1 }"
                        label="每图最少" @update:model-value="(v: number) => put('loraMin', v)"
                      :overridden="isOverridden('loraMin')" :layer="layerOf('loraMin')" @unlock="restoreInherit('loraMin')" />
            <ParamField :model-value="eff('loraMax')" :cfg="{ min: 0, max: 6, step: 1, precision: 0, def: 2 }"
                        label="最多" @update:model-value="(v: number) => put('loraMax', v)"
                      :overridden="isOverridden('loraMax')" :layer="layerOf('loraMax')" @unlock="restoreInherit('loraMax')" />
          </div>
          <div style="margin-top:8px">
            <RangeField :min="0.05" :max="1.5" :step="0.01" label="随机权重区间"
                        :lo="Number(eff('loraWMin') ?? 0.4)" :hi="Number(eff('loraWMax') ?? 0.9)"
                        lo-label="下限" hi-label="上限"
                        @update:lo="(v: number) => put('loraWMin', v)"
                        @update:hi="(v: number) => put('loraWMax', v)" />
          </div>
          <div style="margin-top:8px">
            <ParamField :model-value="Number(eff('loraWSumMax') ?? 1.8)"
                        :cfg="{ min: 0.4, max: 4, step: 0.1, precision: 1, def: 1.8 }"
                        label="合计权重上限" @update:model-value="(v: number) => put('loraWSumMax', v)"
                      :overridden="isOverridden('loraWSumMax')" :layer="layerOf('loraWSumMax')" @unlock="restoreInherit('loraWSumMax')" />
          </div>
          <div class="hint" v-if="squeezed" style="margin-top:6px;color:var(--warning)">
            最多 {{ eff('loraMax') }} 个 × 单重上限 {{ eff('loraWMax') }} 超过合计上限，抽到的权重会被等比压扁
          </div>
        </div>
      </div>
    </section>

    <section v-if="paramTab === 'post'">
      <div class="pad">
        <ParamField :model-value="Number(eff('sharpen') ?? 30)"
                    :cfg="sharpenCfg"
                    label="锐化" unit="%" @update:model-value="(v: number) => put('sharpen', v)"
                      :overridden="isOverridden('sharpen')" :layer="layerOf('sharpen')" @unlock="restoreInherit('sharpen')" />
        <div class="hint" style="margin-top:4px">保存时对成图做 UnsharpMask 后处理，0 = 关闭</div>
      </div>
    </section>

    <section v-if="paramTab === 'out'">
      <div class="pad">
        <label class="lbl">输出目录</label>
        <input :value="eff('outDir')" @change="put('outDir', ($event.target as HTMLInputElement).value)" />
        <div class="hint" style="margin-top:4px">每张图落盘的根目录，留空会用默认输出位置</div>
      </div>
    </section>

          </div>
        </div>
      </div>
    </Teleport>
    <section class="sec-sampling">
      <div class="grp">采样与种子</div>
      <div class="pad">
        <ParamField :model-value="eff('steps')" :cfg="cfgOf('steps')" label="步数"
                    @update:model-value="(v: number) => put('steps', v)"
                      :overridden="isOverridden('steps')" :layer="layerOf('steps')" @unlock="restoreInherit('steps')" />
        <div class="two" style="margin-top:8px">
          <ParamField :model-value="eff('cfg')" :cfg="cfgOf('cfg')" label="CFG"
                      @update:model-value="(v: number) => put('cfg', v)"
                      :overridden="isOverridden('cfg')" :layer="layerOf('cfg')" @unlock="restoreInherit('cfg')" />
          <ParamField :model-value="eff('denoise')" :cfg="cfgOf('denoise')" label="denoise"
                      @update:model-value="(v: number) => put('denoise', v)"
                      :overridden="isOverridden('denoise')" :layer="layerOf('denoise')" @unlock="restoreInherit('denoise')" />
        </div>
        <div class="hint cfg-off" role="status" title="各阶段仅在 CFG 大于 1.01 且未手动关闭时使用负面提示词">
          {{ negativeStages }}
        </div>
        <div class="seedrow">
          <span class="parameter-label">Seed</span>
          <Seg aria-label="Seed 模式" :model-value="D.seedMode"
               :options="[{ v: 'random', t: '每张随机' }, { v: 'fixed', t: '固定' }]"
               @update:model-value="(v: string) => (D.seedMode = v as 'random' | 'fixed')" />
          <input v-if="D.seedMode === 'fixed'" v-model.number="D.seed" class="mono seedin" type="number"
                 min="0" step="1" aria-label="固定 Seed" placeholder="Seed" />
          <span v-else class="hint seedhint">任务冻结时分配</span>
        </div>
        <div class="seedrow" style="margin-top:6px" v-if="D.seedMode === 'fixed'">
          <span class="parameter-label"></span>
          <span class="hint">固定 Seed：本批新任务都用这个种子，结果可精确复现。</span>
        </div>
        <div class="seedrow" style="margin-top:6px">
          <span class="parameter-label">快速预设</span>
          <div class="presetrow">
            <button class="ghost tiny" title="Steps 12 · CFG 1.7（候选生产预设）"
                    @click="put('steps', 12); put('cfg', 1.7)">12 步 · CFG 1.7</button>
            <button class="ghost tiny" title="Steps 8 · CFG 1.6（快速出图）"
                    @click="put('steps', 8); put('cfg', 1.6)">8 步 · CFG 1.6</button>
          </div>
        </div>
        <div style="margin-top:8px">
          <SearchSelect :model-value="eff('sampler')" :options="samplers" :stale="S.caps.stale"
                        ckey="sampler" label="采样器" @update:model-value="(v: string) => put('sampler', v)" />
        </div>
        <div style="margin-top:8px">
          <SearchSelect :model-value="eff('scheduler')" :options="schedulers" :stale="S.caps.stale"
                        ckey="scheduler" label="调度器" @update:model-value="(v: string) => put('scheduler', v)" />
        </div>
        <div class="row" style="margin-top:6px">
          <button class="ghost tiny" @click="refreshCaps">刷新能力</button>
          <span class="hint mono">{{ samplers.length }} / {{ schedulers.length }}</span>
        </div>
      </div>
    </section>

    <section class="sec-model">
      <div class="grp">模型与工作流</div>
      <div class="pad">
        <div class="field">
          <label class="lbl">UNET <i v-if="isLocked('unet')" class="lock" @click="followUp('unet')">锁</i></label>
          <SearchSelect :model-value="String(eff('unet') || '')" :options="S.models.unet" ckey="unet"
                        :labels="KNOWN" @update:model-value="(v: string) => put('unet', v)" />
          <span class="hint mono">{{ eff('unet') }}</span>
        </div>
        <button class="ghost tiny" style="margin-top:8px" @click="modelOpen = !modelOpen">
          {{ modelOpen ? '收起编码器与 VAE' : '编码器与 VAE' }}
        </button>
        <template v-if="modelOpen">
        <div class="field" style="margin-top:8px">
          <label class="lbl">CLIP</label>
          <SearchSelect :model-value="String(eff('clip') || '')" :options="S.models.clip" ckey="clip"
                        :labels="KNOWN" @update:model-value="(v: string) => put('clip', v)" />
        </div>
        <div class="row" style="margin-top:8px">
          <button class="ghost tiny" @click="wfOpen = true">读取工作流…</button>
          <span class="hint">从 ComfyUI 工作流提取参数</span>
        </div>
        <div class="field" style="margin-top:8px">
          <label class="lbl">VAE</label>
          <SearchSelect :model-value="String(eff('vae') || '')" :options="S.models.vae" ckey="vae"
                        :labels="KNOWN" @update:model-value="(v: string) => put('vae', v)" />
        </div>
        </template>
      </div>
    </section>

    <section class="sec-lora">
      <div class="grp">
        <span>LoRA 挂载</span>
        <span class="gsum mono">{{ loraSummary }}</span>
      </div>
      <div class="pad">
        <Seg aria-label="LoRA 策略" :model-value="loraModeView"
             :options="[{ v: 'none', t: '不使用' }, { v: 'fixed', t: '固定挂载' }, { v: 'random', t: '随机抽取' }]"
             @update:model-value="(v: string) => put('loraMode', v)" />
        <div v-if="legacyPool" class="hint" style="margin-top:6px;color:var(--warning)">
          「自选池」已并入固定列表（{{ legacyPicks.length }} 个），
          <button class="ghost tiny" style="margin-left:2px" @click="migrateLegacyPool">转为固定列表</button>
        </div>
        <p v-if="!S.scopeData" class="hint">尚未读到当前挂载配置</p>
        <div v-else-if="eff('loraMode') === 'fixed'" style="margin-top:8px">
          <LoraStack :list="fixedLoras"
                     @commit="(rows, message) => put('loraFixed', rows, message)" @add="openLoraPicker" />
        </div>
        <div v-else-if="['random', 'custom_pool'].includes(String(eff('loraMode')))" style="margin-top:8px">
          <p class="hint" style="margin:0 0 6px">
            每张图按规则抽取，当前：<b>{{ loraSummary }}</b>
            <template v-if="String(eff('loraPool')) === 'groups'"> · 组间不串池</template>
            <template v-else> · 权重 {{ Number(eff('loraWMin') ?? 0.45).toFixed(2) }}–{{ Number(eff('loraWMax') ?? 0.6).toFixed(2) }}，合计上限 {{ Number(eff('loraWSumMax') ?? 1.8) }}</template>
          </p>
          <div class="row">
            <button class="ghost tiny" @click="openCard('lora')">候选池与分组规则</button>
            <button class="ghost tiny" @click="openLoraPicker">挑选并切换为固定</button>
          </div>
        </div>
        <p v-else class="hint" style="margin:6px 0 0">不使用 LoRA：本批次新任务不挂载任何 LoRA。</p>
      </div>
    </section>

    <section class="sec-size">
      <div class="grp size-heading">
        <span>输出尺寸</span>
        <output class="mono size-value" :class="{ blocked: plan.blocked }" aria-label="预计最终尺寸"
                :title="`预计最终尺寸 · ${plan.mp.toFixed(2)} MP · ${ratioLabel(plan.fw, plan.fh, ratioNow)}`">
          {{ plan.fw }} × {{ plan.fh }}
        </output>
      </div>
      <div class="pad">
        <div class="favorites" role="group" aria-label="尺寸与出图方式收藏">
          <button class="ghost tiny" :disabled="sizeSaving || !S.scopeData || !!paramWrite.saving"
                  @click="pickSize(defaultLandscape)">{{ sizeLabel(defaultLandscape) }}</button>
          <button class="ghost tiny" :disabled="alreadySaved || sizeSaving || !S.scopeData || !!paramWrite.saving ||
                  !!plan.serverError || plan.blocked || !validSize(currentSize)"
                  :title="'收藏尺寸与出图方式 · ' + sizeLabel(currentSize)"
                  @click="writeSizes([...favoriteSizes, currentSize])">{{ alreadySaved ? '★ 已收藏' : '☆ 收藏当前' }}</button>
          <div v-for="(p, i) in favoriteSizes" :key="sizeLabel(p)" class="favorite">
            <button class="ghost tiny" :disabled="sizeSaving || !S.scopeData || !!paramWrite.saving"
                    :title="sizeLabel(p)" @click="pickSize(p)">{{ sizeLabel(p) }}</button>
            <button class="ghost tiny" :aria-label="'移除收藏 ' + sizeLabel(p)"
                    @click="writeSizes(favoriteSizes.filter((_, j) => i !== j))">×</button>
          </div>
        </div>
        <div class="ratios">
          <button v-for="o in RATIOS" :key="o.v" :aria-pressed="displayRatio === o.v"
                  :disabled="sizeSaving || !S.scopeData" @click="pickRatio(o)">{{ o.v }}</button>
        </div>
        <div class="tiercap">
          <span>分辨率档位</span>
          <span class="mono">长边 1024 / 2560 / 3072 / 3840</span>
        </div>
        <div class="tiers" role="group" aria-label="分辨率档位">
          <button v-for="t in RES_TIERS" :key="t.edge" type="button" class="tier"
                  :aria-pressed="activeTier?.edge === t.edge"
                  :disabled="sizeSaving || !S.scopeData"
                  :title="`${t.label} · 长边 ${t.edge}px → ${tierDims(t.edge).w}×${tierDims(t.edge).h}（按 ${displayRatio} 比例）`"
                  @click="pickTier(t)">
            <b>{{ t.label }}</b>
            <small class="mono">{{ tierDims(t.edge).w }}×{{ tierDims(t.edge).h }}</small>
          </button>
        </div>
        <div :key="sizeContext" class="whrow">
          <SizeField label="宽" :value="sizeW" :readonly="presetSaving || !S.scopeData"
                     @preview="previewOut('w', $event)" @commit="commitOut" />
          <button type="button" class="ratio-lock" aria-label="锁定宽高比" :aria-pressed="ratioLocked"
                  :title="ratioLocked ? '已锁定宽高比，点击解锁' : '锁定宽高比，修改一边时联动另一边'"
                  :disabled="sizeSaving || !S.scopeData" @click="toggleRatioLock">
            <Icon :n="ratioLocked ? 'lock' : 'unlock'" :s="15" />
          </button>
          <SizeField label="高" :value="sizeH" :readonly="presetSaving || !S.scopeData"
                     @preview="previewOut('h', $event)" @commit="commitOut" />
          <button type="button" class="ghost tiny" title="改回按比例自动计算"
                  :disabled="sizeSaving || !S.scopeData || !(outW || outH)" @click="clearOut">自动</button>
        </div>
        <div class="segline">
          <span class="parameter-label">出图方式</span>
          <Seg class="output-mode" aria-label="出图方式" :model-value="ai ? 'ai' : upModeNow"
               :options="[{ v: 'direct', t: '直出' }, { v: 'ai', t: 'AI 放大' }, { v: 'latent', t: '二段重绘' }]"
               @update:model-value="chooseMode" />
        </div>
        <label v-if="ai" class="segline">
          <span class="parameter-label">放大模型</span>
          <select :value="ai" aria-label="放大模型" :disabled="sizeSaving || !!paramWrite.saving"
                  @change="chooseMode(($event.target as HTMLSelectElement).value)">
            <option v-for="(model, key) in upscaleModels" :key="key" :value="key">{{ model.label }}</option>
          </select>
        </label>
        <div class="segline" v-if="upModeNow !== 'direct'">
          <span class="parameter-label">放大倍率</span>
          <Seg aria-label="放大倍率" :model-value="String(upNum)"
               :options="upFactors"
               @update:model-value="(v: string) => put('up', +v)" />
        </div>
        <div class="segline" v-if="upModeNow === 'latent'" title="在第 2 次结果的基础上继续放大重采样，轮次越多越大也越慢">
          <span class="parameter-label">采样轮次</span>
          <Seg aria-label="采样轮次" :model-value="String(upPassesNow)"
               :options="[{ v: '2', t: '2 次' }, { v: '3', t: '3 次' }, { v: '4', t: '4 次' }]"
               @update:model-value="(v: string) => put('upPasses', +v)" />
        </div>
        <UpscaleStatus v-if="ai" :key="ai" :mode="ai" ref="modelStatus" class="adv" />
        <SeedVR2Color v-if="ai === 'seedvr2'" :key="sizeContext" :settings="colors" :save="put"
                      :disabled="!S.scopeData" class="adv" />
        <div class="hint mono size-meta">
          {{ passFlow }}
        </div>
        <div class="hint" style="margin-top:6px">
          {{ compositionSize
            ? 'Krea 2 超长画幅先完成单幅构图，再裁掉短边两侧以保留目标比例。'
            : plan.direct ? '按输出尺寸采样一次。'
            : ai === 'kandinsky' ? `首采后按原生 ×${upNum > 2 ? 4 : 2} 放大，再对齐目标尺寸。`
            : ai ? '首采后用 SeedVR2 放大到目标尺寸，不再用原模型重绘。' : '先出小图再放大重绘，重绘幅度越高，细节变化越大。' }}
        </div>
        <div class="hint" v-if="plan.capped" style="margin-top:4px;color:var(--warning)">已按长边上限 {{ eff('upMax') }} 截断</div>
        <div class="hint" v-if="plan.serverError" style="margin-top:4px;color:var(--danger)">当前参数无法出图：{{ plan.serverError }}</div>
        <div class="hint" v-if="plan.blocked" style="margin-top:4px;color:var(--warning)">
          追加后长边 {{ Math.max(plan.fw, plan.fh) }}px 超过上限 {{ plan.capP }}px，生成会被拒绝：
          把每轮倍数降到 {{ suggestFactor }} 以下，或把采样轮次改回 {{ upPassesNow - 1 }} 次
        </div>
        <div class="adv" v-if="upModeNow === 'latent'">
          <button class="ghost tiny" :aria-expanded="twoOpen" @click="twoOpen = !twoOpen">
            {{ twoOpen ? '收起重采样参数' : '重采样参数' }}
          </button>
          <div v-if="twoOpen" class="resample-fields">
            <template v-if="passExtra">
              <div class="two">
                <ParamField :model-value="eff('upPassFactor') ?? 1.35"
                            :cfg="{ min: 1.05, max: 2, step: 0.05, precision: 2, common: [1.2, 1.6], def: 1.35 }"
                            label="每轮倍数" unit="×"
                            @update:model-value="(v: number) => put('upPassFactor', v)"
                            :overridden="isOverridden('upPassFactor')" :layer="layerOf('upPassFactor')" @unlock="restoreInherit('upPassFactor')" />
                <ParamField :model-value="eff('upPassDenoise') ?? 0.3"
                            :cfg="{ min: 0.05, max: 0.9, step: 0.01, precision: 2, common: [0.2, 0.4], def: 0.3 }"
                            label="追加 denoise"
                            @update:model-value="(v: number) => put('upPassDenoise', v)"
                            :overridden="isOverridden('upPassDenoise')" :layer="layerOf('upPassDenoise')" @unlock="restoreInherit('upPassDenoise')" />
              </div>
              <div style="margin-top:6px">
                <ParamField :model-value="eff('upPassSteps') ?? 8"
                            :cfg="{ min: 4, max: 30, step: 1, precision: 0, common: [6, 12], def: 8 }"
                            label="追加步数"
                            @update:model-value="(v: number) => put('upPassSteps', v)"
                            :overridden="isOverridden('upPassSteps')" :layer="layerOf('upPassSteps')" @unlock="restoreInherit('upPassSteps')" />
              </div>
            </template>
            <div>
              <div class="two" :class="{ 'second-stage': passExtra }">
                <ParamField :model-value="eff('upSteps')" :cfg="cfgOf('upSteps')" label="二段步数"
                            @update:model-value="(v: number) => put('upSteps', v)"
                            :overridden="isOverridden('upSteps')" :layer="layerOf('upSteps')" @unlock="restoreInherit('upSteps')" />
                <div class="hint" v-if="Number(eff('up') || 1) > 1 && Number(eff('upSteps') || 0) < 4"
                     style="color:#E3C77A;grid-column:1/-1">
                  二段步数 &lt; 4 会把放大插值的网格纹固化 → 成图发糊，建议 8 步
                </div>
                <ParamField :model-value="eff('upDen')" :cfg="cfgOf('upDen')" label="二段 denoise"
                            @update:model-value="(v: number) => put('upDen', v)"
                            :overridden="isOverridden('upDen')" :layer="layerOf('upDen')" @unlock="restoreInherit('upDen')" />
              </div>
              <div style="margin-top:8px">
                <ParamField :model-value="eff('upCfg') ?? eff('cfg')" :cfg="cfgOf('upCfg')" label="二段 CFG"
                            @update:model-value="(v: number) => put('upCfg', v)"
                            :overridden="isOverridden('upCfg')" :layer="layerOf('upCfg')" @unlock="restoreInherit('upCfg')" />
              </div>
              <div style="margin-top:8px">
                <SearchSelect :model-value="eff('upSampler') || eff('sampler')" :options="samplersAdv"
                              :stale="S.caps.stale" ckey="upSampler" label="二段采样器"
                              @update:model-value="(v: string) => put('upSampler', v)" />
              </div>
              <div style="margin-top:8px">
                <SearchSelect :model-value="eff('upScheduler') || eff('scheduler')" :options="schedAdv"
                              :stale="S.caps.stale" ckey="upScheduler" label="二段调度器"
                              @update:model-value="(v: string) => put('upScheduler', v)" />
              </div>
            </div>
          </div>
        </div>
        <div class="adv">
          <button class="ghost tiny" @click="advOpen = !advOpen">{{ advOpen ? '收起高级' : '高级尺寸' }}</button>
          <template v-if="advOpen">
            <div style="margin-top:8px">
              <ParamField :model-value="eff('pxScale')" :cfg="cfgOf('pxScale')" label="基图倍率（自动模式生效）" unit="×"
                          @update:model-value="(v: number) => put('pxScale', v)"
                      :overridden="isOverridden('pxScale')" :layer="layerOf('pxScale')" @unlock="restoreInherit('pxScale')" />
            </div>
            <div style="margin-top:8px">
              <ParamField :model-value="Number(eff('upMax') ?? 2816)"
                          :cfg="{ min: 1024, max: 4096, step: 64, precision: 0, common: [1536, 3072], def: 2816 }"
                          label="长边上限" unit="px" @update:model-value="(v: number) => put('upMax', v)"
                      :overridden="isOverridden('upMax')" :layer="layerOf('upMax')" @unlock="restoreInherit('upMax')" />
            </div>
          </template>
        </div>
      </div>
    </section>


    </div>
    <div class="tabbar" role="group" aria-label="其他配置">
      <button class="ghost tiny" @click="openCard('post')">后处理</button>
      <button class="ghost tiny" @click="openCard('out')">输出目录</button>
      <button v-if="loraModeView === 'random'" class="ghost tiny" @click="openCard('lora')">分组规则</button>
      <button v-else class="ghost tiny" @click="switchSection('lora'); openLoraPicker()">选择 LoRA</button>
    </div>
    <WorkflowPanel v-if="wfOpen" @close="wfOpen = false" />

    <div class="privacy-row" :title="privacyHelp">
      <button type="button" class="ghost privacy-toggle" :role="privacyMixed ? 'checkbox' : 'switch'"
              aria-label="配方混淆" :aria-checked="privacyMixed ? 'mixed' : privacyOn"
              :aria-description="privacyHelp" :disabled="privacyBusy || privacyCovered" @click="togglePrivacy">
        <i aria-hidden="true"></i>配方混淆
      </button>
      <span class="privacy-hint">{{ privacyHint }}</span>
      <button v-if="privacyCovered" class="ghost tiny" @click="setScope('batch')">改批次</button>
      <button v-else-if="privacyOverride" class="ghost tiny" :disabled="privacyBusy"
              title="清除配方混淆覆盖，恢复跟随上级"
              @click="put('stripMetadata', null, '配方混淆已恢复继承')">恢复继承</button>
    </div>

    <div v-if="!taskRepair" class="genbar">
      <div class="genstate" :class="queueMode" role="status">{{ draftBlockReason || (presetSaving || paramWrite.saving ? '正在保存生成参数…' : showSizeProgress ? '正在调整输出尺寸…' : primaryAction.hint) }}
        <button v-if="S.batch && !S.scopeData" class="ghost tiny" @click="loadScope()">重新读取</button>
      </div>
      <div class="genrow">
        <label class="num">张数
          <input v-model.number="D.count" class="mono countin" type="number" min="1" max="32"
                 :disabled="D.busy" aria-label="生成张数" />
        </label>
        <button class="primary genbtn" :disabled="D.busy || sizeSaving || !!draftBlockReason || !!S.stateError" :title="draftBlockReason || primaryAction.hint"
                @click="submit(false)">{{ D.busy ? '提交中…' : primaryAction.label }}</button>
      </div>
      <div class="genrow secondary">
        <button class="ghost tiny" :disabled="D.busy || sizeSaving || !!draftBlockReason" title="只创建任务，不自动开始" @click="submit(false, false)">仅加入队列</button>
        <button class="ghost tiny" :disabled="D.busy || sizeSaving || !!draftBlockReason" title="插到队列最前：当前这张跑完就生成它" @click="submit(true)">优先生成</button>
        <button class="ghost tiny" :disabled="!est" title="开始派发本批待生成任务" @click="runPending">运行待生成</button>
        <div class="grow"></div>
        <span class="mono dim">待生成 {{ est }}</span>
      </div>
      <p v-if="D.error" class="generr" role="alert">{{ D.error }}</p>
      <p v-if="paramWrite.error" class="generr" role="alert">{{ paramWrite.error }}</p>
    </div>
  </aside>
</template>

<style scoped>
.insp{grid-row:2;width:100%;min-width:0;background:var(--bg-surface);border-left:1px solid var(--border-subtle);
  display:flex;flex-direction:column;overflow:auto;scrollbar-gutter:stable}
.scopebar{display:flex;align-items:center;gap:var(--sp2);padding:var(--sp2) var(--studio-gutter) var(--sp1);flex:none}
.repair-ttl{font-size:var(--fs-13);font-weight:600;color:var(--text-primary)}
.grow{flex:1}
.scopeseg{flex:1;min-width:0}
.scopeseg :deep(button){padding-inline:var(--sp1);white-space:nowrap}
.scopehint{padding:0 var(--studio-gutter) var(--sp2);color:var(--text-group);font-size:var(--fs-hint);
  line-height:1.5;border-bottom:1px solid var(--border-subtle);flex:none}
.scopehint .mixed{color:var(--warning)}
.tabbar{padding:var(--sp2) var(--studio-gutter);flex:none;background:var(--bg-surface)}
.tabseg{width:100%}
.tabseg :deep(button){padding-inline:var(--sp1);white-space:nowrap}
.card-mask{position:fixed;inset:0;background:rgba(6,6,7,.55);z-index:60;display:flex;align-items:center;justify-content:center;padding:24px}
.card-box{width:min(540px,94vw);max-height:min(74vh,680px);display:flex;flex-direction:column;background:var(--bg-surface);
  border:1px solid var(--border-default);border-radius:var(--r-lg);overflow:hidden;box-shadow:0 24px 64px #000b}
.card-box header{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--border-subtle);flex:none}
.card-body{flex:1;min-height:0;overflow:auto}
.tab-sum{display:flex;justify-content:flex-end;padding:var(--sp2) var(--studio-gutter) 0;color:var(--text-group);font-size:var(--fs-hint)}
section{border-bottom:1px solid var(--border-subtle);flex:none}
section .grp{padding:var(--sp3) var(--studio-gutter) var(--sp1);border-top:0;min-height:var(--studio-action);
  display:flex;align-items:center;font-size:var(--fs-section);font-weight:600;letter-spacing:normal;
  color:var(--text-primary)}
.pad{padding:var(--sp2) var(--studio-gutter) var(--sp3)}
.field{display:flex;flex-direction:column;gap:var(--sp1)}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp2)}
.lbl{font-size:var(--fs-label);color:var(--text-secondary);font-weight:400}
.lock{float:right;font-style:normal;font-size:var(--fs-hint);color:var(--accent);cursor:pointer;
  border:1px solid color-mix(in srgb,var(--accent) 40%,transparent);border-radius:3px;padding:0 5px}
.size-heading,.split-heading{justify-content:space-between;gap:var(--sp2)}
.size-value{font-size:var(--fs-14);font-weight:600;color:var(--text-primary);white-space:nowrap}
.size-value.blocked{color:var(--warning)}
.size-meta,.resample-fields,.second-stage{margin-top:var(--sp2)}
.favorites,.favorite{display:flex;align-items:center;gap:var(--sp1)}
.favorites{flex-wrap:wrap;margin-bottom:var(--sp2);max-height:120px;overflow:auto}
.favorite{max-width:100%;gap:0}
.favorite button:first-child{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block}
.favorites button{font-size:var(--fs-11);padding-inline:6px}
.ratios{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--sp1)}
.ratios button{height:calc(32px * var(--ui-scale));padding:0;font-size:var(--fs-card);background:var(--bg-input);
  color:var(--text-secondary)}
.ratios button:hover{background:var(--bg-hover)}
.ratios button[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.tiercap{display:flex;align-items:baseline;justify-content:space-between;gap:var(--sp2);margin-top:var(--sp2);
  font-size:var(--fs-hint);color:var(--text-group);line-height:1.3}
.tiercap span:last-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tiers{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--sp1);margin-top:4px}
.tiers .tier{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;min-width:0;
  height:calc(44px * var(--ui-scale));padding:2px 3px;line-height:1.15;background:var(--bg-input);
  color:var(--text-secondary);box-shadow:none}
.tiers .tier b{font-size:var(--fs-card);font-weight:600;color:var(--text-primary);line-height:1.15}
.tiers .tier small{display:block;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
  font-size:var(--fs-10-5);font-weight:400;letter-spacing:-.02em;color:var(--text-secondary)}
.tiers .tier:hover{background:var(--bg-hover)}
.tiers .tier[aria-pressed=true]{background:var(--bg-selected);border-color:var(--border-selected)}
.tiers .tier[aria-pressed=true] small{color:var(--text-secondary)}
.whrow{display:flex;align-items:center;gap:var(--sp2);margin-top:var(--sp2)}
/* 写入期间仍拦截互斥操作，但不要让整片比例、档位和锁按钮跟着每一步忽明忽暗。 */
.adjusting-size .sec-size button:disabled{opacity:1}
.adjusting-size .genbar button:disabled{transition:opacity .14s ease .22s}
.ratio-lock{flex:none;display:grid;place-items:center;width:var(--studio-control);height:var(--studio-control);padding:0;
  background:var(--bg-input);color:var(--text-secondary);box-shadow:none}
.ratio-lock:hover{background:var(--bg-hover)}
.ratio-lock[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.segline{display:grid;grid-template-columns:4.4em minmax(0,1fr);align-items:center;gap:var(--sp2);
  margin-top:var(--sp2);font-size:var(--fs-label)}
.segline select{min-width:0;width:100%}
.parameter-label{color:var(--text-secondary);white-space:nowrap}
.insp :deep(.seg button){min-height:calc(var(--studio-control) - 6px);padding-block:0;white-space:nowrap}
.insp :deep(.output-mode button){padding-inline:2px}
.gsum{margin-inline-start:auto;font-weight:400;color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.adv{margin-top:var(--sp2)}
.tiny{min-height:calc(30px * var(--ui-scale));padding:0 var(--sp2);font-size:var(--fs-card);white-space:nowrap}
.genbar{position:sticky;bottom:0;display:flex;flex-direction:column;gap:var(--sp1);
  padding:var(--sp2) var(--studio-gutter);background:var(--bg-surface);
  border-top:1px solid var(--border-subtle);margin-top:auto;flex:none;z-index:3}
.genstate{font-size:var(--fs-hint);color:var(--text-group);line-height:1.45}
.genstate.paused{color:var(--warning)}
.privacy-row{display:flex;align-items:center;gap:var(--sp2);flex:none;padding:3px var(--studio-gutter);
  border-top:1px solid var(--border-subtle);font-size:var(--fs-hint);color:var(--text-group)}
.privacy-row button{height:calc(26px * var(--ui-scale));min-height:0;padding:0;white-space:nowrap;font-size:inherit}
.privacy-row .privacy-toggle{flex:none;font-size:var(--fs-label);color:var(--text-primary)}
.privacy-toggle i{display:flex;align-items:center;width:28px;height:16px;border-radius:9px;
  background:var(--bg-selected);box-shadow:inset 0 0 0 1px var(--border-selected)}
.privacy-toggle i::before{content:'';height:10px;width:10px;border-radius:50%;background:var(--text-secondary);margin-left:3px}
.privacy-toggle[aria-checked=true] i{background:var(--success);box-shadow:none}
.privacy-toggle[aria-checked=true] i::before{margin-left:15px;background:var(--accent-fg)}
.privacy-toggle[aria-checked=mixed] i::before{margin-left:9px;border-radius:1px;height:3px}
.privacy-hint{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.privacy-toggle[aria-checked=true]+.privacy-hint{color:var(--success)}
.genrow{display:flex;align-items:center;gap:var(--sp2)}
.genrow .num{flex:none}
.countin{width:60px;height:calc(36px * var(--ui-scale));padding:0 8px;text-align:right;font-size:var(--fs-value)}
.genbtn{flex:1;min-width:0;height:var(--action-h);padding:0 var(--sp3);white-space:nowrap;
  font-size:var(--fs-primary);font-weight:600}
.genrow.secondary{gap:var(--sp1);flex-wrap:wrap}
.generr{margin:0;color:var(--danger);font-size:var(--fs-11);line-height:1.4;max-height:3.2em;overflow:auto}
.readoutbar{display:flex;flex-wrap:wrap;gap:2px var(--sp2);padding:var(--sp1) var(--studio-gutter) var(--sp2);
  border-bottom:1px solid var(--border-subtle);flex:none;position:sticky;top:0;z-index:4;
  background:var(--bg-surface)}
.ro{display:flex;align-items:baseline;gap:5px;min-width:0;background:transparent;border:0;box-shadow:none;
  padding:0;font-size:var(--fs-hint);color:var(--text-group);cursor:default;height:auto}
.ro b{color:var(--text-primary);font-weight:600;font-size:var(--fs-card);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis;max-width:13em}
.seedrow{display:grid;grid-template-columns:4.2em minmax(0,1fr);align-items:center;gap:var(--sp2);margin-top:6px}
.seedrow:has(> .seedhint),.seedrow:has(> .seedin){grid-template-columns:4.2em auto minmax(0,1fr)}
.presetrow{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp1)}
.presetrow button{height:24px;padding:0 var(--sp1);font-size:var(--fs-10-5);white-space:nowrap;border-color:var(--border-subtle)}
.seedin{height:var(--studio-control);width:100%;min-width:0;font-size:var(--fs-12);text-align:right}
.seedhint{font-size:var(--fs-10-5)}
.legend{float:right;color:var(--text-group);font-size:var(--fs-10-5)}
.est{display:flex;align-items:baseline;gap:5px;color:var(--text-group)}
.est b{color:var(--text-primary);font-size:var(--fs-15);font-weight:600}
.cfg-off{margin-top:6px;line-height:1.5}
.est .draftn{margin-left:6px;color:var(--warning);font-size:var(--fs-10-5)}
.insp{overflow:hidden;scrollbar-gutter:auto;min-height:0}
.insp .scopehint{font-family:var(--sans);line-height:1.45}
.scopehint .legend{float:none;margin-left:4px}
.param-nav{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));padding:0 var(--sp2);background:var(--bg-app);border-bottom:1px solid var(--border-subtle);flex:none}
.param-nav button{background:transparent;border:none;border-radius:0;padding-inline:var(--sp1);color:var(--text-secondary);height:var(--studio-action)}
.param-nav button:hover{background:var(--bg-hover)}
.param-nav button[aria-pressed=true]{box-shadow:inset 0 -2px var(--text-primary);color:var(--text-primary);font-weight:600}
.param-body{flex:1;min-height:0;overscroll-behavior:contain;scrollbar-gutter:stable}
.param-body[data-section=sampling]>section:not(.sec-sampling),.param-body[data-section=size]>section:not(.sec-size),
.param-body[data-section=model]>section:not(.sec-model),.param-body[data-section=lora]>section:not(.sec-lora){display:none}
.param-body .readoutbar{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp1);background:var(--bg-surface);padding:var(--sp2) var(--studio-gutter);position:static}
.param-body .ro{height:24px;cursor:pointer;justify-content:flex-start;align-items:center;padding:0 3px;overflow:hidden}
.param-body .ro span{flex:none;white-space:nowrap}
.param-body .ro b{min-width:0;font-weight:500;font-size:var(--fs-hint);color:var(--text-secondary)}
.param-body .ro:hover{background:var(--bg-hover)}
.param-body section{border-bottom:0}
.param-body section .grp{font-size:var(--fs-13)}
.insp .tabbar{display:flex;align-items:center;justify-content:space-between;border-top:1px solid var(--border-subtle);padding:var(--sp1) var(--sp2)}
.insp .genbar{position:static;background:var(--bg-elevated);box-shadow:var(--highlight-top)}
.genrow.secondary{justify-content:space-between}.genrow.secondary .grow,.genrow.secondary>.dim{display:none}
.genrow.secondary .tiny{font-size:var(--fs-hint);padding:0 4px}
@media(max-height:810px){.scopehint .legend{display:none}.insp .scopehint{font-size:var(--fs-10-5)}.param-body .readoutbar{padding-block:4px;gap:0}}
</style>
