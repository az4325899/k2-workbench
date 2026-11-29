<script setup lang="ts">
// 常驻提示词编辑器：直接输入 → 建任务 → 入队（与批量导入共用同一套冻结/调度）
import { computed, onMounted, ref, watch } from 'vue'
import { S, say, refresh, pullState, writeSetting } from '../stores/useApp'
import { api } from '../api'

const open = ref(localStorage.getItem('ks_composerOpen') !== '0')
const negOpen = ref(false)
const height = ref(Number(localStorage.getItem('ks_composerH') || 300))
const prompt = ref('')
const neg = ref('')
const count = ref(1)
const ratio = computed({
  get: () => String((S.settings as any).ratio || ''),
  set: (v: string) => writeSetting('ratio', v),
})
const busy = ref(false)
const modal = ref(false)

const emit = defineEmits<{ inspire: [tab: string, text: string] }>()
defineProps<{ hideTools?: boolean }>()
const source = ref<any>(null)
function fill(text: string, negative: string, origin: any) {
  // 内容完全相同就不必确认（画廊复用同一张作品时不该弹窗）
  const same = prompt.value === text && neg.value === (negative || '')
  if (!same && (prompt.value.trim() || neg.value.trim()) && !confirm('替换当前编辑器草稿？')) return false
  open.value = true
  prompt.value = text
  neg.value = negative
  source.value = origin
  return true
}
defineExpose({ fill })

const draftKey = () => 'ks_draft_' + S.batch
function loadDraft() {
  try {
    const d = JSON.parse(localStorage.getItem(draftKey()) || 'null')
    prompt.value = d?.prompt || ''; neg.value = d?.neg || ''; count.value = d?.count || 1; source.value = d?.source || null
  } catch { /* ignore */ }
}
onMounted(loadDraft)
watch(() => S.batch, loadDraft)
watch([prompt, neg, count, source], () => {
  localStorage.setItem(draftKey(), JSON.stringify({ prompt: prompt.value, neg: neg.value, count: count.value, source: source.value }))
})
watch(open, v => localStorage.setItem('ks_composerOpen', v ? '1' : '0'))

const ratios = ['2:3', '3:4', '4:5', '1:1', '16:9', '9:16']

function dragHeight(e: PointerEvent) {
  const y0 = e.clientY
  const h0 = height.value
  const move = (ev: PointerEvent) => {
    height.value = Math.min(760, Math.max(120, h0 - (ev.clientY - y0)))
    localStorage.setItem('ks_composerH', String(height.value))
  }
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}

async function generate() {
  if (!prompt.value.trim()) return say('先写提示词')
  busy.value = true
  try {
    const r = await api.compose(S.batch, prompt.value, neg.value, count.value, ratio.value, 'batch', source.value)
    say(r.appended ? `已追加 ${r.count} 个任务（当前生成不中断）` : `已创建 ${r.count} 个任务并开始生成`)
    if (r.warn) say('注意：' + r.warn)
    await refresh()
    await pullState()
  } catch (e: any) { say('生成失败：' + e.message) }
  finally { busy.value = false }
}
async function copyPrompt() {
  try { await navigator.clipboard.writeText(prompt.value); say('已复制提示词') } catch { say('复制失败') }
}
function clearAll() {
  source.value = null
  prompt.value = ''
  neg.value = ''
  say('已清空草稿')
}
function useHistory() {
  if (!S.detailId) return say('先在画布点选一张作品')
  api.imageDetail(S.detailId).then(d => {
    if ((prompt.value.trim() || neg.value.trim()) && !confirm('会覆盖当前草稿，继续？')) return
    source.value = d.created_from || null
    prompt.value = d.prompts?.raw || d.prompts?.final || ''
    neg.value = d.prompts?.negative || ''
    say('已填入该作品的原始提示词')
  })
}
</script>

<template>
  <div class="comp" :style="{ height: open ? height + 'px' : '38px' }">
    <div v-if="open" class="grip" title="拖动调整编辑器高度" @pointerdown="dragHeight"></div>
    <div class="hd">
      <button class="ghost tiny" :title="open ? '折叠' : '展开'" @click="open = !open">
        {{ open ? '▾' : '▸' }}
      </button>
      <button class="ghost tiny" @click="open = true">直接输入</button>
      <template v-if="!hideTools">
        <button class="tiny" @click="emit('inspire', 'create', prompt)">AI 灵感抽卡</button>
        <button class="ghost tiny" @click="emit('inspire', 'recipes', prompt)">提示词配方</button>
      </template>
      <span class="mono dim">{{ S.scope === 'global' ? '全局' : S.scope === 'batch' ? '批次' : '任务' }} · {{ S.batches.find(b => b.id === S.batch)?.name || '—' }}</span>
      <div class="grow"></div>
      <button class="ghost tiny" title="从选中作品填入原始提示词" @click="useHistory">用历史</button>
      <button v-if="!hideTools" class="ghost tiny" title="批量导入" @click="S.drawer = 'import'">批量导入</button>
      <button class="ghost tiny" @click="copyPrompt">复制</button>
      <button class="ghost tiny" @click="clearAll">清空</button>
      <button class="ghost tiny" @click="modal = true">长文本</button>
    </div>

    <div v-if="open" class="body">
      <textarea v-model="prompt" class="ta mono" placeholder="输入正向提示词，Ctrl+Enter 生成"
                @keydown.ctrl.enter.prevent="generate"></textarea>
      <div v-if="negOpen" class="negrow">
        <textarea v-model="neg" class="ta neg mono" placeholder="反向提示词（可留空，使用默认）" rows="2"></textarea>
      </div>
      <div class="row">
        <button class="ghost tiny" @click="negOpen = !negOpen">{{ negOpen ? '收起反向' : '反向提示词' }}</button>
        <label class="num">张数
          <input v-model.number="count" type="number" min="1" max="32" class="mono" style="width:52px" />
        </label>
        <label class="num">比例
          <select v-model="ratio" class="mono" style="width:76px">
            <option value="">默认</option>
            <option v-for="r in ratios" :key="r" :value="r">{{ r }}</option>
          </select>
        </label>
        <div class="grow"></div>
        <button class="primary" :disabled="busy" @click="generate">
          {{ busy ? '提交中…' : '立即生成' }}
        </button>
      </div>
    </div>

    <div v-if="modal" class="mask" @click.self="modal = false">
      <div class="box">
        <header><b>长文本编辑</b><div class="grow"></div>
          <button class="ghost" @click="modal = false">完成</button></header>
        <textarea v-model="prompt" class="ta mono big"></textarea>
        <textarea v-model="neg" class="ta mono big neg" placeholder="反向提示词"></textarea>
      </div>
    </div>
  </div>
</template>

<style scoped>
.comp{position:relative;border-top:1px solid var(--border-subtle);background:var(--bg-surface);
  display:flex;flex-direction:column;min-height:38px;flex:0 0 auto}
.grip{position:absolute;top:-3px;left:0;right:0;height:6px;cursor:ns-resize;z-index:2}
.grip:hover{background:rgba(210,245,120,.18)}
.hd{display:flex;align-items:center;gap:6px;padding:4px 10px;height:38px;flex:0 0 auto}
.ttl{font-size:12px}
.dim{color:var(--text-group);font-size:10.5px}
.grow{flex:1}
.tiny{padding:0 6px;font-size:10.5px;line-height:18px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.body{flex:1;min-height:0;display:flex;flex-direction:column;gap:6px;padding:0 10px 8px}
.ta{flex:1;min-height:48px;resize:none;font-size:12.5px;line-height:1.55}
.negrow{flex:0 0 auto}
.neg{opacity:.9}
.row{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.num{display:flex;align-items:center;gap:4px;font-size:10.5px;color:var(--text-group)}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.66);z-index:96;display:flex;align-items:center;justify-content:center}
.box{width:min(900px,94vw);height:min(700px,88vh);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);display:flex;flex-direction:column;gap:8px;padding:12px}
.box header{display:flex;align-items:center;gap:8px}
.big{min-height:180px}
</style>
