<script setup lang="ts">
// 作品画廊：只做浏览、选片、评价、比较与资产管理。
// 不加载提示词编辑器与生成参数；复用通过「送往创作工作台」显式确认。
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Viewer from './Viewer.vue'
import InspectorDetail from '../inspector/InspectorDetail.vue'
import ProjectPanel from './ProjectPanel.vue'
import { S, say, sayAction } from '../stores/useApp'
import { api, type ImageRow } from '../api'

type Layout = 'auto' | 'big' | 'masonry' | 'single'
const LS = (k: string) => 'ks_g_' + k

/* ---------------- 持久化状态（画廊独立于工作台） ---------------- */
const saved = (() => { try { return JSON.parse(localStorage.getItem(LS('filters')) || '{}') } catch { return {} } })()
const f = reactive({
  q: saved.q || '', name: saved.name || '', lora: saved.lora || '', unet: saved.unet || '',
  batch: Number(saved.batch ?? S.batch ?? 0), rating: Number(saved.rating || 0), fav: !!saved.fav,
  ratio: saved.ratio || '', source: saved.source || '', tag: saved.tag || '', days: Number(saved.days || 0),
})
const layout = ref<Layout>((localStorage.getItem(LS('layout')) as Layout) || 'auto')
const cardW = ref(Math.min(460, Math.max(140, Number(localStorage.getItem(LS('cardW')) || 220))))
const gap = ref(Math.min(28, Math.max(0, Number(localStorage.getItem(LS('gap')) || 10))))
const colsFixed = ref(Math.max(0, Math.min(8, Number(localStorage.getItem(LS('cols')) || 0))))
const crop = ref(localStorage.getItem(LS('crop')) === '1')
const sort = ref(localStorage.getItem(LS('sort')) || '')
const detailOpen = ref(localStorage.getItem(LS('detail')) !== '0')
const detailW = ref(Math.min(560, Math.max(280, Number(localStorage.getItem(LS('detailW')) || 380))))

watch([f, layout, cardW, gap, crop, sort, colsFixed], () => {
  localStorage.setItem(LS('filters'), JSON.stringify(f))
  localStorage.setItem(LS('layout'), layout.value)
  localStorage.setItem(LS('cardW'), String(cardW.value))
  localStorage.setItem(LS('gap'), String(gap.value))
  localStorage.setItem(LS('cols'), String(colsFixed.value))
  localStorage.setItem(LS('crop'), crop.value ? '1' : '0')
  localStorage.setItem(LS('sort'), sort.value)
}, { deep: true })
watch([detailOpen, detailW], () => {
  localStorage.setItem(LS('detail'), detailOpen.value ? '1' : '0')
  localStorage.setItem(LS('detailW'), String(detailW.value))
})

/* ---------------- 数据 ---------------- */
const rows = ref<ImageRow[]>([])
const total = ref(0)
const hasMore = ref(false)
const loading = ref(false)
const stageEl = ref<HTMLElement | null>(null)
const stageW = ref(1200)
const sel = reactive<Set<number>>(new Set())
const focus = ref(0)
const hoverId = ref(0)
const moreOpen = ref(false)
function pickBatch(id: number) { f.batch = id; load(true) }
function pickAllBatches() { f.batch = 0; load(true) }
const viewerIdx = ref(-1)

const PAGE = 120

/* 筛选项来自库里真实出现过的值（避免选出永远 0 条的模型） */
const facets = ref<{ models: { v: string; n: number }[]; sources: { v: string; n: number }[]
  ratios: { v: string; n: number }[]; tags: { v: string; n: number }[] }>({ models: [], sources: [], ratios: [], tags: [] })
async function loadFacets() {
  try {
    facets.value = await api.galleryFacets(f.batch || S.batch, f.batch ? 'batch' : 'all')
  } catch { /* 离线时保留旧选项 */ }
}

function query(offset: number) {
  const d = f.days ? Math.max(0, Math.floor(Date.now() / 1000) - f.days * 86400) : 0
  return {
    ...(f.q ? { q: f.q } : {}), ...(f.name ? { name: f.name } : {}),
    ...(f.lora ? { lora: f.lora } : {}), ...(f.unet ? { unet: f.unet } : {}),
    ...(f.rating ? { rating: f.rating } : {}), ...(f.fav ? { fav: 1 } : {}),
    ...(f.ratio ? { ratio: f.ratio } : {}), ...(f.source ? { source: f.source } : {}),
    ...(f.tag ? { tag: f.tag } : {}), ...(d ? { date_from: d } : {}),
    ...(sort.value ? { sort: sort.value } : {}),
    scope: f.batch ? 'batch' : 'all', limit: PAGE, offset,
  } as any
}

async function load(reset = true) {
  if (loading.value) return
  loading.value = true
  try {
    const r = await api.images(f.batch || S.batch, query(reset ? 0 : rows.value.length))
    if (reset) { rows.value = r.items; sel.clear(); focus.value = 0 } else {
      const seen = new Set(rows.value.map(x => x.id))
      rows.value = rows.value.concat(r.items.filter(x => !seen.has(x.id)))
    }
    total.value = r.total
    hasMore.value = !!r.has_more
    if (reset) { await restoreScroll(); await loadFacets() }
  } catch (e: any) { say('读取作品失败：' + e.message) } finally { loading.value = false }
}

let timer: number | undefined
watch(() => ({ ...f, sort: sort.value }), () => {
  if (timer) clearTimeout(timer)
  timer = window.setTimeout(() => load(true), 260)
}, { deep: true })
watch(() => S.batch, () => { if (!f.batch) load(true) })

async function loadMore() {
  if (!hasMore.value || loading.value) return
  await load(false)
}

/* 滚动位置：切换页面/刷新后恢复 */
function onScroll() {
  if (!stageEl.value) return
  sessionStorage.setItem(LS('scroll'), String(stageEl.value.scrollTop))
}
async function restoreScroll() {
  const v = Number(sessionStorage.getItem(LS('scroll')) || 0)
  if (!v) return
  await nextTick()
  if (stageEl.value) stageEl.value.scrollTop = v
}

/* ---------------- 布局 ---------------- */
const cols = computed(() => {
  if (colsFixed.value > 0) return colsFixed.value
  return Math.max(1, Math.round((stageW.value + gap.value) / (cardW.value + gap.value)))
})
const gridStyle = computed(() => ({
  gridTemplateColumns: layout.value === 'single'
    ? '1fr'
    : layout.value === 'big'
      ? `repeat(${Math.min(3, cols.value)}, minmax(0, 1fr))`
      : colsFixed.value > 0
        ? `repeat(${colsFixed.value}, minmax(0, 1fr))`
        : `repeat(auto-fill, minmax(${cardW.value}px, 1fr))`,
  gap: gap.value + 'px',
}))

/* ---------------- 选择 / 评分 / 删除 ---------------- */
const lastPick = ref(0)
function toggleSel(im: ImageRow, e?: MouseEvent) {
  if (e?.shiftKey && lastPick.value) {
    const i0 = rows.value.findIndex(x => x.id === lastPick.value)
    const i1 = rows.value.findIndex(x => x.id === im.id)
    if (i0 >= 0 && i1 >= 0) {
      const [lo, hi] = i0 < i1 ? [i0, i1] : [i1, i0]
      for (let i = lo; i <= hi; i++) sel.add(rows.value[i].id)
      lastPick.value = im.id
      return
    }
  }
  sel.has(im.id) ? sel.delete(im.id) : sel.add(im.id)
  lastPick.value = im.id
}
function onCardClick(im: ImageRow, e: MouseEvent) {
  // Ctrl / ⌘ + 左键：切换该图的多选状态，不动详情与当前浏览位置
  if (e.ctrlKey || e.metaKey) {
    toggleSel(im, e)
    return
  }
  selectOnly(im)
}
function selectOnly(im: ImageRow) {
  S.detailId = im.id
  S.inspMode = 'detail'
  if (detailOpen.value) return
  detailOpen.value = true
}
async function rate(im: ImageRow, n: number, e?: Event) {
  e?.stopPropagation()
  const r = await api.rate(im.id, { rating: n })
  im.rating = r.image.rating
  im.fav = r.image.fav
}
async function fav(im: ImageRow, e?: Event) {
  e?.stopPropagation()
  const r = await api.rate(im.id, { fav: !im.fav })
  im.rating = r.image.rating
  im.fav = r.image.fav
}
const selRating = computed(() => {
  if (!sel.size) return -1
  const set = [...sel].map(id => Number(rows.value.find(r => r.id === id)?.rating || 0))
  return set.every(v => v === set[0]) ? set[0] : -1
})
const selFavAll = computed(() => sel.size > 0 && [...sel].every(id => !!rows.value.find(r => r.id === id)?.fav))

async function bulkRate(n: number) {
  if (!sel.size) return
  const n0 = sel.size
  try {
    await api.rateMany([...sel], { rating: n })
    rows.value.forEach(r => { if (sel.has(r.id)) r.rating = n })
    say(n ? `已把 ${n0} 张评为 ${n} 星` : `已清除 ${n0} 张的星级`)
  } catch (e: any) { say('评分失败：' + e.message) }
}
async function bulkFav() {
  if (!sel.size) return
  const n0 = sel.size
  try {
    await api.rateMany([...sel], { fav: true })
    rows.value.forEach(r => { if (sel.has(r.id)) r.fav = 1 })
    say(`已收藏 ${n0} 张`)
  } catch (e: any) { say('收藏失败：' + e.message) }
}
async function exportSel() {
  if (!sel.size) return
  try {
    const r = await api.exportImgs([...sel])
    const name = String(r.dest).split(/[\\/]/).pop() || ''
    sayAction(`已导出 ${r.exported} 张到 ${name}`, '打开目录', () => api.openPath(r.dest))
  } catch (e: any) { say('导出失败：' + e.message) }
}

const delBox = ref<{ ids: number[]; mode: 'trash' | 'record' | 'purge' } | null>(null)
function askDelete(ids: number[]) {
  if (!ids.length) return say('先选择作品')
  delBox.value = { ids, mode: 'trash' }
}
async function doDelete() {
  const d = delBox.value
  if (!d) return
  try {
    const r = await api.deleteImages(d.ids, d.mode)
    delBox.value = null
    sel.clear()
    if (S.detailId && d.ids.includes(S.detailId)) S.detailId = 0
    const label = d.mode === 'trash' ? `已移入回收站 ${r.trashed} 张`
      : d.mode === 'record' ? `已删除记录 ${r.deleted} 张（文件保留）` : `已永久删除 ${r.purged} 张`
    say(r.failed.length ? `${label}，${r.failed.length} 个失败` : label)
    await load(true)
  } catch (e: any) { say('删除失败：' + e.message) }
}
async function restoreLast() {
  const t = await api.trashList()
  if (!t.items.length) return say('回收站为空')
  const r = await api.restoreImages([t.items[0].id])
  say(`已恢复 ${r.restored} 张`)
  await load(true)
}

/* ---------------- 详情 / 看图 ---------------- */
function openViewer(im?: ImageRow) {
  const i = im ? rows.value.findIndex(x => x.id === im.id) : focus.value
  viewerIdx.value = Math.max(0, i)
}
function closeViewer() { viewerIdx.value = -1 }
function addDetailWidth(e: PointerEvent) {
  const sx = e.clientX
  const base = detailW.value
  const move = (ev: PointerEvent) => { detailW.value = Math.min(560, Math.max(280, base - (ev.clientX - sx))) }
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}

/* ---------------- 右键菜单 ---------------- */
const ctx = ref<{ x: number; y: number; im: ImageRow } | null>(null)
const sample = ref<{ id: number; assets: any[]; ids: number[]; cover: boolean } | null>(null)
function openCtx(im: ImageRow, e: MouseEvent) {
  e.preventDefault()
  focus.value = Math.max(0, rows.value.findIndex(x => x.id === im.id))
  S.detailId = im.id
  if (!detailOpen.value) detailOpen.value = true
  ctx.value = { x: Math.min(e.clientX, window.innerWidth - 190), y: Math.min(e.clientY, window.innerHeight - 210), im }
}
function copyTaskId(im: ImageRow) {
  navigator.clipboard.writeText(String(im.task_id)).then(() => say('已复制任务号 ' + im.task_id)).catch(() => {})
  ctx.value = null
}
async function openFile(im: ImageRow) {
  ctx.value = null
  try { await api.openPath(im.path); say('已请求打开文件位置') } catch (e: any) { say('打开失败：' + e.message) }
}
async function chooseSample(im: ImageRow) {
  ctx.value = null
  try {
    const [detail, library] = await Promise.all([api.imageDetail(im.id), api.assets()])
    const names = new Set((detail.loras || []).map((r: any) => r.name))
    const assets = library.items.filter((a: any) => names.has(a.file))
    if (!assets.length) return say('此作品未挂载已入库的 LoRA')
    sample.value = { id: im.id, assets, ids: assets.map((a: any) => a.id), cover: false }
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

/* ---------------- 复用 → 创作工作台 ---------------- */
type Part = 'prompt' | 'loras' | 'params'
const reuseOpen = ref(false)
async function reuse(parts: Part[], seedMode: 'none' | 'same' | 'new' = 'none') {
  const id = [...sel][0] ?? rows.value[focus.value]?.id ?? S.detailId
  reuseOpen.value = false
  if (!id) return say('先选择一张作品')
  try {
    const d = await api.imageDetail(id)
    const prompt = d.prompts?.raw || d.prompts?.final || ''
    const label = [
      parts.includes('prompt') ? '提示词' : '', parts.includes('loras') ? 'LoRA' : '',
      parts.includes('params') ? '参数' : '',
    ].filter(Boolean).join(' + ') || '全部配置'
    if (parts.includes('params') || parts.includes('loras')) {
      const r = await api.reuse(id, 'batch', S.batch, parts)
      if (!r.applied || !Object.keys(r.applied).length) say('该作品没有可复用的参数快照')
    }
    if (seedMode !== 'none') {
      const r = seedMode === 'same'
        ? await api.regen(id, 'same', S.batch)
        : await api.regen(id, 'new', S.batch)
      say(seedMode === 'same'
        ? `已按原 Seed 创建待生成任务 #${r.task}（未开始，等你确认）`
        : `已按新 Seed 创建待生成任务 #${r.task}（未开始，等你确认）`)
    }
    S.handoff = {
      prompt: parts.includes('prompt') || seedMode !== 'none' ? prompt : undefined,
      neg: parts.includes('prompt') || seedMode !== 'none' ? (d.prompts?.negative || '') : undefined,
      label: `#${id} · ${label}${seedMode !== 'none' ? ' · ' + (seedMode === 'same' ? '原 Seed' : '新 Seed') : ''}`,
    }
    S.ws = 'work'
  } catch (e: any) { say('复用失败：' + e.message) }
}

/* ---------------- 键盘 ---------------- */
function typing(e: KeyboardEvent) {
  const t = e.target as HTMLElement
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(t?.tagName) || t?.isContentEditable
}
function key(e: KeyboardEvent) {
  if (delBox.value || viewerIdx.value >= 0) return
  if (typing(e)) return
  const cur = rows.value[focus.value]
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === 'ArrowUp' || e.key === 'ArrowDown') {
    if (!rows.value.length) return
    e.preventDefault()
    const step = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1
      : e.key === 'ArrowUp' ? -Math.max(1, cols.value) : Math.max(1, cols.value)
    focus.value = Math.min(rows.value.length - 1, Math.max(0, focus.value + step))
    document.querySelector(`[data-gid="${rows.value[focus.value]?.id}"]`)?.scrollIntoView({ block: 'nearest' })
    return
  }
  if (e.key === ' ') {
    if (!rows.value.length) return
    e.preventDefault()
    viewerIdx.value >= 0 ? closeViewer() : openViewer()
    return
  }
  if (e.key === 'Escape') {
    if (sel.size) { sel.clear(); e.preventDefault() }
    return
  }
  if (e.key === 'Delete') {
    if (sel.size) { e.preventDefault(); askDelete([...sel]) }
    else if (cur) { e.preventDefault(); askDelete([cur.id]) }
    return
  }
  if (/^[0-5]$/.test(e.key)) {
    const im = rows.value.find(x => x.id === (hoverId.value || cur?.id))
    if (!im) return
    e.preventDefault()
    rate(im, Number(e.key))
  }
}
function onKeyDown(e: KeyboardEvent) { key(e) }

onMounted(async () => {
  f.batch = f.batch || S.batch
  await load(true)
  const ro = new ResizeObserver(() => { if (stageEl.value) stageW.value = stageEl.value.clientWidth })
  if (stageEl.value) { stageW.value = stageEl.value.clientWidth; ro.observe(stageEl.value) }
  window.addEventListener('keydown', onKeyDown)
  const selAll = () => { rows.value.forEach(r => sel.add(r.id)); say(`已全选 ${sel.size} 张`) }
  window.addEventListener('ks:select-all', selAll)
  unsubScroll = () => {
    ro.disconnect()
    window.removeEventListener('keydown', onKeyDown)
    window.removeEventListener('ks:select-all', selAll)
  }
  // 从工作台点「当前结果」进来：定位该作品并打开详情
  if (S.galleryFocus) {
    const id = S.galleryFocus
    const hit = rows.value.find(x => x.id === id)
    if (hit) {
      focus.value = rows.value.indexOf(hit)
      S.detailId = id
      document.querySelector(`[data-gid="${id}"]`)?.scrollIntoView({ block: 'center' })
    } else if (f.batch) {
      f.batch = 0
      await load(true)
      const h2 = rows.value.find(x => x.id === id)
      if (h2) { focus.value = rows.value.indexOf(h2); S.detailId = id }
    }
  }
})
let unsubScroll: (() => void) | null = null
onUnmounted(() => { unsubScroll?.(); if (timer) clearTimeout(timer) })

function clearFilters() {
  Object.assign(f, { q: '', name: '', lora: '', unet: '', rating: 0, fav: false, ratio: '', source: '', tag: '', days: 0 })
}
const moreCount = computed(() => [f.name, f.lora, f.ratio, f.source, f.tag, f.days].filter(Boolean).length)
const activeFilters = computed(() => [f.q, f.name, f.lora, f.unet, f.rating, f.fav, f.ratio, f.source, f.tag, f.days]
  .filter(Boolean).length)
const shortName = (v: string) => (v || '').replace(/\.(safetensors|gguf|ckpt)$/i, '')
const SRC_LBL: Record<string, string> = { manual: '手动输入', tags: '标签抽卡', ai: 'AI 生成', gallery: '画廊复用' }
const sourceOpts = computed(() => {
  const seen = new Set(facets.value.sources.map(x => x.v))
  const fixed = Object.keys(SRC_LBL).map(v => ({ v, t: SRC_LBL[v], n: facets.value.sources.find(x => x.v === v)?.n || 0 }))
  const extra = facets.value.sources.filter(x => !SRC_LBL[x.v]).map(x => ({ v: x.v, t: x.v, n: x.n }))
  return [...fixed.filter(x => seen.has(x.v)), ...extra]
})
const ratioOpts = computed(() => {
  const order = ['2:3', '3:4', '4:5', '1:1', '16:9', '9:16']
  const list = facets.value.ratios.length
    ? facets.value.ratios.map(r => ({ v: r.v, n: r.n }))
    : order.map(v => ({ v, n: 0 }))
  return list.sort((a, b) => {
    const ia = order.indexOf(a.v); const ib = order.indexOf(b.v)
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
  })
})
</script>

<template>
  <main class="gal">
    <!-- 视图条：布局 / 密度 / 排序 -->
    <div class="gbar">
      <b class="ttl">作品画廊</b>
      <div class="segv" role="group" aria-label="浏览布局">
        <button v-for="o in [
          { v: 'auto', t: '自适应' }, { v: 'big', t: '大缩略图' },
          { v: 'masonry', t: '瀑布流' }, { v: 'single', t: '单张大图' }]"
                :key="o.v" :class="{ on: layout === o.v }" :title="o.t"
                @click="layout = o.v as Layout">{{ o.t }}</button>
      </div>
      <label class="rng" title="缩略图尺寸">尺寸
        <input v-model.number="cardW" type="range" min="140" max="460" />
        <span class="mono">{{ cardW }}</span>
      </label>
      <label class="rng" title="图片间距">间距
        <input v-model.number="gap" type="range" min="0" max="28" />
        <span class="mono">{{ gap }}</span>
      </label>
      <select v-model.number="colsFixed" aria-label="列数" class="wcols" title="显示列数">
        <option :value="0">列数自动</option>
        <option v-for="n in 8" :key="n" :value="n">{{ n }} 列</option>
      </select>
      <button class="ghost" :class="{ on: crop }" title="关闭则保留原始画幅比例"
              @click="crop = !crop">{{ crop ? '统一比例裁切' : '原始比例' }}</button>
      <div class="grow"></div>
      <span class="mono dim">{{ rows.length }} / {{ total }} 张</span>
      <select v-model="sort" aria-label="排序" class="sorts">
        <option value="">最新优先</option>
        <option value="old">最早优先</option>
        <option value="rating">星级优先</option>
        <option value="fav">收藏优先</option>
      </select>
      <button class="ghost" :class="{ on: detailOpen }" title="详情面板" @click="detailOpen = !detailOpen">
        <Icon n="list" :s="14" /> 详情
      </button>
    </div>

    <!-- 筛选栏（独立一行，横向滚动，不换行不竖排文字） -->
    <div class="gfilter">
      <input v-model="f.q" class="w180" placeholder="提示词 / 名称" aria-label="搜索提示词" />
      
      
      <select v-model="f.unet" aria-label="模型" class="w180">
        <option value="">全部模型（{{ facets.models.length }}）</option>
        <option v-for="m in facets.models" :key="m.v" :value="m.v">{{ shortName(m.v) }} · {{ m.n }}</option>
      </select>
      <span class="vf"></span>
      <select v-model.number="f.rating" aria-label="星级" class="w110">
        <option :value="0">全部星级</option>
        <option :value="3">3★ 以上</option>
        <option :value="4">4★ 以上</option>
        <option :value="5">5★</option>
      </select>
      <button class="ghost chipbtn" :class="{ on: f.fav }" title="只看收藏"
              @click="f.fav = !f.fav"><Icon n="heart" :s="13" /> 收藏</button>
      
      
      
      <datalist id="g-tags">
        <option v-for="t in facets.tags" :key="t.v" :value="t.v">{{ t.n }}</option>
      </datalist>
      
      <button class="ghost chipbtn" :class="{ on: moreOpen }" title="更多筛选条件"
              @click="moreOpen = !moreOpen">更多筛选<span v-if="moreCount" class="mono"> {{ moreCount }}</span></button>
      <button class="ghost chipbtn" :disabled="!activeFilters" title="清除全部筛选" @click="clearFilters">
        清除<span v-if="activeFilters" class="mono"> {{ activeFilters }}</span>
      </button>
      <button class="chipbtn" :disabled="loading" @click="load(true)">{{ loading ? '读取中…' : '刷新' }}</button>
    </div>

    <div v-show="moreOpen" class="gfilter gmore">
      <input v-model="f.name" class="w140" placeholder="作品名称" aria-label="作品名称" />
      <input v-model="f.lora" class="w140" placeholder="LoRA 名称" aria-label="LoRA 名称" /><select v-model="f.ratio" aria-label="比例" class="w100">
        <option value="">全部比例</option>
        <option v-for="r in ratioOpts" :key="r.v" :value="r.v">{{ r.v }}<template v-if="r.n"> · {{ r.n }}</template></option>
      </select><select v-model="f.source" aria-label="生成来源" class="w120">
        <option value="">全部来源</option>
        <option v-for="o in sourceOpts" :key="o.v" :value="o.v">{{ o.t }}<template v-if="o.n"> · {{ o.n }}</template></option>
      </select><input v-model="f.tag" class="w120" list="g-tags" placeholder="标签" aria-label="标签" /><select v-model.number="f.days" aria-label="日期" class="w120">
        <option :value="0">全部时间</option>
        <option :value="1">今天</option>
        <option :value="7">近 7 天</option>
        <option :value="30">近 30 天</option>
        <option :value="365">近一年</option>
      </select>
    </div>

    <!-- 多选操作条（与筛选栏独立） -->
    <div v-if="sel.size" class="gsel">
      <b class="mono">已选 {{ sel.size }}</b>
      <span class="grp mono">评分</span>
      <button v-for="n in 5" :key="n" class="ghost tiny" :class="{ on: selRating === n }"
              :title="`批量 ${n} 星`" @click="bulkRate(n)">★{{ n }}</button>
      <button class="ghost tiny" :class="{ on: selRating === 0 }" title="清除星级" @click="bulkRate(0)">☆0</button>
      <button class="ghost tiny" :class="{ on: selFavAll }" title="收藏选中" @click="bulkFav">♥</button>
      <span class="sepv"></span>
      <button class="tiny" @click="exportSel">导出原图</button>
      <button class="tiny" :disabled="sel.size !== 1" :title="sel.size !== 1 ? '仅单张可用' : '复用这张作品的配置'"
              @click="reuseOpen = true">复用配置…</button>
      <span class="sepv"></span>
      <button class="tiny danger" title="移入回收站（可恢复）" @click="askDelete([...sel])">移入回收站</button>
      <button class="tiny ghost" title="恢复最近一次删除" @click="restoreLast">撤销删除</button>
      <button class="tiny ghost" @click="sel.clear()">取消选择</button>
    </div>

    <div class="gsplit">
      <aside class="gproj">
        <button class="allbtn" :class="{ on: !f.batch }" @click="pickAllBatches">全部批次</button>
        <ProjectPanel mode="filter" :active-id="f.batch" @pick="pickBatch" />
      </aside>
      <div class="gbody">
      <div ref="stageEl" class="gstage scroll" @scroll="onScroll">
        <!-- 瀑布流 -->
        <div v-if="layout === 'masonry'" class="mason" :style="{ columnCount: cols, columnGap: gap + 'px' }">
          <figure v-for="im in rows" :key="im.id" :data-gid="im.id" class="card"
                  :class="{ sel: sel.has(im.id), cur: im.id === S.detailId }"
                  @mouseenter="hoverId = im.id" @click="onCardClick(im, $event)" @dblclick="openViewer(im)" @contextmenu="openCtx(im, $event)">
            <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im, $event)">{{ sel.has(im.id) ? '✓' : '' }}</button>
            <span v-if="im.rating" class="rstars">{{ '★'.repeat(im.rating) }}</span>
            <img :src="`/api/thumb?id=${im.id}`" loading="lazy" alt="" :style="{ marginBottom: gap + 'px' }" />

            <div v-if="hoverId === im.id" class="ratebar" @click.stop>
              <button v-for="n in 5" :key="n" :class="{ on: (im.rating || 0) >= n }"
                      :title="`${n} 星`" @click.stop="rate(im, n, $event)">★</button>
            </div>
          </figure>
        </div>

        <!-- 网格 / 单张 -->
        <div v-else class="grid" :style="gridStyle">
          <figure v-for="im in rows" :key="im.id" :data-gid="im.id" class="card"
                  :class="{ sel: sel.has(im.id), cur: im.id === S.detailId, crop }"
                  @mouseenter="hoverId = im.id" @click="onCardClick(im, $event)" @dblclick="openViewer(im)" @contextmenu="openCtx(im, $event)">
            <button class="pick" :class="{ on: sel.has(im.id) }" @click.stop="toggleSel(im, $event)">{{ sel.has(im.id) ? '✓' : '' }}</button>
            <span v-if="im.rating" class="rstars">{{ '★'.repeat(im.rating) }}</span>
            <img :src="`/api/thumb?id=${im.id}`" loading="lazy" alt="" />
            <div class="ov">
              <span class="mono">#{{ String(im.task_id).padStart(3, '0') }}</span>
              <span class="mono dim">{{ im.w }}×{{ im.h }}</span>
              <div class="grow"></div>
              <button class="ghost st" :class="{ on: im.fav }" @click="fav(im, $event)"><Icon n="heart" :s="13" /></button>
            </div>
            <div class="ratebar" @click.stop>
              <button v-for="n in 5" :key="n" class="ghost st" :class="{ on: n <= (im.rating || 0) }"
                      @click="rate(im, n, $event)">★</button>
              <button class="ghost st x" title="清除评分" @click="rate(im, 0, $event)">×</button>
            </div>
          </figure>
        </div>

        <div v-if="hasMore" class="morebar">
          <button class="ghost" :disabled="loading" @click="loadMore">
            {{ loading ? '读取中…' : `加载更多（已显示 ${rows.length} / ${total}）` }}
          </button>
        </div>
        <div v-if="!rows.length && !loading" class="empty">
          <b>没有匹配的作品</b><span>调整筛选或切换到「全部批次」</span>
        </div>
      </div>

      <aside v-if="detailOpen && S.detailId" class="gdetail" :style="{ width: detailW + 'px' }" @pointerdown.self>
        <div class="dresizer" title="拖动调整详情宽度" @pointerdown="addDetailWidth"></div>
        <InspectorDetail embedded />
      </aside>
      </div>
    </div>

    <div v-if="ctx" class="ctxmenu" :style="{ left: ctx.x + 'px', top: ctx.y + 'px' }" @click.stop>
      <button @click="copyTaskId(ctx.im)">复制任务号</button>
      <button @click="openFile(ctx.im)">打开文件位置</button>
      <button @click="chooseSample(ctx.im)">设为 LoRA 样图…</button>
      <button @click="sel.clear(); sel.add(ctx.im.id); reuseOpen = true; ctx = null">复用配置…</button>
      <button @click="askDelete([ctx.im.id]); ctx = null">移到回收站</button>
      <button class="danger" @click="askDelete([ctx.im.id]); if (delBox) delBox.mode = 'purge'; ctx = null">永久删除</button>
    </div>

    <div v-if="sample" class="mask" @click.self="sample = null">
      <div class="dlg">
        <h4>设为 LoRA 样图</h4>
        <p class="mono">作品 #{{ sample.id }} 实际挂载的已入库 LoRA</p>
        <label v-for="a in sample.assets" :key="a.id" class="opt">
          <input v-model="sample.ids" type="checkbox" :value="a.id" /> {{ a.zh || a.name || a.file }}
        </label>
        <label class="opt"><input v-model="sample.cover" type="checkbox" /> 同时设为封面</label>
        <p class="warn">记录真实提示词 / 模型 / Seed / LoRA 组合；多 LoRA 作品会标记为组合效果。</p>
        <div class="acts">
          <button class="ghost" @click="sample = null">取消</button>
          <button class="primary" :disabled="!sample.ids.length" @click="saveSample">加入样图库</button>
        </div>
      </div>
    </div>

    <!-- 复用菜单 -->
    <div v-if="reuseOpen" class="mask" @click.self="reuseOpen = false">
      <div class="dlg">
        <h4>复用这张作品的配置</h4>
        <p class="mono dim">只读取历史快照，不修改已冻结的任务；复用后需在创作工作台确认再生成。</p>
        <div class="reuse">
          <button @click="reuse(['prompt'])">仅复用提示词</button>
          <button @click="reuse(['loras'])">仅复用 LoRA</button>
          <button @click="reuse(['params'])">仅复用生成参数</button>
          <button class="primary" @click="reuse(['prompt', 'loras', 'params'])">复用全部配置</button>
          <span class="sepv"></span>
          <button @click="reuse(['prompt', 'loras', 'params'], 'same')">原 Seed 再生成</button>
          <button @click="reuse(['prompt', 'loras', 'params'], 'new')">新 Seed 再生成</button>
        </div>
        <div class="acts"><button class="ghost" @click="reuseOpen = false">取消</button></div>
      </div>
    </div>

    <div v-if="delBox" class="mask" @click.self="delBox = null">
      <div class="dlg">
        <h4>删除作品</h4>
        <p class="mono">将处理 {{ delBox.ids.length }} 张作品</p>
        <label class="opt"><input v-model="delBox.mode" type="radio" value="trash" /> 移入回收站（可恢复，默认）</label>
        <label class="opt"><input v-model="delBox.mode" type="radio" value="record" /> 仅删除记录，保留本地文件</label>
        <label class="opt"><input v-model="delBox.mode" type="radio" value="purge" /> 永久删除记录与文件</label>
        <p class="warn">不删除生成任务与执行记录；文件被其他作品引用时不会误删。</p>
        <div class="acts">
          <button class="ghost" @click="delBox = null">取消</button>
          <button class="primary" @click="doDelete">确认删除</button>
        </div>
      </div>
    </div>

    <Viewer v-if="viewerIdx >= 0 && rows.length" :images="rows" :start="viewerIdx" @close="closeViewer" />
  </main>
</template>

<style scoped>
.gal{grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.grow{flex:1}

/* 视图条 */
.gbar{display:flex;align-items:center;gap:10px;padding:6px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:0 0 auto;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.gbar > *{flex-shrink:0}
.ttl{font-size:12.5px}
.segv{display:flex;gap:2px;background:var(--bg-input);padding:2px;border-radius:var(--r-sm);
  border:1px solid var(--border-default)}
.segv button{border:0;background:transparent;padding:3px 8px;box-shadow:none;color:var(--text-group);font-size:11.5px}
.segv button.on{background:var(--bg-selected);color:var(--text-primary)}
.rng{display:flex;align-items:center;gap:5px;font-size:11px;color:var(--text-group)}
.rng input{width:84px}
.rng .mono{width:30px;text-align:right;font-size:10px}
.sorts{width:104px;font-size:11px}
.gbar button{font-size:11.5px;padding:3px 8px}
.gbar button.on{color:var(--accent)}

/* 筛选栏：横向滚动，任何宽度都不换行 */
.gfilter{display:flex;align-items:center;gap:6px;padding:6px 12px;background:var(--bg-canvas);
  border-bottom:1px solid var(--border-subtle);flex:0 0 auto;flex-wrap:nowrap;white-space:nowrap;
  overflow-x:auto;font-size:11.5px}
.gfilter > *{flex:0 0 auto}
.gfilter input,.gfilter select{height:26px;font-size:11.5px;min-width:0}
.w180{width:180px}.w160{width:160px}.w140{width:140px}.w120{width:120px}.w110{width:110px}.w100{width:100px}.wcols{width:96px}
.vf{width:1px;height:14px;background:var(--border-default);flex:0 0 auto}
.chipbtn{padding:2px 8px;height:26px;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-sm);color:var(--text-secondary);font-size:11.5px}
.chipbtn.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.chipbtn:disabled{opacity:.45}

/* 多选条 */
.gsel{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;margin:8px 12px 0;
  background:var(--bg-surface);border:1px solid var(--border-default);border-radius:6px;
  box-shadow:0 10px 28px #00000088;font-size:11.5px;flex:0 0 auto;align-self:flex-start;
  width:fit-content;max-width:calc(100% - 24px);flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.gsel > *{flex-shrink:0}
.gsel b{color:var(--accent);font-weight:600}
.gsel .grp{color:var(--text-group);font-size:10.5px}
.gsel button{font-size:11.5px;padding:2px 8px;white-space:nowrap}
.gsel .on{color:var(--accent);border-color:rgba(210,245,120,.45)}
.gsel .danger{color:var(--danger);border-color:rgba(215,124,124,.45)}
.sepv{width:1px;height:14px;background:var(--border-default);flex:0 0 auto}

.gsplit{flex:1;display:flex;min-height:0;min-width:0}
.gproj{flex:0 0 196px;display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--border-subtle);
  background:var(--bg-surface)}
.gproj .allbtn{flex:none;margin:8px 8px 4px;padding:4px 8px;font-size:11.5px;background:transparent;
  border:1px solid var(--border-default);box-shadow:none;color:var(--text-secondary)}
.gproj .allbtn.on{background:var(--bg-selected);color:var(--text-primary)}
.gproj :deep(.proj){border-right:0;flex:1;min-height:0}
.gbody{flex:1;display:flex;min-height:0;min-width:0}
.gstage{flex:1;min-width:0;padding:14px 16px 28px}
.grid{display:grid;align-items:start}
.mason{column-gap:10px}
.mason .card{break-inside:avoid;margin:0 0 0}
.card{margin:0;position:relative;cursor:zoom-in;background:var(--bg-surface);
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.07);transition:box-shadow var(--dur) var(--ease)}
.card img{width:100%;height:auto;display:block}
.card.crop img{aspect-ratio:3/4;object-fit:cover}
.card:hover{box-shadow:inset 0 0 0 1px var(--border-selected)}
.card.sel{box-shadow:inset 0 0 0 2px var(--accent)}
.card.cur{outline:1px solid var(--border-selected);outline-offset:-1px}
.card .pick{position:absolute;left:6px;top:6px;width:16px;height:16px;padding:0;font-size:11px;line-height:1;
  border-radius:3px;background:#000000a0;border:1px solid rgba(255,255,255,.25);color:var(--accent);z-index:2;
  opacity:0;transition:opacity var(--dur) var(--ease)}
.card:hover .pick,.pick.on{opacity:1}
.card .ov{position:absolute;left:0;right:0;top:0;display:flex;align-items:center;gap:6px;padding:4px 6px;
  font-size:10px;color:#ddd;background:linear-gradient(rgba(0,0,0,.62),transparent);opacity:0;
  transition:opacity var(--dur) var(--ease)}
.card:hover .ov{opacity:1}
.card .ov .dim{color:#9aa0aa}
.card .ov .st{color:#bbb}
.card .ov .st.on{color:var(--accent)}
.ratebar{position:absolute;left:0;right:0;bottom:0;display:flex;justify-content:center;gap:0;
  padding:14px 4px 3px;background:linear-gradient(transparent,rgba(0,0,0,.7));opacity:0;
  transition:opacity var(--dur) var(--ease)}
.card:hover .ratebar{opacity:1}
.st{font-size:11px;padding:0 1px;color:#9AA0AA;background:transparent;border:0;box-shadow:none;line-height:1}
.st.on{color:var(--accent)}
.st.x{font-size:10px;color:var(--text-group)}
.morebar{display:flex;justify-content:center;padding:14px}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:60px 0;color:var(--text-group);font-size:12px}

/* 详情面板 */
.gdetail{position:relative;border-left:1px solid var(--border-subtle);background:var(--bg-surface);
  display:flex;flex-direction:column;min-width:0;flex:0 0 auto}
.dresizer{position:absolute;left:-3px;top:0;bottom:0;width:6px;cursor:col-resize;z-index:3}
.dresizer:hover{background:rgba(210,245,120,.16)}

.ctxmenu{position:fixed;z-index:95;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-md);padding:4px;min-width:170px;box-shadow:0 16px 40px #000b}
.ctxmenu button{display:block;width:100%;text-align:left;padding:5px 9px;font-size:12px;background:transparent;
  border:0;box-shadow:none;border-radius:3px}
.ctxmenu button:hover{background:var(--bg-selected)}
.ctxmenu .danger{color:var(--danger)}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:92;display:flex;align-items:center;justify-content:center}
.dlg{width:min(520px,92vw);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);padding:14px;display:flex;flex-direction:column;gap:8px}
.dlg h4{margin:0;font-size:13px}
.dlg p{margin:0;font-size:11.5px;color:var(--text-secondary)}
.reuse{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.reuse button{font-size:11.5px;padding:4px 9px}
.opt{display:flex;gap:8px;align-items:center;font-size:12px}
.opt input{width:auto}
.acts{display:flex;justify-content:flex-end;gap:8px}
.warn{color:var(--warning)}
.dim{color:var(--text-group)}
.mono{font-family:var(--mono)}
</style>
