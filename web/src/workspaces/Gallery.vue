<script setup lang="ts">
// 作品画廊：只做浏览、选片、评价、比较与资产管理。
// 复用菜单直接把已选择的内容交给工作台，不自动提交任务。
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import Seg from '../components/Seg.vue'
import Viewer from './Viewer.vue'
import InspectorDetail from '../inspector/InspectorDetail.vue'
import ProjectPanel from './ProjectPanel.vue'
import { S, say, sayAction, sayReview, copyOriginal, revealWork, openBatchTasks, openHires, openImg2Img, loadLoraPresets } from '../stores/useApp'
import { api, ApiError, imageFilename, type ImageFile, type ImageRow, type ReviewFolder, type ReviewMark } from '../api'
import { useDialogFocus } from '../stores/useDialog'
import { shareImages, inspectImages, copyPrivate, compareImages, findSimilar, samePrompt } from '../sharing'
import { inViewport, layoutGallery, moveCard, selectionStats } from './galleryLayout'

type Layout = 'auto' | 'big' | 'masonry' | 'single'
const LS = (k: string) => 'ks_g_' + k

/* ---------------- 持久化状态（画廊独立于工作台） ---------------- */
const saved = (() => { try { return JSON.parse(localStorage.getItem(LS('filters')) || '{}') } catch { return {} } })()
const requestedBatch = S.galleryBatch
S.galleryBatch = null
const requestedLoraGroup = Number(S.galleryLoraGroup || 0)
S.galleryLoraGroup = 0
const requestedPick = S.gallerySamplePick
S.gallerySamplePick = null
/** 选样模式：从 LoRA 组进入时非空，点击作品直接设为该组样图 */
const samplePick = ref<{ id: number; name: string } | null>(requestedPick)
const advancedDefaults = { source: '', tag: '', width: '' as number | '', height: '' as number | '' }
const emptyFilters = { q: '', unet: '', rating: 0, minRating: 0, fav: false, ratio: '', days: 0, loraGroup: 0, ...advancedDefaults }
const reviewFilters = [{ v: 'all', t: '全部' }, { v: '4+', t: '4星及以上' },
  ...Array.from({ length: 5 }, (_, i) => ({ v: String(i + 1), t: `${i + 1}星` })), { v: 'fav', t: '喜欢' }]
// 常规入口恢复画廊的筛选。从工作台进入时先显示目标批次的全部作品。
const savedBatch = saved.picked === true && saved.batch != null ? Number(saved.batch) : 0
const incomingGroup = requestedLoraGroup || requestedPick?.id || 0
const f = reactive(requestedBatch === null ? {
  q: saved.q || '', unet: saved.unet || '', batch: savedBatch,
  project: !savedBatch && !incomingGroup && S.projects.some(p => p.id === saved.project) ? Number(saved.project) : 0,
  rating: !saved.fav && [1, 2, 3, 4, 5].includes(Number(saved.rating)) ? Number(saved.rating) : 0,
  minRating: !saved.fav && !saved.rating && saved.minRating === 4 ? 4 : 0,
  fav: !!saved.fav, ratio: saved.ratio || '', days: Number(saved.days || 0),
  loraGroup: incomingGroup || Number(saved.loraGroup || 0),
  source: String(saved.source || ''), tag: String(saved.tag || ''),
  width: Number(saved.width) || '', height: Number(saved.height) || '',
} : { ...emptyFilters, batch: requestedBatch, project: 0, loraGroup: incomingGroup })
const reviewFilter = computed({
  get: () => f.fav ? 'fav' : f.minRating ? '4+' : f.rating ? String(f.rating) : 'all',
  set: value => { f.fav = value === 'fav'; f.rating = Number(value) || 0; f.minRating = value === '4+' ? 4 : 0 },
})
const layout = ref<Layout>((localStorage.getItem(LS('layout')) as Layout) || 'auto')
const cardW = ref(Math.min(460, Math.max(140, Number(localStorage.getItem(LS('cardW')) || 220))))
const gap = ref(Math.min(28, Math.max(0, Number(localStorage.getItem(LS('gap')) || 10))))
const colsFixed = ref(Math.max(0, Math.min(8, Number(localStorage.getItem(LS('cols')) || 0))))
const crop = ref(localStorage.getItem(LS('crop')) === '1')
const sort = ref(localStorage.getItem(LS('sort')) || '')
const detailOpen = ref(localStorage.getItem(LS('detail')) !== '0')
function defaultDetailW() {
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1920
  return Math.min(560, Math.max(360, Math.round(vw * 0.2)))
}
const savedDetailW = Number(localStorage.getItem(LS('detailW')) || 0)
const detailW = ref(savedDetailW ? Math.min(560, Math.max(280, savedDetailW)) : defaultDetailW())

watch(f, () => {
  localStorage.setItem(LS('filters'), JSON.stringify({ ...f, picked: true }))
}, { immediate: requestedBatch !== null })
watch([layout, cardW, gap, crop, sort, colsFixed], () => {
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
const pageRows = ref<ImageRow[]>([])
const located = ref<ImageRow | null>(null)
const locateId = ref(0)
const locateLoading = ref(false)
const locateError = ref('')
const showLocated = computed(() => {
  const id = located.value?.id
  return !!id && !pageRows.value.some(im => im.id === id)
})
const rows = computed(() => showLocated.value && located.value ? [located.value, ...pageRows.value] : pageRows.value)
const total = ref(0)
const hasMore = ref(false)
const loading = ref(true)
const loadingMore = ref(false)
const loadError = ref('')
const moreError = ref('')
const stageEl = ref<HTMLElement | null>(null)
const gridEl = ref<HTMLElement>()
const stageW = ref(1200)
const stageH = ref(800)
const scrollY = ref(0)
const sel = reactive<Set<number>>(new Set())
const focus = computed(() => geometry.value.index.get(S.detailId) ?? -1)
const lastPick = ref(0)
const layoutOpen = ref(false)
const advancedCount = computed(() => [f.source, f.tag.trim(), f.width, f.height].filter(Boolean).length)
const advancedOpen = ref(!!advancedCount.value)
const temporaryDetail = ref(false)
const detailVisible = computed(() => detailOpen.value || temporaryDetail.value)
function showDetail(id: number, temporary = false) {
  S.detailId = id
  temporaryDetail.value = temporary
  if (!temporary) detailOpen.value = true
}
function pickBatch(id: number, project = 0) {
  if (locateId.value) dismissLocation()
  if (id === f.batch && project === f.project) {
    load()
    loadFacets()
    return
  }
  S.detailId = 0
  f.project = project
  f.batch = id
}
const viewerIdx = ref(-1)

const PAGE = 30
const PRELOAD_MARGIN = 640
const moreEl = ref<HTMLElement | null>(null)
let revision = 0
let pageRequest = new AbortController()
let facetsRevision = 0
let locateRevision = 0
let offset = 0
let timer: number | undefined
let restoreInitialScroll = requestedBatch === null
let autoTimer: number | undefined
let pollTimer: number | undefined
let pendingTotal: number | undefined
let polling = false
let polledRevision: number | undefined
const autoLoading = ref(false)
function scheduleAutoReload() {
  if (autoTimer !== undefined || pendingTotal === undefined || loading.value || loadingMore.value
      || autoLoading.value || viewerIdx.value >= 0) return
  autoTimer = window.setTimeout(() => {
    autoTimer = undefined
    void refreshLoaded()
  }, 800)
}
watch([loading, loadingMore, viewerIdx], scheduleAutoReload)
watch(() => Number(S.stat?.done || 0), (n, prev) => {
  if (n > prev) void pollTotal()
})
/** 用当前筛选条件探测实际落库数量，避免只跟随工作台当前批次的完成数。 */
async function pollTotal() {
  if (document.hidden || loading.value || polling || autoLoading.value) return
  const request = revision
  polling = true
  try {
    let version: number | undefined
    if (!f.days) {
      try {
        const response = await fetch('/api/gallery/revision', { signal: pageRequest.signal, cache: 'no-store' })
        if (response.ok) {
          const data = await response.json()
          if (Number.isSafeInteger(data.revision)) version = data.revision
        }
      } catch { /* 旧服务回落到完整探测 */ }
      if (request !== revision || (version !== undefined && version === polledRevision && offset === pageRows.value.length)) return
    }
    const r = await api.images(f.batch, { ...query(0), limit: 1 }, pageRequest.signal)
    if (request !== revision) return
    const changed = version !== undefined && polledRevision !== undefined && version !== polledRevision && !!(reviewFolder.value || sort.value === 'rating' || sort.value === 'fav')
    pendingTotal = r.total !== total.value || offset > pageRows.value.length || changed ? r.total : pendingTotal
    polledRevision = version
    scheduleAutoReload()
  } catch { /* 下次轮询会重新核对总数 */ }
  finally { polling = false }
}
onUnmounted(() => {
  clearTimeout(autoTimer)
  pageRequest.abort()
})
onUnmounted(() => window.clearInterval(pollTimer))

function emptyFacets() { return { models: [], sources: [], ratios: [], tags: [] } }
/* 筛选项来自库里真实出现过的值（避免选出永远 0 条的模型） */
const facets = ref<Awaited<ReturnType<typeof api.galleryFacets>>>(emptyFacets())
async function loadFacets() {
  const batch = f.batch
  const request = ++facetsRevision
  try {
    const result = await api.galleryFacets(batch, batch ? 'batch' : 'all', f.project)
    if (request === facetsRevision) facets.value = result
  } catch { /* 读取失败时保留同一批次的选项 */ }
}

function query(offset: number) {
  const d = f.days ? Math.max(0, Math.floor(Date.now() / 1000) - f.days * 86400) : 0
  return {
    ...(f.q ? { q: f.q } : {}), ...(f.unet ? { unet: f.unet } : {}),
    ...(f.rating ? { exact_rating: f.rating } : f.minRating ? { rating: f.minRating } : {}), ...(f.fav ? { fav: 1 } : {}),
    ...(f.loraGroup ? { lora_group: f.loraGroup } : {}),
    ...(f.source ? { source: f.source } : {}), ...(f.tag.trim() ? { tag: f.tag.trim() } : {}),
    ...(Number(f.width) > 0 ? { w: Math.round(Number(f.width)) } : {}),
    ...(Number(f.height) > 0 ? { h: Math.round(Number(f.height)) } : {}),
    ...(f.project ? { project: f.project } : {}),
    ...(f.ratio ? { ratio: f.ratio } : {}), ...(d ? { date_from: d } : {}),
    ...(sort.value ? { sort: sort.value } : {}),
    scope: f.batch ? 'batch' : 'all', compact: 2, limit: PAGE, offset,
  } as any
}

function clearSelection() { sel.clear(); lastPick.value = 0 }
function prepareReload() {
  revision++
  pageRequest.abort()
  pageRequest = new AbortController()
  pendingTotal = undefined
  polledRevision = undefined
  loading.value = true
  loadingMore.value = false
  loadError.value = ''
  moreError.value = ''
  hasMore.value = false
  pageRows.value = []
  total.value = 0
  offset = 0
  if (stageEl.value) stageEl.value.scrollTop = 0
  scrollY.value = 0
  viewerIdx.value = -1
  clearSelection()
}

async function appendPage(request: number, limit = PAGE, anchorId = 0) {
  const r = await api.images(f.batch, { ...query(offset), limit, anchor_id: anchorId || undefined }, pageRequest.signal)
  if (request !== revision) return
  const seen = geometry.value.index
  const added = r.items.filter(x => !seen.has(x.id) || x.id === located.value?.id && showLocated.value)
  pageRows.value.push(...added)
  offset += r.items.length
  total.value = r.total
  hasMore.value = r.items.length > 0 && !!r.has_more
  return r.anchor_offset
}

/** 按当前排序补齐已经加载的范围，保留选择和滚动容器。 */
async function refreshLoaded() {
  if (pendingTotal === undefined || loading.value || loadingMore.value || viewerIdx.value >= 0) return
  const request = revision
  const expectedTotal = pendingTotal
  const delta = expectedTotal - total.value
  const wanted = Math.max(PAGE, offset + Math.max(0, delta))
  pendingTotal = undefined
  autoLoading.value = true
  try {
    const first = pageRows.value[0]
    if (!sort.value && first && offset === pageRows.value.length && delta > 0 && delta <= PAGE) {
      const added = await api.images(f.batch, { ...query(0), after_id: first.id }, pageRequest.signal)
      if (request !== revision) return
      if (viewerIdx.value >= 0) { pendingTotal = expectedTotal; return }
      if (added.total === delta && added.items.length === delta && added.items.every(item => item.id > first.id)) {
        const position = readPosition()
        pageRows.value = [...added.items, ...pageRows.value]
        total.value = expectedTotal
        offset += delta
        hasMore.value = offset < expectedTotal
        if (position && scrollY.value > 0) await placePosition(position, request)
        return
      }
    }
    const fresh: ImageRow[] = []
    let result
    do {
      const remaining = Math.min(1000, wanted - fresh.length)
      const next = await api.images(f.batch, { ...query(fresh.length), limit: remaining }, pageRequest.signal)
      if (request !== revision) return
      if (result && result.total !== next.total) { polledRevision = undefined; return }
      if (viewerIdx.value >= 0) { pendingTotal = next.total; return }
      result = next
      fresh.push(...next.items)
    } while (result.has_more && result.items.length && fresh.length < wanted)
    const visible = new Set(fresh.map(row => row.id))
    for (const id of sel) if (!visible.has(id) && id !== located.value?.id) sel.delete(id)
    pageRows.value = fresh
    total.value = result.total
    offset = fresh.length
    hasMore.value = !!result.has_more
    if (S.detailId && focus.value < 0) S.detailId = 0
  } catch { if (request === revision) polledRevision = undefined }
  finally {
    autoLoading.value = false
    scheduleAutoReload()
  }
}

async function load(reset = true, keepPosition = false) {
  const savedAnchor = keepPosition ? readPosition() : undefined
  if (reset) {
    clearTimeout(timer)
    prepareReload()
  } else {
    if (!hasMore.value || loading.value || loadingMore.value || autoLoading.value) return
    loadingMore.value = true
    moreError.value = ''
  }
  const request = revision
  try {
    const position = savedAnchor ?? (reset && restoreInitialScroll && !locateId.value ? savedPosition() : undefined)
    const anchorOffset = await appendPage(request, position ? Math.min(1000, position.index + PAGE) : PAGE, position?.id)
    if (request !== revision) return
    if (reset && f.q.trim() && !locateId.value && !samplePick.value && detailVisible.value) {
      if (total.value === 1 && pageRows.value[0]) S.detailId = pageRows.value[0].id
      else if (!pageRows.value.some(im => im.id === S.detailId)) S.detailId = 0
    }
    if (reset && (restoreInitialScroll || savedAnchor)) {
      if (located.value && S.detailId === located.value.id) await scrollToWork(located.value.id)
      else if (position) await restoreScroll(request, position, anchorOffset)
    }
    if (request === revision) {
      restoreInitialScroll = false
      if (reset && !locateId.value && focus.value < 0) S.detailId = 0
    }
  } catch (e: any) {
    if (request !== revision) return
    if (reset && !pageRows.value.length) loadError.value = e.message || '未知错误'
    else moreError.value = e.message || '未知错误'
  } finally {
    if (request === revision) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

watch(() => f.q, () => { if (locateId.value) dismissLocation() }, { flush: 'sync' })
watch(() => ({ ...f, sort: sort.value }), () => {
  clearTimeout(timer)
  restoreInitialScroll = false
  prepareReload()
  timer = window.setTimeout(() => load(), 260)
}, { flush: 'sync' })
watch([() => f.batch, () => f.project], () => {
  facets.value = emptyFacets()
  loadFacets()
})

/* 预加载哨兵位于画廊滚动容器内。每批结束后重新观察，覆盖内容不足一屏的情况。 */
watch([stageEl, moreEl, loading, loadingMore, autoLoading, moreError, viewerIdx], ([stage, target, busy, adding, updating, error, viewer], _, cleanup) => {
  if (!stage || !target || busy || adding || updating || error || viewer >= 0) return
  const observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) void load(false)
  }, { root: stage, rootMargin: `0px 0px ${PRELOAD_MARGIN}px 0px` })
  observer.observe(target)
  cleanup(() => observer.disconnect())
}, { flush: 'post' })

/* 按作品编号 + 卡片内偏移记忆位置。网格与瀑布流都只挂载视口附近的卡片。 */
const cols = computed(() => {
  if (layout.value === 'single') return 1
  const n = colsFixed.value || Math.max(1, Math.floor((stageW.value + gap.value) / (cardW.value + gap.value)))
  return layout.value === 'big' ? Math.min(3, n) : n
})
const geometry = computed(() => layoutGallery(rows.value, stageW.value, cols.value, gap.value, layout.value === 'masonry', crop.value))
const cards = computed(() => {
  const top = scrollY.value - (gridEl.value?.offsetTop || 0)
  return inViewport(geometry.value.lanes, top - PRELOAD_MARGIN, top + stageH.value + PRELOAD_MARGIN)
    .map(box => ({
      im: rows.value[box.index]!,
      style: { top: box.top + 'px', left: box.left + 'px', width: box.width + 'px', height: box.height + 'px' },
    }))
})
type Position = { key: string; id: number; offset: number; index: number }
function positionKey() { return JSON.stringify([Object.keys(f).sort().map(k => [k, f[k as keyof typeof f]]), sort.value]) }
function readPosition(): Position | undefined {
  const el = stageEl.value
  if (!el || el.scrollTop < 2) return
  const y = el.scrollTop - (gridEl.value?.offsetTop || 0)
  const active = geometry.value.boxes[focus.value]
  const anchor = active && active.top < y + stageH.value && active.top + active.height > y
    ? active : inViewport(geometry.value.lanes, y, y + stageH.value)[0]
  if (anchor) return { key: positionKey(), id: rows.value[anchor.index]!.id, offset: y - anchor.top, index: anchor.index }
}
function savedPosition(): Position | undefined {
  try {
    const p = JSON.parse(sessionStorage.getItem(LS('position')) || 'null')
    if (p?.key === positionKey() && Number.isSafeInteger(p.id) && Number.isSafeInteger(p.index) && p.index >= 0 && Number.isFinite(p.offset)) return p
  } catch { /* 浏览器可能禁用临时存储 */ }
}
function rememberPosition() {
  if (restoreInitialScroll || loading.value || !stageEl.value) return
  try { sessionStorage.setItem(LS('position'), JSON.stringify(readPosition() || null)) } catch { /* 可以继续浏览 */ }
}
let saveScrollTimer: number | undefined
function onScroll() {
  scrollY.value = stageEl.value?.scrollTop || 0
  clearTimeout(saveScrollTimer)
  saveScrollTimer = window.setTimeout(rememberPosition, 140)
}
async function placePosition(p: Position, request: number) {
  await nextTick()
  const stage = stageEl.value
  if (request !== revision || !stage) return
  const i = geometry.value.index.get(p.id) ?? Math.min(p.index, rows.value.length - 1)
  const box = geometry.value.boxes[i]
  if (!box) return
  stage.scrollTop = (gridEl.value?.offsetTop || 0) + box.top + Math.min(p.offset, Math.max(0, box.height - 1))
  scrollY.value = stage.scrollTop
}
// 展开详情、调整列数、切换布局时保持当前作品在视口中，避免深处选片跳到另一行。
watch(geometry, (next, before) => {
  if (loading.value || !scrollY.value || !before.boxes.length || next.boxes.length !== before.boxes.length) return
  const y = scrollY.value - (gridEl.value?.offsetTop || 0)
  const active = before.boxes[before.index.get(S.detailId) ?? -1]
  const anchor = active && active.top < y + stageH.value && active.top + active.height > y
    ? active : inViewport(before.lanes, y, y + stageH.value)[0]
  if (!anchor) return
  const current = next.boxes[anchor.index]
  if (!current || current.top === anchor.top) return
  void placePosition({ key: positionKey(), id: rows.value[anchor.index]!.id, index: anchor.index, offset: y - anchor.top }, revision)
})
async function restoreScroll(request: number, p: Position, anchorOffset?: number) {
  const target = anchorOffset !== undefined && anchorOffset >= 0 ? anchorOffset : p.index
  // 恢复时大页加载元数据，保留连续区间以支持向上翻页、Shift 连选和跨页大图。
  while (request === revision && hasMore.value && offset < target + PAGE) {
    await appendPage(request, Math.min(1000, target + PAGE - offset))
  }
  await placePosition(p, request)
}

/* ---------------- 选择 / 评分 / 删除 ---------------- */
function toggleSel(im: ImageRow, e?: MouseEvent) {
  S.detailId = im.id
  if (e?.shiftKey && lastPick.value) {
    const i0 = geometry.value.index.get(lastPick.value) ?? -1
    const i1 = geometry.value.index.get(im.id) ?? -1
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
  if (samplePick.value) {
    e.preventDefault()
    void chooseSampleWork(im)
    return
  }
  if (e.shiftKey || e.ctrlKey || e.metaKey) {
    e.preventDefault()
    toggleSel(im, e)
    return
  }
  lastPick.value = im.id
  showDetail(im.id)
}
const choosingId = ref(0)
async function chooseSampleWork(im: ImageRow) {
  const pick = samplePick.value
  if (!pick || choosingId.value) return
  choosingId.value = im.id
  try {
    await api.loraPresetSample(pick.id, im.id)
    say(`已将作品 #${im.id} 设为 LoRA 组「${pick.name}」的样图`)
    samplePick.value = null
    localStorage.setItem('ks_mc_tab', 'groups')
    S.ws = 'lora'
  } catch (e: any) {
    say('设为样图失败：' + (e?.message || '未知错误'))
  } finally {
    choosingId.value = 0
  }
}
function cancelSamplePick() {
  if (choosingId.value) return
  samplePick.value = null
  localStorage.setItem('ks_mc_tab', 'groups')
  S.ws = 'lora'
}
const updating = reactive(new Set<number>())
const detailVersion = ref(0)
function applyRename(image: ImageFile) {
  const row = pageRows.value.find(im => im.id === image.id)
  const old = imageFilename(row?.path).toLowerCase()
  if (row) Object.assign(row, image)
  if (located.value?.id === image.id) Object.assign(located.value, image)
  const term = f.q.trim().toLowerCase()
  if (!term) return
  // 用原文件名找到后改名，继续显示改名后的作品，而不是突然清空详情。
  if (old && S.detailId === image.id && (term === old || term === old.replace(/\.[^.]+$/, '') || /^(文件名?|file)[:：]/.test(term))) {
    f.q = '文件名:' + imageFilename(image.path)
  } else void load()
}
function applyReview(image: ReviewMark) {
  const current = rows.value[geometry.value.index.get(image.id) ?? -1]
  if (current) Object.assign(current, image)
  if (located.value?.id === image.id) Object.assign(located.value, image)
  if (reviewFolder.value) void pollTotal()
}
async function updateRating(im: ImageRow, patch: { rating?: number; fav?: boolean }, success: string, error: string) {
  if (updating.has(im.id)) return false
  updating.add(im.id)
  try {
    const { image, archive } = await api.rate(im.id, patch)
    if (!image) throw new Error('作品不存在')
    applyReview(image)
    if (S.detailId === im.id && detailVisible.value) detailVersion.value++
    sayReview(success, archive)
    return true
  } catch (e: any) {
    say(`${error}：${e.message || '未知错误'}`)
    return false
  } finally {
    updating.delete(im.id)
  }
}
function rate(im: ImageRow, n: number) {
  return updateRating(im, { rating: n }, n ? `已评为 ${n} 星` : '已清除评分', '评分失败')
}
function fav(im: ImageRow) {
  const next = !im.fav
  return updateRating(im, { fav: next }, next ? '已收藏作品' : '已取消收藏', '收藏操作失败')
}
const stats = computed(() => selectionStats(rows.value, sel))
const selectedFavorites = computed(() => stats.value.favorites)

async function bulkReview(patch: { rating?: number; fav?: boolean }, message: (count: number) => string) {
  const ids = new Set(sel)
  if (!ids.size || [...ids].some(id => updating.has(id))) return
  ids.forEach(id => updating.add(id))
  try {
    const { count, archive } = await api.rateMany([...ids], patch)
    for (const image of rows.value) {
      if (!ids.has(image.id)) continue
      if (patch.rating !== undefined) image.rating = patch.rating
      if (patch.fav !== undefined) image.fav = Number(patch.fav)
    }
    if (ids.has(S.detailId) && detailVisible.value) detailVersion.value++
    if (reviewFolder.value) void pollTotal()
    sayReview(message(count), archive)
  } catch (e: any) { say('更新作品标记失败：' + e.message) }
  finally { ids.forEach(id => updating.delete(id)) }
}
function bulkRate(n: number) {
  return bulkReview({ rating: n }, count => n ? `已把 ${count} 张评为 ${n} 星` : `已清除 ${count} 张的星级`)
}
function bulkFav() {
  return bulkReview({ fav: true }, count => `已收藏 ${count} 张`)
}
const reviewOpening = ref(false)
async function openReviewFolders() {
  if (reviewOpening.value) return
  reviewOpening.value = true
  try {
    const { count, archive } = await api.reviewFolders()
    if (archive.failed) sayReview(`已检查 ${count} 张作品`, archive)
    await api.openPath(archive.root)
    if (!archive.failed) sayReview(`已检查全部批次的 ${count} 张评分或喜欢作品`, archive)
  } catch (e: any) { say('打开分类文件夹失败：' + e.message) }
  finally { reviewOpening.value = false }
}
/** 把选中作品实际挂载过的 LoRA 合并去重，存成一组预设 */
async function saveSelLoraGroup() {
  if (!sel.size) return
  const unique = new Map<string, any>()
  let imageId: number | undefined
  for (const id of sel) {
    const row = rows.value[geometry.value.index.get(id) ?? -1]
    let list: any[] = []
    try { list = JSON.parse(row?.loras || '[]') } catch { list = [] }
    for (const item of list) {
      const name = String(item?.name || '')
      if (!name || unique.has(name)) continue
      imageId ??= id
      unique.set(name, {
        name,
        weight: Number(item.weight ?? 1),
        clipWeight: Number(item.clipWeight ?? 0),
      })
    }
  }
  const items = [...unique.values()]
  if (!items.length) { say('选中的作品没有 LoRA 记录'); return }
  const stamp = new Date().toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  const name = window.prompt(`把 ${sel.size} 张作品的 ${items.length} 个 LoRA 存为一组`, `作品 LoRA 组 ${stamp}`)?.trim()
  if (!name) return
  try {
    const r = await api.loraPresetSave({ name, items, imageId })
    void loadLoraPresets()
    say(`已存为「${r.preset.name}」，可在「LoRA 挂载管理 → 预设组」中应用`)
  } catch (e: any) { say('存组失败：' + e.message) }
}

async function exportSel() {
  if (!sel.size) return
  try {
    const r = await api.exportImgs([...sel])
    const name = String(r.dest).split(/[\\/]/).pop() || ''
    const failed = r.failed || []
    const note = `导出成功 ${r.exported} 张 · 失败 ${failed.length} 张`
      + (failed.length ? ` · #${failed[0]?.id}：${failed[0]?.error || '未知错误'}` : '')
    if (r.exported && r.dest) sayAction(note + ` · ${name}`, '打开目录', () => api.openPath(r.dest))
    else say(note)
  } catch (e: any) { say('导出失败：' + e.message) }
}

/* ---------------- 批量再生成 / 联系表（旧版批量出图的两个核心动作） ---------------- */
const regenBox = ref<{ variants: number; jitter: boolean; seedMode: 'new' | 'same' } | null>(null)
const sheetBox = ref<{ cols: number } | null>(null)
const bulkBusy = ref<'' | 'regen' | 'sheet'>('')
/** 画廊可能停在「全部批次」上，取当前可写入的目标批次 */
const targetBatch = computed(() => S.batch || f.batch || 0)
const refineBox = ref<{ ids: number[]; batch: number; edge: number; steps: number; denoise: number; mode: 'refine' | 'regen' }>()
const refineBusy = ref(false)
const selectingFavorites = ref(false)
const refineResult = ref<Awaited<ReturnType<typeof api.refineFavorites>>>()
const refineError = ref('')
const refineBatches = computed(() => S.batches.filter(batch => !batch.archived))

// 按当前筛选和排序跨页读取。列表变化时避免拿不完整的集合提交。
async function filteredIds() {
  if (selectingFavorites.value) return
  selectingFavorites.value = true
  const request = revision
  const batch = f.batch
  const filters = { ...query(0), limit: 200 }
  const ids = new Set<number>()
  try {
    const count = total.value
    let offset = 0
    while (request === revision) {
      const page = await api.images(batch, { ...filters, offset }, pageRequest.signal)
      if (request !== revision) return
      if (page.total !== count) { void pollTotal(); break }
      for (const item of page.items) ids.add(item.id)
      if (!page.items.length || !page.has_more) break
      offset += page.items.length
    }
    if (ids.size !== count) { say('筛选结果已变化，请刷新后重试'); return }
    return [...ids]
  } catch (error) {
    if (request === revision) say('读取筛选结果失败：' + (error as Error).message)
  } finally { selectingFavorites.value = false }
}
async function sendFiltered() {
  const ids = await filteredIds()
  if (ids) openHires(ids)
}
function sendSelected() {
  openHires(rows.value.filter(row => sel.has(row.id)).map(row => row.id))
}
async function askRefine(allFavorites = false) {
  const ids = allFavorites ? await filteredIds() : selectedFavorites.value
  if (!ids) return
  if (!ids.length) return say('没有选中的收藏作品')
  const batch = [f.batch, S.batch].find(id => refineBatches.value.some(b => b.id === id)) || refineBatches.value[0]?.id || 0
  if (!batch) return say('请先创建一个可用的目标批次')
  refineError.value = ''
  refineResult.value = undefined
  refineBox.value = { ids, batch, edge: 2160, steps: Number(S.settings.steps) || 8, denoise: 0.25, mode: 'refine' }
}

const outputPrivate = ref<boolean>()
const policyError = ref('')
let policyRequest = 0
async function readRefinePolicy() {
  const request = ++policyRequest
  const box = refineBox.value
  outputPrivate.value = undefined
  policyError.value = ''
  if (!box || refineResult.value) return
  const { mode, batch, steps } = box
  try {
    const policy = mode === 'regen'
      ? await fetch('/api/gallery/regen-policy', { cache: 'no-store' }).then(async r => {
          if (!r.ok) throw new Error('无法读取同参重绘批次设置')
          return await r.json() as { stripMetadata: boolean; steps?: number }
        })
      : (await api.scope(batch, [])).effective
    if (request !== policyRequest || box !== refineBox.value) return
    if (typeof policy.stripMetadata !== 'boolean') throw new Error('服务端未返回隐私状态')
    outputPrivate.value = policy.stripMetadata
    const n = Number(policy.steps)
    if (steps === box.steps && n > 0 && Number.isFinite(n)) box.steps = Math.min(80, Math.round(n))
  } catch (error) {
    if (request === policyRequest) policyError.value = (error as Error).message
  }
}
watch([() => refineBox.value?.batch, () => refineBox.value?.mode], readRefinePolicy, { flush: 'sync' })

async function doRefine() {
  const box = refineBox.value
  if (!box || refineBusy.value || refineResult.value || outputPrivate.value === undefined) return
  refineBusy.value = true
  refineError.value = ''
  try {
    refineResult.value = await api.refineFavorites(box.ids, box.batch, box.edge, box.steps,
      box.mode === 'regen' ? 1 : box.denoise, box.mode)
    if (box.mode === 'regen' && !S.batches.some(b => b.id === refineResult.value?.batch)) {
      try { S.batches = (await api.boot()).batches } catch { say('批次列表读取失败，可稍后刷新') }
    }
    if (refineResult.value.tasks.length) {
      say(box.mode === 'regen'
        ? `已创建 ${refineResult.value.tasks.length} 个重绘任务，写入「同参重绘」批次`
        : `已创建 ${refineResult.value.tasks.length} 个精修任务`)
    }
  } catch (error) {
    refineError.value = error instanceof ApiError && error.status === 404 && error.message === 'Not Found'
      ? '重启 Studio 加载新版后端后可用' : (error as Error).message
  } finally { refineBusy.value = false }
}

function askRegen() {
  if (!sel.size) return say('先选择作品')
  if (!targetBatch.value) return say('先选定一个批次，再批量再生成')
  regenBox.value = { variants: 3, jitter: false, seedMode: 'new' }
}
async function doRegenBatch() {
  const bx = regenBox.value
  if (!bx || bulkBusy.value) return
  const n = Math.max(1, Math.min(8, Math.round(bx.variants) || 1))
  const ids = [...sel]
  bulkBusy.value = 'regen'
  try {
    const r = await api.regenBatch(ids, targetBatch.value, n, bx.seedMode, bx.jitter)
    regenBox.value = null
    const sk = r.skipped || []
    const tail = sk.length ? `，已跳过 ${sk.length} 张 · #${sk[0]?.id} ${sk[0]?.reason || '无法重放'}` : ''
    sayAction(`已为 ${ids.length - sk.length} 张新建 ${r.count} 个待生成任务（未开始）${tail}`, '去任务中心', () => { S.ws = 'queue' })
  } catch (e: any) {
    say('批量再生成失败：' + e.message)
  } finally { bulkBusy.value = '' }
}

function askSheet() {
  sheetBox.value = { cols: 5 }
}
async function doSheet() {
  const bx = sheetBox.value
  if (!bx || bulkBusy.value) return
  const ids = [...sel]
  if (!ids.length && !targetBatch.value) return say('先选择作品，或选定一个批次')
  bulkBusy.value = 'sheet'
  try {
    const r = await api.sheetGen(ids, targetBatch.value, Math.max(1, Math.min(10, Math.round(bx.cols) || 5)))
    sheetBox.value = null
    window.open('/api/sheet/view?p=' + encodeURIComponent(r.path), '_blank')
    say(`联系表已生成：${r.count} 张`)
  } catch (e: any) {
    say('联系表失败：' + e.message)
  } finally { bulkBusy.value = '' }
}

const delBox = ref<{ ids: number[]; batch: number; mode: 'trash' | 'record' | 'purge' } | null>(null)
function askDelete(ids: number[]) {
  if (!ids.length) return say('先选择作品')
  delBox.value = { ids: [...ids], batch: f.batch, mode: 'trash' }
}
const deleting = ref(false)
async function doDelete() {
  const d = delBox.value
  if (!d || deleting.value) return
  deleting.value = true
  try {
    const r = await api.deleteImages(d.ids, d.mode, d.batch)
    delBox.value = null
    clearSelection()
    if (d.ids.includes(locateId.value)) dismissLocation()
    if (S.detailId && d.ids.includes(S.detailId)) S.detailId = 0
    const label = d.mode === 'trash' ? `已移入回收站 ${r.trashed} 张`
      : d.mode === 'record' ? `已删除记录 ${r.deleted} 张（文件保留）` : `已永久删除 ${r.purged} 张`
    const note = r.failed.length ? `${label}，${r.failed.length} 个失败 · ${r.failed[0]?.error}` : label
    notifyDeleted(note, r.trashIds)
    await load(true, true)
  } catch (e: any) { say('删除失败：' + e.message) }
  finally { deleting.value = false }
}
const restoring = ref(false)
function notifyDeleted(note: string, ids?: number[]) {
  if (ids?.length) sayAction(note, '撤销', () => void restoreLast(ids))
  else say(note)
}
async function restoreLast(ids?: number[]) {
  if (restoring.value) return
  restoring.value = true
  try {
    if (!ids) {
      const latest = (await api.trashList()).items[0]
      if (!latest) return say('回收站为空')
      ids = latest.group_ids?.length ? latest.group_ids : [latest.id]
      const when = new Date(latest.deleted_at * 1000).toLocaleString('zh-CN')
      if (!window.confirm(`恢复全部批次中最近一次移入回收站的 ${ids.length} 张作品？\n${when} · 包含作品 #${latest.image_id}`)) return
    }
    const r = await api.restoreImages(ids)
    let msg = `已恢复 ${r.restored} 张`
    if (r.renamed) msg += ` · ${r.renamed} 张因重名另存`
    if (r.failed.length) {
      const failed = r.failed.map(x => x.trash)
      sayAction(`${msg} · ${failed.length} 张失败，${r.failed[0]?.error}`, '重试', () => void restoreLast(failed))
    } else say(msg)
    if (r.restored && !pageRequest.signal.aborted) await load(true, true)
  } catch (e: any) { say('恢复失败：' + e.message) }
  finally { restoring.value = false }
}

/* ---------------- 详情 / 看图 ---------------- */
function openViewer(im?: ImageRow) {
  const i = im ? geometry.value.index.get(im.id) ?? 0 : focus.value
  viewerIdx.value = Math.max(0, i)
}
function onCardDoubleClick(im: ImageRow, e: MouseEvent) {
  if (samplePick.value) return
  if (!e.shiftKey && !e.ctrlKey && !e.metaKey) openViewer(im)
}
function closeViewer(current?: number) {
  viewerIdx.value = -1
  if (current && geometry.value.index.has(current)) {
    S.detailId = current
    void scrollToWork(current, false)
  }
}
function onViewerDeleted(id: number, trashIds: number[] = []) {
  if (trashIds.length) notifyDeleted(`作品 #${id} 已移入回收站`, trashIds)
  if (pageRows.value.some(image => image.id === id)) {
    pageRows.value = pageRows.value.filter(image => image.id !== id)
    offset = Math.max(0, offset - 1)
    total.value = Math.max(0, total.value - 1)
    if (pendingTotal !== undefined) pendingTotal = Math.max(0, pendingTotal - 1)
  }
  sel.delete(id)
  if (lastPick.value === id) lastPick.value = 0
  if (S.detailId === id) S.detailId = 0
  if (locateId.value === id) dismissLocation()
}
async function loadViewerPage() {
  if (loading.value || loadingMore.value || autoLoading.value) return
  const request = revision
  const loaded = pageRows.value.length
  do {
    await load(false)
    // 新作品可能插到列表前面，越过与已加载部分重叠的分页。
  } while (request === revision && viewerIdx.value >= 0 && hasMore.value
    && !moreError.value && pageRows.value.length === loaded)
}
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
const menuEl = ref<HTMLElement>()
async function openCtx(im: ImageRow, e: MouseEvent) {
  e.preventDefault()
  S.detailId = im.id
  lastPick.value = im.id
  ctx.value = { x: e.clientX, y: e.clientY, im }
  await nextTick()
  if (!ctx.value || !menuEl.value) return
  const rect = menuEl.value.getBoundingClientRect()
  ctx.value.x = Math.max(6, Math.min(e.clientX, window.innerWidth - rect.width - 6))
  ctx.value.y = Math.max(6, Math.min(e.clientY, window.innerHeight - rect.height - 6))
}
function sendRepaint(im: ImageRow) {
  ctx.value = null
  S.repaintTarget = { id: im.id }
  S.ws = 'repaint'
}
/** 右键菜单：点击菜单外任意位置、滚动滚轮或按 Esc 都收起 */
function closeCtxOutside(e: Event) {
  if (!ctx.value) return
  const target = e.target as HTMLElement | null
  if (target && typeof target.closest === 'function' && target.closest('.ctxmenu')) return
  ctx.value = null
}
function closeCtxOnKey(e: KeyboardEvent) {
  if (e.key !== 'Escape' || !ctx.value) return
  e.preventDefault()
  e.stopPropagation()
  ctx.value = null
}
function copyTaskId(im: ImageRow) {
  navigator.clipboard.writeText(String(im.task_id)).then(() => say('已复制任务号 ' + im.task_id)).catch(() => {})
  ctx.value = null
}
const reviewFolder = computed<ReviewFolder | undefined>(() => f.rating || f.minRating ? 'rating' : f.fav ? 'fav' : undefined)
async function openFile(im: ImageRow, original = false) {
  ctx.value = null
  try { await revealWork(im, original ? undefined : reviewFolder.value) }
  catch (e: any) { say('打开失败：' + e.message) }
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
const samplePanel = ref<HTMLElement>()
const reusePanel = ref<HTMLElement>()
const regenPanel = ref<HTMLElement>()
const refinePanel = ref<HTMLElement>()
useDialogFocus(computed(() => !!refineBox.value), refinePanel, () => {
  if (!refineBusy.value) refineBox.value = undefined
})
const sheetPanel = ref<HTMLElement>()
const deletePanel = ref<HTMLElement>()
useDialogFocus(computed(() => !!sample.value), samplePanel, () => { sample.value = null })
useDialogFocus(reuseOpen, reusePanel, () => { reuseOpen.value = false })
useDialogFocus(computed(() => !!regenBox.value), regenPanel, () => {
  if (bulkBusy.value !== 'regen') regenBox.value = null
})
useDialogFocus(computed(() => !!sheetBox.value), sheetPanel, () => {
  if (bulkBusy.value !== 'sheet') sheetBox.value = null
})
useDialogFocus(computed(() => !!delBox.value), deletePanel, () => { delBox.value = null })
const reuseBusy = ref(false)
async function reuse(parts: Part[], seedMode: 'none' | 'same' | 'new' = 'none', viewerId?: number) {
  if (reuseBusy.value) return
  const id = viewerId ?? [...sel][0] ?? rows.value[focus.value]?.id ?? S.detailId
  reuseOpen.value = false
  if (!id) return say('先选择一张作品')
  const batch = S.batch
  if (!batch) return say('请先选择工作台目标批次')
  reuseBusy.value = true
  try {
    if (seedMode !== 'none') {
      const r = await api.regen(id, seedMode, batch)
      say(`已按${seedMode === 'same' ? '原 Seed' : '新 Seed'}创建待生成任务 #${r.task}（未开始）`)
      return
    }
    const wantsPrompt = parts.includes('prompt')
    const config = parts.filter(part => part !== 'prompt')
    const d = wantsPrompt ? await api.imageDetail(id) : null
    if (S.ws !== 'gallery' || S.batch !== batch) return
    const label = parts.map(part => ({ prompt: '提示词', loras: 'LoRA', params: '参数' })[part]).join(' + ')
    const prompt = wantsPrompt ? d?.prompts?.raw || d?.prompts?.final || '' : undefined
    if (wantsPrompt && !prompt?.trim()) return say('这张作品没有可用的提示词')
    S.handoff = {
      source: 'gallery', imageId: id, prompt,
      neg: wantsPrompt ? d?.prompts?.negative || '' : undefined,
      negDisabled: wantsPrompt && d?.disableNeg,
      label: `作品 #${id} · ${label}`,
      batch,
      applyParams: config.length ? async target => {
        const r = await api.reuse(id, 'batch', target, config)
        if (!Object.keys(r.applied || {}).length) throw new Error('该作品没有可复用的参数快照')
      } : undefined,
    }
    S.ws = 'work'
  } catch (e: any) { say('复用失败：' + e.message) }
  finally { reuseBusy.value = false }
}

/* ---------------- 键盘 ---------------- */
function typing(e: KeyboardEvent) {
  const t = e.target as HTMLElement
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(t?.tagName) || t?.isContentEditable
}
function key(e: KeyboardEvent) {
  if (delBox.value || viewerIdx.value >= 0 || e.defaultPrevented || e.isComposing || document.querySelector('[role=dialog], dialog[open]')) return
  if (typing(e) || e.ctrlKey || e.metaKey || e.altKey || ctx.value || samplePick.value) return
  const cur = rows.value[focus.value]
  if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) {
    if (!rows.value.length) return
    e.preventDefault()
    const { lanes, boxes } = geometry.value
    const card = boxes[focus.value]
    const next = card ? moveCard(lanes, card, e.key) : inViewport(lanes, scrollY.value, scrollY.value + stageH.value)[0]?.index
    const image = rows.value[next ?? 0]
    if (image) {
      S.detailId = lastPick.value = image.id
      void scrollToWork(image.id, false)
    }
    return
  }
  if (e.key === ' ') {
    if (!rows.value.length) return
    e.preventDefault()
    viewerIdx.value >= 0 ? closeViewer() : openViewer()
    return
  }
  if (e.key === 'Escape') {
    if (sel.size) e.preventDefault()
    clearSelection()
    return
  }
  if (e.repeat) return
  if (e.key === 'Delete') {
    if (sel.size) { e.preventDefault(); askDelete([...sel]) }
    else if (cur) { e.preventDefault(); askDelete([cur.id]) }
    return
  }
  if (cur && /^[0-5]$/.test(e.key)) { e.preventDefault(); void rate(cur, Number(e.key)) }
  if (cur && e.key.toLowerCase() === 'f') { e.preventDefault(); void fav(cur) }
}
function onKeyDown(e: KeyboardEvent) { key(e) }

async function scrollToWork(id: number, center = true) {
  await nextTick()
  const stage = stageEl.value
  const box = geometry.value.boxes[geometry.value.index.get(id) ?? -1]
  if (!stage || !box || id !== S.detailId) return
  const top = (gridEl.value?.offsetTop || 0) + box.top
  const bottom = top + box.height
  if (center) stage.scrollTop = top + (box.height - stage.clientHeight) / 2
  else if (top < stage.scrollTop || box.height > stage.clientHeight) stage.scrollTop = top
  else if (bottom > stage.scrollTop + stage.clientHeight) stage.scrollTop = bottom - stage.clientHeight
  scrollY.value = stage.scrollTop
}
async function locateWork(id: number) {
  const request = ++locateRevision
  locateId.value = id
  locateLoading.value = true
  locateError.value = ''
  located.value = null
  try {
    const hit = pageRows.value.find(im => im.id === id)
    if (hit) {
      located.value = { ...hit }
    } else {
      const detail = await api.imageDetail(id)
      if (request !== locateRevision) return
      if (detail.image?.id !== id) throw new Error('未返回该作品的信息')
      located.value = {
        ...detail.image, name: detail.task?.name || '', loras: JSON.stringify(detail.loras || []),
        prompt: detail.prompts?.final || '', neg: detail.prompts?.negative || '',
      }
    }
    lastPick.value = id
    showDetail(id, true)
    await scrollToWork(id)
  } catch (e: any) {
    if (request === locateRevision) locateError.value = e.message === '404' ? '作品不存在' : e.message || '未知错误'
  } finally {
    if (request === locateRevision) locateLoading.value = false
  }
}
function dismissLocation() {
  const id = locateId.value
  locateRevision++
  locateId.value = 0
  locateLoading.value = false
  locateError.value = ''
  located.value = null
  if (!pageRows.value.some(im => im.id === id)) {
    sel.delete(id)
    if (lastPick.value === id) lastPick.value = 0
    if (S.detailId === id) {
      S.detailId = 0
      temporaryDetail.value = false
    }
    closeViewer()
  }
}
function toggleDetail() {
  const next = !detailVisible.value
  temporaryDetail.value = false
  detailOpen.value = next
}

onMounted(() => {
  pollTimer = window.setInterval(pollTotal, 8000)
  document.addEventListener('visibilitychange', pollTotal)
  function measureStage() {
    stageW.value = gridEl.value?.clientWidth || 1
    stageH.value = stageEl.value?.clientHeight || 1
  }
  const ro = new ResizeObserver(measureStage)
  if (stageEl.value && gridEl.value) {
    measureStage()
    ro.observe(stageEl.value)
    ro.observe(gridEl.value)
  }
  window.addEventListener('pagehide', rememberPosition)
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('pointerdown', closeCtxOutside, true)
  window.addEventListener('wheel', closeCtxOutside, { capture: true, passive: true })
  window.addEventListener('scroll', closeCtxOutside, true)
  window.addEventListener('keydown', closeCtxOnKey, true)
  const selAll = () => {
    if (viewerIdx.value >= 0 || samplePick.value) return
    clearSelection()
    pageRows.value.forEach(r => sel.add(r.id))
    say(`已选本次加载的 ${pageRows.value.length} 张，筛选共 ${total.value} 张`)
  }
  window.addEventListener('ks:select-all', selAll)
  unsubScroll = () => {
    ro.disconnect()
    clearTimeout(saveScrollTimer)
    window.removeEventListener('pagehide', rememberPosition)
    window.removeEventListener('keydown', onKeyDown)
    window.removeEventListener('pointerdown', closeCtxOutside, true)
    window.removeEventListener('wheel', closeCtxOutside, true)
    window.removeEventListener('scroll', closeCtxOutside, true)
    window.removeEventListener('keydown', closeCtxOnKey, true)
    window.removeEventListener('ks:select-all', selAll)
  }
  const id = S.galleryFocus
  const wantViewer = S.galleryFocusViewer
  if (id) {
    S.galleryFocus = 0
    S.galleryFocusViewer = false
    locateWork(id).then(() => {
      if (wantViewer && S.detailId === id) {
        const at = rows.value.findIndex(im => im.id === id)
        if (at >= 0) viewerIdx.value = at
      }
    })
  }
  load()
  loadFacets()
  void loadLoraPresets()
})
onBeforeUnmount(rememberPosition)
let unsubScroll: (() => void) | null = null
onUnmounted(() => {
  revision++
  facetsRevision++
  locateRevision++
  unsubScroll?.()
  document.removeEventListener('visibilitychange', pollTotal)
  clearTimeout(timer)
})

function clearFilters() {
  Object.assign(f, emptyFilters)
}
function searchAll() {
  Object.assign(f, { ...emptyFilters, q: f.q, batch: 0, project: 0 })
}
const activeFilters = computed(() => advancedCount.value + [f.q, f.unet, f.rating, f.minRating, f.fav, f.ratio, f.days, f.loraGroup].filter(Boolean).length)
const shortName = (v: string) => (v || '').replace(/\.(safetensors|gguf|ckpt)$/i, '')
/** 卡片角标：让精修/重绘出来的作品在网格里能一眼分辨 */
const ORIGIN_LBL: Record<string, string> = { refine: '精修', regen: '重绘', hires: '二采', inpaint: '局部重绘', img2img: '图生图' }
const sourceLabels: Record<string, string> = { ...ORIGIN_LBL, manual: '手动', tags: '标签', ai: 'AI', gallery: '画廊', matrix: '矩阵', library: '作品库' }
const ratioOpts = computed(() => {
  const order = ['3:2', '4:3', '2:3', '3:4', '4:5', '1:1', '16:9', '9:16']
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
    <div v-if="samplePick" class="gpickbar" role="status">
      <Icon n="image" :s="15" />
      <b>为 LoRA 组「{{ samplePick.name }}」选择样图</b>
      <span class="hint">已按本组成员筛选作品；点击任意作品即设为该组样图{{ f.loraGroup ? '' : '（当前显示全部作品）' }}。</span>
      <div class="grow"></div>
      <button class="ghost tiny" :disabled="!!choosingId" @click="cancelSamplePick">取消并返回</button>
    </div>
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
      <button class="ghost" title="扫描全库中的相似作品" @click="findSimilar([])">全库查重</button>
      <button class="ghost" :aria-expanded="layoutOpen" @click="layoutOpen = !layoutOpen"><Icon n="grid" :s="14"/>布局设置</button>
      <div class="grow"></div>
      <button v-if="reviewFolder" :disabled="loading || selectingFavorites || !total"
              title="包括尚未滚动加载的筛选结果，先预览再提交" @click="sendFiltered">放大筛选结果 ({{ total }})</button>
      <span class="mono dim">已加载 {{ pageRows.length }} / {{ total }} 张</span>
      <select v-model="sort" aria-label="排序" class="sorts">
        <option value="">最新优先</option>
        <option value="old">最早优先</option>
        <option value="rating">星级优先</option>
        <option value="fav">收藏优先</option>
      </select>
      <button class="ghost" :disabled="restoring" title="恢复最近一次移入回收站的整组作品" @click="restoreLast()">撤销删除</button>
      <button class="ghost" :class="{ on: detailVisible }" title="详情面板" @click="toggleDetail">
        <Icon n="list" :s="14" /> 详情
      </button>
    </div>
    <div v-show="layoutOpen" class="gbar layout-settings">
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
      <button class="ghost tiny" @click="layoutOpen = false">收起布局设置</button>
    </div>

    <!-- 筛选栏（独立一行，横向滚动，不换行不竖排文字） -->
    <div class="gfilter">
      <input v-model="f.q" type="search" placeholder="作品 # / 文件名 / 任务 / Seed / LoRA / 提示词" aria-label="搜索提示词"
             title="搜文件名、任务名、提示词、LoRA 或预设名。精确查找：#3275、任务8697、Seed:522739987、文件名:樱桃"
             @keydown.enter="!$event.isComposing && load()" />
      <select v-model="f.unet" aria-label="模型" class="w180">
        <option value="">全部模型（{{ facets.models.length }}）</option>
        <option v-if="f.unet && !facets.models.some(m => m.v === f.unet)" :value="f.unet">{{ shortName(f.unet) }}</option>
        <option v-for="m in facets.models" :key="m.v" :value="m.v">{{ shortName(m.v) }} · {{ m.n }}</option>
      </select>
      <select v-model.number="f.loraGroup" aria-label="LoRA 组" class="w180"
              title="按 LoRA 组筛选：作品实际挂载的 LoRA 名称集合与该组成员完全一致">
        <option :value="0">全部 LoRA 组</option>
        <option v-if="f.loraGroup && !S.loraPresets.some(g => g.id === f.loraGroup)" :value="f.loraGroup">
          {{ samplePick?.id === f.loraGroup ? samplePick.name : `LoRA 组 #${f.loraGroup}` }}
        </option>
        <option v-for="g in S.loraPresets" :key="g.id" :value="g.id">{{ g.name }} · {{ g.items.length }} 个</option>
      </select>
      <span class="vf"></span>
      <Seg v-model="reviewFilter" class="review-filter" aria-label="星级与喜欢" :options="reviewFilters" />
      <select v-model="f.ratio" aria-label="比例" class="w100">
        <option value="">全部比例</option>
        <option v-if="f.ratio && !ratioOpts.some(r => r.v === f.ratio)" :value="f.ratio">{{ f.ratio }}</option>
        <option v-for="r in ratioOpts" :key="r.v" :value="r.v">{{ r.v }}<template v-if="r.n"> · {{ r.n }}</template></option>
      </select>
      <select v-model.number="f.days" aria-label="日期" class="w120">
        <option :value="0">全部时间</option>
        <option :value="1">近 24 小时</option>
        <option :value="7">近 7 天</option>
        <option :value="30">近 30 天</option>
        <option :value="365">近一年</option>
      </select>
      <button class="ghost chipbtn" :class="{ on: advancedCount }" :aria-expanded="advancedOpen" @click="advancedOpen = !advancedOpen">高级筛选{{ advancedCount ? ` · ${advancedCount}` : '' }}</button>
      <button class="ghost chipbtn" :disabled="!activeFilters" title="清除全部筛选" @click="clearFilters">
        清除<span v-if="activeFilters" class="mono"> {{ activeFilters }}</span>
      </button>
      <button class="ghost chipbtn" :disabled="reviewOpening" title="同步已有星级和喜欢的原图，再打开分类目录"
              @click="openReviewFolders"><Icon n="folder" :s="14" /> {{ reviewOpening ? '同步中…' : '分类文件夹' }}</button>
      <button v-if="f.fav" class="chipbtn" :disabled="loading || selectingFavorites || !total"
              @click="askRefine(true)">{{ selectingFavorites ? '读取收藏…' : '精修当前筛选的收藏' }}</button>
      <button class="chipbtn" :disabled="loading" @click="load(true, true); loadFacets(); loadLoraPresets()">{{ loading ? '读取中…' : '刷新' }}</button>
    </div>

    <div v-if="advancedOpen" class="gfilter advanced">
      <label>精确尺寸 <input v-model.number="f.width" aria-label="精确宽度" type="number" min="1" step="1" placeholder="不限宽" /> ×
        <input v-model.number="f.height" aria-label="精确高度" type="number" min="1" step="1" placeholder="不限高" /> px</label>
      <select v-model="f.source" aria-label="生成来源" class="w160">
        <option value="">全部来源</option>
        <option v-if="f.source && !facets.sources.some(o => o.v === f.source)" :value="f.source">{{ sourceLabels[f.source] || f.source }}</option>
        <option v-for="o in facets.sources" :key="o.v" :value="o.v">{{ sourceLabels[o.v] || o.v }} · {{ o.n }}</option>
      </select>
      <input v-model="f.tag" type="search" aria-label="来源标签" placeholder="来源标签包含…" list="ks-tag-options" />
      <datalist id="ks-tag-options"><option v-for="t in facets.tags" :key="t.v" :value="t.v">{{ t.n }} 张</option></datalist>
      <button class="ghost chipbtn" :disabled="!advancedCount" @click="Object.assign(f, advancedDefaults)">重置高级条件</button>
      <button class="ghost chipbtn" @click="advancedOpen = false">收起</button>
    </div>

    <div v-if="sel.size" class="gsel">
      <b class="mono" title="Ctrl+A 只选择已加载的筛选结果，不含未加载页">已选 {{ sel.size }} · 已加载 {{ pageRows.length }}/{{ total }}</b>
      <span class="grp mono">评分</span>
      <button v-for="n in 5" :key="n" class="ghost tiny" :class="{ on: stats.rating === n }"
              :title="`批量 ${n} 星`" @click="bulkRate(n)">★{{ n }}</button>
      <button class="ghost tiny" :class="{ on: stats.rating === 0 }" title="清除星级" @click="bulkRate(0)">☆0</button>
      <button class="ghost tiny" :class="{ on: stats.allFavorites }" title="收藏选中" @click="bulkFav">♥</button>
      <span class="sepv"></span>
      <button class="tiny" @click="sendSelected">图片放大</button>
      <button v-if="selectedFavorites.length" class="tiny" @click="askRefine()">精修选中收藏 ({{ selectedFavorites.length }})</button>
      <button class="tiny" @click="shareImages([...sel])">无损分享副本</button>
      <button class="tiny" @click="inspectImages([...sel])">隐私检查</button>
      <button class="tiny" :disabled="sel.size !== 2" title="勾选两张作品后对比" @click="compareImages([...sel])">参数对比</button>
      <button class="tiny" :disabled="sel.size < 2" title="检查已选作品中的相似图" @click="findSimilar([...sel])">选中查重</button>
      <button class="tiny" @click="exportSel">导出原图</button>
      <button class="tiny" title="用选中作品的快照批量新建待生成任务（每张多个变体）" @click="askRegen">批量再生成</button>
      <button class="tiny" title="把选中作品（或整批）拼成一张对照图" @click="askSheet">联系表</button>
      <button class="tiny" :disabled="sel.size !== 1" :title="sel.size !== 1 ? '仅单张可用' : '复用这张作品的配置'"
              @click="reuseOpen = true">复用配置…</button>
      <button class="tiny" title="把选中作品实际挂载的 LoRA 存成一组，下次在挂载管理里一键套用"
              @click="saveSelLoraGroup">LoRA 存为组</button>
      <span class="sepv"></span>
      <button class="tiny danger" title="移入回收站（可恢复）" @click="askDelete([...sel])">移入回收站</button>
      <button class="tiny ghost" @click="clearSelection">取消选择</button>
    </div>

    <div class="gsplit">
      <aside class="gproj">
        <button class="allbtn" :class="{ on: !f.batch && !f.project }" @click="pickBatch(0)">全部批次</button>
        <ProjectPanel mode="filter" :active-id="f.batch" :active-project="f.project" @pick="pickBatch" />
      </aside>
      <div class="gbody">
      <div ref="stageEl" class="gstage scroll" @scroll="onScroll">
        <div v-if="locateLoading || locateError || showLocated" class="locatebar" role="status">
          <span v-if="locateLoading">正在定位作品 #{{ locateId }}…</span>
          <span v-else-if="locateError">无法定位作品 #{{ locateId }}（{{ locateError }}）</span>
          <span v-else>已临时显示作品 #{{ locateId }}，该作品不在当前已加载的结果中</span>
          <button v-if="locateError" class="ghost" @click="locateWork(locateId)">重试定位</button>
          <button class="ghost" @click="dismissLocation">关闭定位</button>
        </div>
        <div ref="gridEl" class="tiles" :class="layout === 'masonry' ? 'mason' : 'grid'" :style="{ height: geometry.height + 'px' }">
          <figure v-for="{ im, style } in cards" :key="im.id" :data-gid="im.id" class="card" :style="style"
                  :class="{ sel: sel.has(im.id), cur: im.id === S.detailId, crop, picking: !!samplePick, pending: choosingId === im.id }"
                  :aria-current="im.id === S.detailId ? 'true' : undefined" @click="onCardClick(im, $event)"
                  @dblclick="onCardDoubleClick(im, $event)" @contextmenu="openCtx(im, $event)">
            <button class="pick" :class="{ on: sel.has(im.id) }" :aria-pressed="sel.has(im.id)"
                    title="选择作品（Shift 选择连续区间）" @click.stop="toggleSel(im, $event)" @dblclick.stop>
              <Icon v-if="sel.has(im.id)" n="check" :s="16" aria-hidden="true" />
            </button>
            <span v-if="im.rating" class="rating-badge mono" role="img" :aria-label="`${im.rating} 星`">
              <Icon n="star" :s="12" aria-hidden="true" />{{ im.rating }}
            </span>
            <span v-if="ORIGIN_LBL[im.origin || '']" class="origin-badge">{{ ORIGIN_LBL[im.origin!] }}</span>
            <span v-if="samplePick" class="picktag">{{ choosingId === im.id ? '正在设为样图…' : '设为样图' }}</span>
            <img :src="`/api/thumb?id=${im.id}`" :width="im.w || undefined" :height="im.h || undefined" loading="lazy" :alt="imageFilename(im.path)" />
            <div class="ov">
              <span>作品 #{{ im.id }}</span><span v-if="im.task_id">任务 #{{ im.task_id }}</span>
              <span class="mono dim">{{ im.w }}×{{ im.h }}</span>
            </div>

            <div class="ratebar" @click.stop @dblclick.stop>
              <button v-for="n in 5" :key="n" class="ghost st" :class="{ on: (im.rating || 0) >= n }"
                      :disabled="updating.has(im.id)" :title="`${n} 星`" :aria-label="`${n} 星`"
                      :aria-pressed="im.rating === n" @click="rate(im, n)"><Icon n="star" :s="13" aria-hidden="true" /></button>
              <button class="ghost st x" :disabled="updating.has(im.id)" title="清除评分"
                      @click="rate(im, 0)"><Icon n="x" :s="12" aria-hidden="true" /></button>
              <button class="ghost st favorite" :class="{ on: im.fav }" :disabled="updating.has(im.id)"
                      :title="im.fav ? '取消收藏' : '收藏'" :aria-pressed="!!im.fav" @click="fav(im)"><Icon n="heart" :s="13" /></button>
            </div>
          </figure>
        </div>


        <div v-if="loading" class="empty" role="status">正在读取作品…</div>
        <div v-else-if="loadError" class="empty" role="alert">
          <b>读取作品失败</b><span>{{ loadError }}</span>
          <button class="ghost" @click="load()">重试</button>
        </div>
        <div v-else-if="!pageRows.length" class="empty" role="status">
          <b>没有匹配的作品</b>
          <span v-if="samplePick">LoRA 组「{{ samplePick.name }}」下没有符合当前筛选的作品；可清除 LoRA 组筛选，从全部作品里选择。</span>
          <span v-else>调整筛选或切换到「全部批次」</span>
          <button v-if="f.q.trim() && (f.batch || f.project || activeFilters > 1)" class="ghost tiny" @click="searchAll">保留关键词，在全部作品中搜索</button>
          <button v-if="f.loraGroup" class="ghost tiny" @click="f.loraGroup = 0">清除 LoRA 组筛选</button>
        </div>
        <div v-if="hasMore" ref="moreEl" class="morebar">
          <template v-if="moreError">
            <span role="alert">加载更多失败（{{ moreError }}）</span>
            <button class="ghost" @click="load(false)">重试加载更多</button>
          </template>
          <span v-else-if="loadingMore" role="status">正在加载更多…</span>
        </div>
      </div>

      <aside v-if="detailVisible && S.detailId" class="gdetail" :style="{ width: detailW + 'px' }" @pointerdown.self>
        <div class="dresizer" title="拖动调整详情宽度" @pointerdown="addDetailWidth"></div>
        <InspectorDetail :key="`${S.detailId}:${detailVersion}`" embedded :review-folder="reviewFolder" :preset-filter="f.loraGroup"
                         @review="applyReview" @locate="locateWork" @renamed="applyRename" />
      </aside>
      </div>
    </div>

    <div v-if="ctx" ref="menuEl" class="ctxmenu" :style="{ left: ctx.x + 'px', top: ctx.y + 'px' }" @click.stop>
      <button @click="copyOriginal(ctx.im.id); ctx = null">复制原图</button>
      <button @click="samePrompt(ctx.im.id); ctx = null">同提示词对照</button>
      <button @click="copyPrivate(ctx.im.id); ctx = null">复制无参数图片</button>
      <button @click="shareImages([ctx.im.id]); ctx = null">导出无损分享副本</button>
      <button @click="inspectImages([ctx.im.id]); ctx = null">隐私检查</button>
      <button @click="copyTaskId(ctx.im)">复制任务号</button>
      <button @click="openFile(ctx.im)">打开文件位置</button>
      <button v-if="reviewFolder" @click="openFile(ctx.im, true)">打开原图位置</button>
      <button @click="openImg2Img(ctx.im.id); ctx = null">送去图生图</button>
      <button @click="openHires([ctx.im.id]); ctx = null">图片放大</button>
      <button @click="sendRepaint(ctx.im)">送去图片重绘</button>
      <button @click="chooseSample(ctx.im)">设为 LoRA 样图…</button>
      <button @click="clearSelection(); sel.add(ctx.im.id); reuseOpen = true; ctx = null">复用配置…</button>
      <button :disabled="!S.batch" @click="S.matrixSource = { batch: S.batch, imageId: ctx.im.id }; S.ws = 'matrix'; ctx = null">用作矩阵基础</button>
      <button @click="askDelete([ctx.im.id]); ctx = null">移到回收站</button>
      <button class="danger" @click="askDelete([ctx.im.id]); if (delBox) delBox.mode = 'purge'; ctx = null">永久删除</button>
    </div>

    <div v-if="sample" class="mask" @click.self="sample = null">
      <div ref="samplePanel" class="dlg" role="dialog" aria-modal="true" aria-label="设为 LoRA 样图" tabindex="-1">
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
      <div ref="reusePanel" class="dlg" role="dialog" aria-modal="true" aria-label="复用这张作品的配置" tabindex="-1">
        <h4>复用这张作品的配置</h4>
        <p class="dim">复用到「{{ S.batches.find(b => b.id === S.batch)?.name || '当前批次' }}」。选中的配置会直接生效，提示词替换后可撤销。不会自动开始生成。</p>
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

    <div v-if="refineBox" class="mask" @click.self="!refineBusy && (refineBox = undefined)">
      <div ref="refinePanel" class="dlg" role="dialog" aria-modal="true" aria-labelledby="refine-title" tabindex="-1">
        <h4 id="refine-title">{{ refineBox.mode === 'regen' ? '按原参数重绘' : '批量精修' }} {{ refineBox.ids.length }} 张收藏</h4>
        <p v-if="refineBox.mode === 'regen'">沿用原作品的 seed、LoRA、CFG、提示词与模型，只把画幅换成目标尺寸，从满噪声重新出图。结果是一张新作品，不是原图的放大版。</p>
        <p v-else>以原图为起点做低强度重绘，保留构图、五官与画幅，只在放大产生的模糊处补细节。种子、提示词、模型和 LoRA 同样沿用原作品。</p>
        <div class="modes" role="radiogroup" aria-label="精修方式">
          <label :class="{ on: refineBox.mode === 'refine' }">
            <input v-model="refineBox.mode" type="radio" value="refine" :disabled="refineBusy || !!refineResult" />
            <b>放大重绘</b>
            <small>以原图为起点，保留构图与五官，只补放大后的细节</small>
          </label>
          <label :class="{ on: refineBox.mode === 'regen' }">
            <input v-model="refineBox.mode" type="radio" value="regen" :disabled="refineBusy || !!refineResult" />
            <b>同参重绘</b>
            <small>不读原图，用同一 seed / LoRA / CFG / 提示词在该尺寸从零出图</small>
          </label>
        </div>
        <label class="opt refine-field"><span>目标批次</span>
          <select v-model.number="refineBox.batch" :disabled="refineBusy || !!refineResult || refineBox.mode === 'regen'">
            <option v-if="refineBox.mode === 'regen'" :value="refineBox.batch">同参重绘</option>
            <template v-else>
              <option v-for="batch in refineBatches" :key="batch.id" :value="batch.id">{{ batch.name }}</option>
            </template>
          </select>
        </label>
        <p v-if="refineBox.mode === 'regen'" class="mono dim refine-note">
          重绘固定写入「同参重绘」批次（不存在时自动创建），成品另存一份到「作品分类/同参重绘」。
        </p>
        <label class="opt refine-field"><span>步数</span>
          <input v-model.number="refineBox.steps" class="mono" type="number" min="1" max="80" step="1"
                 :disabled="refineBusy || !!refineResult" aria-label="精修步数" />
        </label>
        <label class="opt refine-field"><span>重绘强度</span>
          <input v-model.number="refineBox.denoise" class="mono" type="number" min="0.05" max="1" step="0.05"
                 :disabled="refineBusy || !!refineResult || refineBox.mode === 'regen'" aria-label="精修重绘强度" />
        </label>
        <p class="mono dim refine-note">
          单次直出 {{ refineBox.edge }} px，无二次采样；实际采样 ≈
          {{ refineBox.mode === 'regen'
            ? refineBox.steps
            : Math.max(1, Math.round(refineBox.steps * refineBox.denoise)) }} 步
          <template v-if="refineBox.mode === 'regen'">（从满噪声跑满 {{ refineBox.steps }} 步，同等尺寸下约为放大重绘的数倍耗时）</template>
          <template v-else>（步数 × 强度；强度越低越贴近原图）</template>
        </p>
        <label class="opt refine-field"><span>精修长边</span>
          <select v-model.number="refineBox.edge" :disabled="refineBusy || !!refineResult">
            <option :value="1920">1920 px</option>
            <option :value="2160">2160 px（默认）</option>
            <option :value="2560">2560 px</option>
            <option :value="3840">4K · 长边 3840 px</option>
          </select>
        </label>
        <p class="mono">尺寸按原图画幅等比放大，已超过档位的作品按原尺寸精修。</p>
        <p v-if="policyError" role="alert" class="warn">{{ policyError }} <button @click="readRefinePolicy">重试</button></p>
        <p v-else-if="outputPrivate === undefined" role="status">正在核对目标批次的隐私设置…</p>
        <p v-else :class="{ warn: !(refineResult?.stripMetadata ?? outputPrivate) }" role="status">
          新图使用目标批次的隐私设置，不继承原图：{{ (refineResult?.stripMetadata ?? outputPrivate) ? '移除 PNG 生成参数' : 'PNG 将保留提示词与生成参数' }}。
          <strong v-if="refineResult && refineResult.stripMetadata !== outputPrivate">设置在提交期间发生了变化。</strong>
        </p>
        <p v-if="refineError" role="alert" class="warn">{{ refineError }}</p>
        <template v-if="refineResult">
          <p role="status">已创建 {{ refineResult.tasks.length }} 个 · 已存在 {{ refineResult.existing.length }} 个 · 跳过 {{ refineResult.skipped.length }} 张</p>
          <ul v-if="refineResult.skipped.length" class="refine-skipped scroll">
            <li v-for="item in refineResult.skipped" :key="item.id">作品 #{{ item.id }} · {{ item.reason }}</li>
          </ul>
        </template>
        <div class="acts">
          <button class="ghost" :disabled="refineBusy" @click="refineBox = undefined">{{ refineResult ? '关闭' : '取消' }}</button>
          <button v-if="!refineResult" class="primary" :disabled="refineBusy || outputPrivate === undefined" @click="doRefine">{{ refineBusy ? '创建中…' : (refineBox.mode === 'regen' ? '创建重绘任务' : '创建精修任务') }}</button>
          <button v-else-if="refineResult.tasks.length || refineResult.existing.length" class="primary"
                  @click="openBatchTasks(refineResult.batch, refineResult.existing.length ? 'all' : 'pending'); refineBox = undefined">去任务中心</button>
        </div>
      </div>
    </div>

    <!-- 批量再生成 -->
    <div v-if="regenBox" class="mask" @click.self="regenBox = null">
      <div ref="regenPanel" class="dlg" role="dialog" aria-modal="true" aria-label="批量再生成" tabindex="-1">
        <h4>批量再生成 {{ sel.size }} 张</h4>
        <p class="mono dim">按每张作品自己的提示词 / LoRA / 参数快照新建任务；新任务属于待生成，不会自动开跑。</p>
        <div class="regenform">
          <label class="opt">每张变体数
            <input v-model.number="regenBox.variants" type="number" min="1" max="8" class="mono" style="width:64px" />
          </label>
          <label class="opt"><input v-model="regenBox.seedMode" type="radio" value="new" /> 全部新 Seed</label>
          <label class="opt"><input v-model="regenBox.seedMode" type="radio" value="same" /> 首张沿用原 Seed</label>
          <label class="opt"><input v-model="regenBox.jitter" type="checkbox" /> 轻微扰动 LoRA 权重（±0.1 阶梯）</label>
        </div>
        <p class="warn">将新建 {{ Math.max(1, Math.min(8, Math.round(regenBox.variants) || 1)) * sel.size }} 个任务。</p>
        <div class="acts">
          <button class="ghost" @click="regenBox = null">取消</button>
          <button class="primary" :disabled="bulkBusy === 'regen'" @click="doRegenBatch">
            {{ bulkBusy === 'regen' ? '创建中…' : '创建任务' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 联系表 -->
    <div v-if="sheetBox" class="mask" @click.self="sheetBox = null">
      <div ref="sheetPanel" class="dlg" role="dialog" aria-modal="true" aria-label="生成联系表" tabindex="-1">
        <h4>生成联系表</h4>
        <p class="mono dim">{{ sel.size ? `用选中的 ${sel.size} 张拼图` : '未选作品，将使用当前批次的全部作品' }}；原始作品不会被修改。</p>
        <label class="opt">每行张数
          <input v-model.number="sheetBox.cols" type="number" min="1" max="10" class="mono" style="width:64px" />
        </label>
        <div class="acts">
          <button class="ghost" @click="sheetBox = null">取消</button>
          <button class="primary" :disabled="bulkBusy === 'sheet'" @click="doSheet">
            {{ bulkBusy === 'sheet' ? '生成中…' : '生成并打开' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="delBox" class="mask" @click.self="delBox = null">
      <div ref="deletePanel" class="dlg" role="dialog" aria-modal="true" aria-label="删除作品" tabindex="-1">
        <h4>{{ delBox.mode === 'purge' ? '永久删除作品 · 无法撤销' : '删除作品' }}</h4>
        <div class="delete-previews">
          <span v-for="id in delBox.ids.slice(0, 4)" :key="id"><img :src="'/api/thumb?id=' + id" alt="" />作品 #{{ id }}</span>
          <b v-if="delBox.ids.length > 4">另 {{ delBox.ids.length - 4 }} 张</b>
        </div>
        <p class="mono">{{ delBox.batch ? `批次 #${delBox.batch}` : '全部批次视图' }} · 仅处理选中的 {{ delBox.ids.length }} 张作品</p>
        <label class="opt"><input v-model="delBox.mode" type="radio" value="trash" /> 移入回收站（可恢复，默认）</label>
        <label class="opt"><input v-model="delBox.mode" type="radio" value="record" /> 仅删除记录，保留本地文件</label>
        <label class="opt"><input v-model="delBox.mode" type="radio" value="purge" /> 永久删除记录与文件</label>
        <p class="warn">关联锐化副本一并处理（仅删记录除外）。不删除生成任务与执行记录；文件被其他作品引用时不会误删。</p>
        <div class="acts">
          <button class="ghost" @click="delBox = null">取消</button>
          <button class="primary" @click="doDelete" :disabled="deleting">确认删除</button>
        </div>
      </div>
    </div>

    <Viewer v-if="viewerIdx >= 0 && rows.length" :images="rows" :start="viewerIdx"
            :total="total" :has-more="hasMore" :loading-more="loadingMore || autoLoading"
            :more-error="moreError" :load-next-page="loadViewerPage" @close="closeViewer" @deleted="onViewerDeleted"
            :review-rating="rate" :review-favorite="fav">
      <template #review="{ image, mark }">
        <button class="ghost" @click="openImg2Img(image.id)">送去图生图</button>
        <button class="ghost" @click="openHires([image.id])">图片放大</button>
        <button class="ghost reuse-current" :disabled="reuseBusy || !S.batch" :title="`将作品 #${image.id} 的提示词和参数应用到当前生成批次`" @click="reuse(['prompt','loras','params'], 'none', image.id)">复用此图</button>
        <div class="viewer-review" role="group" aria-label="收藏与评分">
          <button type="button" class="ghost" :class="{ marked: image.fav }" :disabled="updating.has(image.id)"
                  :aria-pressed="!!image.fav" :aria-label="image.fav ? '取消收藏' : '收藏'"
                  :title="image.fav ? '取消收藏' : '收藏'" @click="mark()">
            <Icon n="heart" :s="16" />
          </button>
          <div class="viewer-stars" role="group" :aria-label="image.rating ? `当前评分 ${image.rating} 星` : '当前未评分'">
            <button v-for="n in 5" :key="n" type="button" class="ghost" :class="{ marked: n <= (image.rating || 0) }"
                    :disabled="updating.has(image.id)" :aria-pressed="image.rating === n"
                    :aria-label="image.rating === n ? `清除 ${n} 星评分` : `评为 ${n} 星`"
                    :title="image.rating === n ? '再次点击清除评分' : `${n} 星`"
                    @click="mark(image.rating === n ? 0 : n)">
              <Icon n="star" :s="15" />
            </button>
          </div>
        </div>
      </template>
    </Viewer>
  </main>
</template>

<style scoped>
.viewer-review,.viewer-stars{display:flex;align-items:center;gap:2px}
.viewer-review{padding-right:8px;border-right:1px solid var(--border-subtle)}
.viewer-review button{display:grid;place-items:center;width:28px;height:30px;padding:0;color:var(--text-secondary)}
.viewer-review button:hover,.viewer-review button:focus-visible,.viewer-review button.marked{color:var(--text-primary)}
.viewer-review button.marked :deep(svg){fill:currentColor}
.gal{grid-row:2;display:flex;flex-direction:column;min-width:0;min-height:0;background:var(--bg-canvas)}
.grow{flex:1}

/* 视图条 */
.gbar{display:flex;align-items:center;gap:10px;padding:6px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle);flex:0 0 auto;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.gbar > *{flex-shrink:0}
.ttl{font-size:var(--fs-page);font-weight:600;letter-spacing:-.015em;color:var(--text-primary)}
.segv{display:flex;gap:2px;background:var(--bg-input);padding:2px;border-radius:var(--r-sm);
  border:1px solid var(--border-default)}
.segv button{border:0;background:transparent;padding:3px 8px;box-shadow:none;color:var(--text-group);font-size:var(--fs-11-5)}
.segv button.on{background:var(--bg-selected);color:var(--text-primary)}
.rng{display:flex;align-items:center;gap:5px;font-size:var(--fs-11);color:var(--text-group)}
.rng input{width:84px}
.rng .mono{width:30px;text-align:right;font-size:var(--fs-10)}
.sorts{width:104px;font-size:var(--fs-11)}
.gbar button{font-size:var(--fs-11-5);padding:3px 8px}
.gbar button.on{color:var(--accent)}

/* 筛选栏：横向滚动，任何宽度都不换行 */
.gfilter{display:flex;align-items:center;gap:6px;padding:6px 12px;background:var(--bg-canvas);
  border-bottom:1px solid var(--border-subtle);flex:0 0 auto;flex-wrap:nowrap;white-space:nowrap;
  overflow-x:auto;font-size:var(--fs-11-5)}
.gfilter > *{flex:0 0 auto}
.gfilter input,.gfilter select{height:26px;font-size:var(--fs-11-5);min-width:0}
.w180{width:180px}.w160{width:160px}.w120{width:120px}.w100{width:100px}.wcols{width:96px}
.review-filter{flex:none}
.gal .review-filter :deep(button){flex:0 0 auto;white-space:nowrap;height:24px;padding-inline:7px}
.vf{width:1px;height:14px;background:var(--border-default);flex:0 0 auto}
.chipbtn{padding:2px 8px;height:26px;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-sm);color:var(--text-secondary);font-size:var(--fs-11-5)}
.chipbtn.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.chipbtn:disabled{opacity:.45}

/* 从 LoRA 组进入画廊选样 */
.gpickbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 14px;background:var(--bg-elevated);
  border-bottom:1px solid var(--border-subtle);font-size:var(--fs-card);flex:0 0 auto}
.gpickbar b{font-weight:600;color:var(--text-primary)}
.gpickbar .hint{color:var(--text-group);font-size:var(--fs-hint)}
.gpickbar .grow{flex:1}
.gpickbar button{font-size:var(--fs-11-5);padding:3px 8px;white-space:nowrap}
.card.picking{cursor:pointer}
.picktag{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);z-index:3;display:inline-flex;align-items:center;
  padding:4px 10px;border:1px solid var(--border-selected);border-radius:var(--r-sm);background:#0b0c0ee6;
  color:var(--text-primary);font-size:var(--fs-card);white-space:nowrap;pointer-events:none;
  opacity:0;transition:opacity var(--dur) var(--ease)}
.card.picking:hover .picktag,.card.picking.pending .picktag,.card.picking:focus-within .picktag{opacity:1}

/* 多选条 */
.gsel{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;margin:8px 12px 0;
  background:var(--bg-surface);border:1px solid var(--border-default);border-radius:6px;
  box-shadow:0 10px 28px #00000088;font-size:var(--fs-11-5);flex:0 0 auto;align-self:flex-start;
  width:fit-content;max-width:calc(100% - 24px);flex-wrap:nowrap;overflow-x:auto;white-space:nowrap}
.gsel > *{flex-shrink:0}
.gsel b{color:var(--accent);font-weight:600}
.gsel .grp{color:var(--text-group);font-size:var(--fs-10-5)}
.gsel button{font-size:var(--fs-11-5);padding:2px 8px;white-space:nowrap}
.gsel .on{color:var(--accent);border-color:rgba(210,245,120,.45)}
.gsel .danger{color:var(--danger);border-color:rgba(215,124,124,.45)}
.sepv{width:1px;height:14px;background:var(--border-default);flex:0 0 auto}

.gsplit{flex:1;display:flex;min-height:0;min-width:0}
.gproj{flex:0 0 clamp(212px,15vw,252px);display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--border-subtle);
  background:var(--bg-surface)}
.gproj .allbtn{flex:none;margin:8px 8px 4px;padding:4px 8px;font-size:var(--fs-11-5);background:transparent;
  border:1px solid var(--border-default);box-shadow:none;color:var(--text-secondary)}
.gproj .allbtn.on{background:var(--bg-selected);color:var(--text-primary)}
.gproj :deep(.proj){border-right:0;flex:1;min-height:0}
.gbody{flex:1;display:flex;min-height:0;min-width:0;background:var(--bg-canvas)}
.gstage{position:relative;flex:1;min-width:0;padding:14px 16px 28px;overflow-anchor:none;scrollbar-gutter:stable}
.tiles{position:relative;min-width:0}
.delete-previews{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.delete-previews span{display:grid;gap:4px;text-align:center;font:var(--fs-11) var(--mono)}
.delete-previews img{width:86px;height:82px;object-fit:contain;background:var(--bg-canvas)}
.delete-previews span:only-child img{width:190px;height:140px}
.gfilter.advanced label input{width:95px;flex:none}
.card{margin:0;position:absolute;isolation:isolate;cursor:zoom-in;background:var(--bg-surface);
  --photo-chip:#1a1a1d;--photo-text:#f6f4f0;--photo-border:#ffffff3d;--photo-star:#efd19a}
.card img{width:100%;height:100%;object-fit:contain;display:block}
.card.crop img{aspect-ratio:3/4;object-fit:cover}
.card::after{content:'';position:absolute;inset:0;z-index:1;pointer-events:none;
  box-shadow:inset 0 0 0 1px #ffffff1a;transition:box-shadow var(--dur) var(--ease)}
.card:hover::after{box-shadow:inset 0 0 0 1px #ffffff80}
.card.cur::after{box-shadow:inset 0 0 0 1px #202124,inset 0 0 0 2px #f6f4f0}
.card.sel::after{box-shadow:inset 0 0 0 1px #202124,inset 0 0 0 4px #f6f4f0,inset 0 0 0 5px #202124}
.card .pick,.rating-badge{position:absolute;top:7px;z-index:2;display:inline-flex;align-items:center;justify-content:center;
  min-height:22px;color:var(--photo-text);background:var(--photo-chip);border:1px solid var(--photo-border);
  border-radius:4px;box-shadow:0 1px 3px #0005}
.card .pick{left:7px;width:22px;padding:0;opacity:0;transition:opacity var(--dur) var(--ease)}
.card:hover .pick,.card .pick.on,.card .pick:focus-visible{opacity:1}
.card .pick:hover{border-color:var(--photo-text)}
.card .pick.on{background:var(--photo-text);color:var(--photo-chip);border-color:var(--photo-chip)}
.card .pick.on :deep(svg){stroke-width:2.5}
.rating-badge{right:7px;gap:4px;padding:0 6px;font-size:var(--fs-11);font-weight:600;line-height:1;pointer-events:none}
.origin-badge{position:absolute;left:50%;top:7px;transform:translateX(-50%);z-index:2;
  padding:1px 7px;border-radius:999px;font-size:var(--fs-hint);font-weight:600;line-height:1.5;
  color:var(--text-primary);background:color-mix(in srgb, var(--bg-canvas) 78%, transparent);
  border:1px solid color-mix(in srgb, var(--text-primary) 22%, transparent);pointer-events:none;
  backdrop-filter:blur(2px)}
.rating-badge :deep(svg){color:var(--photo-star);fill:currentColor}
.card .ov{position:absolute;inset:0 0 auto;display:flex;align-items:center;flex-wrap:wrap;gap:2px 7px;padding:9px 35px 12px;
  font-size:var(--fs-10);color:var(--photo-text);background:linear-gradient(#000b,transparent);opacity:0;
  overflow:hidden;white-space:nowrap;pointer-events:none;transition:opacity var(--dur) var(--ease)}
.card:hover .ov,.card:focus-within .ov{opacity:1}
.card:hover .origin-badge,.card:focus-within .origin-badge{opacity:0}
.card .ov .dim{color:#ddd}
.ratebar{position:absolute;left:50%;bottom:6px;z-index:2;display:flex;align-items:center;gap:1px;
  width:max-content;max-width:calc(100% - 12px);padding:2px;border:1px solid var(--photo-border);border-radius:5px;
  background:var(--photo-chip);box-shadow:0 1px 3px #0005;transform:translateX(-50%);opacity:0;pointer-events:none;
  transition:opacity var(--dur) var(--ease)}
.card:hover .ratebar,.ratebar:focus-within{opacity:1;pointer-events:auto}
.ratebar .st{display:grid;place-items:center;width:22px;height:20px;min-width:0;padding:0;flex:0 1 22px;
  color:var(--photo-text);background:transparent;border:0;box-shadow:none;border-radius:3px}
.ratebar .st:hover,.ratebar .st:focus-visible{background:#ffffff24}
.ratebar .st.on{color:var(--photo-star)}
.ratebar .st.on :deep(svg){fill:currentColor}
.morebar,.locatebar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;color:var(--text-secondary);font-size:var(--fs-12)}
.morebar{justify-content:center;padding:14px}
.locatebar{margin-bottom:10px}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:60px 0;color:var(--text-group);font-size:var(--fs-12)}

/* 详情面板 */
.gdetail{position:relative;border-left:1px solid var(--border-subtle);background:var(--bg-surface);
  display:flex;flex-direction:column;min-width:0;flex:0 0 auto}
.dresizer{position:absolute;left:-3px;top:0;bottom:0;width:6px;cursor:col-resize;z-index:3}
.dresizer:hover{background:rgba(210,245,120,.16)}

.ctxmenu{position:fixed;max-height:calc(100vh - 12px);overflow-y:auto;z-index:95;background:var(--bg-elevated);border:1px solid var(--border-default);
  border-radius:var(--r-md);padding:4px;min-width:170px;box-shadow:0 16px 40px #000b}
.ctxmenu button{display:block;width:100%;text-align:left;padding:5px 9px;font-size:var(--fs-12);background:transparent;
  border:0;box-shadow:none;border-radius:3px}
.ctxmenu button:hover{background:var(--bg-selected)}
.ctxmenu .danger{color:var(--danger)}
.mask{position:fixed;inset:0;background:rgba(6,6,7,.6);z-index:92;display:flex;align-items:center;justify-content:center}
.dlg{width:min(520px,92vw);background:var(--bg-surface);border:1px solid var(--border-default);
  border-radius:var(--r-lg);padding:14px;display:flex;flex-direction:column;gap:8px}
.dlg h4{margin:0;font-size:var(--fs-13)}
.dlg p{margin:0;font-size:var(--fs-11-5);color:var(--text-secondary)}
.refine-field{display:grid;grid-template-columns:5em minmax(0,1fr)}
.refine-field span{white-space:nowrap}
.refine-field select{width:100%;min-width:0}
.refine-field input{width:100%;min-width:0}
.refine-note{margin:2px 0 0;font-size:var(--fs-11);color:var(--text-group)}
.modes{display:grid;gap:6px;margin:8px 0}
.modes label{display:grid;grid-template-columns:auto 1fr;gap:2px 8px;align-items:center;padding:7px 9px;
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);cursor:pointer;background:var(--bg-input)}
.modes label.on{border-color:var(--border-selected);background:var(--bg-selected)}
.modes b{font-size:var(--fs-12);font-weight:600;color:var(--text-primary)}
.modes small{grid-column:2;color:var(--text-group);font-size:var(--fs-11)}
.refine-skipped{max-height:120px;overflow:auto;margin:0;padding-left:20px;color:var(--text-secondary);font-size:var(--fs-12)}
.reuse{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.reuse button{font-size:var(--fs-11-5);padding:4px 9px}
.regenform{display:flex;flex-direction:column;gap:7px;margin:2px 0}
.opt{display:flex;gap:8px;align-items:center;font-size:var(--fs-12)}
.opt input{width:auto}
.acts{display:flex;justify-content:flex-end;gap:8px}
.warn{color:var(--warning)}
.dim{color:var(--text-group)}
.mono{font-family:var(--mono)}
.gal .gbar{min-height:var(--page-bar);padding:0 var(--sp4);gap:var(--sp2)}
.gal .gbar .segv{background:none;border:0;padding:0}
.gal .gbar .segv button{height:var(--page-bar);border-radius:0;font-size:var(--fs-btn);padding-inline:var(--sp3)}
.gal .gbar .segv button.on{background:none;box-shadow:inset 0 -2px var(--text-primary);color:var(--text-primary);font-weight:600}
.gal .gbar.layout-settings{min-height:var(--studio-toolbar);background:var(--bg-app)}
.gal .gfilter{flex-wrap:wrap;overflow:visible;background:var(--bg-app);gap:var(--sp2);padding:var(--sp2) var(--sp4)}
.gal .gfilter input{flex:1 1 260px;max-width:340px}
.gal .gsel{margin:0;border:0;border-radius:0;border-bottom:1px solid var(--border-subtle);background:var(--bg-elevated);max-width:100%;align-self:stretch;overflow-x:auto}
.gal .gsel .grp{padding:0;border:0}
.gal .gsel button.on{background:var(--bg-selected);color:var(--text-primary);border-color:var(--border-selected)}
.gal .gdetail{max-width:38vw}
@media(max-width:1450px){.gal .gbar{gap:5px;padding-inline:10px}.gal .gbar .segv button{padding-inline:7px}.gal .gfilter{gap:4px;padding-inline:10px}.gal .gfilter .w180{width:150px}}
</style>
