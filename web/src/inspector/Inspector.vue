<script setup lang="ts">
import { computed } from 'vue'
import Scrub from '../components/Scrub.vue'
import Seg from '../components/Seg.vue'
import LoraStack from './LoraStack.vue'
import { S, writeSetting, say, refresh, loadScope } from '../stores/useApp'
import { api } from '../api'

const scopeOpts = computed(() => [
  { v: 'global', t: '全局' },
  { v: 'batch', t: '批次' },
  { v: 'task', t: `任务${S.selTasks.size ? '(' + S.selTasks.size + ')' : ''}` },
])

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
  if (v === 'task' && !S.selTasks.size) {
    say('先在任务表勾选任务，再切到任务作用域')
    return
  }
  S.scope = v as any
  loadScope()
}
function put(k: string, v: any) { writeSetting(k, v) }
async function followUp(k: string) {
  await api.unlock([...S.selTasks], [k])
  await loadScope()
  say(`「${k}」已恢复跟随上级`)
}

/** 模型友好名：中文/产品名 + 精度，原始文件名作副标题 */
const KNOWN: Record<string, string> = {
  'krea2_turbo_int8_convrot.safetensors': 'Krea2 Turbo · int8',
  'krea2_turbo_nvfp4.safetensors': 'Krea2 Turbo · NVFP4',
  'krea2_turbo-Q4_K_M.gguf': 'Krea2 Turbo · GGUF Q4_K_M',
  'qwen3vl_4b_int8_convrot.safetensors': 'Qwen3-VL 4B · int8',
  'qwen3vl_4b_fp8_scaled.safetensors': 'Qwen3-VL 4B · FP8',
  'qwen_image_vae.safetensors': 'Qwen-Image VAE',
}
const pretty = (f: string) => KNOWN[f] || f.replace(/\.(safetensors|gguf|ckpt|pt)$/i, '')
const modelOpts = (list: string[]) => list.map(f => ({ v: f, label: pretty(f), raw: f }))

/** 按当前参数推算：基础 → 放大 → 最终尺寸与像素（与后端同一公式） */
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
  fw = Math.round(fw / 8) * 8; fh = Math.round(fh / 8) * 8
  return { ratio, w, h, up, fw, fh, mp: (fw * fh) / 1e6, capped }
})

const est = computed(() => S.tasks.filter(t => ['pending', 'draft'].includes(t.status)).length)

async function gen() {
  try {
    const r = await api.run(S.batch)
    say(r.ok ? `开始生成（${est.value} 张待跑）` : '无法开始：' + r.error)
  } catch (e: any) { say('生成失败：' + e.message) }
}
async function doFree() {
  try {
    const r = await api.freeVram(true)
    say(r.ok ? '已释放显存（模型已卸载）' : '未释放：' + r.error)
    await refresh()
  } catch (e: any) { say('释放失败：' + e.message) }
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
          <select :value="eff('unet')" @change="put('unet', ($event.target as HTMLSelectElement).value)">
            <option v-for="m in modelOpts(S.models.unet)" :key="m.v" :value="m.v">{{ m.label }}</option>
          </select>
          <span class="hint mono">{{ eff('unet') }}</span>
        </div>
        <div class="field" style="margin-top:10px">
          <label class="lbl">CLIP</label>
          <select :value="eff('clip')" @change="put('clip', ($event.target as HTMLSelectElement).value)">
            <option v-for="m in modelOpts(S.models.clip)" :key="m.v" :value="m.v">{{ m.label }}</option>
          </select>
          <span class="hint mono">{{ eff('clip') }}</span>
        </div>
        <div class="field" style="margin-top:10px">
          <label class="lbl">VAE</label>
          <select :value="eff('vae')" @change="put('vae', ($event.target as HTMLSelectElement).value)">
            <option v-for="m in modelOpts(S.models.vae)" :key="m.v" :value="m.v">{{ m.label }}</option>
          </select>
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
          <LoraStack @add="S.picker = true" />
        </div>
        <div v-else-if="['random', 'custom_pool'].includes(eff('loraMode'))" style="margin-top:8px">
          <label class="lbl">候选池</label>
          <select :value="eff('loraPool')" @change="put('loraPool', ($event.target as HTMLSelectElement).value)">
            <option value="all_krea">全部 Krea LoRA</option>
            <option value="custom">自选清单</option>
            <option value="category">按分类随机</option>
            <option value="all">全部 LoRA</option>
          </select>
          <template v-if="eff('loraPool') === 'category'">
            <label class="lbl" style="margin-top:6px">分类</label>
            <select :value="eff('loraCategory')" @change="put('loraCategory', ($event.target as HTMLSelectElement).value)">
              <option v-for="c in ['官方风格', '画师画风', '光影画质', '角色', '其他']" :key="c" :value="c">{{ c }}</option>
            </select>
          </template>
          <div class="two" style="margin-top:6px">
            <Scrub :model-value="eff('loraMin')" :min="0" :max="6" :step="1" label="最少"
                   @update:model-value="(v: number) => put('loraMin', v)" />
            <Scrub :model-value="eff('loraMax')" :min="0" :max="6" :step="1" label="最多"
                   @update:model-value="(v: number) => put('loraMax', v)" />
          </div>
        </div>
        <div v-else class="mono" style="margin-top:6px">
          {{ eff('loraMode') === 'none' ? '不加载 LoRA' : `每图随机 ${eff('loraMin')}~${eff('loraMax')} 个` }}
        </div>
        <button v-if="eff('loraMode') !== 'fixed'" style="margin-top:8px;width:100%"
                @click="S.picker = true">从资产库挑选</button>
      </div>
    </section>

    <section>
      <div class="grp">尺寸与放大</div>
      <div class="pad">
        <Scrub :model-value="eff('pxScale')" :min="0.7" :max="1.4" :step="0.05" label="基图倍率"
               @update:model-value="(v: number) => put('pxScale', v)" />
        <div style="margin-top:8px">
          <Seg :model-value="String(eff('up'))"
               :options="[{ v: '1', t: '×1' }, { v: '1.5', t: '×1.5' }, { v: '2', t: '×2' }, { v: '3', t: '×3' }]"
               @update:model-value="(v: string) => put('up', +v)" />
        </div>
        <div class="readout" style="margin-top:8px">
          <span>基础 <b class="mono">{{ sizePlan.w }}×{{ sizePlan.h }}</b></span>
          <span>×{{ sizePlan.up }}</span>
        </div>
        <div class="readout" style="margin-top:6px">
          <span>最终 <b class="mono">{{ sizePlan.fw }}×{{ sizePlan.fh }}</b></span>
          <span class="mono">{{ sizePlan.mp.toFixed(2) }} MP · {{ sizePlan.ratio }}</span>
        </div>
        <div class="hint" v-if="sizePlan.capped" style="margin-top:4px">
          已受长边上限 {{ eff('upMax') }} 限制
        </div>
        <div class="two" style="margin-top:8px">
          <Scrub :model-value="eff('upDen')" :min="0.1" :max="0.8" :step="0.02" label="二段 denoise"
                 @update:model-value="(v: number) => put('upDen', v)" />
          <Scrub :model-value="eff('upSteps')" :min="1" :max="30" :step="1" label="二段步数"
                 @update:model-value="(v: number) => put('upSteps', v)" />
        </div>
      </div>
    </section>

    <section>
      <div class="grp">采样</div>
      <div class="pad">
        <Scrub :model-value="eff('steps')" :min="1" :max="40" :step="1" label="步数"
               @update:model-value="(v: number) => put('steps', v)" />
        <div class="two" style="margin-top:8px">
          <Scrub :model-value="eff('cfg')" :min="1" :max="8" :step="0.1" label="CFG"
                 @update:model-value="(v: number) => put('cfg', v)" />
          <Scrub :model-value="eff('denoise')" :min="0.1" :max="1" :step="0.05" label="denoise"
                 @update:model-value="(v: number) => put('denoise', v)" />
        </div>
        <div class="two" style="margin-top:8px">
          <div><label class="lbl">采样器</label>
            <input :value="eff('sampler')" @change="put('sampler', ($event.target as HTMLInputElement).value)" /></div>
          <div><label class="lbl">调度器</label>
            <input :value="eff('scheduler')" @change="put('scheduler', ($event.target as HTMLInputElement).value)" /></div>
        </div>
        <div class="hint" style="margin-top:6px">CFG=1 时走 ConditioningZeroOut（Turbo 推荐）</div>
        <div class="row" style="margin-top:8px;gap:4px">
          <button style="flex:1" @click="applyPreset('speed')">速度</button>
          <button style="flex:1" @click="applyPreset('balanced')">均衡</button>
          <button style="flex:1" @click="applyPreset('quality')">画质</button>
        </div>
      </div>
    </section>

    <section>
      <div class="grp">显存策略</div>
      <div class="pad">
        <Seg :model-value="eff('vramPolicy') || 'auto'"
             :options="[{ v: 'auto', t: '自动' }, { v: 'performance', t: '性能优先' }, { v: 'lowvram', t: '低显存' }]"
             @update:model-value="(v: string) => put('vramPolicy', v)" />
        <div class="mono" style="margin-top:6px">
          {{ (eff('vramPolicy') || 'auto') === 'auto' ? 'OOM 或手动时才释放模型'
             : (eff('vramPolicy') === 'performance' ? '模型常驻，不主动释放' : '每张后回收缓存，模型不卸载') }}
        </div>
        <button style="margin-top:8px;width:100%" @click="doFree">释放显存（卸载模型）</button>
      </div>
    </section>

    <section>
      <div class="grp">输出</div>
      <div class="pad">
        <input :value="eff('outDir')" @change="put('outDir', ($event.target as HTMLInputElement).value)" />
      </div>
    </section>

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
.scopebar :deep(.seg){flex:1}
.scopehint{padding:0 12px 8px;color:var(--text-group);font-size:10.5px;
  border-bottom:1px solid var(--border-subtle)}
.scopehint .mixed{color:var(--warning)}
section{border-bottom:1px solid var(--border-subtle)}
.pad{padding:8px 12px 14px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.lock{float:right;font-style:normal;font-size:10px;color:var(--accent);cursor:pointer;
  border:1px solid rgba(210,245,120,.35);border-radius:3px;padding:0 4px}
.genbar{position:sticky;bottom:0;display:flex;align-items:center;gap:8px;padding:10px 12px;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);margin-top:auto;
  box-shadow:0 -8px 16px rgba(0,0,0,.25)}
.est{display:flex;align-items:baseline;gap:5px;color:var(--text-group)}
.est b{color:var(--text-primary);font-size:15px;font-weight:600}
</style>
