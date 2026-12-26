<script setup lang="ts">
// 模型资源中心：在线探索 / 本地资产 / 下载管理 / 模型收藏（同一个一级页面）
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import LoraGroupManager from '../components/LoraGroupManager.vue'
import RecipeStats from '../components/RecipeStats.vue'
import { S, say, loadScope, mountLoras } from '../stores/useApp'
import { api } from '../api'
import { useDialogFocus } from '../stores/useDialog'

type Tab = 'online' | 'local' | 'downloads' | 'fav' | 'groups' | 'stats'
const savedTab = localStorage.getItem('ks_mc_tab')
const tab = ref<Tab>(savedTab === 'online' || savedTab === 'groups' || savedTab === 'stats' ? savedTab : 'local')
const refineOnline = ref(false)
let onlineStarted = false
watch(tab, value => {
  if (value === 'local' || value === 'online' || value === 'groups' || value === 'stats') localStorage.setItem('ks_mc_tab', value)
  if (value === 'online' && !onlineStarted) void search()
})
/* 切页记住在线列表的滚动位置：来回切不会把人甩回顶部 */
const onlineList = ref<HTMLElement>()
let onlineScroll = 0
function switchTab(next: Tab) {
  if (tab.value === 'online' && onlineList.value) onlineScroll = onlineList.value.scrollTop
  tab.value = next
  if (next === 'downloads') loadDls()
  if (next === 'local') loadAssets()
  if (next === 'fav') void hydrateFavorites()
  if (next === 'online') nextTick(() => { if (onlineList.value) onlineList.value.scrollTop = onlineScroll })
}

/* 查看方式：网格 / 列表；网格密度可调（个人习惯持久化） */
type ViewMode = 'grid' | 'list'
const viewMode = ref<ViewMode>((localStorage.getItem('ks_mc_view') as ViewMode) || 'grid')
const cardW = ref(Math.min(340, Math.max(150, Number(localStorage.getItem('ks_mc_cardW') || 200))))
const gridStyle = computed(() => viewMode.value === 'list' ? {} :
  { gridTemplateColumns: `repeat(auto-fill, minmax(${cardW.value}px, 1fr))` })
watch([viewMode, cardW], () => {
  localStorage.setItem('ks_mc_view', viewMode.value)
  localStorage.setItem('ks_mc_cardW', String(cardW.value))
})

/* ---------------- 在线探索 ---------------- */
const q = ref('')
const tagQ = ref('')
const userQ = ref('')
const sort = ref('Most Downloaded')
const period = ref('')
const baseModel = ref('Krea 2')
const types = ref('LORA')
const nsfw = ref('')
const online = ref<any[]>([])
const cursor = ref('')
const loading = ref(true)
const loadingMore = ref(false)
const searchError = ref('')
const moreError = ref('')
const stale = ref(false)
let onlineRequest = 0
let searchTimer: number | undefined
const baseModels = ref<string[]>([])
const onlyInstalled = ref(false)
const onlyFavOnline = ref(false)
const favOnline = ref<Set<number>>(new Set(JSON.parse(localStorage.getItem('ks_civFav') || '[]')))
/** 收藏不能只存 id：刷新后 online 为空，收藏页会整页消失；同时缓存模型快照 */
const favData = ref<Record<number, any>>(JSON.parse(localStorage.getItem('ks_civFavData') || '{}'))
const favLoading = ref(false)
const favorites = computed(() => {
  const out: any[] = []
  for (const id of favOnline.value) {
    const model = favData.value[id] || online.value.find(m => m.id === id)
    if (model) out.push(model)
  }
  return out
})
function saveFav() {
  localStorage.setItem('ks_civFav', JSON.stringify([...favOnline.value]))
  localStorage.setItem('ks_civFavData', JSON.stringify(favData.value))
}
async function hydrateFavorites() {
  const missing = [...favOnline.value].filter(id => !favData.value[id]).slice(0, 20)
  if (!missing.length) return
  favLoading.value = true
  for (const id of missing) {
    try {
      const d = await api.civModel(id)
      if (d.model) favData.value[id] = d.model
    } catch { /* 单个收藏失效不影响其它 */ }
  }
  favLoading.value = false
  saveFav()
}

const sel = ref<any>(null)
const selVer = ref(0)
const detailLoading = ref(false)
const detailError = ref('')
let detailRequest = 0

const openUrl = (u: string) => { if (u) window.open(u, '_blank') }
const broken = reactive(new Set<string>())
const img = (u: string, w = 512) => (u ? `/api/civitai/img?w=${w}&u=${encodeURIComponent(u)}` : '')
const assetImg = (path: string) => `/api/asset/image?path=${encodeURIComponent(path)}`
const isVideo = (im: any) => im.type === 'video' || /\.(mp4|webm|mov)(?:[?#]|$)/i.test(im.url || '')

function coverPreview(urls: string[]) {
  const src = urls.find(u => !broken.has(u)) || ''
  return { src, message: urls.length ? '封面加载失败' : '暂无图片封面' }
}
function recordImageError(event: Event) {
  const src = (event.currentTarget as HTMLImageElement).getAttribute('src')
  if (src) broken.add(src)
}
const onlinePreviews = computed(() => new Map(online.value.map(m => {
  const media = (m.versions || []).flatMap((v: any) => v.images || [])
  const urls = [m.cover, ...media.map((im: any) => im.url)].filter(u =>
    u && !isVideo({ url: u }) && !media.some((im: any) => im.url === u && isVideo(im)))
  return [m.id, coverPreview([...new Set<string>(urls)].map(url => img(url, 320)))]
})))

/** 搜索结果的版本可能没图，但模型详情里有；只对缺封面的卡片补一次详情。 */
const hydrating = new Set<number>()
async function hydrateCovers() {
  const missing = online.value.filter(m => !onlinePreviews.value.get(m.id)?.src).slice(0, 12)
  for (const m of missing) {
    if (hydrating.has(m.id)) continue
    hydrating.add(m.id)
    try {
      const d = await api.civModel(m.id)
      const model = d.model
      const at = online.value.findIndex(x => x.id === m.id)
      if (at >= 0 && model) {
        online.value[at] = {
          ...online.value[at],
          cover: model.cover || online.value[at].cover,
          versions: model.versions?.length ? model.versions : online.value[at].versions,
        }
      }
    } catch { /* 单张封面失败不影响列表 */ } finally {
      hydrating.delete(m.id)
    }
  }
}
const num = (n: number) => (n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n || 0))
const mb = (kb: number) => (kb ? (kb / 1024).toFixed(0) + ' MB' : '—')

function prepareSearch() {
  onlineRequest++
  online.value = []
  cursor.value = ''
  page.value = 1
  loading.value = true
  loadingMore.value = false
  searchError.value = ''
  moreError.value = ''
  stale.value = false
}

async function search(reset = true) {
  onlineStarted = true
  if (reset) {
    clearTimeout(searchTimer)
    prepareSearch()
  } else {
    if (!cursor.value || loading.value || loadingMore.value) return
    loadingMore.value = true
    moreError.value = ''
  }
  const request = onlineRequest
  try {
    const r = await api.civSearch({
      query: q.value.trim(), tag: tagQ.value.trim(), username: userQ.value.trim(), types: types.value,
      sort: sort.value, period: period.value, baseModels: baseModel.value, nsfw: nsfw.value,
      limit: 24, cursor: cursor.value,
    })
    if (request !== onlineRequest) return
    if (reset) {
      for (const src of broken) if (src.startsWith('/api/civitai/img?')) broken.delete(src)
    }
    const seen = new Set(online.value.map(m => m.id))
    online.value = online.value.concat(r.items.filter(m => !seen.has(m.id)))
    cursor.value = r.nextCursor || ''
    stale.value = stale.value || r.stale
    for (const m of r.items) if (favOnline.value.has(m.id)) favData.value[m.id] = m
    if (r.items.length) saveFav()
    void hydrateCovers()
  } catch (e: any) {
    if (request !== onlineRequest) return
    if (reset) searchError.value = e.message || '未知错误'
    else moreError.value = e.message || '未知错误'
  } finally {
    if (request === onlineRequest) {
      loading.value = false
      loadingMore.value = false
    }
  }
}
watch([q, tagQ, userQ, types, sort, period, baseModel, nsfw], () => {
  clearTimeout(searchTimer)
  prepareSearch()
  searchTimer = window.setTimeout(() => search(), 260)
}, { flush: 'sync' })

const shownOnline = computed(() => online.value.filter(m => {
  if (onlyInstalled.value && !m.installed) return false
  if (onlyFavOnline.value && !favOnline.value.has(m.id)) return false
  return true
}))

/* ---------------- 手动分页 ---------------- */
const PAGE = 24
const page = ref(1)
const jumpTo = ref<number | string>('')
const pageCount = computed(() => Math.max(1, Math.ceil(shownOnline.value.length / PAGE)))
const pagedOnline = computed(() => shownOnline.value.slice((page.value - 1) * PAGE, page.value * PAGE))
const pageList = computed(() => {
  const last = pageCount.value, cur = page.value
  const set = new Set<number>([1, last])
  for (let i = Math.max(1, cur - 2); i <= Math.min(last, cur + 2); i++) set.add(i)
  return [...set].sort((a, b) => a - b)
})
watch([onlyInstalled, onlyFavOnline], () => { page.value = 1 })
async function goPage(n: number) {
  const target = Math.max(1, Math.floor(Number(n) || 1))
  if (target === page.value || loading.value || loadingMore.value) return
  const request = onlineRequest
  const installed = onlyInstalled.value, favorite = onlyFavOnline.value
  // 目标页尚未加载时，按游标顺次补拉；重新点击「下一页」可重试失败的请求。
  for (let i = 0; i < 5 && pageCount.value < target && cursor.value; i++) {
    await search(false)
    if (request !== onlineRequest || tab.value !== 'online'
        || installed !== onlyInstalled.value || favorite !== onlyFavOnline.value || moreError.value) return
  }
  const next = Math.min(target, pageCount.value)
  if (next === page.value) return
  page.value = next
  await nextTick()
  if (onlineList.value) onlineList.value.scrollTop = 0
}

function toggleFavOnline(id: number, model?: any) {
  if (favOnline.value.has(id)) {
    favOnline.value.delete(id)
    delete favData.value[id]
  } else {
    favOnline.value.add(id)
    if (model) favData.value[id] = model
    else void hydrateFavorites()
  }
  saveFav()
}

const detailCache = new Map<number, any>()
const detailInflight = new Map<number, Promise<any>>()
/** 样图放大预览：只点开时才取大图，平时列表用小图，避免切换时同时解码多张大图 */
const imagePreview = ref<{ src: string; label: string } | null>(null)
function openImage(url: string, label = '') {
  if (!url) return
  imagePreview.value = { src: img(url, 1400), label }
}
function openAssetImage(path: string, label = '') {
  if (!path) return
  imagePreview.value = { src: assetImg(path), label }
}
function closeImage() { imagePreview.value = null }
function onPreviewKey(e: KeyboardEvent) {
  if (e.key === 'Escape' && imagePreview.value) { e.stopPropagation(); closeImage() }
}
function rememberDetail(id: number, model: any) {
  detailCache.set(id, model)
  if (detailCache.size > 60) detailCache.delete(detailCache.keys().next().value as number)
  if (favOnline.value.has(id)) { favData.value[id] = model; saveFav() }
}
let prefetchTimer: number | undefined
/** 悬停预热详情：点开时直接有数据，不用再等一次网络 */
function prefetchModel(m: any) {
  clearTimeout(prefetchTimer)
  if (!m?.id || detailCache.has(m.id)) return
  prefetchTimer = window.setTimeout(() => {
    api.civModel(m.id).then(r => rememberDetail(m.id, r.model)).catch(() => {})
  }, 200)
}
function cancelPrefetch() { clearTimeout(prefetchTimer) }

async function openModel(m: any) {
  const request = ++detailRequest
  cancelPrefetch()
  const cached = detailCache.get(m.id)
  sel.value = cached || m
  selVer.value = 0
  detailError.value = ''
  if (cached) { detailLoading.value = false; return }
  detailLoading.value = true
  try {
    let pending = detailInflight.get(m.id)
    if (!pending) {
      pending = api.civModel(m.id)
      detailInflight.set(m.id, pending)
    }
    const r = await pending
    if (request === detailRequest) { sel.value = r.model; rememberDetail(m.id, r.model) }
  } catch (e: any) {
    if (request === detailRequest) detailError.value = e.message || '未知错误'
  } finally {
    detailInflight.delete(m.id)
    if (request === detailRequest) detailLoading.value = false
  }
}
function closeModel() {
  detailRequest++
  sel.value = null
}

const cv = computed(() => sel.value?.versions?.[selVer.value] || null)
const selInstalledId = computed(() => {
  const v = cv.value
  if (!v) return 0
  const hit = (sel.value?.versions || []).find((x: any) =>
    (S.assets || []).some((a: any) => Number(a.version_id) === Number(x.id)))
  return hit ? Number(hit.id) : 0
})

async function download(v: any) {
  if (!v?.id) return
  try {
    const r = await api.downloadAdd(v.id, '')
    say(r.existing ? '该版本已在下载队列中' : `已开始后台下载：${v.filename || v.name}`)
    // 不切页：留在当前位置继续浏览，下载进度看右上角「下载管理」的计数
    await loadDls()
  } catch (e: any) { say('下载失败：' + e.message) }
}

/* ---------------- 下载管理 ---------------- */
const dls = ref<any[]>([])
const downloadsLoading = ref(true)
const downloadsLoaded = ref(false)
const downloadsError = ref('')
let downloadsRequest = 0
let timer: number | undefined

async function loadDls() {
  const request = ++downloadsRequest
  downloadsLoading.value = true
  try {
    const { items } = await api.downloads()
    if (request !== downloadsRequest) return
    dls.value = items
    downloadsLoaded.value = true
    downloadsError.value = ''
  } catch (e: any) {
    if (request === downloadsRequest) downloadsError.value = e.message || '未知错误'
  } finally {
    if (request === downloadsRequest) downloadsLoading.value = false
  }
}
function pct(d: any) { return d.size ? Math.min(100, Math.round((d.downloaded / d.size) * 100)) : 0 }
/** 进行中的下载数：徽标与后台轮询都用它 */
const activeDls = computed(() => dls.value.filter(d => ['downloading', 'queued', 'pending'].includes(String(d.status))).length)
function eta(d: any) {
  if (!d.speed || !d.size || d.status !== 'downloading') return ''
  const left = (d.size - d.downloaded) / (d.speed * 1024)
  if (left <= 0) return ''
  return left > 60 ? `${Math.round(left / 60)} 分` : `${Math.round(left)} 秒`
}
async function act(d: any, a: 'pause' | 'resume' | 'cancel' | 'retry') {
  try { await api.downloadAct(d.id, a); await loadDls() } catch (e: any) { say('操作失败：' + e.message) }
}

/* ---------------- 本地资产 ---------------- */
const assets = ref<any[]>([])
const assetsLoading = ref(true)
const assetsError = ref('')
let assetsRequest = 0
const aKw = ref('')
const aCompat = ref('all')
const aType = ref('')
const aBase = ref('')
const aTag = ref('')
const aSamples = ref('')
const aSel = ref<any>(null)
const edit = ref<any>({})
const scanning = ref(false)
const orgOpen = ref(false)
const orgBusy = ref(false)
const orgPreview = ref<any>(null)
async function openOrganize() {
  orgOpen.value = true
  orgPreview.value = null
  try { orgPreview.value = await api.loraOrganizePreview() } catch (e: any) { say('读取失败：' + e.message) }
}
async function applyOrganize() {
  orgBusy.value = true
  try {
    const r = await api.loraOrganizeApply()
    say(`已整理 ${r.moved} 个模型${r.skipped ? `，跳过 ${r.skipped}` : ''}`)
    orgOpen.value = false
    await scan()
  } catch (e: any) { say('整理失败：' + e.message) } finally { orgBusy.value = false }
}
async function undoOrganize() {
  orgBusy.value = true
  try {
    const r = await api.loraOrganizeUndo()
    say(`已还原 ${r.restored} 个模型${r.failed ? `，失败 ${r.failed}` : ''}`)
    orgOpen.value = false
    await scan()
  } catch (e: any) { say(e.message) } finally { orgBusy.value = false }
}
/* 多选：勾选框精确选，Shift+点击选区间；批量动作只作用于选中的资产 */
const picked = reactive<Set<number>>(new Set())
const lastPickId = ref(0)
const bulkBusy = ref(false)

function togglePick(a: any, ev: Event) {
  ev.stopPropagation()
  if (picked.has(a.id)) picked.delete(a.id)
  else picked.add(a.id)
  lastPickId.value = a.id
}
function onAssetClick(a: any, ev: MouseEvent) {
  if (ev.shiftKey && lastPickId.value) {
    const list = shownAssets.value
    const i0 = list.findIndex(x => x.id === lastPickId.value)
    const i1 = list.findIndex(x => x.id === a.id)
    if (i0 >= 0 && i1 >= 0) {
      const [lo, hi] = i0 < i1 ? [i0, i1] : [i1, i0]
      for (let i = lo; i <= hi; i++) picked.add(list[i].id)
      lastPickId.value = a.id
      return
    }
  }
  pickAsset(a)
  lastPickId.value = a.id
}
function pickAllShown() {
  for (const a of shownAssets.value) picked.add(a.id)
}
async function useAuthorCovers() {
  const ids = [...picked]
  if (!ids.length || bulkBusy.value) return
  if (!confirm(`对选中的 ${ids.length} 个资产使用作者样图并设为封面？\n（没有作者样图的会先向 Civitai 拉取）`)) return
  bulkBusy.value = true
  try {
    const r = await api.bulkAuthorCover(ids)
    await loadAssets()
    const fail = (r.items || []).filter((x: any) => !x.ok)
    const ok = r.updated || 0
    say(`已处理 ${ok}/${ids.length}：${fail.length ? '失败 ' + fail.length + '（' + fail.slice(0, 2).map((f: any) => f.reason).join('；') + '）' : '全部成功'}`)
    if (!fail.length) picked.clear()
  } catch (e: any) { say('批量失败：' + e.message) } finally { bulkBusy.value = false }
}

const ASSET_LBL: Record<string, string> = {
  verified: '已验证', preliminary: '初步匹配', partial: '部分匹配',
  incompatible: '不兼容', unverified: '未验证', compatible: '初步匹配',
}
const KIND_LBL: Record<string, string> = { author: '作者', user: '我的', combo: '组合', test: '实验' }
const DL_LBL: Record<string, string> = {
  queued: '等待中', downloading: '下载中', paused: '已暂停', installing: '安装中',
  done: '已安装', failed: '失败', cancelled: '已取消',
}
const assetStatus = (a: any) => a?.compat?.status || 'unverified'
const assetLabel = (a: any) => ASSET_LBL[assetStatus(a)] || '未验证'

const LORA_TYPES = [
  { id: 'style', label: '画风', tags: ['style', 'styles', 'style lora', '画风', '风格'] },
  { id: 'character', label: '角色', tags: ['character', 'characters', '角色'] },
  { id: 'concept', label: '概念', tags: ['concept', 'concepts', '概念'] },
  { id: 'clothing', label: '服装', tags: ['clothing', 'outfit', 'costume', '服装'] },
  { id: 'pose', label: '姿势', tags: ['pose', 'poses', '姿势'] },
  { id: 'object', label: '物件', tags: ['object', 'objects', '物件'] },
  { id: 'scene', label: '场景', tags: ['scene', 'background', 'environment', '场景'] },
  { id: 'lighting', label: '光影', tags: ['light', 'lighting', '光影'] },
  { id: 'detail', label: '细节与画质', tags: ['detail', 'detailer', 'quality', '细节', '画质'] },
]
function parseAssetTags(raw: unknown): string[] {
  let tags = raw
  if (typeof raw === 'string') {
    try { tags = JSON.parse(raw) } catch { tags = raw }
  }
  const values = Array.isArray(tags) ? tags : typeof tags === 'string' ? tags.split(/[,，;；\n]/) : []
  return [...new Set(values.filter((tag): tag is string => typeof tag === 'string')
    .map(tag => tag.trim().toLowerCase()).filter(Boolean))]
}
const assetFilters = computed(() => assets.value.map(a => {
  const tags = parseAssetTags(a.tags)
  const types = LORA_TYPES.filter(type => type.tags.some(tag => tags.includes(tag))).map(type => type.id)
  return { asset: a, tags, types, base: String(a.base_model || '').trim() }
}))
const assetTypes = computed(() => LORA_TYPES.filter(type => assetFilters.value.some(a => a.types.includes(type.id))))
const assetOptions = computed(() => {
  const sorted = (values: string[]) => [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'))
  return { bases: sorted(assetFilters.value.map(a => a.base)), tags: sorted(assetFilters.value.flatMap(a => a.tags)) }
})
const shownAssets = computed(() => assetFilters.value.filter(({ asset: a, tags, types, base }) => {
  const hay = [a.file, a.name, a.zh, a.author, a.effect, a.trigger, ...tags].filter(Boolean).join(' ').toLowerCase()
  if (!hay.includes(aKw.value.trim().toLowerCase())) return false
  const status = assetStatus(a) === 'compatible' ? 'preliminary' : assetStatus(a)
  if (aCompat.value === 'usable' && !['verified', 'preliminary'].includes(status)) return false
  if (aCompat.value !== 'all' && aCompat.value !== 'usable' && aCompat.value !== status) return false
  if (aType.value && (aType.value === 'unclassified' ? types.length > 0 : !types.includes(aType.value))) return false
  if (aBase.value && (aBase.value === 'unknown' ? !!base : base !== aBase.value)) return false
  if (aTag.value && !tags.includes(aTag.value)) return false
  if (aSamples.value === 'author' && !a.images?.some((im: any) => im.kind === 'author')) return false
  if (aSamples.value === 'none' && (a.cover || a.images?.length)) return false
  return true
}).map(({ asset }) => asset))
const localPreviews = computed(() => new Map(assets.value.map(a => {
  const paths = [a.cover, ...(a.images || []).map((im: any) => im.path)].filter(Boolean)
  const preview = coverPreview([...new Set<string>(paths)].map(assetImg))
  return [a.id, { ...preview, message: paths.length ? preview.message : '无样图' }]
})))

async function loadAssets() {
  const request = ++assetsRequest
  assetsLoading.value = true
  assetsError.value = ''
  try {
    const r = await api.assets()
    if (request !== assetsRequest) return
    for (const src of broken) if (src.startsWith('/api/asset/image?')) broken.delete(src)
    assets.value = r.items
    S.assets = r.items
    if (aSel.value) {
      const again = r.items.find((x: any) => x.id === aSel.value.id)
      if (again) { aSel.value = again; syncEdit(again) }
    }
  } catch (e: any) {
    if (request === assetsRequest) assetsError.value = e.message || '未知错误'
  } finally {
    if (request === assetsRequest) assetsLoading.value = false
  }
}

function syncEdit(a: any) {
  edit.value = {
    zh: a.zh || '', name: a.name || '', effect: a.effect || '', trigger: a.trigger || '',
    weight: a.weight ?? '', clip_weight: a.clip_weight ?? '',
    weight_min: a.weight_min ?? '', weight_max: a.weight_max ?? '',
    tags: a.tags || '', source_url: a.source_url || '',
  }
}
function pickAsset(a: any) { aSel.value = a; syncEdit(a); tab.value = 'local' }

const busyAsset = ref(0)          // 正在处理的资产 id：按钮禁用，避免连点
async function saveAsset() {
  const a = aSel.value
  if (!a || busyAsset.value) return
  busyAsset.value = a.id
  try {
    const r = await api.assetSave(a.id, edit.value)
    if (aSel.value?.id === a.id) aSel.value = r.asset
    await loadAssets()
    say('资料已保存')
  } catch (e: any) { say('保存失败：' + e.message) } finally { busyAsset.value = 0 }
}

async function scan() {
  scanning.value = true
  say('正在扫描本地 LoRA 并反查 Civitai…')
  try {
    const r = await api.assetsScan(true, true)
    await loadAssets()
    say(`扫描完成：${r.files} 个文件，哈希 ${r.hashed}，反查命中 ${r.matched}，资料迁移 ${r.notes_migrated}`)
  } catch (e: any) { say('扫描失败：' + e.message) } finally { scanning.value = false }
}

async function setCover(imgId: number) {
  const a = aSel.value
  if (!a || busyAsset.value) return
  busyAsset.value = a.id
  try {
    const r = await api.assetCover(a.id, imgId)
    // 期间用户可能切到别的资产：只更新对应的那一个，不能把面板拉回去
    if (aSel.value?.id === a.id) aSel.value = r.asset
    await loadAssets()
    say('已设为封面')
  } catch (e: any) { say('设封面失败：' + e.message) } finally { busyAsset.value = 0 }
}
/* ---------------- 删除本地模型 ---------------- */
const delAsk = ref<{ items: any[] } | null>(null)
const delBusy = ref(false)
const delPanel = ref<HTMLElement>()
useDialogFocus(computed(() => !!delAsk.value), delPanel, () => { if (!delBusy.value) delAsk.value = null })
const orgPanel = ref<HTMLElement>()
useDialogFocus(orgOpen, orgPanel, () => { if (!orgBusy.value) orgOpen.value = false })
function askDelete(items: any[]) {
  const list = (items || []).filter(Boolean)
  if (list.length) delAsk.value = { items: list }
}
async function doDelete(hard: boolean) {
  const ask = delAsk.value
  if (!ask || delBusy.value) return
  delBusy.value = true
  let ok = 0
  const failed: string[] = []
  for (const a of ask.items) {
    try {
      await api.assetDelete(a.id, !hard)
      ok++
    } catch (e: any) {
      failed.push(`${a.file}：${e.message}`)
    }
  }
  delBusy.value = false
  delAsk.value = null
  if (aSel.value && ask.items.some(a => a.id === aSel.value!.id)) aSel.value = null
  picked.clear()
  await loadAssets()
  await loadScope().catch(() => {})
  if (failed.length) say(`删除 ${ok} 个，${failed.length} 个失败：${failed[0]}`)
  else say(hard ? `已删除 ${ok} 个模型文件` : `已从库中移除 ${ok} 个模型（文件保留）`)
}

async function delSample(imgId: number) {
  const a = aSel.value
  if (!a || busyAsset.value) return
  busyAsset.value = a.id
  try {
    const r = await api.assetDelImage(a.id, imgId)
    if (aSel.value?.id === a.id) aSel.value = r.asset
    await loadAssets()
  } catch (e: any) { say('删除失败：' + e.message) } finally { busyAsset.value = 0 }
}
async function pullSamples() {
  const a = aSel.value
  if (!a || busyAsset.value) return
  busyAsset.value = a.id
  try {
    const r = await api.assetPull(a.id)
    if (aSel.value?.id === a.id) aSel.value = r.asset
    await loadAssets()
    if (tab.value === 'local' && a.id !== aSel.value?.id) return   // 已切走：不打扰当前面板
    say(`已拉取 ${r.added} 张作者样图`)
  } catch (e: any) { say('拉取失败：' + e.message) } finally { busyAsset.value = 0 }
}
async function uploadSample(ev: Event) {
  const f = (ev.target as HTMLInputElement).files?.[0]
  const a = aSel.value
  if (!f || !a) return
  const fd = new FormData()
  fd.append('file', f)
  busyAsset.value = a.id
  try {
    const up = await fetch('/api/upload/sample', { method: 'POST', body: fd }).then(r => r.json())
    await api.assetAddImage(a.id, { path: up.path, kind: 'user' })
    await loadAssets()
    if (aSel.value?.id === a.id) aSel.value = (await api.assetGet(a.id)).asset
    say('已加入样图')
  } catch (e: any) { say('上传失败：' + e.message) } finally { busyAsset.value = 0 }
}

const mounting = ref(false)
async function mountToWork(a: any, useAuthorWeight = false) {
  if (mounting.value) return
  const batch = S.batch
  const weight = useAuthorWeight && a.weight != null && a.weight !== '' ? Number(a.weight) : 0.6
  const clipWeight = useAuthorWeight ? Number(a.clip_weight || 0) : 0
  mounting.value = true
  try {
    const count = await mountLoras(batch, [], [{ name: a.file, weight, clipWeight }])
    if (S.batch === batch && S.ws === 'lora') {
      const hadTaskSelection = S.selTasks.size > 0
      S.selTasks.clear()
      S.scope = 'batch'
      S.inspMode = 'config'
      S.loraOpen = true
      S.ws = 'work'
      if (hadTaskSelection) await loadScope()
    }
    say(count ? `已挂载 ${a.zh || a.file}` : `当前批次已使用 ${a.zh || a.file} 的固定配置`)
  } catch (e: any) { say('挂载失败：' + e.message) }
  finally { mounting.value = false }
}

/* ---------------- 生命周期 ---------------- */
onMounted(() => {
  window.addEventListener('keydown', onPreviewKey)
  if (tab.value === 'online') void search()
  loadAssets()
  loadDls()
  api.civBaseModels().then(({ items }) => { baseModels.value = items }).catch(() => {})
  timer = window.setInterval(() => {
    if (downloadsLoading.value || downloadsError.value) return
    // 停在别的页时只为了刷新徽标：没有进行中的任务就不打扰后端
    if (tab.value === 'downloads' || activeDls.value) loadDls()
  }, 1200)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onPreviewKey)
  onlineRequest++
  detailRequest++
  assetsRequest++
  downloadsRequest++
  clearTimeout(searchTimer)
  clearInterval(timer)
})
</script>

<template>
  <main class="mc">
    <div class="tabs">
      <b class="page-name">模型资源中心</b>
      <button :class="{ on: tab === 'local' }" @click="switchTab('local')">本地资产</button>
      <button :class="{ on: tab === 'online' }" @click="switchTab('online')">在线探索</button>
      <button :class="{ on: tab === 'groups' }" title="查看并修改保存的 LoRA 组预设" @click="switchTab('groups')">LoRA 组</button>
      <button :class="{ on: tab === 'stats' }" @click="switchTab('stats')">配方分析</button>
      <button :class="{ on: tab === 'downloads' }" title="后台下载进度" @click="switchTab('downloads')">
        下载管理 <b v-if="activeDls">{{ activeDls }}</b>
      </button>
      <button :class="{ on: tab === 'fav' }" @click="switchTab('fav')">模型收藏</button>
      <div class="grow"></div>
      <template v-if="['online', 'local', 'fav'].includes(tab)">
        <div class="viewseg">
          <button :class="{ on: viewMode === 'grid' }" title="网格视图" @click="viewMode = 'grid'">▦ 网格</button>
          <button :class="{ on: viewMode === 'list' }" title="列表视图（信息更密）" @click="viewMode = 'list'">☰ 列表</button>
        </div>
        <label v-if="viewMode === 'grid'" class="denbox" :title="`卡片目标宽度 ${cardW}px`">
          <input v-model.number="cardW" type="range" min="150" max="340" />
          <span class="mono">{{ cardW }}px</span>
        </label>
      </template>
      <span v-if="tab === 'online' && stale" class="badge warn" title="网络请求失败，显示的是本地缓存">离线缓存</span>
    </div>

    <!-- ================= 在线探索 ================= -->
    <div v-if="tab === 'online'" class="body online-body" :class="{ 'has-detail': !!sel }">
      <div class="explore">
        <div class="filters online-filters">
          <input v-model="q" type="search" aria-label="搜索在线模型" placeholder="模型名称或描述" @keyup.enter="search(true)" />
          <button class="ghost" :aria-expanded="refineOnline" @click="refineOnline = !refineOnline"><Icon n="filter" :s="14"/>标签与作者{{ tagQ || userQ ? ' · 已筛选' : '' }}</button>
          <input v-show="refineOnline" v-model="tagQ" placeholder="标签" style="width:110px" @keyup.enter="search(true)" />
          <input v-show="refineOnline" v-model="userQ" placeholder="作者" style="width:110px" @keyup.enter="search(true)" />
          <select v-model="types">
            <option value="LORA">LoRA</option>
            <option value="">全部类型</option>
            <option value="Checkpoint">Checkpoint</option>
            <option value="TextualInversion">Embedding</option>
          </select>
          <select v-model="baseModel">
            <option value="">全部底模</option>
            <option v-for="b in baseModels" :key="b" :value="b">{{ b }}</option>
            <option v-if="!baseModels.includes('Krea 2')" value="Krea 2">Krea 2</option>
          </select>
          <select v-model="sort">
            <option>Most Downloaded</option>
            <option>Newest</option>
            <option>Highest Rated</option>
          </select>
          <select v-model="period">
            <option value="">全部时间</option>
            <option value="Day">近 24 小时</option>
            <option value="Week">近一周</option>
            <option value="Month">近一月</option>
            <option value="Year">近一年</option>
          </select>
          <select v-model="nsfw">
            <option value="">默认分级</option>
            <option value="None">仅安全</option>
            <option value="Soft">含轻度</option>
            <option value="Mature">含成人</option>
          </select>
          <button class="primary" @click="search()">搜索</button>
          <button class="ghost" :class="{ on: onlyInstalled }" @click="onlyInstalled = !onlyInstalled">已安装</button>
          <button class="ghost" :class="{ on: onlyFavOnline }" @click="onlyFavOnline = !onlyFavOnline">收藏</button>
        </div>

        <div ref="onlineList" class="grid scroll" :class="viewMode" :style="gridStyle">
          <figure v-for="m in pagedOnline" :key="m.id" class="civcard" @click="openModel(m)"
                  @mouseenter="prefetchModel(m)" @mouseleave="cancelPrefetch">
            <div class="cover">
              <img v-if="onlinePreviews.get(m.id)?.src" :src="onlinePreviews.get(m.id)?.src" loading="lazy" alt="" @error="recordImageError" />
              <div v-else class="noimg" :title="onlinePreviews.get(m.id)?.message">{{ onlinePreviews.get(m.id)?.message }}</div>
              <span v-if="m.installed" class="tag ok">已安装</span>
              <button class="favstar" :class="{ on: favOnline.has(m.id) }" @click.stop="toggleFavOnline(m.id, m)">
                <Icon n="star" :s="13" />
              </button>
            </div>
            <figcaption>
              <b>{{ m.name }}</b>
              <i class="mono">{{ m.creator || '未提供' }} · {{ m.versions[0]?.baseModel || '—' }}</i>
              <i class="mono dim">↓{{ num(m.stats?.downloadCount) }} · ♥{{ num(m.stats?.thumbsUpCount) }} · {{ mb(m.versions[0]?.sizeKB) }}</i>
            </figcaption>
          </figure>
          <div v-if="loading" class="empty" role="status">正在搜索模型…</div>
          <div v-else-if="searchError" class="empty" role="alert">
            <b>暂时无法读取在线模型</b>
            <span class="hint">{{ searchError }}</span>
            <div class="row"><button @click="search()">重新搜索</button><button class="ghost" @click="switchTab('local')">查看本地资产</button></div>
          </div>
          <div v-else-if="!shownOnline.length" class="empty" role="status">
            {{ online.length ? '当前已加载的模型中没有符合条件的结果' : '没有匹配的模型（试试切换底模或清空关键词）' }}
          </div>
        </div>

        <div v-if="shownOnline.length || cursor" class="pager" role="group" aria-label="翻页">
          <span class="mono dim">{{ shownOnline.length }} 个 · 第 {{ page }}/{{ pageCount }} 页</span>
          <button class="ghost tiny" :disabled="loading || loadingMore || page <= 1" @click="goPage(page - 1)">上一页</button>
          <template v-for="(p, i) in pageList" :key="p">
            <span v-if="i && p - pageList[i - 1] > 1" class="mono dim">…</span>
            <button class="ghost tiny" :class="{ on: p === page }" :aria-current="p === page ? 'page' : undefined"
                    :disabled="loading || loadingMore" @click="goPage(p)">{{ p }}</button>
          </template>
          <button class="ghost tiny" :disabled="loading || loadingMore || (page >= pageCount && !cursor)"
                  @click="goPage(page + 1)">下一页</button>
          <span class="grow"></span>
          <span v-if="loadingMore" class="mono dim">正在加载更多…</span>
          <span v-else-if="moreError" role="alert" class="mono" style="color:var(--warning)">
            加载失败（{{ moreError }}）
          </span>
          <label class="mono dim">跳到
            <input v-model="jumpTo" type="number" min="1" class="jumpin" :disabled="loading || loadingMore"
                   @keydown.enter="goPage(Number(jumpTo)); jumpTo = ''" />
            页
            <button class="ghost tiny" :disabled="loading || loadingMore" @click="goPage(Number(jumpTo)); jumpTo = ''">前往</button>
          </label>
        </div>
      </div>

      <!-- 详情检查器 -->
      <aside v-if="sel" class="detail scroll">
        <header>
          <b>{{ sel.name }}</b>
          <button class="ghost tiny" @click="closeModel">关闭</button>
        </header>
        <div v-if="detailLoading" class="hint" role="status">正在读取详情…</div>
        <div v-else-if="detailError" class="hint" role="alert">
          读取详情失败（{{ detailError }}） <button class="ghost tiny" @click="openModel(sel)">重试</button>
        </div>
        <template v-if="!detailLoading && !detailError">
        <div class="chips">
          <span class="chip">{{ sel.type }}</span>
          <span class="chip" :class="{ bad: sel.nsfw }">{{ sel.nsfw ? '含成人内容' : '安全' }}</span>
          <span class="chip">作者 {{ sel.creator || '未提供' }}</span>
        </div>
        <div class="ver">
          <select v-model.number="selVer">
            <option v-for="(v, i) in sel.versions" :key="v.id" :value="i">
              {{ v.name }} · {{ v.baseModel }} · {{ mb(v.sizeKB) }}
            </option>
          </select>
          <span v-if="selInstalledId === cv?.id" class="badge ok">已安装</span>
        </div>
        <div v-if="cv" class="kv">
          <div><span>文件</span><b class="mono">{{ cv.filename || '未提供' }}</b></div>
          <div><span>格式</span><b>{{ cv.format || '未提供' }}{{ cv.precision ? ' · ' + cv.precision : '' }}</b></div>
          <div><span>SHA256</span><b class="mono small">{{ cv.sha256 ? cv.sha256.slice(0, 16) + '…' : '未提供' }}</b></div>
          <div><span>触发词</span><b>{{ cv.trainedWords?.length ? cv.trainedWords.join(', ') : '作者未标注' }}</b></div>
          <div><span>发布</span><b>{{ (cv.publishedAt || '').slice(0, 10) || '未提供' }}</b></div>
          <div><span>许可</span><b>{{ sel.license?.length ? sel.license.join('；') : '未提供' }}</b></div>
          <div><span>样图</span><b>{{ cv.images?.length || 0 }} 张（作者发布）</b></div>
        </div>
        <div class="acts">
          <button class="primary" :disabled="!cv || selInstalledId === cv.id" @click="download(cv)">
            {{ selInstalledId === cv?.id ? '已安装' : '下载并安装' }}
          </button>
          <button class="ghost" @click="openUrl(sel.url)">在浏览器打开</button>
        </div>
        <div class="samples">
          <figure v-for="(im, i) in (cv?.images || [])" :key="i"
                  :class="{ zoomable: im.url && !isVideo(im) }" :title="im.url && !isVideo(im) ? '点击放大样图' : ''"
                  @click="im.url && !isVideo(im) && openImage(im.url, sel.name)">
            <img v-if="im.url && !isVideo(im) && !broken.has(img(im.url, 320))" :src="img(im.url, 320)"
                 loading="lazy" decoding="async" alt="" @error="recordImageError" />
            <div v-else class="noimg small">{{ isVideo(im) ? '视频样图' : '样图不可用' }}</div>
          </figure>
        </div>
        <div class="note">
          作者样图可能使用了多个模型组合，不能当作「单个 LoRA 的效果」；本页不展示无法获取的生成参数。
        </div>
        <details class="desc">
          <summary>作者原始介绍</summary>
          <div class="html" v-html="sel.description || '未提供'"></div>
        </details>
        </template>
      </aside>
    </div>

    <!-- ================= 本地资产 ================= -->
    <div v-else-if="tab === 'local'" class="body local-body" :class="{ 'has-detail': aSel }">
      <div class="explore">
        <div class="filters local-filters">
          <div class="local-filter-fields">
            <input v-model="aKw" type="search" aria-label="搜索本地 LoRA" placeholder="搜索文件名 / 中文名 / 作者 / 触发词" />
            <select v-model="aType" aria-label="LoRA 类型" title="按资产已有标签归类">
              <option value="">全部类型</option>
              <option v-for="type in assetTypes" :key="type.id" :value="type.id">{{ type.label }}</option>
              <option value="unclassified">未归类</option>
            </select>
            <select v-model="aBase" aria-label="底模">
              <option value="">全部底模</option>
              <option v-for="base in assetOptions.bases" :key="base" :value="base">{{ base }}</option>
              <option value="unknown">底模未知</option>
            </select>
            <select v-model="aTag" aria-label="标签">
              <option value="">全部标签</option>
              <option v-for="tag in assetOptions.tags" :key="tag" :value="tag">{{ tag }}</option>
            </select>
            <select v-model="aCompat" aria-label="兼容状态">
              <option value="all">全部兼容状态</option>
              <option value="usable">可用</option>
              <option v-for="status in ['verified', 'preliminary', 'partial', 'incompatible', 'unverified']"
                      :key="status" :value="status">{{ ASSET_LBL[status] }}</option>
            </select>
            <select v-model="aSamples" aria-label="样图">
              <option value="">全部样图状态</option>
              <option value="author">有作者样图</option>
              <option value="none">无样图</option>
            </select>
          </div>
          <button class="ghost" title="按底模把 LoRA 分进子目录（可撤销）" @click="openOrganize">整理</button>
          <button :disabled="scanning" @click="scan">{{ scanning ? '扫描中…' : '扫描并反查' }}</button>
        </div>
        <div v-if="picked.size" class="bulkstrip">
          <span class="mono">已选 {{ picked.size }} 个资产</span>
          <button class="primary" :disabled="bulkBusy" @click="useAuthorCovers">
            {{ bulkBusy ? '处理中…' : '使用作者样图并设为封面' }}
          </button>
          <button class="ghost" @click="pickAllShown">全选当前筛选</button>
          <button class="ghost danger" :disabled="bulkBusy"
                  @click="askDelete(assets.filter(a => picked.has(a.id)))">删除所选</button>
          <button class="ghost" @click="picked.clear()">清除选择</button>
          <span class="hint">Shift+点击可选连续区间；没有作者样图的会先向 Civitai 拉取</span>
        </div>
        <div class="grid scroll" :class="viewMode" :style="gridStyle">
          <figure v-for="a in shownAssets" :key="a.id" class="asset"
                  :class="{ cur: aSel?.id === a.id, picked: picked.has(a.id) }"
                  @click="onAssetClick(a, $event)">
            <div class="cover">
              <button class="pickbox" :class="{ on: picked.has(a.id) }" :title="'多选（Shift 点选区间）'"
                      @click="togglePick(a, $event)">{{ picked.has(a.id) ? '✓' : '' }}</button>
              <img v-if="localPreviews.get(a.id)?.src" :src="localPreviews.get(a.id)?.src" loading="lazy" alt="" @error="recordImageError" />
              <div v-else class="noimg" :title="localPreviews.get(a.id)?.message">{{ localPreviews.get(a.id)?.message }}</div>
              <span class="tag" :class="assetStatus(a)">{{ assetLabel(a) }}</span>
              <span v-if="a.images?.length" class="cnt mono">{{ a.images.length }}</span>
            </div>
            <figcaption>
              <b>{{ a.zh || a.name || a.file }}</b>
              <i class="mono">{{ a.author || '未知作者' }} · {{ a.base_model || '—' }}</i>
              <i class="mono dim">{{ a.file }}</i>
            </figcaption>
          </figure>
          <div v-if="assetsError" class="empty" role="alert">
            <span>读取本地资产失败（{{ assetsError }}）</span><button class="ghost" @click="loadAssets">重试</button>
          </div>
          <div v-else-if="!shownAssets.length && assetsLoading" class="empty" role="status">正在读取本地资产…</div>
          <div v-else-if="!shownAssets.length" class="empty" role="status">
            {{ assets.length ? '没有符合筛选条件的资产' : '还没有本地资产，可以扫描并反查' }}
          </div>
        </div>
      </div>

      <aside v-if="aSel" class="detail scroll">
        <header>
          <b>{{ aSel.zh || aSel.name || aSel.file }}</b>
          <button class="ghost tiny" @click="aSel = null">关闭</button>
        </header>
        <div class="chips">
          <span class="chip" :class="assetStatus(aSel)">{{ assetLabel(aSel) }}</span>
          <span class="chip">{{ aSel.base_model || '底模未知' }}</span>
          <span class="chip mono">{{ (aSel.size / 1024 / 1024).toFixed(0) }} MB</span>
        </div>
        <div class="hint">{{ aSel.compat?.evidence || '' }}</div>

        <div class="samples">
          <figure v-for="im in aSel.images" :key="im.id" class="sa">
            <img v-if="im.path && !broken.has(assetImg(im.path))" :src="assetImg(im.path)" loading="lazy" decoding="async"
                 alt="" class="zoomable" title="点击放大样图"
                 @click="openAssetImage(im.path, aSel.zh || aSel.name || aSel.file)" @error="recordImageError" />
            <div v-else class="noimg">样图不可用</div>
            <div class="ops">
              <button class="mini" :class="{ on: im.is_cover }" :disabled="busyAsset === aSel.id" @click="setCover(im.id)">封面</button>
              <button class="mini danger" :disabled="busyAsset === aSel.id" @click="delSample(im.id)">删</button>
            </div>
            <span class="kind mono">{{ KIND_LBL[im.kind] || im.kind }}</span>
          </figure>
          <div v-if="!aSel.images?.length" class="empty small">无样图</div>
        </div>
        <div class="acts">
          <label class="ghost tiny filebtn">上传样图<input type="file" accept="image/*" hidden @change="uploadSample" /></label>
          <button class="ghost tiny" :disabled="busyAsset === aSel.id" @click="pullSamples">
            {{ busyAsset === aSel.id ? '拉取中…' : '拉作者样图' }}
          </button>
          <button v-if="aSel.version_id" class="ghost tiny" @click="openUrl(aSel.source_url)">来源页</button>
        </div>

        <div class="edit">
          <label>中文名<input v-model="edit.zh" /></label>
          <label>原始名<input v-model="edit.name" /></label>
          <label>效果说明<textarea v-model="edit.effect" rows="2"></textarea></label>
          <label>触发词<input v-model="edit.trigger" /></label>
          <div class="two">
            <label>推荐权重<input v-model.number="edit.weight" type="number" step="0.05" min="0" max="3" /></label>
            <label>CLIP<input v-model.number="edit.clip_weight" type="number" step="0.05" min="-1" max="3" /></label>
          </div>
          <div class="two">
            <label>权重下限<input v-model.number="edit.weight_min" type="number" step="0.05" /></label>
            <label>权重上限<input v-model.number="edit.weight_max" type="number" step="0.05" /></label>
          </div>
          <label>标签<input v-model="edit.tags" placeholder="逗号分隔" /></label>
          <button @click="saveAsset">保存资料</button>
        </div>

        <div class="acts" aria-label="挂载 LoRA">
          <span class="hint">目标：{{ S.batches.find(batch => batch.id === S.batch)?.name || '未选择批次' }} · 批次参数</span>
          <button class="primary" :disabled="mounting || !S.batch" @click="mountToWork(aSel, true)">{{ mounting ? '挂载中…' : '按推荐权重挂载' }}</button>
          <button class="ghost" :disabled="mounting || !S.batch" @click="mountToWork(aSel, false)">用默认权重挂载</button>
        </div>

        <div class="acts delzone">
          <button class="ghost tiny danger" @click="askDelete([aSel])">删除这个模型…</button>
          <span class="hint">库里移除，或连同模型文件一起删</span>
        </div>
      </aside>
    </div>

    <!-- ================= 下载管理 ================= -->
    <div v-else-if="tab === 'downloads'" class="dlwrap scroll">
      <div v-if="downloadsError" class="empty" role="alert">
        <span>读取下载队列失败（{{ downloadsError }}）</span>
        <button class="ghost" :disabled="downloadsLoading" @click="loadDls">{{ downloadsLoading ? '正在重试…' : '重试' }}</button>
      </div>
      <div v-else-if="!downloadsLoaded && downloadsLoading" class="empty" role="status">正在读取下载队列…</div>
      <div v-else-if="!dls.length" class="empty" role="status">下载队列是空的</div>
      <div v-for="d in dls" :key="d.id" class="dlrow">
        <div class="dtop">
          <b>{{ d.name || d.filename }}</b>
          <span class="mono dim">{{ d.version_name }} · {{ d.base_model || '—' }}</span>
          <div class="grow"></div>
          <span class="chip" :class="d.status">{{ DL_LBL[d.status] || d.status }}</span>
        </div>
        <div class="bar2"><i :style="{ width: pct(d) + '%' }"></i></div>
        <div class="dmeta mono">
          {{ (d.downloaded / 1024 / 1024).toFixed(1) }} / {{ (d.size / 1024 / 1024).toFixed(1) }} MB
          · {{ d.speed ? d.speed.toFixed(1) + ' MB/s' : '—' }}
          <template v-if="eta(d)"> · 剩余 {{ eta(d) }}</template>
          <span v-if="d.error" class="err"> · {{ d.error }}</span>
        </div>
        <div class="dacts">
          <button v-if="d.status === 'downloading'" class="ghost tiny" @click="act(d, 'pause')">暂停</button>
          <button v-if="['paused', 'failed', 'cancelled'].includes(d.status)" class="ghost tiny"
                  @click="act(d, d.status === 'failed' ? 'retry' : 'resume')">
            {{ d.status === 'failed' ? '重试' : '继续' }}
          </button>
          <button v-if="!['done', 'cancelled'].includes(d.status)" class="ghost tiny danger"
                  @click="act(d, 'cancel')">取消</button>
        </div>
      </div>
    </div>

    <RecipeStats v-else-if="tab === 'stats'" />

    <!-- ================= LoRA 组 ================= -->
    <div v-else-if="tab === 'groups'" class="body groups-body">
      <LoraGroupManager />
    </div>

    <!-- ================= 模型收藏 ================= -->
    <div v-else class="body">
      <div class="explore">
        <div class="filters"><b>在线收藏（{{ favOnline.size }}）</b>
          <span class="hint">{{ favLoading ? '正在读取收藏…' : '在「在线探索」点卡片右上角星标即可收藏' }}</span></div>
        <div class="grid scroll">
          <figure v-for="m in favorites" :key="m.id" class="civcard" @click="openModel(m)">
            <div class="cover">
              <img v-if="onlinePreviews.get(m.id)?.src" :src="onlinePreviews.get(m.id)?.src" loading="lazy" alt="" @error="recordImageError" />
              <div v-else class="noimg" :title="onlinePreviews.get(m.id)?.message">{{ onlinePreviews.get(m.id)?.message }}</div>
            </div>
            <figcaption><b>{{ m.name }}</b><i class="mono">{{ m.creator }}</i></figcaption>
          </figure>
          <div v-if="favLoading" class="empty" role="status">正在读取收藏…</div>
          <div v-else-if="!favorites.length" class="empty">{{ favOnline.size ? '收藏模型读取失败，请检查网络后重试' : '还没有收藏' }}</div>
        </div>
      </div>
    </div>
    <!-- ================= 删除确认 ================= -->
    <div v-if="delAsk" class="mask" @click.self="delAsk = null">
      <div ref="delPanel" class="box delbox" role="dialog" aria-modal="true" aria-label="删除模型确认" tabindex="-1">
        <header><b>删除 {{ delAsk.items.length }} 个模型</b><div class="grow"></div>
          <button class="ghost" :disabled="delBusy" @click="delAsk = null">取消</button>
        </header>
        <div class="del-list scroll">
          <div v-for="a in delAsk.items" :key="a.id" class="delrow">
            <b>{{ a.zh || a.name || a.file }}</b>
            <span class="mono dim">{{ a.file }}</span>
          </div>
        </div>
        <p class="hint">
          只从库里移除：文件留在磁盘，ComfyUI 里仍能加载。
          连同文件删除：会从模型目录彻底删掉，无法在 Studio 内恢复。
        </p>
        <div class="acts">
          <button class="primary" :disabled="delBusy" @click="doDelete(false)">仅从库中移除</button>
          <button class="ghost danger" :disabled="delBusy" @click="doDelete(true)">
            {{ delBusy ? '删除中…' : '连同模型文件删除' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="orgOpen" class="mask" @click.self="orgOpen = false">
      <div ref="orgPanel" class="dlg" role="dialog" aria-modal="true" aria-label="按底模整理 LoRA" tabindex="-1">
        <h4>按底模整理 LoRA</h4>
        <p class="mono dim">{{ orgPreview?.root }}</p>
        <div v-if="orgPreview" class="orggroups">
          <span v-for="(n, k) in orgPreview.groups" :key="k" class="chip mono">{{ k }} · {{ n }}<template v-if="k === 'unknown'">（不整理）</template></span>
        </div>
        <p class="hint">
          将把 {{ orgPreview?.moves?.length || 0 }} 个模型移进对应子目录；文件名不变，ComfyUI 仍能按名找到。整理后可一键撤销。
        </p>
        <div v-if="orgPreview?.moves?.length" class="orglist scroll">
          <div v-for="m in orgPreview.moves.slice(0, 40)" :key="m.from" class="mono">{{ m.from }} → {{ m.to }}</div>
        </div>
        <div class="acts">
          <button class="ghost" @click="orgOpen = false">取消</button>
          <button class="ghost" :disabled="orgBusy" @click="undoOrganize">撤销上次整理</button>
          <button class="primary" :disabled="orgBusy || !orgPreview?.moves?.length" @click="applyOrganize">
            {{ orgBusy ? '处理中…' : '开始整理' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="imagePreview" class="imgmask" role="dialog" aria-modal="true" aria-label="样图预览"
         @click.self="closeImage">
      <button class="imgclose" @click="closeImage">关闭</button>
      <img :src="imagePreview.src" :alt="imagePreview.label || '样图预览'" />
    </div>
  </main>
</template>

<style scoped>
.mc{grid-row:2;display:flex;flex-direction:column;background:var(--bg-canvas);min-width:0;height:100%;overflow:hidden}
.tabs{display:flex;align-items:center;gap:4px;padding:6px 12px;border-bottom:1px solid var(--border-subtle);background:var(--bg-surface)}
.viewseg{display:flex;gap:2px;background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:var(--r-sm);padding:1px}
.viewseg button{border:0;background:transparent;box-shadow:none;padding:2px 8px;font-size:var(--fs-11);color:var(--text-group)}
.viewseg button.on{background:var(--bg-selected);color:var(--text-primary)}
.denbox{display:flex;align-items:center;gap:6px;font-size:var(--fs-11);color:var(--text-group)}
.denbox input{width:90px}
.denbox span{width:38px;text-align:right}
.bulkstrip{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 12px;margin:0 0 6px;
  background:rgba(210,245,120,.06);border-top:1px solid rgba(210,245,120,.22);border-bottom:1px solid rgba(210,245,120,.22)}
.bulkstrip .primary,.bulkstrip .ghost{white-space:nowrap}
.bulkstrip .hint{margin-left:auto}
.pickbox{position:absolute;right:6px;top:6px;width:18px;height:18px;padding:0;border-radius:3px;z-index:3;
  background:rgba(10,10,12,.66);border:1px solid var(--border-default);color:var(--accent);
  font-size:var(--fs-11);line-height:16px;box-shadow:none;opacity:0;transition:opacity var(--dur) var(--ease)}
.asset:hover .pickbox,.pickbox.on{opacity:1}
.pickbox.on{background:var(--accent);border-color:var(--accent);color:var(--accent-fg);font-weight:700}
.asset.picked{box-shadow:inset 0 0 0 2px var(--accent)}
/* 列表视图：同一份 DOM，改成高密度行 */
.grid figure,.samples figure{margin:0}
.grid.list{display:flex;flex-direction:column;gap:2px;padding:6px 10px}
.grid.list figure{display:flex;align-items:center;gap:10px;padding:4px 6px;background:transparent;
  border-radius:var(--r-sm);box-shadow:none;flex:0 0 auto;min-height:60px}
.grid.list figure:hover{background:var(--bg-hover)}
.grid.list .cover{width:56px;height:56px;flex:0 0 56px;aspect-ratio:auto;border-radius:4px}
.grid.list .cover img{object-fit:cover}
.grid.list .cover .noimg{font-size:0;letter-spacing:0}
.grid.list .cover .noimg::after{content:"无图";font-size:var(--fs-9);color:var(--text-group)}
.grid.list figcaption{flex:1;min-width:0;padding:0;display:grid;align-items:center;gap:10px;
  grid-template-columns:minmax(160px,1.5fr) minmax(120px,1fr) minmax(110px,.9fr)}
.grid.list figcaption b{max-width:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.grid.list figcaption i{font-size:var(--fs-10-5);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.grid.list .cover .tag{position:absolute;left:2px;bottom:2px;margin:0;font-size:var(--fs-8);padding:0 3px;line-height:12px}
.grid.list .pickbox{position:static;opacity:1;flex:0 0 18px;margin-right:2px}
.tabs button{border:0;background:transparent;padding:5px 12px;border-radius:var(--r-sm);color:var(--text-secondary);font-size:var(--fs-12-5)}
.tabs button.on{background:var(--bg-selected);color:var(--text-primary)}
.tabs b{color:var(--accent);margin-left:4px}
.body{flex:1;display:grid;grid-template-columns:minmax(0,1fr) 380px;min-height:0}
.explore{display:flex;flex-direction:column;min-width:0;min-height:0}
.filters{display:flex;gap:6px;align-items:center;padding:8px 12px;flex-wrap:nowrap;overflow-x:auto;
  border-bottom:1px solid var(--border-subtle);font-size:var(--fs-11-5)}
.filters > *{flex:0 0 auto}
.filters input,.filters select{height:26px;font-size:var(--fs-11-5);width:auto;min-width:0}
.filters input:not([style]){width:220px;min-width:180px}
.filters select{width:auto;max-width:180px}
.filters button,.filters label,.filters b,.filters span{white-space:nowrap;flex:0 0 auto}
.local-body{grid-template-columns:minmax(0,1fr)}
.local-body.has-detail{grid-template-columns:minmax(0,1fr) clamp(260px,28vw,380px)}
.local-filters{flex:none;overflow:visible}
.local-filter-fields{display:flex;align-items:center;gap:6px;flex:1 1 auto;min-width:0;overflow-x:auto;padding:2px}
.local-filter-fields input{width:auto;flex:0 1 220px;min-width:132px}
.local-filter-fields select{width:auto;max-width:124px;flex:none}
.local-filters button{flex:none;white-space:nowrap}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(178px,1fr));gap:10px;padding:10px 12px;
  align-content:start;grid-auto-rows:max-content}
.civcard{padding:0;overflow:hidden;border-radius:5px;background:var(--bg-surface);cursor:pointer;
  box-shadow:inset 0 0 0 1px var(--border-subtle)}
.civcard:hover{box-shadow:inset 0 0 0 1px var(--accent)}
.cover{position:relative;aspect-ratio:3/4;overflow:hidden;background:#111}
.cover img{width:100%;height:100%;object-fit:cover;display:block}
.noimg{display:grid;place-items:center;height:100%;color:var(--text-group);font-size:var(--fs-11)}
.noimg.small{aspect-ratio:3/4}
.tag{position:absolute;left:6px;top:6px;font-size:var(--fs-9-5);padding:1px 5px;border-radius:2px;background:#000000b0;color:#ddd}
.tag.verified,.tag.ok,.tag.compatible{color:#A8E05F;border:1px solid rgba(168,224,95,.5)}
.tag.incompatible{color:#E9A5A5;border:1px solid rgba(233,165,165,.5)}
.tag.partial,.tag.unverified,.tag.preliminary{color:#E3C77A;border:1px solid rgba(227,199,122,.45)}
.favstar{position:absolute;right:6px;top:6px;width:22px;height:22px;border-radius:3px;border:0;
  background:#000000a0;color:#888;display:grid;place-items:center;padding:0}
.favstar.on{color:var(--accent)}
.cnt{position:absolute;right:6px;bottom:6px;font-size:var(--fs-9-5);color:#ddd;background:#000000a0;padding:0 4px;border-radius:2px}
figcaption{display:flex;flex-direction:column;gap:2px;padding:6px 8px}
figcaption b{font-size:var(--fs-11-5);font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
figcaption i{font-size:var(--fs-10);color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-style:normal}
figcaption i.dim{color:var(--text-group)}
.morebar,.empty{display:flex;align-items:center;justify-content:center;gap:8px;flex-wrap:wrap;padding:10px}
.pager{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:8px 10px;border-top:1px solid var(--border-subtle);
  font-size:var(--fs-11);flex:0 0 auto}
.pager button{padding:1px 7px;font-size:var(--fs-11);min-width:24px}
.pager button.on{background:var(--bg-selected);color:var(--text-primary);box-shadow:0 0 0 1px var(--border-selected) inset}
.pager .jumpin{width:54px;height:20px;padding:0 4px;font-size:var(--fs-11);text-align:right;margin:0 4px}
.grid .empty{grid-column:1/-1}
.detail{border-left:1px solid var(--border-subtle);padding:10px 12px;display:flex;flex-direction:column;gap:8px;min-height:0}
.detail header{display:flex;align-items:center;gap:8px}
.detail header b{font-size:var(--fs-12-5);flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.chips{display:flex;gap:4px;flex-wrap:wrap}
.chip{font-size:var(--fs-10);padding:1px 6px;border-radius:2px;background:var(--bg-input);color:var(--text-secondary)}
.chip.verified,.chip.compatible{color:#A8E05F}
.chip.incompatible{color:#E9A5A5}
.chip.partial,.chip.unverified,.chip.preliminary{color:#E3C77A}
.chip.downloading{color:var(--accent)}
.chip.failed{color:#E9A5A5}
.chip.done{color:#A8E05F}
.ver{display:flex;gap:6px;align-items:center}
.ver select{flex:1;height:26px;font-size:var(--fs-11-5)}
.kv{display:flex;flex-direction:column;gap:4px;font-size:var(--fs-11)}
.kv div{display:flex;gap:8px}
.kv span{color:var(--text-group);min-width:56px}
.kv b{font-weight:500;color:var(--text-primary);word-break:break-all}
.kv b.small{font-size:var(--fs-10)}
.acts{display:flex;gap:6px;flex-wrap:wrap}
.samples{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.samples figure{position:relative;aspect-ratio:3/4;overflow:hidden;border-radius:3px;background:#111;margin:0}
.samples img{width:100%;height:100%;object-fit:cover;display:block}
.samples figure.zoomable{cursor:zoom-in}
.samples img.zoomable{cursor:zoom-in}
.imgmask{position:fixed;inset:0;z-index:96;display:grid;place-items:center;padding:24px;background:rgba(4,4,5,.9)}
.imgmask img{max-width:94vw;max-height:90vh;object-fit:contain;border-radius:4px;box-shadow:0 18px 60px #000c}
.imgclose{position:fixed;right:18px;top:16px;height:30px;padding:0 12px;border:1px solid rgba(255,255,255,.22);
  border-radius:4px;background:#1b1c1f;color:#e6e7ea;cursor:pointer;font-size:var(--fs-11-5)}
.imgclose:hover{background:#26272b}
.samples .ops{position:absolute;left:0;right:0;bottom:0;display:flex;gap:2px;padding:2px;background:#000000a0}
.mini{font-size:var(--fs-9);padding:1px 4px;border-radius:2px;border:1px solid rgba(255,255,255,.2);background:#000000c0;color:#ddd}
.mini.on{border-color:var(--accent);color:var(--accent)}
.mini.danger{color:#E9A5A5}
.danger{color:var(--danger,#E9A5A5)}
/* 弹窗：删除确认与「按底模整理」共用 */
.mask{position:fixed;inset:0;background:rgba(6,6,7,.66);z-index:96;display:flex;align-items:center;justify-content:center;padding:16px}
.dlg,.delbox{width:min(560px,94vw);max-height:min(620px,88vh);overflow:auto;background:var(--bg-surface);
  border:1px solid var(--border-default);border-radius:var(--r-lg);padding:14px;display:flex;flex-direction:column;gap:10px}
.delbox header{display:flex;align-items:center;gap:8px}
.delbox header .grow{flex:1}
.del-list{max-height:240px;overflow:auto;display:flex;flex-direction:column;gap:4px}
.delrow{display:flex;flex-direction:column;gap:2px;padding:6px 8px;background:var(--bg-input);border-radius:3px;min-width:0}
.delrow .dim{font-size:var(--fs-10-5);color:var(--text-group);word-break:break-all}
.delzone{border-top:1px solid var(--border-subtle);padding-top:8px;margin-top:8px;align-items:center}
.samples .kind{position:absolute;left:4px;top:4px;font-size:var(--fs-9);background:#000000a0;padding:0 3px;border-radius:2px;color:#ccc}
.note{font-size:var(--fs-10);color:var(--text-group);line-height:1.5}
.desc summary{font-size:var(--fs-11);cursor:pointer;color:var(--text-secondary)}
.html{font-size:var(--fs-11);line-height:1.55;color:var(--text-secondary);max-height:220px;overflow:auto}
.html :deep(img){max-width:100%}
.edit{display:flex;flex-direction:column;gap:5px;border-top:1px solid var(--border-subtle);padding-top:8px}
.edit label{display:flex;flex-direction:column;gap:2px;font-size:var(--fs-10-5);color:var(--text-group)}
.edit input,.edit textarea{font-size:var(--fs-11-5)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.badge{font-size:var(--fs-10);padding:1px 6px;border-radius:2px;background:var(--bg-input);color:var(--text-secondary)}
.badge.warn{color:#E3C77A}
.badge.ok{color:#A8E05F}
.dlwrap{padding:10px 12px;display:flex;flex-direction:column;gap:8px}
.dlrow{border:1px solid var(--border-subtle);border-radius:4px;padding:8px 10px;display:flex;flex-direction:column;gap:5px}
.dtop{display:flex;gap:8px;align-items:center;font-size:var(--fs-11-5)}
.bar2{height:4px;background:var(--bg-input);border-radius:2px;overflow:hidden}
.bar2 i{display:block;height:100%;background:var(--accent);transition:width .3s}
.dmeta{font-size:var(--fs-10-5);color:var(--text-secondary)}
.dmeta .err{color:#E9A5A5}
.dacts{display:flex;gap:6px}
.empty.small{padding:10px;font-size:var(--fs-11)}
.filebtn{cursor:pointer}
.tabs .page-name{font-size:var(--fs-page);color:var(--text-primary);font-weight:600;margin:0 var(--sp3) 0 0}
.mc .tabs{flex:none;min-height:var(--page-bar);padding:0 var(--sp4);overflow-x:auto;white-space:nowrap}
.mc .tabs>button{height:var(--page-bar);font-size:var(--fs-btn);border-radius:0}
.mc .tabs>button.on{background:transparent;box-shadow:inset 0 -2px var(--text-primary);font-weight:600}
.mc .filters.online-filters{flex-wrap:wrap;flex:none;max-height:25vh;overflow-y:auto;background:var(--bg-app)}
.mc .online-filters button[aria-expanded=true],.mc .filters button.on{background:var(--bg-selected);color:var(--text-primary)}
.mc .filters input,.mc .filters select{font-size:var(--fs-card)}
.mc .filters .local-filter-fields{display:grid;grid-template-columns:minmax(145px,1.85fr) repeat(5,minmax(0,1fr));max-width:1160px;min-width:0;overflow:visible}
.mc .filters .local-filter-fields>select{width:100%;max-width:none;text-overflow:ellipsis;padding-left:7px}
.mc .local-filters{container:local-tools / inline-size}
@container local-tools (max-width:980px){
  .mc .filters .local-filter-fields{grid-template-columns:repeat(3,minmax(0,1fr))}
}
.mc .filters .local-filter-fields>input:not([style]){width:100%;min-width:0;text-overflow:ellipsis}
.mc .grid .empty{grid-column:1/-1;line-height:1.7}
.mc .online-body:not(.has-detail),.mc .groups-body{grid-template-columns:minmax(0,1fr)}
.mc .online-body .grid{flex:1;min-height:0}
.mc .grid .empty[role=alert]{display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:40vh;color:var(--text-secondary);gap:var(--sp2);overflow-wrap:anywhere}
.mc .grid .empty[role=alert] b{font-size:var(--fs-section);color:var(--text-primary)}
.mc .grid .empty .hint{max-width:56ch}
</style>
