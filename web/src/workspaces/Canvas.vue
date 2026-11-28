<script setup lang="ts">
import { ref, computed, watch, onUnmounted } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say, pullState, refresh, loadScope } from '../stores/useApp'
import { api, type ImageRow } from '../api'
import TaskTable from './TaskTable.vue'
import Viewer from './Viewer.vue'
import Composer from '../components/Composer.vue'
import InspirationDrawer from '../components/InspirationDrawer.vue'
import Viewfinder from '../components/Viewfinder.vue'
import { P, onProgress } from '../stores/useProgress'
import { onMounted as _onM } from 'vue'

const composer = ref<InstanceType<typeof Composer> | null>(null)
const creation = ref<InstanceType<typeof InspirationDrawer> | null>(null)
function onInspire(tab: string, text: string) {
  const map: Record<string, string> = { create: 'ai', recipes: 'recipe', tags: 'draw', assets: 'asset' }
  creation.value?.show(map[tab] || tab, text)
}
function onFill(prompt: string, neg: string, origin: any) {
  composer.value?.fill(prompt, neg, origin)
  S.drawer = ''
}
function restoreCreation(event: Event) {
  creation.value?.show('create', '', (event as CustomEvent).detail)
}
_onM(() => window.addEventListener('ks:restore-creation', restoreCreation))
onUnmounted(() => window.removeEventListener('ks:restore-creation', restoreCreation))
const sample = ref<{ id: number, assets: any[], ids: number[], cover: boolean } | null>(null)
async function chooseSample(id: number) {
  ctx.value = null
  try {
    const [detail, library] = await Promise.all([api.imageDetail(id), api.assets()])
    const names = new Set((detail.loras || []).map((row: any) => row.name))
    const assets = library.items.filter(a => names.has(a.file))
    if (!assets.length) return say('此作品未挂载已入库的 LoRA')
    sample.value = { id, assets, ids: assets.map(a => a.id), cover: false }
  } catch (e: any) { say(e.message) }
}
async function saveSample() {
  const s = sample.value
  if (!s?.ids.length) return
  try {
    await api.workSamples(s.id, s.ids, s.cover)
    sample.value = null
    say('作品已加入所选 LoRA 样图库')
  } catch (e: any) { say(e.message) }
}
const viewerIdx = ref(-1)
const layout = ref<'auto' | 'grid' | 'justified' | 'masonry'>(
  (localStorage.getItem('ks_layout') as any) || 'auto')
// 密度持久化：按个人习惯记住，刷新/重启不回到默认
const savedCardW = Number(localStorage.getItem('ks_cardW') || 0)
if (savedCardW >= 150 && savedCardW <= 340) S.cardW = savedCardW
watch(() => S.cardW, (v: number) => localStorage.setItem('ks_cardW', String(v)))
const stageEl = ref<HTMLElement | null>(null)
const stageW = ref(1200)
const focus = ref(0)
const sel = ref<Set<number>>(new Set())
const filters = ref({ rating: 0, fav: 0, lora: "", ratio: "", q: "" })

const PAGE = 120
const more = ref(false)
const loadingMore = ref(false)

async function applyFilters() {
  const r = await api.images(S.batch, {
    ...filters.value, scope: S.viewScope, sort: sortBy.value, limit: PAGE, offset: 0,
  })
  S.images = r.items
  S.imgTotal = r.total
  S.imgLoaded = r.items.length
  more.value = !!r.has_more
  sel.value.clear()
}

async function loadMore() {
  if (!more.value || loadingMore.value) return
  loadingMore.value = true
  try {
    const r = await api.images(S.batch, {
      ...filters.value, scope: S.viewScope, sort: sortBy.value,
      limit: PAGE, offset: S.imgLoaded,
    })
    const seen = new Set(S.images.map(x => x.id))
    const add = r.items.filter(x => !seen.has(x.id))
    S.images = S.images.concat(add)
    S.imgLoaded = S.images.length
    S.imgTotal = r.total
    more.value = !!r.has_more
  } finally { loadingMore.value = false }
}
function toggleSel(id: number) {
  sel.value.has(id) ? sel.value.delete(id) : sel.value.add(id)
}
async function reuseParams() {
  const first = [...sel.value][0] ?? S.images[focus.value]?.id
  if (!first) return say("先选一张作品")
  const r = await api.reuse(first, S.scope === "global" ? "global" : "batch")
  await loadScope()
  say(`已复用该图参数（${Object.keys(r.applied).length} 项）`)
}
async function regenSelected(n: number) {
  if (!sel.value.size) return say("先选作品")
  const r = await api.regenBatch([...sel.value], S.batch, n, "new", false)
  say(`已生成 ${r.count} 个裂变任务，点「开始生成」执行`)
  await refresh()
}
async function exportSelected() {
  if (!sel.value.size) return say("先选作品")
  const r = await api.exportImgs([...sel.value])
  say(`已导出 ${r.exported} 张 → ${r.dest}`)
}
async function sheetSelected() {
  const r = await api.sheetGen([...sel.value], S.batch, 5)
  if (r.ok) {
    say(`联系表已生成（${r.count} 张）`)
    window.open("/api/sheet/view?p=" + encodeURIComponent(r.path), "_blank")
  }
}

// 运行期间定时刷新任务/作品，保证状态与取景器同步
let tick: number | undefined
watch(() => S.stat.mode, m => {
  if (m === 'running' || m === 'paused') {
    refresh()
    if (!tick) tick = window.setInterval(() => { refresh(); pullState() }, 4000)
  } else if (tick) {
    clearInterval(tick); tick = undefined; refresh()
  }
}, { immediate: true })
onUnmounted(() => { if (tick) clearInterval(tick) })
_onM(() => {
  loadScope()
  // 任务完成时刷新作品，避免等轮询
  onProgress(m => {
    if (m?.type === 'execution_success') setTimeout(() => refresh(), 800)
  })
  // 自适应等高需要真实容器宽度
  const ro = new ResizeObserver(() => { if (stageEl.value) stageW.value = stageEl.value.clientWidth })
  setTimeout(() => {
    if (stageEl.value) { stageW.value = stageEl.value.clientWidth; ro.observe(stageEl.value) }
  }, 400)
  window.addEventListener('keydown', onKey)
  window.addEventListener('keydown', ratingKey)
  window.addEventListener('keydown', delKey)
  const selAll = () => { S.images.forEach(im => sel.value.add(im.id)); say(`已全选 ${sel.value.size} 张`) }
  window.addEventListener('ks:select-all', selAll)
  onUnmounted(() => window.removeEventListener('ks:select-all', selAll))
  onUnmounted(() => {
    ro.disconnect()
    window.removeEventListener('keydown', onKey)
    window.removeEventListener('keydown', ratingKey)
    window.removeEventListener('keydown', delKey)
  })
})
const shown = computed(() => (S.view === 'grid' ? S.images : []))

async function rate(im: ImageRow, kind: 'star' | 'fav', e: Event) {
  e.stopPropagation()
  const patch = kind === 'fav' ? { fav: !im.fav } : { rating: ((im.rating || 0) + 1) % 6 }
  const r = await api.rate(im.id, patch)
  im.rating = r.image.rating
  im.fav = r.image.fav
}

async function job(kind: 'run' | 'pause' | 'resume' | 'stop') {
  try {
    if (kind === 'run') {
      const r = await api.run(S.batch)
      say(r.ok ? '开始生成' : '无法开始：' + r.error)
    }
    if (kind === 'pause') { await api.pause(); say('暂停派发（当前那张会跑完）') }
    if (kind === 'resume') { await api.resume(); say('继续') }
    if (kind === 'stop') { const r = await api.stop(false); say(r.note || '已停止派发') }
    await pullState()
  } catch (e: any) {
    say('操作失败：' + e.message)
  }
}

async function onRetry(id: number) {
  try {
    await api.retry(id, S.batch)
    say('已重试任务 #' + id)
    await refresh()
  } catch (e: any) { say('重试失败：' + e.message) }
}

async function onResave(id: number) {
  try {
    const r = await api.resave(id)
    say(r.saved ? `任务 #${id} 补存成功（未重跑 GPU）` : `任务 #${id} 补存失败，检查输出目录`)
    await refresh()
  } catch (e: any) { say('补存失败：' + e.message) }
}

function open(im: ImageRow) {
  viewerIdx.value = S.images.findIndex(x => x.id === im.id)
  if (viewerIdx.value < 0) viewerIdx.value = 0
}
/** 单击：切到作品详情（不打断当前配置编辑） */
function select(im: ImageRow) {
  S.detailId = im.id
  S.inspMode = 'detail'
  localStorage.setItem('ks_lastDetail', String(im.id))
}
const hoverId = ref(0)
const ctx = ref<{ x: number; y: number; id: number } | null>(null)
function openCtx(im: ImageRow, e: MouseEvent) {
  e.preventDefault()
  ctx.value = { x: e.clientX, y: e.clientY, id: im.id }
}
/** 沿用这张作品的创作来源：恢复标签组合，直接重新抽卡（不是复制提示词） */
async function reuseCreation(id: number) {
  ctx.value = null
  try {
    const d = await api.imageDetail(id)
    const src = d.created_from || { origin: 'manual' }
    if (src.origin === 'manual') return say('这张是手动输入的，没有标签组合可恢复')
    creation.value?.show('draw', '', src)
    say('已恢复创作来源，可继续抽卡或微调')
  } catch (e: any) { say(e.message) }
}
async function setRating(im: ImageRow, n: number) {
  try {
    await api.rate(im.id, { rating: n })
    im.rating = n
    if (S.detailId === im.id && S.inspMode === 'detail') S.detailId = im.id
    await refresh()
    say(`#${im.id} → ${n} 星`)
  } catch (e: any) { say('评分失败：' + e.message) }
}
async function bulkRate(n: number) {
  if (!sel.value.size) return
  await api.rateMany([...sel.value], { rating: n })
  say(`已批量评为 ${n} 星（${sel.value.size} 张）`)
  await applyFilters()
}
const delBox = ref<{ ids: number[]; mode: 'trash' | 'record' | 'purge' } | null>(null)
function askDelete(ids: number[]) {
  if (!ids.length) return say('先选作品')
  delBox.value = { ids, mode: 'trash' }
}
async function doDelete() {
  const d = delBox.value
  if (!d) return
  try {
    const r = await api.deleteImages(d.ids, d.mode)
    delBox.value = null
    sel.value.clear()
    if (S.detailId && d.ids.includes(S.detailId)) { S.detailId = 0; S.inspMode = 'config' }
    const label = d.mode === 'trash' ? `已移入回收站 ${r.trashed} 张` : d.mode === 'record' ? `已删除记录 ${r.deleted} 张（文件保留）` : `已永久删除 ${r.purged} 张`
    say(r.failed.length ? `${label}，${r.failed.length} 个文件失败：${r.failed[0].error}` : label)
    await applyFilters()
  } catch (e: any) { say('删除失败：' + e.message) }
}
async function restoreLast() {
  const t = await api.trashList()
  if (!t.items.length) return say('回收站为空')
  const r = await api.restoreImages([t.items[0].id])
  say(`已恢复 ${r.restored} 张`)
  await applyFilters()
}
function copyId(id: number) {
  navigator.clipboard.writeText(String(id)).then(() => say('已复制任务号 ' + id)).catch(() => {})
  ctx.value = null
}
function delKey(e: KeyboardEvent) {
  const tag = (e.target as HTMLElement)?.tagName
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return
  if (e.key === 'Delete' && sel.value.size) { e.preventDefault(); askDelete([...sel.value]) }
}

async function bulkFav() {
  if (!sel.value.size) return
  await api.rateMany([...sel.value], { fav: true })
  say(`已收藏 ${sel.value.size} 张`)
  await applyFilters()
}
const sortBy = ref(localStorage.getItem('ks_sort') || '')
async function setSort(v: string) {
  sortBy.value = v
  localStorage.setItem('ks_sort', v)
  await applyFilters()
}
// 键盘 1–5 评分 / 0 清除（输入框聚焦时不劫持）
function ratingKey(e: KeyboardEvent) {
  const tag = (e.target as HTMLElement)?.tagName
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return
  const id = hoverId.value || S.detailId
  if (!id || !/^[0-5]$/.test(e.key)) return
  const im = S.images.find(x => x.id === id)
  if (im) setRating(im, Number(e.key))
}
function closeViewer() { viewerIdx.value = -1 }

function onKey(e: KeyboardEvent) {
  if (viewerIdx.value >= 0) return
  const tag = (e.target as HTMLElement)?.tagName
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter'].includes(e.key)) return
  if (!S.images.length) return
  e.preventDefault()
  const step = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' ? -4 : e.key === 'ArrowDown' ? 4 : 0
  if (e.key === 'Enter') { open(S.images[focus.value] || S.images[0]); return }
  focus.value = Math.min(S.images.length - 1, Math.max(0, focus.value + step))
  const el = document.querySelectorAll('figure')[focus.value] as HTMLElement | undefined
  el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
}

/** 智能适应：1 张放大居中 / 2 张并排 / 3–6 张按空间算密度 / 更多走等高 */
/** 生成中强制显示取景器：单图/双图的自动布局原本没有任何进度视图 */
const runningTask = computed(() => {
  const running = ['running', 'paused', 'stopping'].includes(S.stat.mode)
  if (!running || !S.stat.total) return null
  const id = S.stat.current
  const t = (id ? S.tasks.find(x => x.id === id) : null)
    || S.tasks.find(x => ['running', 'submitted', 'saving'].includes(x.status))
  return t || { id: 0, name: '正在生成', ratio: '2:3', prompt: '' }
})

const smart = computed(() => {
  if (layout.value !== 'auto') return null
  if (runningTask.value && S.images.length <= 2) {
    return { kind: 'grid' as const, cols: S.images.length + 1 >= 2 ? 2 : 1 }
  }
  const n = S.images.length
  if (n === 0) return null
  if (n === 1) return { kind: 'single' as const }
  if (n === 2) return { kind: 'pair' as const }
  // 列数必须由「密度」决定，否则滑块在默认布局下完全无效
  const cols = Math.max(2, Math.min(6, Math.round(stageW.value / (S.cardW + 10))))
  return { kind: 'grid' as const, cols }
})

/** 自适应等高：按目标行高把图分组，同组内按比例分配宽度 */
const justifiedRows = computed(() => {
  const on = layout.value === 'justified'
  if (!on) return []
  const target = S.cardW * 0.82
  const gap = 10
  const rows: { items: typeof S.images; h: number }[] = []
  let cur: typeof S.images = []
  let sum = 0
  for (const im of S.images) {
    const w = target * ((im.w || 1) / (im.h || 1))
    cur.push(im)
    sum += w + gap
    if (sum >= stageW.value - 40) {
      const scale = (stageW.value - 40 - gap * (cur.length - 1)) / (sum - gap * cur.length)
      rows.push({ items: cur, h: Math.max(120, target * scale) })
      cur = []; sum = 0
    }
  }
  if (cur.length) {
    const scale = (stageW.value - 40 - gap * (cur.length - 1)) / (sum - gap * cur.length || 1)
    rows.push({ items: cur, h: Math.min(target * 1.6, Math.max(120, target * scale)) })
  }
  return rows
})
const masonryCols = computed(() => Math.max(2, Math.round((stageW.value - 40) / (S.cardW + 10))))
</script>

<template>
  <main class="canvas">
    <div class="bar">
      <div class="segv">
        <button :class="{ on: S.view === 'grid' }" title="作品视图" @click="S.view = 'grid'">作品</button>
        <button :class="{ on: S.view === 'list' }" title="任务列表" @click="S.view = 'list'">任务</button>
      </div>
      <div v-if="S.view === 'grid'" class="segv">
        <button :class="{ on: layout === 'auto' }" title="自动（按数量适应）" @click="layout = 'auto'">自动</button>
        <button :class="{ on: layout === 'grid' }" title="等宽网格" @click="layout = 'grid'">网格</button>
        <button :class="{ on: layout === 'justified' }" title="自适应等高" @click="layout = 'justified'">等高</button>
        <button :class="{ on: layout === 'masonry' }" title="瀑布流" @click="layout = 'masonry'">瀑布</button>
      </div>
      <div class="segv">
        <button v-for="o in [{ v: 'batch', t: '当前批次' }, { v: 'all', t: '全部作品' }, { v: 'fav', t: '收藏' }]"
                :key="o.v" :class="{ on: S.viewScope === o.v }"
                @click="S.viewScope = o.v as any; applyFilters()">{{ o.t }}</button>
      </div>
      <span class="mono">{{ S.images.length }} 张 · {{ S.tasks.length }} 任务</span>
      <div class="grow"></div>
      <label class="den" :title="`作品卡片目标宽度 ${S.cardW}px`">密度
        <input v-model.number="S.cardW" type="range" min="150" max="340" />
        <span class="mono denv">{{ S.cardW }}px</span>
      </label>
      <button @click="job('run')"><Icon n="play" :s="14" /> 生成</button>
      <button v-if="S.stat.mode !== 'paused'" :disabled="S.stat.mode !== 'running'" @click="job('pause')">
        <Icon n="pause" :s="14" /> 暂停
      </button>
      <button v-else @click="job('resume')"><Icon n="play" :s="14" /> 继续</button>
      <button :disabled="S.stat.mode === 'idle'" @click="job('stop')"><Icon n="stop" :s="14" /> 停止</button>
    </div>

    <div v-if="S.view === 'grid'" class="filters">
      <span class="mono">星级</span>
      <div class="fseg">
        <button v-for="n in [0, 3, 4, 5]" :key="n" :class="{ on: filters.rating === n }"
                @click="filters.rating = n; applyFilters()">{{ n === 0 ? '全部' : n + '★+' }}</button>
      </div>
      <button class="ghost" :class="{ on: filters.fav === 1 }"
              @click="filters.fav = filters.fav ? 0 : 1; applyFilters()"><Icon n="heart" :s="14" /> 收藏</button>
      <input v-model="filters.q" placeholder="搜索提示词 / 名称" style="width:180px" @keyup.enter="applyFilters" />
      <select :value="sortBy" style="width:88px" @change="setSort(($event.target as HTMLSelectElement).value)">
        <option value="">最新</option>
        <option value="rating">星级</option>
        <option value="fav">收藏优先</option>
      </select>
      <div class="grow"></div>
      <span class="mono dim">{{ S.images.length }} 张</span>
    </div>

    <div v-if="sel.size" class="ctx">
      <b class="mono count">已选 {{ sel.size }}</b>
      <span class="grp mono">评分</span>
      <button v-for="n in 5" :key="'c' + n" class="ghost tiny" :title="`批量 ${n} 星`" @click="bulkRate(n)">★{{ n }}</button>
      <button class="ghost tiny" title="收藏选中" @click="bulkFav">♥</button>
      <span class="sepv"></span>
      <button @click="exportSelected">导出</button>
      <button @click="sheetSelected">联系表</button>
      <button @click="regenSelected(3)">同参裂变 ×3</button>
      <button :disabled="sel.size !== 1" :title="sel.size !== 1 ? '仅单张可用' : '复用当前作品参数'" @click="reuseParams">复用参数</button>
      <span class="sepv"></span>
      <button class="danger" title="移入回收站（可恢复）" @click="askDelete([...sel])">移到回收站</button>
      <button class="danger ghost" title="永久删除记录与文件" @click="askDelete([...sel]); delBox && (delBox.mode = 'purge')">永久删除</button>
      <span class="sepv"></span>
      <button class="ghost" @click="restoreLast" title="恢复最近一次移入回收站的作品">撤销删除</button>
      <button class="ghost" @click="sel.clear()">取消选择</button>
    </div>

    <div v-if="S.view === 'grid'" ref="stageEl" class="stage scroll">
      <div v-if="runningTask && layout !== 'grid' && smart?.kind !== 'grid'" class="floatprev">
        <Viewfinder :ratio="runningTask.ratio || '2:3'" :step="P.step" :total="P.total"
                    :preview="P.preview" :label="runningTask.name" />
      </div>
      <!-- 智能适应：单张 / 两张 -->
      <div v-if="smart?.kind === 'single'" class="solo">
        <figure v-for="im in S.images" :key="im.id" @mouseenter="hoverId = im.id"
                @click="select(im)" @dblclick="open(im)" @contextmenu="openCtx(im, $event)">
          <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im.id)">{{ sel.has(im.id) ? '✓' : '' }}</button>
          <img :src="`/api/thumb?id=${im.id}`" alt="" />
          <figcaption class="mono">{{ im.w }}×{{ im.h }} · #{{ im.task_id }}</figcaption>
        </figure>
      </div>
      <div v-else-if="smart?.kind === 'pair'" class="pair">
        <figure v-for="im in S.images" :key="im.id" @mouseenter="hoverId = im.id"
                @click="select(im)" @dblclick="open(im)" @contextmenu="openCtx(im, $event)">
          <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im.id)">{{ sel.has(im.id) ? '✓' : '' }}</button>
          <img :src="`/api/thumb?id=${im.id}`" alt="" />
        </figure>
      </div>

      <!-- 等宽网格（auto 的 3~6 张也走这里） -->
      <div v-if="layout === 'grid' || smart?.kind === 'grid'" class="grid"
           :style="smart?.kind === 'grid'
             ? { gridTemplateColumns: `repeat(${smart.cols}, minmax(0, 1fr))`,
                 gridTemplateRows: `repeat(${Math.ceil(S.images.length / smart.cols)}, minmax(0, 1fr))` }
             : { gridTemplateColumns: `repeat(auto-fill, minmax(${S.cardW}px, 1fr))` }">
        <Viewfinder v-if="runningTask" :ratio="runningTask.ratio || '2:3'"
                    :step="P.step" :total="P.total" :preview="P.preview"
                    :label="`${runningTask.name}`" />
        <figure v-for="im in shown" :key="im.id" :class="{ sel: sel.has(im.id) }"
                @mouseenter="hoverId = im.id" @click="select(im)" @dblclick="open(im)"
                @contextmenu="openCtx(im, $event)">
          <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im.id)">{{ sel.has(im.id) ? '✓' : '' }}</button>
          <img :src="`/api/thumb?id=${im.id}`" loading="lazy" alt="" />
          <div class="ov">
            <span class="mono tag">#{{ String(im.task_id).padStart(3, '0') }} · S:{{ im.seed }}</span>
            <span class="acts">
              <button class="ghost" :class="{ on: im.fav }" @click="rate(im, 'fav', $event)"><Icon n="heart" :s="14" /></button>
              <button class="ghost" @click="rate(im, 'star', $event)"><Icon n="star" :s="14" /></button>
            </span>
          </div>
          <div class="ratebar" @click.stop>
            <button v-for="n in 5" :key="n" class="ghost st" :class="{ on: n <= (im.rating || 0) }"
                    @click="setRating(im, n)">★</button>
            <button class="ghost st x" title="清除评分" @click="setRating(im, 0)">×</button>
            <button class="ghost st" :class="{ on: im.fav }" title="收藏"
                    @click="api.rate(im.id, { fav: !im.fav }).then(() => { im.fav = im.fav ? 0 : 1; refresh() })">♥</button>
          </div>
          <figcaption class="mono">{{ im.w }}×{{ im.h }}
            <em v-if="im.rating">{{ '★'.repeat(im.rating) }}</em>
            <i v-if="im.fav" class="favmark">♥</i>
          </figcaption>
        </figure>
      </div>
      <!-- 自适应等高 -->
      <div v-if="layout === 'justified'" class="just">
        <div v-for="(row, ri) in justifiedRows" :key="ri" class="jrow" :style="{ height: row.h + 'px' }">
          <figure v-for="im in row.items" :key="im.id" :class="{ sel: sel.has(im.id) }"
                  @mouseenter="hoverId = im.id" @click="select(im)" @dblclick="open(im)"
                  @contextmenu="openCtx(im, $event)">
            <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im.id)">{{ sel.has(im.id) ? '✓' : '' }}</button>
            <img :src="`/api/thumb?id=${im.id}`" loading="lazy" alt="" />
          </figure>
        </div>
      </div>
      <!-- 瀑布流 -->
      <div v-if="layout === 'masonry'" class="mason" :style="{ columnCount: masonryCols }">
        <figure v-for="im in shown" :key="im.id" :class="{ sel: sel.has(im.id) }"
                @mouseenter="hoverId = im.id" @click="select(im)" @dblclick="open(im)"
                @contextmenu="openCtx(im, $event)">
          <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im.id)">{{ sel.has(im.id) ? '✓' : '' }}</button>
          <img :src="`/api/thumb?id=${im.id}`" loading="lazy" alt="" />
          <figcaption class="mono">{{ im.w }}×{{ im.h }}</figcaption>
        </figure>
      </div>
      <div v-if="more" class="morebar">
        <button class="ghost" :disabled="loadingMore" @click="loadMore">
          {{ loadingMore ? '加载中…' : `加载更多（已显示 ${S.imgLoaded} / ${S.imgTotal}）` }}
        </button>
      </div>

      <div v-if="!S.images.length && !runningTask" class="empty">
        <b>还没有作品</b>
        <span>导入提示词并点「生成」，结果会出现在这里</span>
      </div>
    </div>

    <div v-else class="stage list">
      <TaskTable :tasks="S.tasks" @retry="onRetry" @resave="onResave" />
    </div>

    <Composer ref="composer" @inspire="onInspire" />
    <InspirationDrawer ref="creation" @fill="onFill" />

    <div v-if="ctx" class="ctxmenu" :style="{ left: ctx.x + 'px', top: ctx.y + 'px' }" @click.stop>
      <button @click="copyId(ctx.id)">复制任务号</button>
      <button @click="chooseSample(ctx.id)">设为 LoRA 样图…</button>
      <button @click="reuseCreation(ctx.id)">沿用此创作（标签抽卡）</button>
      <button @click="askDelete([ctx.id]); ctx = null">移到回收站</button>
      <button class="danger" @click="askDelete([ctx.id]); if (delBox) delBox.mode = 'purge'; ctx = null">永久删除</button>
    </div>

    <div v-if="sample" class="mask" @click.self="sample = null">
      <div class="dlg">
        <h4>设为 LoRA 样图</h4>
        <p class="mono">作品 #{{ sample.id }} 实际挂载的已入库 LoRA</p>
        <label v-for="a in sample.assets" :key="a.id" class="opt">
          <input type="checkbox" :value="a.id" v-model="sample.ids" /> {{ a.name_cn || a.file }}
        </label>
        <label class="opt"><input type="checkbox" v-model="sample.cover" /> 同时设为封面</label>
        <p class="warn">记录真实提示词 / 模型 / Seed / LoRA 组合；多 LoRA 作品会标记为组合效果。</p>
        <div class="acts">
          <button class="ghost" @click="sample = null">取消</button>
          <button class="primary" :disabled="!sample.ids.length" @click="saveSample">加入样图库</button>
        </div>
      </div>
    </div>

    <div v-if="delBox" class="mask" @click.self="delBox = null">
      <div class="dlg">
        <h4>删除作品</h4>
        <p class="mono">将处理 {{ delBox.ids.length }} 张作品</p>
        <label class="opt"><input type="radio" value="trash" v-model="delBox.mode" /> 移入回收站（可恢复，默认）</label>
        <label class="opt"><input type="radio" value="record" v-model="delBox.mode" /> 仅删除记录，保留本地文件</label>
        <label class="opt"><input type="radio" value="purge" v-model="delBox.mode" /> 永久删除记录与文件</label>
        <p class="warn">不删除生成任务与执行记录；同一文件被其他作品引用时不会误删。</p>
        <div class="acts">
          <button class="ghost" @click="delBox = null">取消</button>
          <button class="primary" @click="doDelete">确认删除</button>
        </div>
      </div>
    </div>

    <Viewer v-if="viewerIdx >= 0 && S.images.length" :images="S.images" :start="viewerIdx" @close="closeViewer" />
  </main>
</template>

<style scoped>
.canvas{grid-row:2;background:var(--bg-canvas);grid-column:auto;display:flex;flex-direction:column;min-width:0}
.bar{display:flex;align-items:center;gap:10px;padding:6px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.segv{display:flex;gap:2px;background:var(--bg-input);padding:2px;border-radius:var(--r-sm);
  border:1px solid var(--border-default)}
.segv button{border:0;background:transparent;padding:3px 7px;box-shadow:none;color:var(--text-group)}
.segv button.on{background:var(--bg-selected);color:var(--text-primary)}
.denv{font-size:10px;color:var(--text-group);width:40px;text-align:right}
.den{display:flex;align-items:center;gap:6px;font-size:11.5px;color:var(--text-group)}
.den input{width:90px}
.stage{flex:1;padding:16px 20px 24px;min-height:0}
.stage.list{padding:0;display:flex;flex-direction:column}
.grid{display:grid;gap:10px;align-content:start}
.grid figure{align-self:start}
.grid figure img{width:100%;height:auto;display:block}
.solo{display:grid;place-items:center;padding:8px 0}
.solo figure{max-width:min(100%,1100px);background:transparent;box-shadow:none;cursor:zoom-in}
.solo img{max-height:calc(100vh - 210px);width:auto;max-width:100%;display:block;
  box-shadow:0 24px 60px #0008,inset 0 0 0 1px rgba(255,255,255,.08)}
.solo figcaption{margin-top:8px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:14px;align-items:start}
.pair figure{margin:0}
.pair img{width:100%;height:auto;display:block}
.just{display:flex;flex-direction:column;gap:10px}
.jrow{display:flex;gap:10px}
.jrow figure{flex:0 0 auto;height:100%}
.jrow img{height:100%;width:auto;display:block;object-fit:cover}
.mason{column-gap:10px}
.mason figure{break-inside:avoid;margin:0 0 10px}
.mason img{width:100%;display:block}
.filters{display:flex;align-items:center;gap:10px;padding:6px 12px;background:var(--bg-canvas);
  border-bottom:1px solid var(--border-subtle);font-size:11.5px;color:var(--text-group);
  flex-wrap:nowrap;overflow-x:auto;white-space:nowrap;flex:0 0 auto}
.filters > *, .ctx > *{flex-shrink:0}
.ctx{display:flex;align-items:center;gap:6px;padding:5px 12px;background:var(--bg-elevated);
  border-bottom:1px solid var(--border-subtle);font-size:11.5px;flex-wrap:nowrap;
  overflow-x:auto;white-space:nowrap;flex:0 0 auto}
.ctx button{font-size:11.5px;padding:2px 8px;white-space:nowrap}
.ctx .count{color:var(--accent);font-size:11.5px}
.ctx .grp{font-size:10.5px;color:var(--text-group)}
.sepv{width:1px;height:14px;background:var(--border-default);flex:0 0 auto}
.ctx .danger{color:var(--danger);border-color:rgba(215,124,124,.45)}
.ctxmenu{position:fixed;z-index:85;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-md);padding:4px;min-width:140px;box-shadow:0 16px 40px #000b}
.ctxmenu button{display:block;width:100%;text-align:left;padding:5px 9px;font-size:12px;background:transparent;
  border:0;box-shadow:none;border-radius:3px}
.ctxmenu button:hover{background:var(--bg-selected)}
.ctxmenu .danger{color:var(--danger)}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:92;display:flex;align-items:center;justify-content:center}
.dlg{width:min(460px,92vw);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);padding:14px;display:flex;flex-direction:column;gap:8px}
.dlg h4{margin:0;font-size:13px}
.dlg p{margin:0;font-size:11.5px;color:var(--text-secondary)}
.opt{display:flex;gap:8px;align-items:center;font-size:12px}
.opt input{width:auto}
.acts{display:flex;justify-content:flex-end;gap:8px;margin-top:6px}
.warn{color:var(--warning)}
.fseg{display:flex;gap:2px;background:var(--bg-input);border:1px solid var(--border-default);
  border-radius:var(--r-sm);padding:2px}
.fseg button{border:0;background:transparent;padding:2px 8px;font-size:11px;color:var(--text-secondary);box-shadow:none}
.fseg button.on{background:var(--bg-selected);color:var(--text-primary)}
.filters .ghost.on{color:var(--accent)}
.ratebar{position:absolute;left:0;right:0;bottom:0;display:flex;gap:0;justify-content:center;
  padding:14px 4px 3px;background:linear-gradient(transparent,rgba(0,0,0,.7));opacity:0;
  transition:opacity var(--dur) var(--ease)}
figure:hover .ratebar{opacity:1}
.st{font-size:11px;padding:0 1px;color:#9AA0AA;background:transparent;border:0;box-shadow:none;line-height:1}
.st.on{color:var(--accent)}
.st.x{font-size:10px;color:var(--text-group)}
.pick{position:absolute;left:6px;top:6px;width:16px;height:16px;padding:0;font-size:11px;line-height:1;
  border-radius:3px;background:#000000a0;border:1px solid rgba(255,255,255,.25);color:var(--accent);z-index:2;
  opacity:0;transition:opacity var(--dur) var(--ease)}
figure:hover .pick,.pick.on{opacity:1}
.pick.on{border-color:var(--accent);background:rgba(210,245,120,.18)}
figure{margin:0;position:relative;background:var(--bg-surface);cursor:zoom-in;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.08);transition:box-shadow var(--dur) var(--ease)}
figure:hover{box-shadow:inset 0 0 0 1px var(--border-selected)}
figure.sel{box-shadow:inset 0 0 0 2px var(--accent)}
figure img{display:block;width:100%;height:auto}
.ov{position:absolute;inset:auto 0 0 0;display:flex;align-items:center;justify-content:space-between;
  padding:6px 8px;background:linear-gradient(transparent,rgba(0,0,0,.65));opacity:0;
  transition:opacity var(--dur) var(--ease)}
figure:hover .ov{opacity:1}
.tag{color:#fff;font-size:10.5px}
.acts{display:flex;gap:2px}
.acts button{color:#fff;padding:2px 4px}
.acts button.on{color:var(--accent)}
figcaption{position:absolute;top:6px;left:8px;color:#fff;font-size:10.5px;opacity:0;
  transition:opacity var(--dur) var(--ease);text-shadow:0 1px 3px #000}
figure:hover figcaption{opacity:.85}
figcaption em{color:var(--accent);font-style:normal;margin-left:6px}
figcaption .favmark{color:#ff7d9c;font-style:normal;margin-left:6px}
.morebar{display:flex;justify-content:center;padding:14px 0}
.morebar button{font-size:11.5px}
.empty{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;
  color:var(--text-group);padding:60px 0}
.empty b{color:var(--text-secondary);font-size:14px;font-weight:600}
.tbl{width:100%;border-collapse:collapse;font-size:12px}
.tbl th{text-align:left;color:var(--text-group);font-weight:600;font-size:11px;padding:6px 8px;
  border-bottom:1px solid var(--border-subtle);position:sticky;top:0;background:var(--bg-canvas)}
.tbl td{padding:5px 8px;border-bottom:1px solid var(--border-subtle)}
.tbl tr:hover td{background:var(--bg-hover)}
.nm{max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.p{max-width:520px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-group)}
.st{font-size:10.5px;padding:1px 6px;border:1px solid var(--border-default);border-radius:3px;color:var(--text-group)}
.st.completed{color:var(--success);border-color:rgba(119,185,154,.4)}
.st.failed,.st.interrupted{color:var(--danger);border-color:rgba(215,124,124,.4)}
.st.running,.st.submitted,.st.saving{color:var(--accent);border-color:rgba(210,245,120,.35)}
.lb{position:fixed;inset:0;background:rgba(8,8,9,.96);z-index:60;display:flex;flex-direction:column;align-items:center}
.lbar{width:100%;display:flex;align-items:center;gap:10px;padding:8px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.lb img{max-width:92vw;max-height:86vh;margin:auto;transition:transform var(--dur) var(--ease)}
.floatprev{position:absolute;right:14px;top:14px;width:220px;z-index:6;
  border:1px solid var(--border-default);border-radius:var(--r-md);overflow:hidden;
  box-shadow:0 12px 32px #000a;background:var(--bg-surface)}
</style>