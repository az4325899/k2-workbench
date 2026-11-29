<script setup lang="ts">
// 属性检查器：模型感知参数控件 / 可搜索采样器 / LoRA 栈 / 三层作用域
import { computed, ref } from 'vue'
import Seg from '../components/Seg.vue'
import ParamField from '../components/ParamField.vue'
import RangeField from '../components/RangeField.vue'
import SearchSelect from '../components/SearchSelect.vue'
import LoraStack from './LoraStack.vue'
import WorkflowPanel from '../components/WorkflowPanel.vue'
import { S, writeSetting, say, refresh, loadScope, pullState } from '../stores/useApp'
import { api } from '../api'

const scopeOpts = computed(() => [
  { v: 'global', t: '全局' },
  { v: 'batch', t: '批次' },
  { v: 'task', t: `任务${S.selTasks.size ? '(' + S.selTasks.size + ')' : ''}` },
])

const wfOpen = ref(false)
const advOpen = ref(false)
const loraOpen = ref(false)
const twoOpen = ref(false)
const modelOpen = ref(false)
const postOpen = ref(false)
const eff = (k: string) => {
  const d = S.scopeData
  if (d && d.effective && k in d.effective) return d.effective[k]
  return (S.settings as any)[k]
}
const taskLocked = computed<string[]>(() => {
  if (S.scope !== 'task' || !S.scopeData?.tasks?.length) return []
  return S.scopeData.tasks[0]?.locked || []
})
const isLocked = (k: string) => taskLocked.value.includes(k)

function setScope(v: string) {
  if (v === 'task' && !S.selTasks.size) { say('先在任务表勾选任务，再切到任务作用域'); return }
  S.scope = v as any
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

const plan = computed(() => {
  const up = Math.max(1, upNum.value)
  const direct = upModeNow.value === 'direct'
  if (outW.value >= 64 && outH.value >= 64) {
    const fw = r8(outW.value), fh = r8(outH.value)
    const bw = direct ? fw : r8(fw / up)
    const bh = direct ? fh : r8(fh / up)
    return { fw, fh, bw, bh, up, direct, mp: (fw * fh) / 1e6, capped: false, manual: true }
  }
  const [a, b] = ratioNow.value.split(':').map(Number)
  const area = 1024 * 1024 * Number(eff('pxScale') || 1)
  const bw = Math.max(256, Math.round(Math.sqrt((area * a) / b) / 16) * 16)
  const bh = Math.max(256, Math.round(((bw * b) / a) / 16) * 16)
  let fw = direct ? bw : Math.round(bw * up)
  let fh = direct ? bh : Math.round(bh * up)
  const cap = Number(eff('upMax') || 2816)
  const long = Math.max(fw, fh)
  const capped = long > cap
  if (capped) { const k = cap / long; fw = r8(fw * k); fh = r8(fh * k) }
  return { fw, fh, bw: direct ? fw : bw, bh: direct ? fh : bh, up, direct, mp: (fw * fh) / 1e6, capped, manual: false }
})

async function pickRatio(o: { v: string; w: number; h: number }) {
  await put('ratio', o.v)
  await put('outW', o.w)
  await put('outH', o.h)
}
function setOut(which: 'w' | 'h', raw: string) {
  const n = Math.max(0, Math.round(Number(raw) || 0))
  put(which === 'w' ? 'outW' : 'outH', n)
}
async function clearOut() { await put('outW', 0); await put('outH', 0) }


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
  const lo = Number(eff('loraMin') ?? 0), hi = Number(eff('loraMax') ?? 0)
  return `随机 · ${lo}–${hi}`
})
const squeezed = computed(() => {
  const m = String(eff('loraMode') || 'none')
  if (!['random', 'custom_pool'].includes(m)) return false
  const hi = Number(eff('loraMax') ?? 0), w = Number(eff('loraWMax') ?? 0), cap = Number(eff('loraWSumMax') ?? 0)
  return hi > 0 && w > 0 && cap > 0 && hi * w > cap + 1e-9
})

const est = computed(() => S.tasks.filter(t => t.status === 'pending').length)
const draftN = computed(() => S.tasks.filter(t => t.status === 'draft').length)

async function gen() {
  if (!est.value && !S.selTasks.size) return say('没有待生成的任务')
  try {
    const ids = [...S.selTasks]
    const r = await api.run(S.batch, ids.length ? ids : undefined)
    if (!r.ok) { say('无法开始：' + r.error); return }
    say(r.appended ? `已追加 ${r.appended} 个任务到当前队列` : `已开始生成 ${est.value} 张（${ids.length ? '选中任务' : '整个批次'}）`)
    await pullState()
    await refresh()
  } catch (e: any) { say('运行队列失败：' + e.message) }
}
async function applyPreset(n: string) {
  const r = await api.preset(n)
  Object.assign(S.settings, r.settings)
  await loadScope()
  say('已应用预设：' + n)
}
</script>

<template>
  <aside class="insp scroll">
    <div class="scopebar">
      <div class="presets">
        <button class="ghost tiny" title="少步数、单阶段" @click="applyPreset('speed')">速度</button>
        <button class="ghost tiny" title="8 步 + 二阶段" @click="applyPreset('balanced')">均衡</button>
        <button class="ghost tiny" title="12 步 + 直出大图" @click="applyPreset('quality')">画质</button>
      </div>
      <Seg class="scopeseg" :model-value="S.scope" :options="scopeOpts" @update:model-value="setScope" />
    </div>
    <div class="scopehint mono">
      {{ S.scope === 'global' ? '作用于所有批次 · 默认值'
        : S.scope === 'batch' ? '仅覆盖当前批次 · 未改字段跟随全局'
        : `锁定 ${S.selTasks.size} 个任务 · 未改字段跟随批次` }}
      <span v-if="S.scopeData?.mixed?.length" class="mixed"> · 混合 {{ S.scopeData.mixed.length }} 项</span>
    </div>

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
      <div class="grp">输出尺寸</div>
      <div class="pad">
        <div class="ratios">
          <button v-for="o in RATIOS" :key="o.v" :class="{ on: outW > 0 && outH > 0 && outW === o.w && outH === o.h }"
                  @click="pickRatio(o)">{{ o.v }}</button>
        </div>
        <div class="whrow">
          <label>宽<input type="number" :value="outW || plan.bw" min="64" max="4096" step="8"
                          @change="setOut('w', ($event.target as HTMLInputElement).value)"></label>
          <span class="x">×</span>
          <label>高<input type="number" :value="outH || plan.bh" min="64" max="4096" step="8"
                          @change="setOut('h', ($event.target as HTMLInputElement).value)"></label>
          <button class="ghost tiny" v-if="outW > 0 || outH > 0" title="改回按比例自动计算" @click="clearOut">自动</button>
        </div>
        <div class="segline">
          <Seg :model-value="upModeNow"
               :options="[{ v: 'direct', t: '单阶段直出' }, { v: 'latent', t: '二阶段重绘' }]"
               @update:model-value="(v: string) => put('upMode', v)" />
        </div>
        <div class="segline" v-if="upModeNow !== 'direct'">
          <Seg :model-value="String(upNum)"
               :options="[{ v: '1.5', t: '×1.5' }, { v: '2', t: '×2' }, { v: '3', t: '×3' }]"
               @update:model-value="(v: string) => put('up', +v)" />
        </div>
        <div class="readout planline" style="margin-top:8px">
          <span class="mono dim">{{ plan.bw }}×{{ plan.bh }} →</span>
          <b class="mono">{{ plan.fw }}×{{ plan.fh }}</b>
          <span class="mono dim">{{ plan.mp.toFixed(2) }} MP</span>
          <span v-if="!plan.direct && plan.up > 1.01" class="mono dim">×{{ plan.up }}</span>
        </div>
        <div class="hint" style="margin-top:6px">
          {{ plan.direct
            ? '一次按输出尺寸生成，细节最实；时间随像素线性增长'
            : '先出小图再放大重绘，构图不变；denoise 越高细节越多也越容易出噪点' }}
        </div>
        <div class="hint" v-if="plan.capped" style="margin-top:4px;color:var(--warning)">已按长边上限 {{ eff('upMax') }} 截断</div>
        <div class="adv" v-if="upModeNow !== 'direct'" style="margin-top:10px;padding-top:8px;border-top:1px dashed var(--border-subtle)">
          <button class="ghost tiny" @click="twoOpen = !twoOpen">{{ twoOpen ? '收起二段参数' : '二段参数：步数 / denoise / 采样器' }}</button>
          <template v-if="twoOpen">

        <div class="two">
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

    <section>
      <div class="grp">LoRA 挂载<span class="gsum mono">{{ loraSummary }}</span><button class="ghost tiny" style="float:right" @click="loraOpen = !loraOpen">{{ loraOpen ? '收起' : '展开' }}</button></div>
      <div class="pad" v-show="loraOpen">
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
            <select :value="eff('loraPool')" @change="put('loraPool', ($event.target as HTMLSelectElement).value)">
              <option value="all_krea">全部 Krea LoRA</option>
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
          <div class="two" style="margin-top:6px">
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
          <button style="margin-top:8px;width:100%" @click="S.picker = true">从资产库挑选</button>
        </div>
      </div>
    </section>

    <section>
      <div class="grp">后处理<button class="ghost tiny" style="float:right" @click="postOpen = !postOpen">{{ postOpen ? '收起' : '展开' }}</button></div>
      <div class="pad" v-show="postOpen">
        <ParamField :model-value="Number(eff('sharpen') ?? 30)"
                    :cfg="sharpenCfg"
                    label="锐化" unit="%" @update:model-value="(v: number) => put('sharpen', v)"
                      :overridden="isOverridden('sharpen')" @unlock="unlock('sharpen')" />
        <div class="hint" style="margin-top:4px">保存时对成图做 UnsharpMask 后处理，0 = 关闭</div>
      </div>
    </section>

    <section>
      <div class="grp">输出</div>
      <div class="pad">
        <input :value="eff('outDir')" @change="put('outDir', ($event.target as HTMLInputElement).value)" />
      </div>
    </section>

    <WorkflowPanel v-if="wfOpen" @close="wfOpen = false" />

    <div class="genbar">
      <div class="est" :class="{ clickable: est > 0 }" :title="est ? '点击开始跑队列里的任务' : ''" @click="est && gen()">
        <span class="mono">待生成</span><b class="mono">{{ est }}</b><span class="mono">张</span>
        <span v-if="draftN" class="mono draftn" title="参数体检未通过，去任务中心看原因">待修正 {{ draftN }}</span>
      </div>
      <button class="ghost" title="刷新" @click="refresh()">↻</button>
      <button class="ghost" style="flex:1" :disabled="est === 0" :title="est === 0 ? '当前没有待生成的任务' : '运行队列中待生成的任务'" @click="gen">
        运行队列{{ est ? ' (' + est + ')' : '' }}
      </button>
    </div>
  </aside>
</template>

<style scoped>
.insp{grid-row:2;width:100%;min-width:0;background:var(--bg-surface);border-left:1px solid var(--border-subtle);
  display:flex;flex-direction:column;overflow:auto}
.scopebar{display:flex;align-items:center;gap:8px;padding:8px 12px 6px}
.presets{display:flex;gap:2px;flex:none}
.scopeseg{flex:1;min-width:0}
.scopehint{padding:0 12px 8px;color:var(--text-group);font-size:10.5px;border-bottom:1px solid var(--border-subtle)}
.scopehint .mixed{color:var(--warning)}
section{border-bottom:1px solid var(--border-subtle)}
.pad{padding:8px 12px 14px}
.field{display:flex;flex-direction:column;gap:4px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.lbl{font-size:12px;color:var(--text-secondary)}
.lock{float:right;font-style:normal;font-size:10px;color:var(--accent);cursor:pointer;
  border:1px solid rgba(210,245,120,.35);border-radius:3px;padding:0 4px}
.readout{display:flex;justify-content:space-between;font-size:11px;color:var(--text-group);
  padding:5px 8px;background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:var(--r-sm)}
.readout b{color:var(--text-primary)}
.planline{gap:6px;align-items:baseline;justify-content:flex-start}
.planline b{font-size:12px}
.ratios{display:grid;grid-template-columns:repeat(6,1fr);gap:3px}
.ratios button{padding:4px 0;font-size:11px;background:var(--bg-input);border:1px solid var(--border-default);
  box-shadow:none;color:var(--text-secondary);border-radius:3px}
.ratios button.on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.whrow{display:flex;align-items:center;gap:6px;margin-top:8px}
.whrow label{flex:1;display:flex;align-items:center;gap:5px;font-size:11px;color:var(--text-group)}
.whrow input{flex:1;min-width:0;height:24px;font-size:12px;font-variant-numeric:tabular-nums}
.whrow .x{color:var(--text-group);font-size:11px}
.segline{margin-top:8px}
.gsum{float:right;margin-right:6px;font-weight:400;color:var(--text-secondary);letter-spacing:0}
.adv{margin-top:10px;padding-top:8px;border-top:1px dashed var(--border-subtle)}
.tiny{padding:0 6px;font-size:10px;line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.genbar{position:sticky;bottom:0;display:flex;align-items:center;gap:8px;padding:10px 12px;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);margin-top:auto;
  box-shadow:0 -8px 16px rgba(0,0,0,.25)}
.est{display:flex;align-items:baseline;gap:5px;color:var(--text-group)}
.est b{color:var(--text-primary);font-size:15px;font-weight:600}
.est.clickable{cursor:pointer}
.est .draftn{margin-left:6px;color:var(--warning);font-size:10.5px}
</style>
