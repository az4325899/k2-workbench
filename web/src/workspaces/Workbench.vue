<script setup lang="ts">
// 创作工作台：以生成为唯一核心。大提示词编辑器 + 生成控制 + 当前任务结果预览。
// 不再承载历史作品分类/批量评分等画廊职责；历史浏览全部交给「作品画廊」。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Composer from '../components/Composer.vue'
import InspirationDrawer from '../components/InspirationDrawer.vue'
import Viewfinder from '../components/Viewfinder.vue'
import { S, say, pullState, refresh, loadScope } from '../stores/useApp'
import { api } from '../api'
import { P } from '../stores/useProgress'

const composer = ref<InstanceType<typeof Composer> | null>(null)
const creation = ref<InstanceType<typeof InspirationDrawer> | null>(null)
const previewOpen = ref(localStorage.getItem('ks_wb_preview') !== '0')

function onInspire(tab: string, text: string) {
  const map: Record<string, string> = { create: 'ai', recipes: 'recipe', tags: 'draw', assets: 'asset' }
  creation.value?.show(map[tab] || tab, text)
}
function onFill(prompt: string, neg: string, origin: any) {
  const ok = composer.value?.fill(prompt, neg, origin)
  if (ok) S.handoff = null
}
function restoreCreation(e: Event) {
  creation.value?.show('create', '', (e as CustomEvent).detail)
}
/** 顶部入口：自由创作 / AI 抽卡 / 标签超市 / 创作配方 / 批量导入 */
function openPanel(kind: 'ai' | 'draw' | 'recipe') { creation.value?.show(kind, '') }

/* ---------------- 生成控制 ---------------- */
const busy = ref(false)
const running = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(S.stat.mode))
const modeLabel = computed(() => ({
  idle: '空闲', running: '生成中', paused: '已暂停', stopping: '收尾中', draining: '收尾中',
} as Record<string, string>)[S.stat.mode] || S.stat.mode)
const progress = computed(() => {
  const t = S.stat.total || 0
  return t ? Math.round(((S.stat.done || 0) + (S.stat.fail || 0)) / t * 100) : 0
})
const runningTask = computed(() => {
  if (!running.value) return null
  const id = S.stat.current
  const t = (id ? S.tasks.find(x => x.id === id) : null)
    || S.tasks.find(x => ['running', 'submitted', 'saving'].includes(x.status))
  return t || { id: 0, name: '正在生成', ratio: '2:3', prompt: '' }
})

async function switchBatch(id: number) {
  if (!id || id === S.batch) return
  S.batch = id
  localStorage.setItem('ks_batch', String(id))
  S.selTasks.clear()
  await refresh()
  await loadScope()
}
async function job(kind: 'run' | 'pause' | 'resume' | 'stop') {
  if (kind === 'run' && busy.value) return
  busy.value = true
  try {
    if (kind === 'run') {
      const r = await api.run(S.batch)
      say(r.ok ? '开始生成' : '无法开始：' + r.error)
    }
    if (kind === 'pause') { await api.pause(); say('暂停派发（当前这张会跑完）') }
    if (kind === 'resume') { await api.resume(); say('继续') }
    if (kind === 'stop') { const r = await api.stop(false); say(r.note || '已停止派发') }
    await pullState()
  } catch (e: any) { say('操作失败：' + e.message) } finally { busy.value = false }
}

/* ---------------- 当前结果预览 ---------------- */
const results = computed(() => S.images.slice(0, 24))
const pending = computed(() => S.tasks.filter(t => t.status === 'pending').length)
const draftN = computed(() => S.tasks.filter(t => t.status === 'draft').length)

function openInGallery(id: number) {
  S.galleryFocus = id
  S.ws = 'gallery'
}
watch(previewOpen, v => localStorage.setItem('ks_wb_preview', v ? '1' : '0'))

/* 生成中定时刷新结果，完成后自动出现 */
let tick: number | undefined
watch(() => S.stat.mode, m => {
  if (['running', 'paused', 'draining'].includes(m)) {
    if (!tick) tick = window.setInterval(() => { refresh(); pullState() }, 4000)
  } else if (tick) { clearInterval(tick); tick = undefined; refresh() }
}, { immediate: true })

onMounted(() => {
  window.addEventListener('ks:restore-creation', restoreCreation)
  window.addEventListener('ks:wb-focus', focusPrompt as any)
})
onUnmounted(() => {
  window.removeEventListener('ks:restore-creation', restoreCreation)
  window.removeEventListener('ks:wb-focus', focusPrompt as any)
  if (tick) clearInterval(tick)
})
function focusPrompt() {
  const ta = document.querySelector('.comp textarea.ta') as HTMLTextAreaElement | null
  ta?.focus()
}
function applyHandoff() {
  const h = S.handoff
  if (!h) return
  const ok = composer.value?.fill(h.prompt || '', h.neg || '', { origin: 'gallery', label: h.label })
  if (ok) { S.handoff = null; say('已填入编辑器，确认参数后点「立即生成」') }
}
</script>

<template>
  <main class="wb">
    <header class="wbh">
      <select class="batchsel" :value="S.batch" title="生成目标批次（批次管理在作品画廊）"
              @change="switchBatch(+($event.target as HTMLSelectElement).value)">
        <option v-for="b in S.batches" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <span class="vsep"></span>
      <button class="ghost" title="聚焦提示词编辑器" @click="focusPrompt"><Icon n="edit" :s="14" /> 自由创作</button>
      <button class="ghost" @click="openPanel('ai')">AI 灵感抽卡</button>
      <button class="ghost" @click="openPanel('draw')">标签超市</button>
      <button class="ghost" @click="openPanel('recipe')">创作配方</button>
      <button class="ghost" title="批量导入" @click="S.drawer = 'import'"><Icon n="upload" :s="14" /> 导入</button>
      <span class="vsep"></span>
      <button class="ghost" title="用选中作品填入" @click="composer?.useHistory()">用历史</button>
      <button class="ghost" @click="composer?.copyPrompt()">复制</button>
      <button class="ghost" @click="composer?.clearAll()">清空</button>
      <button class="ghost" @click="composer?.openModal()">长文本</button>
      <div class="grow"></div>
      <button v-if="pending" class="ghost tiny" title="点击开始跑队列里的任务" @click="job('run')">待生成 {{ pending }}</button>
      <button v-if="draftN" class="ghost tiny draftbtn" title="参数体检未通过的任务，去任务中心查看原因"
              @click="S.ws = 'queue'">待修正 {{ draftN }}</button>
      <span v-if="running" class="state live"><i></i>{{ modeLabel }} {{ progress }}%</span>
      <button v-if="S.stat.mode !== 'paused'" :disabled="S.stat.mode !== 'running'" title="暂停" @click="job('pause')">
        <Icon n="pause" :s="14" />
      </button>
      <button v-else title="继续" @click="job('resume')"><Icon n="play" :s="14" /></button>
      <button :disabled="S.stat.mode === 'idle'" title="停止" @click="job('stop')"><Icon n="stop" :s="14" /></button>
    </header>

    <div v-if="S.handoff" class="handoff">
      <b>来自画廊</b>
      <span class="mono ell">{{ S.handoff.label }}</span>
      <div class="grow"></div>
      <span class="mono dim">草稿不会被静默覆盖，确认后再生成</span>
      <button class="ghost tiny" @click="S.handoff = null">丢弃</button>
      <button class="primary tiny" @click="applyHandoff">填入编辑器</button>
    </div>

    <section class="results" :class="{ shut: !previewOpen }">
      <div class="rh" @click="previewOpen = !previewOpen">
        <button class="ghost tiny" :title="previewOpen ? '折叠当前结果' : '展开当前结果'">{{ previewOpen ? '▾' : '▸' }}</button>
        <b>当前批次结果</b>
        <span class="mono dim">{{ S.images.length }} 张</span>
        <div class="grow"></div>
        <button class="ghost tiny" @click.stop="S.ws = 'gallery'">在作品画廊查看全部 →</button>
      </div>
      <div v-show="previewOpen" class="rbody">
        <div v-if="runningTask" class="live">
          <Viewfinder :ratio="runningTask.ratio || '2:3'" :step="P.step" :total="P.total"
                      :preview="P.preview" :label="runningTask.name" />
        </div>
        <div class="thumbs">
          <figure v-for="im in results" :key="im.id" class="th" @click="openInGallery(im.id)">
            <img :src="`/api/thumb?id=${im.id}`" loading="lazy" alt="" />
            <figcaption class="mono">#{{ String(im.task_id).padStart(3, '0') }}</figcaption>
          </figure>
          <div v-if="!results.length" class="empty">
            还没有作品。写下提示词后点「立即生成」，结果会出现在这里；完整历史在作品画廊。
          </div>
        </div>
      </div>
    </section>

    <section class="editor">
      <Composer ref="composer" hide-tools :class="{ big: true }" @inspire="onInspire" />
    </section>

    <InspirationDrawer ref="creation" @fill="onFill" />
  </main>
</template>

<style scoped>
.wb{grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.wbh{display:flex;align-items:center;gap:2px;height:36px;padding:0 10px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:0 0 auto;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.wbh > *{flex-shrink:0}
.ttl{font-size:12.5px;letter-spacing:.02em}
.wchip{font-size:10.5px;color:var(--text-secondary);background:var(--bg-input);border:1px solid var(--border-subtle);
  border-radius:2px;padding:1px 6px;max-width:220px;overflow:hidden;text-overflow:ellipsis}
.state{display:flex;align-items:center;gap:5px;font-size:11px;color:var(--text-group)}
.state i{width:6px;height:6px;border-radius:50%;background:var(--text-group)}
.state.live{color:var(--accent)}
.state.live i{background:var(--accent)}
.wbh button{font-size:11.5px;padding:3px 8px}
.wbh .draftbtn{color:var(--warning)}
.wbh .batchsel{width:172px;height:24px;font-size:11.5px;padding:0 22px 0 8px;flex:none}
.wbh .vsep{width:1px;height:16px;background:var(--border-subtle);margin:0 6px}
.handoff{display:flex;align-items:center;gap:8px;padding:5px 12px;background:rgba(210,245,120,.05);
  border-bottom:1px solid rgba(210,245,120,.22);font-size:11.5px;flex:0 0 auto}
.handoff b{color:var(--accent);font-weight:600}
.handoff > *{flex-shrink:0}
.entries{display:flex;align-items:center;gap:6px;padding:5px 12px;border-bottom:1px solid var(--border-subtle);
  background:var(--bg-surface);flex:0 0 auto;overflow-x:auto;white-space:nowrap}
.entries > *{flex-shrink:0}
.entries button{font-size:11.5px;padding:3px 9px}
.editor{flex:0 0 auto;display:flex;flex-direction:column;padding:0 12px 8px;min-height:164px}
.editor :deep(.comp){flex:0 0 auto;min-height:0}
.editor :deep(.comp .ta){font-size:13px;line-height:1.6}
.results{flex:1 1 auto;border-bottom:1px solid var(--border-subtle);background:var(--bg-canvas);
  display:flex;flex-direction:column;min-height:0}
.results.shut{flex:0 0 auto}
.rh{display:flex;align-items:center;gap:8px;padding:5px 12px;font-size:11.5px;cursor:pointer;flex:0 0 auto}
.rh b{font-weight:600;color:var(--text-primary)}
.rbody{display:flex;gap:12px;padding:0 12px 12px;min-height:0;overflow:hidden;flex:1}
.live{flex:0 0 clamp(180px,22vw,280px);max-height:min(52vh,520px)}
.thumbs{display:flex;gap:8px;overflow-x:auto;min-width:0;padding-bottom:2px}
.th{margin:0;flex:0 0 auto;cursor:pointer;background:var(--bg-input);box-shadow:inset 0 0 0 1px rgba(255,255,255,.06)}
.th img{height:min(46vh,420px);width:auto;display:block;object-fit:contain}
.th figcaption{font-size:9.5px;color:var(--text-group);padding:2px 4px;text-align:center}
.th:hover{box-shadow:inset 0 0 0 1px var(--border-selected)}
.empty{font-size:11.5px;color:var(--text-group);padding:18px 4px}
.grow{flex:1}
.dim{color:var(--text-group)}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}
.tiny{padding:1px 7px;font-size:10.5px;line-height:17px}
</style>
