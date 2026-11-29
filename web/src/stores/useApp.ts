import { reactive } from 'vue'
import { api, type Batch, type ImageRow, type ScopeView, type Settings, type Stat, type Task } from '../api'

const LAST_WS = localStorage.getItem('ks_lastWs')
const WS_LIST = ['work', 'gallery', 'lora', 'library', 'matrix', 'queue']
export type Ws = 'work' | 'gallery' | 'lora' | 'library' | 'matrix' | 'queue'
export const S = reactive({
  ready: false,
  comfy: false,
  batches: [] as Batch[],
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
  ws: (WS_LIST.includes(LAST_WS || '') ? LAST_WS : 'work') as Ws,
  wide: true,
  panel: false,
  settingsOpen: false,
  assets: [] as any[],
  imgTotal: 0,
  imgLoaded: 0,
  inspMode: 'config' as 'config' | 'detail',
  detailId: 0,
  // 画廊 → 创作工作台的交接（复用后等用户确认再生成，不静默提交）
  handoff: null as null | { prompt?: string; neg?: string; seed?: number | null; label: string },
  // 画廊定位：从工作台当前结果点进来时要聚焦的作品
  galleryFocus: 0,
  viewScope: 'batch' as 'batch' | 'all' | 'fav',
  caps: { samplers: [] as string[], schedulers: [] as string[], samplers_advanced: [] as string[],
          schedulers_advanced: [] as string[], stale: true, fetched_at: 0 },
  scope: 'global' as 'global' | 'batch' | 'task',
  selTasks: new Set<number>(),
  scopeData: null as ScopeView | null,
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

export async function boot() {
  const d = await api.boot()
  S.batches = d.batches; S.settings = d.settings; S.notes = d.notes; S.lib = d.lib
  S.models = d.models; S.combos = d.combos || []; S.comfy = d.comfy
  // 当前批次属于创作工作台状态：记住上次选择，刷新/重启后不跳走
  const savedBatch = Number(localStorage.getItem('ks_batch') || 0)
  const keep = d.batches.some(b => b.id === savedBatch) ? savedBatch : 0
  S.batch = keep || d.batches[0]?.id || 0
  S.stat = d.state
  S.ready = true
  await refresh()
  say(`就绪：${S.batches.length} 个批次 / ${S.lib.length} 个 LoRA`)
}

export async function onSelectionChanged() {
  if (S.scope === 'task' && !S.selTasks.size) S.scope = 'batch'
  await loadScope()
}

export async function refresh() {
  if (!S.batch) return
  const [t, im] = await Promise.all([api.tasks(S.batch), api.images(S.batch, { scope: S.viewScope })])
  S.tasks = t.items; S.images = im.items
  await pullState()
}

export async function pullState() {
  try { S.stat = await api.state(S.batch) } catch { /* 离线时忽略 */ }
}

export async function loadScope() {
  try {
    S.scopeData = await api.scope(S.batch, [...S.selTasks])
  } catch (e) { S.scopeData = null }
}

/** 按当前作用域写入参数：全局 / 批次 / 选中任务（锁定） */
/** 写参数：尊重作用域；若当前是全局但该字段已被批次覆盖，则写到批次层（否则用户看不到变化） */
export async function writeSetting(k: string, v: any) {
  try {
    const r = await api.setParam(k, v, {
      scope: S.scope, batch: S.batch, ids: [...S.selTasks],
    })
    if (r.layer === 'global') (S.settings as any)[k] = v
    await loadScope()
    if (r.layer === 'batch' && S.scope === 'global') {
      say(`「${k}」已写入批次覆盖（该字段当前由批次覆盖）`)
    }
  } catch (e: any) { say('写入参数失败：' + e.message) }
}

export async function setSetting(k: string, v: any) {
  S.settings[k] = v
  try { await api.settings({ [k]: v }) } catch (e: any) { say('保存设置失败：' + e.message) }
}

export function toggleSel(id: number) {
  S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id)
}
