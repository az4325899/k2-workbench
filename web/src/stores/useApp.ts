import { computed, reactive } from 'vue'
import { api, ApiError, type Batch, type BatchGroup, type ImageRow, type LoraPreset, type ReviewArchive, type ReviewFolder, type ReviewMark, type ScopeView, type Settings, type Stat, type Task } from '../api'
import { expectPrompt, P } from './useProgress'

const LAST_WS = localStorage.getItem('ks_lastWs')
const WS_LIST = ['work', 'gallery', 'img2img', 'hires', 'repaint', 'lora', 'library', 'matrix', 'queue']
export type Ws = 'work' | 'gallery' | 'img2img' | 'hires' | 'repaint' | 'lora' | 'library' | 'matrix' | 'queue'
export const S = reactive({
  ready: false,
  bootError: '',
  stateError: '',
  stateUpdatedAt: 0,
  resultsLoading: false,
  resultsError: '',
  queueTarget: null as { batch: number; filter: string } | null,
  comfy: false,
  batches: [] as Batch[],
  projects: [] as BatchGroup[],
  loraPresets: [] as LoraPreset[],
  batch: 0,
  tasks: [] as Task[],
  images: [] as ImageRow[],
  settings: {} as Settings,
  models: { unet: [] as string[], clip: [] as string[], vae: [] as string[] },
  notes: {} as Record<string, any>,
  lib: [] as string[],
  combos: [] as any[],
  stat: {} as Stat,
  view: 'grid' as 'grid' | 'list',
  cardW: 210,
  sel: new Set<number>(),
  log: [] as string[],
  drawer: '' as '' | 'import' | 'log',
  picker: false,
  loraOpen: false,
  ws: (WS_LIST.includes(LAST_WS || '') ? LAST_WS : 'work') as Ws,
  settingsOpen: false,
  shortcutsOpen: false,
  assets: [] as any[],
  imgTotal: 0,
  imgLoaded: 0,
  inspMode: 'config' as 'config' | 'detail',
  detailId: 0,
  // 只有画廊明确点选复用时直接应用。矩阵和拖入文件仍由用户选择。
  handoff: null as null | {
    imageId?: number; retry?: boolean
    prompt?: string; neg?: string; seed?: number | null; label: string
    applyParams?: (batch: number) => Promise<void>; batch?: number; negDisabled?: boolean; source?: 'matrix' | 'gallery' | 'library'
  },
  // 从工作台打开本批作品时，只覆盖这次进入画廊的初始筛选。
  galleryBatch: null as number | null,
  // 画廊定位：从工作台当前结果点进来时要聚焦的作品
  galleryFocus: 0,
  galleryFocusViewer: false,
  // 从模型资源中心进入画廊：按 LoRA 组筛选；samplePick 非空时点击作品直接设为该组样图
  galleryLoraGroup: 0,
  gallerySamplePick: null as null | { id: number; name: string },
  matrixSource: null as { batch: number; imageId: number } | null,
  // 从作品画廊右键「送去图片重绘」交给图片重绘工作区选中的作品
  repaintTarget: null as { id: number } | null,
  hiresTarget: null as { ids: number[] } | null,
  img2imgTarget: 0,
  img2imgBusy: false,
  viewScope: 'batch' as 'batch' | 'all' | 'fav',
  caps: { samplers: [] as string[], schedulers: [] as string[], samplers_advanced: [] as string[],
          schedulers_advanced: [] as string[], stale: true, fetched_at: 0 },
  scope: 'batch' as 'global' | 'batch' | 'task',
  zen: false,
  selTasks: new Set<number>(),
  scopeData: null as ScopeView | null,
})

/** 仅传图片编号，来源没有工作流快照也可作为图生图输入。 */
export function openImg2Img(id: number) {
  if (!Number.isSafeInteger(id) || id <= 0) return say('请先选择作品')
  S.img2imgTarget = id
  S.ws = 'img2img'
}

/** 仅交给二采页预览，用户明确提交后才新增任务。 */
export function openHires(ids: number[]) {
  const selected = [...new Set(ids)].filter(id => Number.isSafeInteger(id) && id > 0)
  if (!selected.length) return say('请先选择作品')
  S.hiresTarget = { ids: selected }
  S.ws = 'hires'
}

/** 顶栏和底栏跟随实际运行批次，排除已取消的历史任务。 */
export const queueSummary = computed(() => {
  const stat = S.stat
  const id = stat.run_batch && stat.run_batch !== S.batch && stat.run_counts ? stat.run_batch : S.batch
  const counts = id === S.batch ? stat.counts : stat.run_counts
  const n = (k: string) => Number(counts?.[k] || 0)
  const done = counts ? n('completed') : stat.done || 0
  const fail = counts ? n('failed') + n('interrupted') : stat.fail || 0
  const pending = counts ? n('pending') : stat.pending || 0
  const running = counts ? n('running') + n('submitted') + n('saving') + n('submitting') : stat.running || 0
  const issues = n('save_failed') + n('recovery_required') + n('draft')
  const total = done + fail + pending + running + issues
  // 单个任务运行期间完成数一直是 0：把当前 ComfyUI 的采样 step 比例算进进度，避免 3 分钟卡在 0%
  const liveStep = running && stat.prompt_id && P.pid === stat.prompt_id && P.total > 0
    ? Math.min(1, Math.max(0, P.step / P.total)) : 0
  const percent = total
    ? Math.min(pending + running + issues ? 99 : 100, Math.round((done + fail + liveStep) * 100 / total))
    : 0
  return { id, done, fail, pending, running, issues, total, percent }
})

/** 全局轻提示：右下角浮出，3.2s 自动消失；可带一个操作按钮 */
export const toast = reactive({
  msg: '', show: false, action: '', _fn: null as null | (() => void),
})
let toastTimer: number | undefined
export function say(msg: string) {
  const t = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  S.log.push(`[${t}] ${msg}`)
  if (S.log.length > 300) S.log.shift()
  toast.msg = msg
  toast.action = ''
  toast._fn = null
  toast.show = true
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.show = false }, 3200)
}
export function sayAction(msg: string, action: string, fn: () => void) {
  say(msg)
  toast.action = action
  toast._fn = fn
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => { toast.show = false }, 8000)
}
export function dismissToast() { toast.show = false }

export function sayReview(message: string, archive?: ReviewArchive | null) {
  if (archive?.failed) {
    say(`${message}，${archive.failed} 项分类同步失败。${archive.errors[0] || ''}`)
  } else if (archive?.copied) {
    say(`${message}，已复制 ${archive.copied} 份原图`)
  } else {
    say(message)
  }
}

async function originalPng(id: number) {
  const response = await fetch('/api/full?id=' + id)
  if (!response.ok) throw new Error('无法读取原图')
  const blob = await response.blob()
  if (blob.type === 'image/png') return blob
  // 剪贴板的通用图片格式为 PNG；其他格式也按原始像素大小复制。
  const bitmap = await createImageBitmap(blob)
  try {
    const canvas = document.createElement('canvas')
    canvas.width = bitmap.width
    canvas.height = bitmap.height
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('无法读取原图像素')
    ctx.drawImage(bitmap, 0, 0)
    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(png => png ? resolve(png) : reject(new Error('无法转换图片')), 'image/png')
    })
  } finally { bitmap.close() }
}

export async function copyOriginal(id: number) {
  if (!navigator.clipboard?.write || typeof ClipboardItem === 'undefined') {
    return say('当前浏览器不支持直接复制，请打开大图，右键选择「复制图片」')
  }
  try {
    // 在点击或按键的用户手势中立即请求写入，不能先等待大文件下载。
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': originalPng(id) })])
    say('已复制原图 #' + id)
  } catch {
    say('图片复制失败，请检查原图和剪贴板权限，或在大图上右键复制')
  }
}

export async function revealWork(image: ReviewMark & { path?: string }, group?: ReviewFolder) {
  if (!group) return api.revealFile(image.path || '')
  try {
    await api.revealReviewFile(image.id, group)
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 404) throw error
    // 旧后端正在生成时，可先打开已经归档的分类目录。
    const output = String(S.settings.outDir || '').replace(/[\\/]+$/, '')
    const category = group === 'rating' && Number.isInteger(image.rating) && image.rating >= 1 && image.rating <= 5
      ? `${image.rating}星` : group === 'fav' && image.fav ? '喜欢' : ''
    if (!output || !category) throw error
    await api.openPath(`${output}/作品分类/${category}`)
  }
}

// 画廊筛选和两处作品详情共用当前预设，切图不重复请求整套预设。
let presetsRequest = 0
export async function loadLoraPresets() {
  const revision = ++presetsRequest
  try {
    const { items } = await api.loraPresets()
    if (revision === presetsRequest) S.loraPresets = items || []
  } catch { /* 保留上一次成功读取的预设 */ }
}

export async function boot() {
  S.bootError = ''
  try {
    const d = await api.boot()
    S.batches = d.batches; S.settings = d.settings; S.notes = d.notes; S.lib = d.lib
    S.projects = d.projects || []
    S.loraPresets = d.settings.loraPresets || []
    S.models = d.models; S.combos = d.combos || []; S.comfy = d.comfy
    const savedBatch = Number(localStorage.getItem('ks_batch') || 0)
    const keep = d.batches.some(b => b.id === savedBatch) ? savedBatch : 0
    S.batch = keep || d.batches.find(b => !b.archived)?.id || 0
    S.stat = d.state
    expectPrompt(d.state.prompt_id || '')
    S.stateUpdatedAt = Date.now()
    S.ready = true
    await Promise.all([refresh(), loadScope()])
  } catch (error) {
    if (!S.ready) S.bootError = (error as Error).message
  }
}

export async function onSelectionChanged() {
  // 任务切换和离开任务中心时，不能把上次选择的配方隐私状态带进下一次提交。
  if (S.scope === 'task') S.scopeData = null
  if (S.scope === 'task' && !S.selTasks.size) S.scope = 'batch'
  await loadScope()
}

export function openBatchTasks(batch: number, filter = 'all') {
  S.queueTarget = { batch, filter }
  S.ws = 'queue'
}

let refreshRequest = 0
let resultsRequest: AbortController | undefined
let stateRequest: { batch: number; result: Promise<boolean> } | undefined
let scopeRequest = 0

export async function selectBatch(id: number) {
  if (S.batch === id) return
  S.batch = id
  S.tasks = []
  S.images = []
  S.imgTotal = 0
  S.imgLoaded = 0
  S.scopeData = null
  S.selTasks.clear()
  if (S.scope === 'task') S.scope = 'batch'
  await Promise.all([refresh(), loadScope()])
}

export async function refresh() {
  const request = ++refreshRequest
  const batch = S.batch
  resultsRequest?.abort()
  const controller = new AbortController()
  resultsRequest = controller
  S.resultsError = ''
  S.resultsLoading = !!batch
  if (!batch) { await pullState(); return }
  try {
    const [tasks, images] = await Promise.all([
      api.tasks(batch, true, true, controller.signal),
      api.images(batch, { scope: S.viewScope, compact: 1, limit: 60 }, controller.signal),
    ])
    if (request === refreshRequest && batch === S.batch) {
      S.tasks = tasks.items
      S.images = images.items
      S.imgTotal = images.total
      S.imgLoaded = images.items.length
    }
  } catch (error) {
    if (request === refreshRequest && batch === S.batch) S.resultsError = (error as Error).message
  } finally {
    if (request === refreshRequest) {
      S.resultsLoading = false
      resultsRequest = undefined
    }
  }
  if (request === refreshRequest) await pullState()
}

export function pullState(): Promise<boolean> {
  const batch = S.batch
  if (stateRequest?.batch === batch) return stateRequest.result
  const result = api.state(batch).then(async state => {
    if (stateRequest?.result !== result || batch !== S.batch) return false
    // 正在生成别的批次时补一次那个批次的状态：状态栏要显示真实进度，
    // 而不是当前工作台批次的 100%（新后端直接带 run_counts，这里兼容旧后端）
    const runBatch = Number(state.run_batch || state.current_batch || 0)
    let merged: any = state
    if (runBatch && runBatch !== batch) {
      let counts = state.run_counts
      if (!counts) {
        try { counts = (await api.state(runBatch)).counts || {} } catch { counts = {} }
      }
      merged = { ...state, run_batch: runBatch, run_counts: counts }
    }
    if (stateRequest?.result !== result || batch !== S.batch) return false
    S.stat = merged
    expectPrompt(state.prompt_id || '')
    S.stateUpdatedAt = Date.now()
    S.stateError = ''
    return true
  }).catch(error => {
    if (stateRequest?.result === result && batch === S.batch) S.stateError = (error as Error).message
    return false
  }).finally(() => {
    if (stateRequest?.result === result) stateRequest = undefined
  })
  stateRequest = { batch, result }
  return result
}

export async function loadScope() {
  const request = ++scopeRequest
  const batch = S.batch
  const ids = S.scope === 'task' ? [...S.selTasks] : []
  try {
    const data = await api.scope(batch, ids)
    if (request === scopeRequest && batch === S.batch) S.scopeData = data
  } catch {
    if (request === scopeRequest && batch === S.batch) S.scopeData = null
  }
}

/** 按当前作用域写入参数：全局 / 批次 / 选中任务（锁定） */
/** 写参数：尊重作用域；若当前是全局但该字段已被批次覆盖，则写到批次层（否则用户看不到变化） */
export async function writeSetting(k: string, v: any) {
  try {
    const r = await api.setParam(k, v, {
      scope: S.scope, batch: S.batch, ids: [...S.selTasks],
    })
    // 后端没真的收下这个值（旧进程未加载该设置）时不要假装已生效
    if (r.effective !== undefined && JSON.stringify(r.effective) !== JSON.stringify(v)) {
      say(`「${k}」没有生效：当前 Studio 进程可能未加载该设置，重启后可用`)
      await loadScope()
      return
    }
    if (r.layer === 'global') (S.settings as any)[k] = v
    await loadScope()
    if (r.layer === 'global' && S.scopeData?.batch && (S.scopeData.batch as any)[k] !== undefined) {
      say(`「${k}」已写入全局默认；本批次仍使用自己的覆盖值`)
    }
  } catch (e: any) { say('写入参数失败：' + e.message) }
}

export type LoraMount = { name: string; weight: number; clipWeight: number; on?: boolean }

export async function mountLoras(batch: number, ids: number[], entries: LoraMount[]) {
  return updateLoraStack(batch, ids, entries)
}

export function toggleLoraMount(batch: number, ids: number[], entry: LoraMount, checked: boolean) {
  return updateLoraStack(batch, ids, checked ? [entry] : [], entry.name)
}

async function updateLoraStack(batch: number, ids: number[], entries: LoraMount[], toggledName?: string) {
  if (!batch || !S.batches.some(b => b.id === batch)) throw new Error('请先选择创作批次')
  const view = await api.scope(batch, ids)
  if (ids.length && view.tasks.length !== ids.length) throw new Error('任务选择已变更，请重新选择')
  if (view.mixed.includes('loraFixed') || view.mixed.includes('loraMode')) {
    throw new Error('所选任务的 LoRA 配置不同，请分别挂载')
  }
  const current: LoraMount[] = view.effective.loraFixed || []
  const names = new Set(current.map(item => item.name))
  const added = entries.filter(item => !names.has(item.name))
  const removing = toggledName !== undefined && entries.length === 0
  const reenable = toggledName !== undefined && !removing && current.some(item => item.name === toggledName && item.on === false)
  if (removing ? view.effective.loraMode !== 'fixed' || !names.has(toggledName)
    : !added.length && !reenable && view.effective.loraMode === 'fixed') return 0

  let next = current
  if (removing) next = current.filter(item => item.name !== toggledName)
  else if (reenable) next = current.map(item => item.name === toggledName ? { ...item, on: true } : item)
  const patch = { loraMode: 'fixed', loraFixed: [...next, ...added] }
  if (ids.length) {
    const result = await api.taskOverrides(ids, patch)
    if (result.count !== ids.length) throw new Error('部分任务已不存在，请重新选择')
    for (const task of view.tasks) {
      Object.assign(task.overrides, patch)
      Object.assign(task.effective, patch)
      task.locked = [...new Set([...task.locked, ...Object.keys(patch)])]
    }
  } else {
    const result = await api.batchOverrides(batch, patch)
    view.batch = result.overrides
  }
  view.effective = view.tasks[0]?.effective ?? { ...view.global, ...view.batch }
  if (S.batch === batch) {
    if (ids.length === S.selTasks.size && ids.every(id => S.selTasks.has(id))) {
      ++scopeRequest
      S.scopeData = view
    } else {
      await loadScope()
    }
    S.loraOpen = true
  }
  return added.length
}

export async function setSetting(k: string, v: any) {
  S.settings[k] = v
  try { await api.settings({ [k]: v }) } catch (e: any) { say('保存设置失败：' + e.message) }
}

export function toggleSel(id: number) {
  S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id)
}
