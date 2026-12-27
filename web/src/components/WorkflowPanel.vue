<script setup lang="ts">
import { aiName } from '../upscale'
// 工作流读取（模式 A：提取参数应用到内置配置）
import { computed, onMounted, ref } from 'vue'
import { S, say, loadScope } from '../stores/useApp'
import { api } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const emit = defineEmits<{ (e: 'close'): void }>()
const open = ref(true)
const panelEl = ref<HTMLElement>()
useDialogFocus(open, panelEl, () => { if (!busy.value) emit('close') })
const items = ref<any[]>([])
const kw = ref('')
const picked = ref<any>(null)
const parsed = ref<any>(null)
const busy = ref(false)
const scope = ref<string>(S.scope)
const parts = ref<string[]>(['model', 'lora', 'sampling', 'upscale'])
const applyPrompt = ref(false)
const err = ref('')

const list = computed(() => items.value.filter(x => !kw.value || x.name.toLowerCase().includes(kw.value.toLowerCase())))

onMounted(async () => {
  try { items.value = (await api.workflows()).items } catch (e: any) { err.value = '读取列表失败：' + e.message }
})

async function choose(w: any) {
  picked.value = w
  busy.value = true
  err.value = ''
  try {
    parsed.value = await api.workflowParse({ path: w.path })
  } catch (e: any) { err.value = e.message; parsed.value = null }
  finally { busy.value = false }
}

function pickFile() {
  const inp = document.createElement('input')
  inp.type = 'file'
  inp.accept = '.json'
  inp.onchange = async () => {
    const f = inp.files?.[0]
    if (!f) return
    busy.value = true
    err.value = ''
    try {
      const js = JSON.parse(await f.text())
      picked.value = { name: f.name }
      parsed.value = await api.workflowParse({ json: js })
    } catch (e: any) { err.value = '解析失败：' + (e.message || e); parsed.value = null }
    finally { busy.value = false }
  }
  inp.click()
}

async function apply() {
  const p = parsed.value
  if (!p) return
  if (p.missing?.length) { say('存在缺失模型/LoRA：' + p.missing.join('、') + '，请先补齐或手动选择'); return }
  const body = {
    params: p.params, loras: p.loras, stage2: p.stage2,
    scope: scope.value, batch: S.batch, ids: [...S.selTasks], parts: parts.value,
  }
  try {
    const r = await api.workflowApply(body)
    await loadScope()
    say(`已应用 ${r.applied.length} 项：${r.applied.join('、')}` +
        (r.unverified ? '（含未验证模型，执行前会再校验）' : ''))
    emit('close')
  } catch (e: any) {
    const msg = String(e.message || '')
    if (msg.includes('allowUnverified') || msg.includes('无法校验')) {
      if (!confirm(msg + '  —  仍然保存为「未验证草稿」？')) return
      try {
        const r = await api.workflowApply({ ...body, allowUnverified: true })
        await loadScope()
        say(`已存为未验证草稿：${r.applied.join('、')}（执行前会再校验）`)
        emit('close')
      } catch (e2: any) { say('保存失败：' + e2.message) }
      return
    }
    say('应用失败：' + msg)
  }
}
const toggle = (k: string) => { parts.value.includes(k) ? parts.value = parts.value.filter(x => x !== k) : parts.value.push(k) }
</script>

<template>
  <div class="mask" @click.self="emit('close')">
    <div ref="panelEl" class="box" role="dialog" aria-modal="true" aria-label="读取工作流" tabindex="-1">
      <header>
        <b>读取工作流</b>
        <span class="mono dim">模式 A：提取参数 → 应用内置配置（不执行原始工作流）</span>
        <div class="grow"></div>
        <button class="ghost" @click="pickFile">导入 JSON</button>
        <button class="ghost" @click="emit('close')">关闭</button>
      </header>

      <div class="split">
        <div class="left">
          <input v-model="kw" placeholder="搜索工作流…" class="mono" />
          <div class="list scroll">
            <div v-for="w in list" :key="w.path" class="it" :class="{ on: picked?.path === w.path }" @click="choose(w)">
              <span class="nm">{{ w.name }}</span>
              <span class="mono dim">{{ (w.size / 1024).toFixed(0) }}KB</span>
            </div>
            <div v-if="!list.length" class="dim mono pad">没有找到工作流（可在 ComfyUI 里保存后刷新）</div>
          </div>
        </div>

        <div class="right scroll">
          <div v-if="err" class="err mono">{{ err }}</div>
          <div v-else-if="busy" class="dim mono pad">解析中…</div>
          <template v-else-if="parsed">
            <div class="grp">识别到的参数</div>
            <div class="kv mono">
              <span>模型</span><b>{{ parsed.params.unet || '未记录' }}</b>
              <span>CLIP / VAE</span><b>{{ parsed.params.clip || '—' }} / {{ parsed.params.vae || '—' }}</b>
              <span>采样</span><b>{{ parsed.params.sampler || '—' }} / {{ parsed.params.scheduler || '—' }}</b>
              <span>Steps / CFG</span><b>{{ parsed.params.steps ?? '—' }} / {{ parsed.params.cfg ?? '—' }}</b>
              <span>尺寸</span><b>{{ parsed.params.bw || '—' }}×{{ parsed.params.bh || '—' }} · 放大 ×{{ parsed.params.pxScale || 1 }}</b>
              <span>Seed</span><b>{{ parsed.params.seed ?? '动态/未记录' }}</b>
            </div>

            <div class="grp">LoRA（{{ parsed.loras.length }}）</div>
            <div v-for="(l, i) in parsed.loras" :key="i" class="kv mono">
              <span>{{ Number(i) + 1 }}. {{ l.name }}</span><b>M {{ l.weight }} / C {{ l.clipWeight }}</b>
            </div>
            <div v-if="!parsed.loras.length" class="dim mono">无</div>

            <div class="grp" v-if="parsed.stage2">二阶段</div>
            <div v-if="aiName(parsed.stage2?.upMode)" class="kv mono">
              <span>{{ aiName(parsed.stage2.upMode) }} 放大</span><b>×{{ parsed.params.up }} · {{ parsed.params.outW }}×{{ parsed.params.outH }}</b>
            </div>
            <div v-else-if="parsed.stage2" class="kv mono">
              <span>采样</span><b>{{ parsed.stage2.upSampler || '—' }} / {{ parsed.stage2.upScheduler || '—' }}</b>
              <span>Steps / CFG / Den</span>
              <b>{{ parsed.stage2.upSteps ?? '—' }} / {{ parsed.stage2.upCfg ?? '—' }} / {{ parsed.stage2.upDen ?? '—' }}</b>
            </div>

            <div v-if="parsed.prompt?.positive || parsed.prompt?.negative" class="grp">提示词</div>
            <div v-if="parsed.prompt?.positive" class="prompt mono">{{ parsed.prompt.positive }}</div>
            <div v-if="parsed.prompt?.negative" class="prompt mono dim">{{ parsed.prompt.negative }}</div>
            <label v-if="parsed.prompt?.positive" class="opt"><input type="checkbox" v-model="applyPrompt" /> 同时应用到草稿提示词</label>

            <div v-if="parsed.missing?.length" class="err mono">缺失：{{ parsed.missing.join('、') }}（需补齐后才能应用）</div>
            <div v-if="parsed.unsupported?.length" class="warn mono">无法识别：{{ parsed.unsupported.join('、') }}</div>
            <div v-if="parsed.warnings?.length" class="warn mono">{{ parsed.warnings.join('；') }}</div>

            <div class="grp">应用范围</div>
            <div class="row">
              <button v-for="o in [{ v: 'global', t: '全局' }, { v: 'batch', t: '批次' }, { v: 'task', t: '选中任务' }]"
                      :key="o.v" class="ghost tiny" :class="{ on: scope === o.v }" @click="scope = o.v">{{ o.t }}</button>
            </div>
            <div class="row" style="margin-top:6px">
              <button v-for="o in [{ v: 'model', t: '模型' }, { v: 'lora', t: 'LoRA' }, { v: 'sampling', t: '采样' }, { v: 'upscale', t: '二阶段' }]"
                      :key="o.v" class="ghost tiny" :class="{ on: parts.includes(o.v) }" @click="toggle(o.v)">{{ o.t }}</button>
            </div>
            <div class="row" style="margin-top:10px">
              <button class="primary" :disabled="!!parsed.missing?.length" @click="apply">应用这些参数</button>
            </div>
          </template>
          <div v-else class="dim mono pad">左侧选择一个工作流，或导入 JSON</div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mask{position:fixed;inset:0;background:rgba(6,6,7,.66);z-index:96;display:flex;align-items:center;justify-content:center}
.box{width:min(980px,94vw);height:min(700px,88vh);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;overflow:hidden}
header{display:flex;align-items:center;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border-subtle)}
.grow{flex:1}
.dim{color:var(--text-group)}
.split{display:grid;grid-template-columns:280px minmax(0,1fr);flex:1;min-height:0}
.left{border-right:1px solid var(--border-subtle);display:flex;flex-direction:column;gap:6px;padding:10px;min-height:0}
.list{overflow:auto;flex:1}
.it{display:flex;justify-content:space-between;gap:8px;padding:5px 7px;border-radius:3px;font-size:var(--fs-12);cursor:pointer}
.it:hover{background:var(--bg-hover)}
.it.on{background:var(--bg-selected)}
.nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.right{padding:12px 14px;overflow:auto}
.grp{font-size:var(--fs-11);color:var(--text-group);letter-spacing:.06em;text-transform:uppercase;margin:12px 0 6px}
.kv{display:grid;grid-template-columns:120px 1fr;gap:3px 8px;font-size:var(--fs-11-5);color:var(--text-group)}
.kv b{color:var(--text-primary);font-weight:500}
.prompt{font-size:var(--fs-11-5);line-height:1.5;background:var(--bg-input);padding:6px 8px;border-radius:3px;
  max-height:90px;overflow:auto;margin-bottom:6px}
.opt{display:flex;gap:6px;align-items:center;font-size:var(--fs-11-5);color:var(--text-secondary)}
.opt input{width:auto}
.row{display:flex;gap:6px;flex-wrap:wrap}
.tiny{padding:0 8px;font-size:var(--fs-11);line-height:20px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{color:var(--accent);border-color:rgba(210,245,120,.45)}
.err{color:var(--danger);font-size:var(--fs-11);margin:6px 0}
.warn{color:var(--warning);font-size:var(--fs-11);margin:4px 0}
.pad{padding:14px}
</style>
