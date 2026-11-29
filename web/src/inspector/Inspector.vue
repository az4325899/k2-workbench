<script setup lang="ts">
// 属性检查器：模型感知参数控件 / 可搜索采样器 / LoRA 栈 / 三层作用域
import { computed, ref } from 'vue'
import Seg from '../components/Seg.vue'
import ParamField from '../components/ParamField.vue'
import RangeField from '../components/RangeField.vue'
import SearchSelect from '../components/SearchSelect.vue'
import LoraStack from './LoraStack.vue'
import WorkflowPanel from '../components/WorkflowPanel.vue'
import { S, writeSetting, say, refresh, loadScope } from '../stores/useApp'
import { api } from '../api'

const scopeOpts = computed(() => [
  { v: 'global', t: '全局' },
  { v: 'batch', t: '批次' },
  { v: 'task', t: `任务${S.selTasks.size ? '(' + S.selTasks.size + ')' : ''}` },
])

const wfOpen = ref(false)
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
const sizePlan = computed(() => {
  const ratio = (() => {
    const first = [...S.selTasks][0]
    const t = first ? S.tasks.find(x => x.id === first) : null
    return t?.ratio || '2:3'
  })()
  const [a, b] = ratio.split(':').map(Number)
  const area = 1024 * 1024 * Number(eff('pxScale') || 1)
  const w = Math.max(256, Math.round(Math.sqrt((area * a) / b) / 16) * 16)
  const h = Math.max(256, Math.round(((w * b) / a) / 16) * 16)
  const up = Number(eff('up') || 1)
  const cap = Number(eff('upMax') || 2816)
  let fw = Math.round(w * up), fh = Math.round(h * up)
  const long = Math.max(fw, fh)
  const capped = long > cap
  if (capped) { const k = cap / long; fw = Math.round(fw * k); fh = Math.round(fh * k) }
  return { ratio, w, h, up, fw, fh, mp: (fw * fh) / 1e6, capped }
})

const KNOWN: Record<string, string> = {
  'krea2_turbo_int8_convrot.safetensors': 'Krea2 Turbo · int8',
  'krea2_turbo_nvfp4.safetensors': 'Krea2 Turbo · NVFP4',
  'krea2_turbo-Q4_K_M.gguf': 'Krea2 Turbo · GGUF Q4_K_M',
  'qwen3vl_4b_int8_convrot.safetensors': 'Qwen3-VL 4B · int8',
  'qwen3vl_4b_fp8_scaled.safetensors': 'Qwen3-VL 4B · FP8',
  'qwen_image_vae.safetensors': 'Qwen-Image VAE',
}

const est = computed(() => S.tasks.filter(t => ['pending', 'draft'].includes(t.status)).length)

async function gen() {
  try {
    const ids = [...S.selTasks]
    const r = await api.run(S.batch, ids.length ? ids : undefined)
    say(r.ok ? (ids.length ? `开始生成选中的 ${ids.length} 个任务` : `开始生成（${est.value} 张待跑）`) : '无法开始：' + r.error)
  } catch (e: any) { say('生成失败：' + e.message) }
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
      <Seg :model-value="S.scope" :options="scopeOpts" @update:model-value="setScope" />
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
        <div class="field" style="margin-top:10px">
          <label class="lbl">CLIP</label>
          <SearchSelect :model-value="String(eff('clip') || '')" :options="S.models.clip" ckey="clip"
                        :labels="KNOWN" @update:model-value="(v: string) => put('clip', v)" />
        </div>
        <div class="row" style="margin-top:8px">
          <button class="ghost tiny" @click="wfOpen = true">读取工作流…</button>
          <span class="hint">从 ComfyUI 工作流提取参数</span>
        </div>
        <div class="field" style="margin-top:10px">
          <label class="lbl">VAE</label>
          <SearchSelect :model-value="String(eff('vae') || '')" :options="S.models.vae" ckey="vae"
                        :labels="KNOWN" @update:model-value="(v: string) => put('vae', v)" />
        </div>
      </div>
    </section>

    <section>
      <div class="grp">LoRA 挂载</div>
      <div class="pad">
        <Seg :model-value="eff('loraMode')"
             :options="[{ v: 'none', t: '无' }, { v: 'fixed', t: '固定' }, { v: 'random', t: '随机' }, { v: 'custom_pool', t: '自选池' }]"
             @update:model-value="(v: string) => put('loraMode', v)" />

        <div v-if="eff('loraMode') === 'fixed'" style="margin-top:8px">
          <LoraStack :list="(eff('loraFixed') || []) as any[]"
                     @commit="(v: any[]) => put('loraFixed', v)" @add="S.picker = true" />
        </div>

        <div v-else-if="['random', 'custom_pool'].includes(eff('loraMode'))" style="margin-top:8px">
          <div class="field">
            <label class="lbl">候选池</label>
            <select :value="eff('loraPool')" @change="put('loraPool', ($event.target as HTMLSelectElement).value)">
              <option value="all_krea">全部 Krea LoRA</option>
              <option value="custom">自选清单</option>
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
                        label="每图最少" @update:model-value="(v: number) => put('loraMin', v)" />
            <ParamField :model-value="eff('loraMax')" :cfg="{ min: 0, max: 6, step: 1, precision: 0, def: 2 }"
                        label="最多" @update:model-value="(v: number) => put('loraMax', v)" />
          </div>
          <div style="margin-top:8px">
            <RangeField :min="0.05" :max="1.5" :step="0.01" label="随机权重区间"
                        :lo="Number(eff('loraWMin') ?? 0.4)" :hi="Number(eff('loraWMax') ?? 0.9)"
                        lo-label="下限" hi-label="上限"
                        @update:lo="(v: number) => put('loraWMin', v)"
                        @update:hi="(v: number) => put('loraWMax', v)" />
          </div>
          <button style="margin-top:8px;width:100%" @click="S.picker = true">从资产库挑选</button>
        </div>
      </div>
    </section>

    <section>
      <div class="grp">尺寸与放大</div>
      <div class="pad">
        <ParamField :model-value="eff('pxScale')" :cfg="cfgOf('pxScale')" label="基图倍率" unit="×"
                    @update:model-value="(v: number) => put('pxScale', v)" />
        <div style="margin-top:8px">
          <Seg :model-value="String(eff('up'))"
               :options="[{ v: '1', t: '×1' }, { v: '1.5', t: '×1.5' }, { v: '2', t: '×2' }, { v: '3', t: '×3' }]"
               @update:model-value="(v: string) => put('up', +v)" />
        </div>
        <div style="margin-top:8px">
          <Seg :model-value="String(eff('upMode') || 'latent')"
               :options="[{ v: 'latent', t: '缩放重绘' }, { v: 'direct', t: '直出大图' }]"
               @update:model-value="(v: string) => put('upMode', v)" />
        </div>
        <div class="hint" style="margin-top:6px">
          {{ String(eff('upMode') || 'latent') === 'direct'
            ? '按最终尺寸一次生成（单阶段），画质最好；耗时约为基图的 2–3 倍'
            : '先 latent 放大再低 denoise 重绘，保持构图；denoise 越高噪点越多' }}
        </div>
        <div class="readout" style="margin-top:8px">
          <span>基础 <b class="mono">{{ sizePlan.w }}×{{ sizePlan.h }}</b></span>
          <span>×{{ sizePlan.up }}</span>
        </div>
        <div class="readout" style="margin-top:6px">
          <span>最终 <b class="mono">{{ sizePlan.fw }}×{{ sizePlan.fh }}</b></span>
          <span class="mono">{{ sizePlan.mp.toFixed(2) }} MP · {{ sizePlan.ratio }}</span>
        </div>
        <div style="margin-top:8px">
          <ParamField :model-value="Number(eff('upMax') ?? 2816)"
                      :cfg="{ min: 1024, max: 4096, step: 64, precision: 0, common: [1536, 3072], def: 2816 }"
                      label="长边上限" unit="px" @update:model-value="(v: number) => put('upMax', v)" />
        </div>
        <div class="hint" v-if="sizePlan.capped" style="margin-top:4px">当前最终尺寸已被长边上限截断</div>
      </div>
    </section>

    <section>
      <div class="grp">后处理</div>
      <div class="pad">
        <ParamField :model-value="Number(eff('sharpen') ?? 30)"
                    :cfg="sharpenCfg"
                    label="锐化" unit="%" @update:model-value="(v: number) => put('sharpen', v)" />
        <div class="hint" style="margin-top:4px">保存时对成图做 UnsharpMask 后处理，0 = 关闭</div>
      </div>
    </section>

    <section>
      <div class="grp">采样</div>
      <div class="pad">
        <ParamField :model-value="eff('steps')" :cfg="cfgOf('steps')" label="步数"
                    @update:model-value="(v: number) => put('steps', v)" />
        <div class="two" style="margin-top:8px">
          <ParamField :model-value="eff('cfg')" :cfg="cfgOf('cfg')" label="CFG"
                      @update:model-value="(v: number) => put('cfg', v)" />
          <ParamField :model-value="eff('denoise')" :cfg="cfgOf('denoise')" label="denoise"
                      @update:model-value="(v: number) => put('denoise', v)" />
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

    <section v-if="String(eff('upMode') || 'latent') !== 'direct'">
      <div class="grp">二阶段放大</div>
      <div class="pad">
        <div class="two">
          <ParamField :model-value="eff('upSteps')" :cfg="cfgOf('upSteps')" label="二段步数"
                      @update:model-value="(v: number) => put('upSteps', v)" />
          <div class="hint" v-if="Number(eff('up') || 1) > 1 && Number(eff('upSteps') || 0) < 4"
               style="color:#E3C77A">
            二段步数 &lt; 4 会把放大插值的网格纹固化 → 成图发糊，建议 8 步
          </div>
          <ParamField :model-value="eff('upDen')" :cfg="cfgOf('upDen')" label="二段 denoise"
                      @update:model-value="(v: number) => put('upDen', v)" />
        </div>
        <div style="margin-top:8px">
          <ParamField :model-value="eff('upCfg') ?? eff('cfg')" :cfg="cfgOf('upCfg')" label="二段 CFG"
                      @update:model-value="(v: number) => put('upCfg', v)" />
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
    </section>

    <section>
      <div class="grp">输出</div>
      <div class="pad">
        <input :value="eff('outDir')" @change="put('outDir', ($event.target as HTMLInputElement).value)" />
        <div class="row" style="margin-top:8px;gap:4px">
          <button style="flex:1" @click="applyPreset('speed')">速度</button>
          <button style="flex:1" @click="applyPreset('balanced')">均衡</button>
          <button style="flex:1" @click="applyPreset('quality')">画质</button>
        </div>
      </div>
    </section>

    <WorkflowPanel v-if="wfOpen" @close="wfOpen = false" />

    <div class="genbar">
      <div class="est"><span class="mono">待生成</span><b class="mono">{{ est }}</b><span class="mono">张</span></div>
      <button class="ghost" title="刷新" @click="refresh()">↻</button>
      <button class="primary" style="flex:1" @click="gen">开始生成</button>
    </div>
  </aside>
</template>

<style scoped>
.insp{grid-row:2;width:100%;min-width:0;background:var(--bg-surface);border-left:1px solid var(--border-subtle);
  display:flex;flex-direction:column;overflow:auto}
.scopebar{padding:10px 12px 6px}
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
.tiny{padding:0 6px;font-size:10px;line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.genbar{position:sticky;bottom:0;display:flex;align-items:center;gap:8px;padding:10px 12px;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);margin-top:auto;
  box-shadow:0 -8px 16px rgba(0,0,0,.25)}
.est{display:flex;align-items:baseline;gap:5px;color:var(--text-group)}
.est b{color:var(--text-primary);font-size:15px;font-weight:600}
</style>
