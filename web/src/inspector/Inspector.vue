<script setup lang="ts">
// 属性检查器：模型感知参数控件 / 可搜索采样器 / LoRA 栈 / 三层作用域
import { computed, onMounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Seg from '../components/Seg.vue'
import ParamField from '../components/ParamField.vue'
import RangeField from '../components/RangeField.vue'
import SearchSelect from '../components/SearchSelect.vue'
import LoraStack from './LoraStack.vue'
import LoraGroups from './LoraGroups.vue'
import WorkflowPanel from '../components/WorkflowPanel.vue'
import { S, writeSetting, say, loadScope } from '../stores/useApp'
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
function revealLoras() {
  if (!S.loraOpen) return
  paramTab.value = 'lora'
  cardOpen.value = true
}
onMounted(revealLoras)
watch(() => S.picker, open => { if (!open) revealLoras() }, { flush: 'post' })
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
function openCard(v: string) {
  paramTab.value = v as 'lora' | 'post' | 'out'
  cardOpen.value = true
}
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
  loadScope()
}
const put = (k: string, v: any) => writeSetting(k, v)

async function followUp(k: string) {
  await api.unlock([...S.selTasks], [k])
  await loadScope()
  say(`「${k}」已恢复跟随上级`)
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
  { v: '16:9', w: 1920, h: 1080 },
  { v: '9:16', w: 1080, h: 1920 },
]
const r8 = (n: number) => Math.max(8, Math.round(n / 8) * 8)
const ratioNow = computed(() => String(eff('ratio') || '2:3'))
const outW = computed(() => Number(eff('outW') || 0))
const outH = computed(() => Number(eff('outH') || 0))
const upNum = computed(() => Number(eff('up') || 1))
const upModeNow = computed(() => String(eff('upMode') || 'latent'))
const upPassesNow = computed(() => Math.min(4, Math.max(2, Number(eff('upPasses') || 2))))
const passFactor = computed(() => Math.min(2, Math.max(1.05, Number(eff('upPassFactor') || 1.35))))
/** 直出只有一次采样，轮次设置不参与；避免界面暗示会跑多轮 */
const passExtra = computed(() => upModeNow.value === 'direct' ? 0 : upPassesNow.value - 2)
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
  const capP = Number(eff('upPassMax') || 4096)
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
  if (!sp) return local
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
const sizeSaving = ref(false)
const ratioLocked = ref(localStorage.getItem('ks_outputRatioLock') === '1')
const sizeContext = computed(() => `${S.scope}:${S.batch}:${S.scope === 'task' ? [...S.selTasks].join(',') : ''}`)
const lockedRatio = ref<number>()
watch(sizeContext, () => { lockedRatio.value = undefined })

function toggleRatioLock() {
  ratioLocked.value = !ratioLocked.value
  localStorage.setItem('ks_outputRatioLock', ratioLocked.value ? '1' : '0')
  lockedRatio.value = ratioLocked.value ? r8(sizeW.value) / r8(sizeH.value) : undefined
}

async function saveOutputSize(patch: OutputSizePatch) {
  if (sizeSaving.value || !S.scopeData) return false
  const scope = S.scope
  sizeSaving.value = true
  try {
    const r = await api.setOutputSize(patch, { scope, batch: S.batch, ids: [...S.selTasks] })
    if (!Object.entries(patch).every(([key, value]) => r.effective[key as keyof OutputSizePatch] === value)) {
      throw new Error('服务端未应用完整尺寸')
    }
    if (r.layer === 'global') Object.assign(S.settings, patch)
    await loadScope()
    if (r.layer === 'batch' && scope === 'global') say('尺寸已写入当前批次的覆盖参数')
    return true
  } catch (e) {
    say('写入尺寸失败：' + (e as Error).message)
    return false
  } finally {
    sizeSaving.value = false
  }
}

async function pickRatio(o: { v: string; w: number; h: number }) {
  const context = sizeContext.value
  if (await saveOutputSize({ outW: o.w, outH: o.h, ratio: o.v }) && ratioLocked.value && context === sizeContext.value) {
    lockedRatio.value = o.w / o.h
  }
}
const RATIO_PRESETS: [string, number][] = [
  ['1:1', 1], ['4:5', 0.8], ['2:3', 2 / 3], ['3:4', 0.75], ['16:9', 16 / 9], ['9:16', 9 / 16],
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
async function setOut(which: 'w' | 'h', input: HTMLInputElement) {
  const raw = input.valueAsNumber
  const fromWidth = which === 'w'
  if (Number.isFinite(raw) && !sizeSaving.value && S.scopeData) {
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
    await saveOutputSize({ outW: w, outH: h, ratio: ratioLabel(w, h, ratioNow.value) })
  }
  input.value = String(fromWidth ? sizeW.value : sizeH.value)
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
  if (S.scope === 'task') return !!((d.tasks?.[0]?.overrides || {}) as any)[k]
  if (S.scope === 'batch') return !!(d.batch as any)?.[k]
  return false
}
async function unlock(k: string) {
  if (S.scope !== 'task' || !S.selTasks.size) {
    say('切到「任务」作用域并勾选任务后，才能恢复继承')
    return
  }
  try {
    await api.unlock([...S.selTasks], [k])
    await loadScope()
    say(`已恢复 ${k} 的继承`)
  } catch (e: any) { say('恢复失败：' + e.message) }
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
  const m = String(eff('loraMode') || 'none')
  if (m === 'none') return '无'
  if (m === 'fixed') return `固定 · ${((eff('loraFixed') || []) as any[]).length} 个`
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
function onPoolChange(v: string) {
  put('loraPool', v)
  // 首次切到分组时给一张空卡片，避免用户面对空白不知道从哪下手
  if (v === 'groups' && !loraGroups.value.length) {
    put('loraGroups', [{ category: '画师画风', members: [], min: 1, max: 1 }])
  }
}
const est = computed(() => S.tasks.filter(t => t.status === 'pending').length)
const draftN = computed(() => S.tasks.filter(t => t.status === 'draft').length)
</script>

<template>
  <aside class="insp scroll">
    <div class="scopebar">
      <template v-if="taskRepair">
        <span class="repair-ttl">任务参数修正</span>
        <div class="grow"></div>
        <button class="ghost tiny" @click="setScope('batch')">退出修正</button>
      </template>
      <Seg v-if="!taskRepair" class="scopeseg" :model-value="S.scope" :options="scopeOpts" @update:model-value="setScope" />
    </div>
    <div class="scopehint mono">
      {{ S.scope === 'global' ? '作用于所有批次 · 默认值'
        : S.scope === 'batch' ? '仅覆盖当前批次 · 未改字段跟随全局'
        : `锁定 ${S.selTasks.size} 个任务 · 未改字段跟随批次` }}
      <span v-if="S.scopeData?.mixed?.length" class="mixed"> · 混合 {{ S.scopeData.mixed.length }} 项</span>
    </div>

    <div class="tabbar">
      <Seg class="tabseg" :model-value="paramTab"
           :options="[{ v: 'lora', t: 'LoRA 挂载' }, { v: 'post', t: '后处理' }, { v: 'out', t: '输出' }]"
           @update:model-value="openCard" />
    </div>

    <Teleport to="body">
      <div v-if="cardOpen" class="card-mask" @click.self="cardOpen = false">
        <div class="card-box" role="dialog" aria-modal="true" :aria-label="cardTitle">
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
        <Seg :model-value="loraModeView"
             :options="[{ v: 'none', t: '无' }, { v: 'fixed', t: '固定' }, { v: 'random', t: '随机' }]"
             @update:model-value="(v: string) => put('loraMode', v)" />

        <div v-if="legacyPool" class="hint" style="margin-top:6px;color:var(--warning)">
          「自选池」已移除。该批次仍在用自选清单（{{ legacyPicks.length }} 个），
          <button class="ghost tiny" style="margin-left:2px" @click="migrateLegacyPool">转为固定列表</button>
        </div>
        <div v-if="eff('loraMode') === 'fixed'" style="margin-top:8px">
          <LoraStack :list="(eff('loraFixed') || []) as any[]"
                     @commit="(v: any[]) => put('loraFixed', v)" @add="S.picker = true" />
        </div>

        <div v-else-if="['random', 'custom_pool'].includes(String(eff('loraMode')))" style="margin-top:8px">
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
                      :overridden="isOverridden('loraMin')" @unlock="unlock('loraMin')" />
            <ParamField :model-value="eff('loraMax')" :cfg="{ min: 0, max: 6, step: 1, precision: 0, def: 2 }"
                        label="最多" @update:model-value="(v: number) => put('loraMax', v)"
                      :overridden="isOverridden('loraMax')" @unlock="unlock('loraMax')" />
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
                      :overridden="isOverridden('loraWSumMax')" @unlock="unlock('loraWSumMax')" />
          </div>
          <div class="hint" v-if="squeezed" style="margin-top:6px;color:var(--warning)">
            最多 {{ eff('loraMax') }} 个 × 单重上限 {{ eff('loraWMax') }} 超过合计上限，抽到的权重会被等比压扁
          </div>
          <button style="margin-top:8px;width:100%" @click="S.picker = true">挑选并切换为固定挂载</button>
        </div>
      </div>
    </section>

    <section v-if="paramTab === 'post'">
      <div class="pad">
        <ParamField :model-value="Number(eff('sharpen') ?? 30)"
                    :cfg="sharpenCfg"
                    label="锐化" unit="%" @update:model-value="(v: number) => put('sharpen', v)"
                      :overridden="isOverridden('sharpen')" @unlock="unlock('sharpen')" />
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
    <section>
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

    <section>
      <div class="grp size-heading">
        <span>输出尺寸</span>
        <output class="mono size-value" :class="{ blocked: plan.blocked }" aria-label="预计最终尺寸"
                :title="`预计最终尺寸 · ${plan.mp.toFixed(2)} MP · ${ratioLabel(plan.fw, plan.fh, ratioNow)}`">
          {{ plan.fw }} × {{ plan.fh }}
        </output>
      </div>
      <div class="pad">
        <div class="ratios">
          <button v-for="o in RATIOS" :key="o.v" :aria-pressed="outW === o.w && outH === o.h"
                  :disabled="sizeSaving || !S.scopeData" @click="pickRatio(o)">{{ o.v }}</button>
        </div>
        <div class="whrow">
          <label>宽<input type="number" :value="sizeW" min="64" max="4096" step="8"
                          :readonly="sizeSaving || !S.scopeData" @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
                          @change="setOut('w', $event.target as HTMLInputElement)"></label>
          <button type="button" class="ratio-lock" aria-label="锁定宽高比" :aria-pressed="ratioLocked"
                  :title="ratioLocked ? '已锁定宽高比，点击解锁' : '锁定宽高比，修改一边时联动另一边'"
                  :disabled="sizeSaving || !S.scopeData" @click="toggleRatioLock">
            <Icon :n="ratioLocked ? 'lock' : 'unlock'" :s="15" />
          </button>
          <label>高<input type="number" :value="sizeH" min="64" max="4096" step="8"
                          :readonly="sizeSaving || !S.scopeData" @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
                          @change="setOut('h', $event.target as HTMLInputElement)"></label>
          <button type="button" class="ghost tiny" v-if="outW > 0 || outH > 0" title="改回按比例自动计算"
                  :disabled="sizeSaving || !S.scopeData" @click="clearOut">自动</button>
        </div>
        <div class="segline">
          <span class="parameter-label">出图方式</span>
          <Seg aria-label="出图方式" :model-value="upModeNow"
               :options="[{ v: 'direct', t: '单阶段直出' }, { v: 'latent', t: '二阶段重绘' }]"
               @update:model-value="(v: string) => put('upMode', v)" />
        </div>
        <div class="segline" v-if="upModeNow !== 'direct'">
          <span class="parameter-label">放大倍率</span>
          <Seg aria-label="放大倍率" :model-value="String(upNum)"
               :options="[{ v: '1.5', t: '×1.5' }, { v: '2', t: '×2' }, { v: '3', t: '×3' }]"
               @update:model-value="(v: string) => put('up', +v)" />
        </div>
        <div class="segline" v-if="upModeNow !== 'direct'" title="在第 2 次结果的基础上继续放大重采样，轮次越多越大也越慢">
          <span class="parameter-label">采样轮次</span>
          <Seg aria-label="采样轮次" :model-value="String(upPassesNow)"
               :options="[{ v: '2', t: '2 次' }, { v: '3', t: '3 次' }, { v: '4', t: '4 次' }]"
               @update:model-value="(v: string) => put('upPasses', +v)" />
        </div>
        <div class="hint" v-else style="margin-top:6px">单阶段直出：按输出尺寸采样一次，不插二段放大。</div>
        <div class="hint mono size-meta">
          <span v-if="plan.bw !== plan.fw || plan.bh !== plan.fh">首采 {{ plan.bw }} × {{ plan.bh }} · </span>
          {{ ratioLabel(plan.fw, plan.fh, ratioNow) }} · {{ plan.mp.toFixed(2) }} MP
        </div>
        <div class="hint" style="margin-top:6px">
          {{ plan.direct
            ? '一次按输出尺寸生成，细节最实；时间随像素线性增长'
            : '先出小图再放大重绘，构图不变；denoise 越高细节越多也越容易出噪点' }}
        </div>
        <div class="hint" v-if="plan.capped" style="margin-top:4px;color:var(--warning)">已按长边上限 {{ eff('upMax') }} 截断</div>
        <div class="hint" v-if="plan.serverError" style="margin-top:4px;color:var(--danger)">当前参数无法出图：{{ plan.serverError }}</div>
        <div class="hint" v-if="plan.blocked" style="margin-top:4px;color:var(--warning)">
          追加后长边 {{ Math.max(plan.fw, plan.fh) }}px 超过上限 {{ plan.capP }}px，生成会被拒绝：
          把每轮倍数降到 {{ suggestFactor }} 以下，或把采样轮次改回 {{ upPassesNow - 1 }} 次
        </div>
        <div class="adv" v-if="upModeNow !== 'direct' || passExtra">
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
                            :overridden="isOverridden('upPassFactor')" @unlock="unlock('upPassFactor')" />
                <ParamField :model-value="eff('upPassDenoise') ?? 0.3"
                            :cfg="{ min: 0.05, max: 0.9, step: 0.01, precision: 2, common: [0.2, 0.4], def: 0.3 }"
                            label="追加 denoise"
                            @update:model-value="(v: number) => put('upPassDenoise', v)"
                            :overridden="isOverridden('upPassDenoise')" @unlock="unlock('upPassDenoise')" />
              </div>
              <div style="margin-top:6px">
                <ParamField :model-value="eff('upPassSteps') ?? 8"
                            :cfg="{ min: 4, max: 30, step: 1, precision: 0, common: [6, 12], def: 8 }"
                            label="追加步数"
                            @update:model-value="(v: number) => put('upPassSteps', v)"
                            :overridden="isOverridden('upPassSteps')" @unlock="unlock('upPassSteps')" />
              </div>
            </template>
            <template v-if="upModeNow !== 'direct'">
              <div class="two" :class="{ 'second-stage': passExtra }">
                <ParamField :model-value="eff('upSteps')" :cfg="cfgOf('upSteps')" label="二段步数"
                            @update:model-value="(v: number) => put('upSteps', v)"
                            :overridden="isOverridden('upSteps')" @unlock="unlock('upSteps')" />
                <div class="hint" v-if="Number(eff('up') || 1) > 1 && Number(eff('upSteps') || 0) < 4"
                     style="color:#E3C77A;grid-column:1/-1">
                  二段步数 &lt; 4 会把放大插值的网格纹固化 → 成图发糊，建议 8 步
                </div>
                <ParamField :model-value="eff('upDen')" :cfg="cfgOf('upDen')" label="二段 denoise"
                            @update:model-value="(v: number) => put('upDen', v)"
                            :overridden="isOverridden('upDen')" @unlock="unlock('upDen')" />
              </div>
              <div style="margin-top:8px">
                <ParamField :model-value="eff('upCfg') ?? eff('cfg')" :cfg="cfgOf('upCfg')" label="二段 CFG"
                            @update:model-value="(v: number) => put('upCfg', v)"
                            :overridden="isOverridden('upCfg')" @unlock="unlock('upCfg')" />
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
            </template>
          </div>
        </div>
        <div class="adv">
          <button class="ghost tiny" @click="advOpen = !advOpen">{{ advOpen ? '收起高级' : '高级尺寸' }}</button>
          <template v-if="advOpen">
            <div style="margin-top:8px">
              <ParamField :model-value="eff('pxScale')" :cfg="cfgOf('pxScale')" label="基图倍率（自动模式生效）" unit="×"
                          @update:model-value="(v: number) => put('pxScale', v)"
                      :overridden="isOverridden('pxScale')" @unlock="unlock('pxScale')" />
            </div>
            <div style="margin-top:8px">
              <ParamField :model-value="Number(eff('upMax') ?? 2816)"
                          :cfg="{ min: 1024, max: 4096, step: 64, precision: 0, common: [1536, 3072], def: 2816 }"
                          label="长边上限" unit="px" @update:model-value="(v: number) => put('upMax', v)"
                      :overridden="isOverridden('upMax')" @unlock="unlock('upMax')" />
            </div>
          </template>
        </div>
      </div>
    </section>

    <section>
      <div class="grp">采样</div>
      <div class="pad">
        <ParamField :model-value="eff('steps')" :cfg="cfgOf('steps')" label="步数"
                    @update:model-value="(v: number) => put('steps', v)"
                      :overridden="isOverridden('steps')" @unlock="unlock('steps')" />
        <div class="two" style="margin-top:8px">
          <ParamField :model-value="eff('cfg')" :cfg="cfgOf('cfg')" label="CFG"
                      @update:model-value="(v: number) => put('cfg', v)"
                      :overridden="isOverridden('cfg')" @unlock="unlock('cfg')" />
          <ParamField :model-value="eff('denoise')" :cfg="cfgOf('denoise')" label="denoise"
                      @update:model-value="(v: number) => put('denoise', v)"
                      :overridden="isOverridden('denoise')" @unlock="unlock('denoise')" />
        </div>
        <div v-if="Number(eff('cfg') ?? 1) <= 1.01" class="hint cfg-off" role="status">
          当前 CFG = {{ Number(eff('cfg') ?? 1) }}：负面提示词不参与采样，写多写少都不影响这张图。要让它生效，把 CFG 调到 1.05 以上。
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

    <WorkflowPanel v-if="wfOpen" @close="wfOpen = false" />

    <div v-if="!taskRepair" class="genbar">
      <div class="est" :title="est ? '当前批次还有 ' + est + ' 张待生成' : '当前批次没有待生成任务'">
        <span class="mono">待生成</span><b class="mono">{{ est }}</b><span class="mono">张</span>
        <span v-if="draftN" class="mono draftn" title="参数体检未通过，去任务中心看原因">待修正 {{ draftN }}</span>
      </div>
      <button class="ghost" style="flex:1" title="查看排队、失败与日志" @click="S.ws = 'queue'">任务中心 →</button>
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
.scopehint{padding:0 var(--studio-gutter) var(--sp2);color:var(--text-group);font-size:var(--fs-11-5);border-bottom:1px solid var(--border-subtle);flex:none}
.scopehint .mixed{color:var(--warning)}
.tabbar{padding:var(--sp2) var(--studio-gutter);flex:none;position:relative;z-index:61;background:var(--bg-surface)}
.tabseg{width:100%}
.tabseg :deep(button){padding-inline:var(--sp1);white-space:nowrap}
.card-mask{position:fixed;inset:0;background:rgba(6,6,7,.55);z-index:60;display:flex;align-items:center;justify-content:center;padding:24px}
.card-box{width:min(540px,94vw);max-height:min(74vh,680px);display:flex;flex-direction:column;background:var(--bg-surface);
  border:1px solid var(--border-default);border-radius:var(--r-lg);overflow:hidden;box-shadow:0 24px 64px #000b}
.card-box header{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--border-subtle);flex:none}
.card-body{flex:1;min-height:0;overflow:auto}
.tab-sum{display:flex;justify-content:flex-end;padding:var(--sp2) var(--studio-gutter) 0;color:var(--text-group);font-size:var(--fs-11-5)}
section{border-bottom:1px solid var(--border-subtle);flex:none}
section .grp{padding:var(--sp2) var(--studio-gutter) 0;border-top:0;min-height:var(--studio-action);
  display:flex;align-items:center;font-size:var(--fs-13);font-weight:600;letter-spacing:normal;color:var(--text-primary)}
.pad{padding:var(--sp2) var(--studio-gutter) var(--sp3)}
.field{display:flex;flex-direction:column;gap:var(--sp1)}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sp2)}
.lbl{font-size:var(--fs-12);color:var(--text-secondary)}
.lock{float:right;font-style:normal;font-size:var(--fs-10);color:var(--accent);cursor:pointer;
  border:1px solid rgba(210,245,120,.35);border-radius:3px;padding:0 4px}
.size-heading,.split-heading{justify-content:space-between;gap:var(--sp2)}
.size-value{font-size:var(--fs-14);font-weight:600;color:var(--text-primary);white-space:nowrap}
.size-value.blocked{color:var(--warning)}
.size-meta,.resample-fields,.second-stage{margin-top:var(--sp2)}
.ratios{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:var(--sp1)}
.ratios button{height:var(--studio-control);padding:0;font-size:var(--fs-12);background:var(--bg-input);
  color:var(--text-secondary);box-shadow:none}
.ratios button:hover{background:var(--bg-hover)}
.ratios button[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.whrow{display:flex;align-items:center;gap:var(--sp2);margin-top:var(--sp2)}
.whrow label{flex:1;min-width:0;display:flex;align-items:center;gap:var(--sp1);font-size:var(--fs-12);white-space:nowrap}
.whrow input{flex:1;min-width:0;height:var(--studio-control);font-size:var(--fs-12);text-align:right}
.ratio-lock{flex:none;display:grid;place-items:center;width:var(--studio-control);height:var(--studio-control);padding:0;
  background:var(--bg-input);color:var(--text-secondary);box-shadow:none}
.ratio-lock:hover{background:var(--bg-hover)}
.ratio-lock[aria-pressed=true]{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.segline{display:grid;grid-template-columns:4em minmax(0,1fr);align-items:center;gap:var(--sp2);
  margin-top:var(--sp2);font-size:var(--fs-12)}
.parameter-label{color:var(--text-secondary);white-space:nowrap}
.insp :deep(.seg button){min-height:calc(var(--studio-control) - 6px);padding-block:0;white-space:nowrap}
.gsum{margin-inline-start:auto;font-weight:400;color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.adv{margin-top:var(--sp2)}
.tiny{min-height:var(--studio-control);padding:0 var(--sp1);font-size:var(--fs-11-5);box-shadow:none;white-space:nowrap}
.genbar{position:sticky;bottom:0;display:flex;align-items:center;gap:var(--sp2);padding:var(--sp2) var(--studio-gutter);
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);margin-top:auto;flex:none}
.est{display:flex;align-items:baseline;gap:5px;color:var(--text-group)}
.est b{color:var(--text-primary);font-size:var(--fs-15);font-weight:600}
.cfg-off{margin-top:6px;color:var(--warning);line-height:1.5}
.est .draftn{margin-left:6px;color:var(--warning);font-size:var(--fs-10-5)}
</style>
