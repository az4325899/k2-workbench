<script setup lang="ts">
// 创作工作台：以生成为唯一核心。大提示词编辑器 + 生成控制 + 当前任务结果预览。
// 不再承载历史作品分类/批量评分等画廊职责；历史浏览全部交给「作品画廊」。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Composer from '../components/Composer.vue'
import InspirationDrawer from '../components/InspirationDrawer.vue'
import Viewfinder from '../components/Viewfinder.vue'
import { S, say, pullState, refresh, selectBatch, loadScope, openBatchTasks } from '../stores/useApp'
import { api, type ImageRow, type Settings } from '../api'
import { P, resetProgress, expectPrompt } from '../stores/useProgress'

const composer = ref<InstanceType<typeof Composer> | null>(null)
const creation = ref<InstanceType<typeof InspirationDrawer> | null>(null)
const previewOpen = ref(localStorage.getItem('ks_wb_preview') !== '0')
const savedThumbW = Number(localStorage.getItem('ks_wb_thumbW') || 0)
const manualThumbW = ref(Number.isFinite(savedThumbW) && savedThumbW ? Math.min(420, Math.max(140, savedThumbW)) : 0)
const viewportW = ref(window.innerWidth)
const thumbW = computed({
  get: () => manualThumbW.value || Math.min(300, Math.max(190, Math.round(viewportW.value / 11))),
  set: value => {
    manualThumbW.value = value
    localStorage.setItem('ks_wb_thumbW', String(value))
  },
})
const thumbs = ref<HTMLElement>()
const thumbsW = ref(0)
const thumbGap = 8
const columnCapacity = computed(() => Math.max(1, Math.floor((thumbsW.value + thumbGap) / (thumbW.value + thumbGap))))
const balanceTwoRows = computed(() => columnCapacity.value > 2 && results.value.length === columnCapacity.value + 1)
const columns = computed(() => balanceTwoRows.value
  ? Math.ceil(results.value.length / 2)
  : Math.max(1, Math.min(columnCapacity.value, results.value.length)))
const singleRow = computed(() => results.value.length > 0 && results.value.length <= columnCapacity.value && !S.resultsError)
const thumbsStyle = computed(() => ({
  '--thumb-gap': `${thumbGap}px`,
  gridTemplateColumns: results.value.length ? `repeat(${columns.value}, min(${thumbW.value}px, 100%))` : 'minmax(0, 1fr)',
}))
const thumbsObserver = new ResizeObserver(([entry]) => { thumbsW.value = entry.contentRect.width })
function syncViewport() { viewportW.value = window.innerWidth }
/** 放大预览时按作品真实画幅显示，避免 16:9 塞进 3:4 框留大片黑边 */
const arOf = (im: ImageRow) => im.w && im.h ? `${im.w} / ${im.h}` : '3 / 4'
const dpr = window.devicePixelRatio || 1
/** 按幻灯片实际像素取图：大图模式至少 1280 档（竖图长边），避免拉伸发糊 */
const thumbSrc = (id: number) => {
  const need = Math.ceil((thumbW.value * dpr) / 160) * 160
  const w = Math.max(thumbW.value >= 260 ? 1280 : 0, Math.min(1600, need))
  return `/api/thumb?id=${id}` + (w ? `&w=${w}` : '')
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

async function job(kind: 'run' | 'pause' | 'resume' | 'stop') {
  if (busy.value || S.stateError) return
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
/** 批次作品和任务共用同一次刷新，避免启动时把全局统计显示为本批统计。 */
const cn = computed(() => {
  const counts: Record<string, number> = {}
  for (const { status } of S.tasks) counts[status] = (counts[status] || 0) + 1
  return counts
})
const nOf = (...keys: string[]) => keys.reduce((total, key) => total + (cn.value[key] || 0), 0)
const stats = computed(() => [
  { k: 'wait', label: '等待', n: pending.value, filter: 'pending' },
  { k: 'run', label: '执行', n: nOf('submitting', 'submitted', 'running', 'saving'), filter: 'active' },
  { k: 'done', label: '完成', n: nOf('completed'), filter: 'completed' },
  { k: 'bad', label: '待处理', n: nOf('failed', 'interrupted', 'save_failed', 'recovery_required'), filter: 'issues' },
])
function gotoQueue(filter: string) {
  openBatchTasks(S.batch, filter)
}

const reuseBusy = ref(false)
const reusedImage = ref(0)
let clickTimer: number | undefined
const reusableParams = [
  'unet', 'clip', 'clipType', 'vae', 'steps', 'cfg', 'sampler', 'scheduler', 'denoise',
  'up', 'upMode', 'upSteps', 'upDen', 'upCfg', 'upSampler', 'upScheduler', 'upMax',
  'pxScale', 'outW', 'outH', 'ratio', 'pre', 'post', 'injectTrigger', 'sharpen',
  'loraExclude', 'loraDisabled',
]
function imageSnapshot(im: ImageRow): Settings {
  const raw = im.snapshot || S.tasks.find(task => task.id === im.task_id)?.snapshot
  const snap = raw ? JSON.parse(raw) : null
  if (!snap?.unet || !snap.sampler || !snap.steps || !Array.isArray(snap.loras)) {
    throw new Error('这张图没有完整的生成快照，无法按原参数出图')
  }
  return snap
}
async function reuseResult(im: ImageRow) {
  if (reuseBusy.value || !S.batch || !composer.value) return
  const batch = S.batch
  reuseBusy.value = true
  try {
    const snap = imageSnapshot(im)
    const prompt = snap.rawPrompt ?? snap.finalPrompt ?? im.prompt
    const negative = snap.rawNegative ?? snap.finalNegative ?? snap.negative ?? im.neg ?? ''
    if (!String(prompt || '').trim()) throw new Error('快照中没有可用的正向提示词')
    const patch: Settings = Object.fromEntries(reusableParams.filter(key => snap[key] != null).map(key => [key, snap[key]]))
    Object.assign(patch, {
      outW: snap.outW ?? 0, outH: snap.outH ?? 0, upMode: snap.upMode ?? 'latent',
      pre: snap.rawPrompt == null ? '' : snap.prefix ?? snap.pre ?? '',
      post: snap.rawPrompt == null ? '' : snap.suffix ?? snap.post ?? '',
      injectTrigger: snap.rawPrompt != null && Boolean(snap.injectTrigger ?? snap.injectedTriggers?.length),
      loraMode: snap.loras.length ? 'fixed' : 'none', loraFixed: snap.loras,
      upCfg: snap.upCfg ?? snap.cfg, upSampler: snap.upSampler ?? snap.sampler,
      upScheduler: snap.upScheduler ?? snap.scheduler,
    })
    const previous = (await api.scope(batch, [])).batch
    if (S.batch !== batch || S.ws !== 'work') return
    await api.batchOverrides(batch, patch)
    if (S.batch !== batch || S.ws !== 'work') return
    S.selTasks.clear()
    S.scope = 'batch'
    S.inspMode = 'config'
    S.detailId = 0
    S.handoff = null
    await loadScope()
    if (S.batch !== batch || S.ws !== 'work') return
    const restore = Object.fromEntries(Object.keys(patch).map(key => [key, previous[key] ?? null]))
    composer.value?.fillFromResult(prompt, negative, im.id, async () => {
      await api.batchOverrides(batch, restore)
      await loadScope()
      reusedImage.value = 0
    })
    reusedImage.value = im.id
    say('已载入作品提示词与参数，下次生成使用新种子')
  } catch (error) {
    say('载入作品失败：' + (error as Error).message)
  } finally { reuseBusy.value = false }
}
function onResultClick(im: ImageRow, event: MouseEvent) {
  clearTimeout(clickTimer)
  if (event.detail === 0) void reuseResult(im)
  else if (event.detail === 1) clickTimer = window.setTimeout(() => void reuseResult(im), 450)
}
function openInGallery(id: number) {
  clearTimeout(clickTimer)
  S.galleryFocus = id
  S.galleryFocusViewer = true
  S.ws = 'gallery'
}
watch(() => S.batch, () => { clearTimeout(clickTimer); reusedImage.value = 0 })
/** 换了一张任务就清掉上一张的预览帧，避免取景器里显示别的图 */
watch(() => runningTask.value?.id, () => {
  expectPrompt(String((runningTask.value as any)?.prompt_id || ''))
  resetProgress()
})
watch(() => (runningTask.value as any)?.prompt_id, pid => { expectPrompt(String(pid || '')) })
watch(previewOpen, v => localStorage.setItem('ks_wb_preview', v ? '1' : '0'))

/* 生成中定时刷新结果；结束前后多补几次，避免最后一两张图落库晚于状态切换 */
let tick: number | undefined
let settle: number[] = []
function settleRefresh() {
  settle.forEach(window.clearTimeout)
  settle = [300, 900, 2200, 4000].map(ms => window.setTimeout(refresh, ms))
}
watch(() => S.stat.mode, m => {
  if (['running', 'paused', 'draining', 'stopping'].includes(m)) {
    if (!tick) tick = window.setInterval(refresh, 2500)
  } else {
    if (tick) { clearInterval(tick); tick = undefined }
    settleRefresh()
  }
}, { immediate: true })
/** 完成数变化就立刻拉一次，不等下一次轮询 */
watch(() => S.stat.done, (n, prev) => { if (n !== prev) refresh() })
function onVisible() { if (document.visibilityState === 'visible') refresh() }

onMounted(() => {
  if (thumbs.value) thumbsObserver.observe(thumbs.value)
  window.addEventListener('resize', syncViewport)
  window.addEventListener('ks:restore-creation', restoreCreation)
  window.addEventListener('ks:wb-focus', focusPrompt as any)
  document.addEventListener('visibilitychange', onVisible)
  refresh()
})
onUnmounted(() => {
  thumbsObserver.disconnect()
  window.removeEventListener('resize', syncViewport)
  window.removeEventListener('ks:restore-creation', restoreCreation)
  window.removeEventListener('ks:wb-focus', focusPrompt as any)
  document.removeEventListener('visibilitychange', onVisible)
  if (tick) clearInterval(tick)
  settle.forEach(window.clearTimeout)
  settle = []
  clearTimeout(clickTimer)
})
function focusPrompt() {
  void composer.value?.focusPrompt()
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
      <div class="create-tools">
        <select class="batchsel" :value="S.batch" aria-label="生成目标批次" title="生成目标批次（在作品画廊管理批次）"
                @change="selectBatch(+($event.target as HTMLSelectElement).value)">
          <option v-if="!S.batch" :value="0" disabled>未选择批次</option>
          <option v-for="b in S.batches.filter(b => !b.archived || b.id === S.batch)" :key="b.id" :value="b.id">{{ b.name }}</option>
        </select>
        <button class="ghost" @click="openPanel('ai')">AI 灵感抽卡</button>
        <button class="ghost" @click="openPanel('draw')">标签超市</button>
        <button class="ghost" @click="openPanel('recipe')">创作配方</button>
      </div>
      <div class="queue-tools" role="group" aria-label="队列控制">
        <span v-if="running" class="state"><i></i>{{ modeLabel }} {{ progress }}%</span>
        <span v-else class="queue-status mono">待生成 {{ pending }}</span>
        <button class="queue-run tiny" :disabled="busy || !!S.stateError || running || !pending"
                :title="pending ? `运行当前批次队列（${pending} 个待生成）` : '没有待生成任务：先写提示词，或批量导入'"
                @click="job('run')">运行队列</button>
        <button v-if="S.stat.mode !== 'paused'" class="ghost ic" title="暂停派发（当前这张会跑完）"
                :disabled="busy || !!S.stateError || S.stat.mode !== 'running'" @click="job('pause')">
          <Icon n="pause" :s="14" />
        </button>
        <button v-else class="ghost ic" title="继续派发" :disabled="busy || !!S.stateError" @click="job('resume')">
          <Icon n="play" :s="14" />
        </button>
        <button class="ghost ic" title="停止派发（当前这张会跑完）"
                :disabled="busy || !!S.stateError || !running" @click="job('stop')">
          <Icon n="stop" :s="14" />
        </button>
        <button v-if="draftN" class="ghost tiny draftbtn" title="查看待修正任务"
                @click="gotoQueue('needs_fix')">待修正 {{ draftN }}</button>
      </div>
    </header>

    <div v-if="S.handoff" class="handoff">
      <b>来自画廊</b>
      <span class="mono ell">{{ S.handoff.label }}</span>
      <div class="grow"></div>
      <span class="mono dim">草稿不会被静默覆盖，确认后再生成</span>
      <button class="ghost tiny" @click="S.handoff = null">丢弃</button>
      <button class="primary tiny" @click="applyHandoff">填入编辑器</button>
    </div>

    <section class="results review-surface" :class="{ shut: !previewOpen }">
      <div class="rh">
        <button class="ghost result-toggle" :aria-expanded="previewOpen" aria-controls="workbench-results"
                @click="previewOpen = !previewOpen">
          <span class="result-chevron" aria-hidden="true"></span>
          <span>当前批次结果</span>
          <span class="mono dim">{{ S.images.length }} 张</span>
        </button>
        <div class="qsum" role="group" aria-label="本批任务概览">
          <button v-for="s in stats" :key="s.k" class="qchip" :class="s.k" :disabled="!s.n"
                  :title="s.n ? `查看「${s.label}」的任务` : `暂无${s.label}的任务`"
                  @click="gotoQueue(s.filter)">{{ s.label }} <b>{{ s.n }}</b></button>
        </div>
        <div class="result-tools">
          <label v-if="previewOpen && results.length" class="rng" title="结果预览大小，只影响这里的显示">
            <span>预览大小</span>
            <input v-model.number="thumbW" type="range" min="140" max="420" step="1" aria-label="结果预览大小" />
            <span class="mono">{{ thumbW }}</span>
          </label>
          <button class="ghost tiny" title="在作品画廊查看全部" @click="S.ws = 'gallery'">作品画廊 →</button>
        </div>
      </div>
      <div v-show="previewOpen" id="workbench-results" class="rbody">
        <div v-if="runningTask" class="live">
          <Viewfinder :ratio="runningTask.ratio || '2:3'" :step="P.step" :total="P.total"
                      :preview="P.preview" :label="runningTask.name" />
        </div>
        <div ref="thumbs" class="thumbs scroll" :class="{ big: thumbW >= 260, 'single-row': singleRow, 'balanced-rows': balanceTwoRows, 'no-results': !results.length }" :style="thumbsStyle">
          <figure v-for="im in results" :key="im.id" class="th"
                  :class="{ on: reusedImage === im.id }"
                  :style="{ '--ar': arOf(im) }"
                  :title="`单击：按这张图的提示词与参数再出一张（换新种子）\n双击：到作品画廊看大图`"
                  @click="onResultClick(im, $event)" @dblclick="openInGallery(im.id)"
                  @keydown.enter.prevent="reuseResult(im)" tabindex="0">
            <img :src="thumbSrc(im.id)" loading="lazy" decoding="async" alt="" />
            <figcaption class="mono">#{{ String(im.task_id).padStart(3, '0') }}</figcaption>
          </figure>
          <div v-if="S.resultsError" class="empty" role="alert">
            <span>读取批次失败：{{ S.resultsError }}</span>
            <button @click="refresh">重试</button>
          </div>
          <div v-else-if="S.resultsLoading && !results.length" class="empty" role="status">正在读取批次结果…</div>
          <div v-else-if="!results.length" class="empty">
            <span>{{ S.batch ? '此批次还没有作品' : '尚未选择批次' }}</span>
            <button v-if="S.batch" @click="focusPrompt">写提示词</button>
            <button v-else @click="S.ws = 'gallery'">前往画廊创建批次</button>
          </div>
        </div>
      </div>
    </section>

    <section class="editor">
      <Composer ref="composer" />
    </section>

    <InspirationDrawer ref="creation" @fill="onFill" />
  </main>
</template>

<style scoped>
.wb{grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas);container:workbench / inline-size}
.wbh,.rh{display:flex;align-items:center;flex-wrap:wrap;gap:var(--sp1) var(--sp3);flex:0 0 auto;
  min-height:var(--studio-toolbar);padding:var(--sp1) var(--studio-gutter);white-space:nowrap}
.wbh{background:var(--bg-surface);border-bottom:1px solid var(--border-subtle)}
.create-tools,.queue-tools,.result-tools{display:flex;align-items:center;gap:var(--sp1)}
.create-tools,.queue-tools{flex-wrap:wrap}
.create-tools > *,.queue-tools > *{flex:none}
.queue-tools,.result-tools{margin-inline-start:auto}
.queue-status,.state{color:var(--text-secondary);font-size:var(--fs-11-5);padding-inline-end:var(--sp1)}
.queue-tools .queue-run{background:var(--bg-input);color:var(--text-primary);box-shadow:none}
.queue-tools .queue-run:hover:not(:disabled){background:var(--bg-hover)}
.state{display:flex;align-items:center;gap:var(--sp1)}
.state i{width:6px;height:6px;border-radius:50%;background:var(--accent)}
.wbh button,.rh button{height:var(--studio-control);padding:0 var(--sp2);font-size:var(--fs-12)}
.wbh .ic{display:grid;place-items:center;width:var(--studio-control);padding:0}
.wbh .draftbtn{color:var(--warning)}
.wbh .batchsel{width:clamp(160px,21cqi,240px);height:var(--studio-control);font-size:var(--fs-12);padding:0 24px 0 8px;
  text-overflow:ellipsis;background-position:calc(100% - 12px) center,calc(100% - 7px) center}
.handoff{display:flex;align-items:center;flex-wrap:wrap;gap:var(--sp2);padding:var(--sp1) var(--studio-gutter);
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle);font-size:var(--fs-12);flex:0 0 auto}
.handoff b{font-weight:600}
.editor{flex:0 0 auto;min-width:0}
.results{flex:1 1 auto;background:var(--bg-canvas);display:flex;flex-direction:column;min-height:0}
.results.shut{flex:0 0 auto}
.rh{border-bottom:1px solid var(--border-subtle)}
.rh .result-toggle{display:flex;align-items:center;gap:var(--sp2);padding-inline:var(--sp1) var(--sp2);
  font-size:var(--fs-13);font-weight:600;color:var(--text-primary)}
.result-chevron{width:6px;height:6px;border-right:1px solid currentColor;border-bottom:1px solid currentColor;transform:rotate(-45deg)}
.result-toggle[aria-expanded=true] .result-chevron{transform:rotate(45deg) translateY(-2px)}
.qsum{display:flex;align-items:center;gap:var(--sp1);min-width:0}
.qchip{background:transparent;border-color:transparent;color:var(--text-group);box-shadow:none;white-space:nowrap}
.qchip b{font-weight:600;color:var(--text-secondary);margin-left:2px;font-variant-numeric:tabular-nums}
.qchip:hover:not(:disabled){background:var(--bg-hover);border-color:transparent;color:var(--text-primary)}
.qchip:disabled{opacity:1;cursor:default}
.qchip:disabled:hover{background:transparent;border-color:transparent}
.qchip.bad:not(:disabled) b{color:var(--danger)}
.rbody{display:flex;gap:var(--sp3);padding:var(--sp2) var(--studio-gutter) var(--sp3);min-height:0;overflow:hidden;flex:1}
.live{flex:0 0 clamp(150px,16vw,220px);min-height:0;max-height:100%;overflow:hidden}
.thumbs{flex:1;min-width:0;min-height:0;overflow:auto;scrollbar-gutter:stable both-edges;
  display:grid;align-content:start;grid-auto-rows:max-content;gap:var(--thumb-gap);padding:4px 2px}
.thumbs.single-row,.thumbs.balanced-rows{justify-content:center}
.thumbs.single-row{align-content:safe center}
.th{position:relative;margin:0;cursor:pointer;background:var(--bg-input);overflow:hidden;border-radius:2px;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.06);aspect-ratio:3/4}
.th:focus-visible{outline:2px solid var(--text-primary);outline-offset:1px}
.th.on{box-shadow:inset 0 0 0 1px var(--border-selected)}
.th img{display:block;width:100%;height:100%;object-fit:cover}
/* 放大预览时按作品真实画幅，不裁边也不留黑边 */
.thumbs.big{align-items:start}
.thumbs.big .th{aspect-ratio:var(--ar, 3 / 4)}
.thumbs.big .th img{object-fit:cover}
.th figcaption{position:absolute;left:0;right:0;bottom:0;font-size:var(--fs-10);color:#e8e8ea;
  padding:2px 5px;background:rgba(0,0,0,.55);text-align:left}
.th:hover{box-shadow:inset 0 0 0 1px var(--border-selected)}
.empty{grid-column:1/-1;display:flex;align-items:center;gap:var(--sp2);flex-wrap:wrap;
  font-size:var(--fs-12);color:var(--text-secondary);padding:var(--sp3);overflow-wrap:anywhere}
.empty button{height:var(--studio-control);padding:0 var(--sp2);color:var(--text-primary);box-shadow:none}
.no-results{align-content:safe center}
.no-results .empty{flex-direction:column;text-align:center}
.rng{display:flex;align-items:center;gap:var(--sp2);font-size:var(--fs-12);color:var(--text-secondary)}
.rng input[type=range]{width:clamp(72px,9cqi,120px);height:var(--studio-control)}
.rng .mono{min-width:3ch;text-align:right}
@container workbench (max-width:720px){
  .wbh,.rh{column-gap:var(--sp2)}
  .result-tools{flex-wrap:wrap}
  .rh .qchip{padding-inline:var(--sp1)}
}
.grow{flex:1}
.dim{color:var(--text-group)}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}
.tiny{padding:1px 7px;font-size:var(--fs-10-5);line-height:17px}
</style>
