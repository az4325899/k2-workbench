// 创作草稿与提交：左侧编辑、右侧生成按钮共用同一份状态，避免两处副本互相覆盖。
import { computed, reactive, shallowReactive, shallowRef, watch } from 'vue'
import { S, say, refresh, loadScope, type LoraMount } from './useApp'
import { api } from '../api'

export type NegMode = 'inherit' | 'custom' | 'off'
export type SeedMode = 'random' | 'fixed'

type Snapshot = { prompt: string; neg: string; negMode: NegMode; source: typeof D.source }

const HISTORY_MAX = 80

export const D = reactive({
  prompt: '',
  neg: '',
  negMode: 'inherit' as NegMode,
  seedMode: 'random' as SeedMode,
  seed: '' as number | '',
  count: 1,
  source: null as any,
  batch: 0,
  savedAt: 0,
  dirty: false,
  storageError: '',
  busy: false,
  loadingFill: false,
  error: '',
  /** 需要用户确认才覆盖的载入内容；after 在确认后才执行（例如写批次参数） */
  pendingFill: null as null | {
    prompt: string; neg: string; label: string; origin: any
    after?: () => Promise<void>
    onFilled?: () => void
  },
})

const past = shallowReactive<Snapshot[]>([])
const future = shallowReactive<Snapshot[]>([])
let pendingBefore: Snapshot | null = null
let coalesceTimer: number | undefined
/** 撤销/重做/载入时不要把手动赋值当成新输入，否则会清空 future 并再次进入历史 */
let muteWatch = false
function assignSnapshot(prompt: string, neg: string) {
  muteWatch = true
  D.prompt = prompt
  D.neg = neg
  queueMicrotask(() => { muteWatch = false })
}

const snap = (): Snapshot => ({ prompt: D.prompt, neg: D.neg, negMode: D.negMode, source: D.source })

function pushPast(value: Snapshot) {
  if (past.length && JSON.stringify(past[past.length - 1]) === JSON.stringify(value)) return
  past.push(value)
  if (past.length > HISTORY_MAX) past.shift()
  future.length = 0
}

/** 把还没归并的最后一段输入立刻记成一步，保证撤销不丢最后一个字符 */
function flushHistory() {
  if (coalesceTimer) { clearTimeout(coalesceTimer); coalesceTimer = undefined }
  if (pendingBefore) {
    if (JSON.stringify(pendingBefore) !== JSON.stringify(snap())) pushPast(pendingBefore)
    pendingBefore = null
  }
}

export const canUndo = () => past.length > 0 || D.dirty
export const canRedo = () => future.length > 0

function restoreHistory(value: Snapshot) {
  assignSnapshot(value.prompt, value.neg)
  D.negMode = value.negMode
  D.source = value.source
  saveDraft()
}

export function undo() {
  flushHistory()
  const prev = past.pop()
  if (!prev) return
  future.push(snap())
  restoreHistory(prev)
}

export function redo() {
  if (coalesceTimer) { clearTimeout(coalesceTimer); coalesceTimer = undefined }
  pendingBefore = null
  const next = future.pop()
  if (!next) return
  past.push(snap())
  restoreHistory(next)
}

/** 输入停顿 600ms 归并成一步，避免每个字符都占一层撤销 */
watch(() => JSON.stringify(snap()), (value, previous) => {
  if (muteWatch || value === previous) return
  D.dirty = true
  future.length = 0
  if (!pendingBefore && previous) pendingBefore = JSON.parse(previous) as Snapshot
  if (coalesceTimer) clearTimeout(coalesceTimer)
  coalesceTimer = window.setTimeout(() => {
    if (pendingBefore && JSON.stringify(pendingBefore) !== value) pushPast(pendingBefore)
    pendingBefore = null
    saveDraft()
  }, 600)
}, { flush: 'sync' })

const draftKey = (batch: number) => `ks_draft_${batch}`
let draftRevision = 0

export function flushDraft() {
  if (!pendingBefore) return
  flushHistory()
  saveDraft()
}

export function draftForBatch(batch: number) {
  if (D.batch === batch) return D
  try {
    return JSON.parse(localStorage.getItem(draftKey(batch)) || 'null') as Pick<typeof D, 'prompt' | 'neg' | 'negMode' | 'seedMode' | 'seed'> | null
  } catch { return null }
}

export function loadDraft(batch: number) {
  draftRevision++
  // 切批前先把旧批次的最新输入落盘：600ms 归并窗口内切走也不会丢尾稿
  if (D.batch && D.batch !== batch) {
    if (coalesceTimer) { clearTimeout(coalesceTimer); coalesceTimer = undefined }
    pendingBefore = null
    saveDraft()
  }
  D.batch = batch
  D.dirty = false
  D.storageError = ''
  D.error = ''
  D.pendingFill = null
  paramWrite.failed = []
  paramWrite.error = ''
  muteWatch = true
  try {
    const raw = JSON.parse(localStorage.getItem(draftKey(batch)) || 'null')
    D.prompt = raw?.prompt || ''
    D.neg = raw?.neg || ''
    D.negMode = ['inherit', 'custom', 'off'].includes(raw?.negMode) ? raw.negMode : (D.neg ? 'custom' : 'inherit')
    D.seedMode = raw?.seedMode === 'fixed' ? 'fixed' : 'random'
    D.seed = Number.isFinite(raw?.seed) && raw?.seed !== '' ? Number(raw.seed) : ''
    D.count = Math.min(32, Math.max(1, Number(raw?.count) || 1))
    D.source = raw?.source || null
    D.savedAt = Number(raw?.savedAt) || 0
  } catch {
    D.prompt = ''; D.neg = ''; D.negMode = 'inherit'; D.count = 1; D.source = null
    D.seed = ''; D.seedMode = 'random'; D.savedAt = 0
    D.storageError = '读取本批次草稿失败'
  } finally {
    muteWatch = false
  }
  past.length = 0
  future.length = 0
  pendingBefore = null
}

export function saveDraft() {
  if (!D.batch) return
  const savedAt = Date.now()
  try {
    localStorage.setItem(draftKey(D.batch), JSON.stringify({
      prompt: D.prompt, neg: D.neg, negMode: D.negMode, seedMode: D.seedMode,
      seed: D.seed, count: D.count, source: D.source, savedAt,
    }))
    D.savedAt = savedAt
    D.dirty = false
    D.storageError = ''
  } catch {
    D.storageError = '浏览器未能保存草稿，请先复制提示词再离开'
  }
}

watch([() => D.negMode, () => D.count, () => D.seedMode, () => D.seed, () => D.source], saveDraft)

/** 载入外部内容：当前有草稿时先请求确认，不静默覆盖 */
export function requestFill(
  prompt: string, neg: string, label: string, origin: any = null,
  after?: () => Promise<void>, onFilled?: () => void, alwaysConfirm = false,
) {
  const same = D.prompt === prompt && D.neg === (neg || '')
  if (alwaysConfirm || !same && (D.prompt.trim() || D.neg.trim())) {
    D.pendingFill = { prompt, neg: neg || '', label, origin, after, onFilled }
    return false
  }
  D.pendingFill = null
  applyFill(prompt, neg, origin)
  onFilled?.()
  return true
}

export function applyFill(prompt: string, neg: string, origin: any = null) {
  flushHistory()
  const before = snap()
  assignSnapshot(prompt, neg || '')
  D.negMode = D.neg ? 'custom' : 'inherit'
  D.source = origin
  if (JSON.stringify(before) !== JSON.stringify(snap())) pushPast(before)
  saveDraft()
}

export async function confirmFill() {
  const p = D.pendingFill
  if (!p || D.loadingFill) return
  const batch = D.batch
  const revision = draftRevision
  const isCurrent = () => S.ws === 'work' && S.batch === batch && draftRevision === revision
  D.loadingFill = true
  D.pendingFill = null
  try {
    if (p.after) await p.after()
    if (!isCurrent()) return
    applyFill(p.prompt, p.neg, p.origin)
    p.onFilled?.()
    say(`已载入${p.label ? '「' + p.label + '」' : ''}，确认参数后生成`)
  } catch (e: any) {
    if (isCurrent() && !D.pendingFill) D.pendingFill = p
    say('载入失败：' + (e?.message || e))
  } finally {
    D.loadingFill = false
  }
}

export function clearDraft() {
  flushHistory()
  const before = snap()
  assignSnapshot('', '')
  D.negMode = 'inherit'
  D.source = null
  if (JSON.stringify(before) !== JSON.stringify(snap())) pushPast(before)
  saveDraft()
  say('已清空草稿')
}

/* ---------------- 参数写入：提交前必须全部落库 ---------------- */
export const paramWrite = reactive({ saving: '', error: '', failed: [] as string[] })
const inflight = new Set<Promise<void>>()

// 卡片和计数共用最后一次提交的列表。只在原作用域内覆盖较早的回包，落库或失败后交还给服务端。
const pendingFixed = shallowRef<{ rows: LoraMount[]; current: () => boolean }>()
export const fixedLoras = computed<LoraMount[]>(() => {
  const edit = pendingFixed.value
  return edit?.current() ? edit.rows : S.scopeData?.effective.loraFixed ?? []
})

export async function saveParam(key: string, value: any, success?: string) {
  if (!S.batch) { say('先选择用于创作的批次'); return }
  if (typeof value === 'number' && !Number.isFinite(value)) return
  if (S.scope === 'task' && !S.selTasks.size) { say('切到「任务」作用域并勾选任务后，才能改单任务参数'); return }
  const target = { scope: S.scope, batch: S.batch, ids: [...S.selTasks] }
  const current = () => target.batch === S.batch && target.scope === S.scope &&
    (target.scope !== 'task' || (target.ids.length === S.selTasks.size && target.ids.every(id => S.selTasks.has(id))))
  const payload = JSON.parse(JSON.stringify({ value }))
  const edit = key === 'loraFixed' ? { rows: payload.value, current } : undefined
  if (edit) pendingFixed.value = edit
  paramWrite.saving = key
  // 批次覆盖按整份 JSON 保存。串行写入，避免快速改两项时旧请求覆盖新值。
  const job = Promise.allSettled([...inflight]).then(async () => {
    try {
      // 恢复继承也必须排进同一队列；不能在清除覆盖尚未返回时按旧隐私状态生成。
      if (key === 'stripMetadata' && target.scope === 'task') {
        const result = await api.taskOverrides(target.ids, { [key]: payload.value })
        if (result.count !== target.ids.length) throw new Error('任务选择已变更，请重新选择')
      } else if (key === 'stripMetadata' && target.scope === 'batch' && payload.value === null) {
        await api.batchOverrides(target.batch, { [key]: null })
      } else {
        const result = await api.setParam(key, payload.value, target)
        if (key === 'stripMetadata' && result.layer === 'global') S.settings[key] = result.effective
      }
      if (!current()) return
      paramWrite.failed = paramWrite.failed.filter(item => item !== key)
      if (!paramWrite.failed.length) paramWrite.error = ''
      await loadScope()
      if (success && current() && S.scopeData && (!edit || pendingFixed.value === edit)) say(success)
    } catch (e: any) {
      if (!current()) return say(`批次 #${target.batch} 的参数「${key}」保存失败`)
      if (!paramWrite.failed.includes(key)) paramWrite.failed.push(key)
      paramWrite.error = `参数「${key}」保存失败：${e.message}`
      say(paramWrite.error)
    }
  })
  inflight.add(job)
  try { await job } finally {
    if (edit && pendingFixed.value === edit) pendingFixed.value = undefined
    inflight.delete(job)
    if (!inflight.size) paramWrite.saving = ''
  }
}

export async function settleParams() {
  while (inflight.size) await Promise.allSettled([...inflight])
  return !paramWrite.failed.length && !paramWrite.error
}

/** 一次提交的生效参数，用于在提交前把「界面显示」和「实际写入」对齐 */
export const ratioNow = computed(() => String(S.scopeData?.effective?.ratio || S.settings.ratio || '2:3'))
export const pendingCount = computed(() => S.tasks.filter(t => t.status === 'pending').length)
export const queueMode = computed(() => String(S.stat.mode || 'idle'))
export const generating = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(queueMode.value))

export const draftBlockReason = computed(() => {
  if (D.loadingFill) return '正在载入复用内容'
  if (D.pendingFill) return '请先替换草稿或保留当前'
  if (S.handoff && (S.handoff.batch === undefined || S.handoff.batch === S.batch)) return '请在顶部应用或丢弃待复用内容'
  if (S.batch && !S.scopeData) return '等待本批次参数加载'
  return ''
})

/** 主按钮的真实行为说明：不同队列状态下文案必须与实际动作一致 */
export const primaryAction = computed(() => {
  const n = D.count
  if (S.stateError) return { label: '状态不可用', hint: '等服务恢复后再生成' }
  if (queueMode.value === 'paused') return { label: `生成 ${n} 张（并继续派发）`, hint: '队列已暂停，生成会同时恢复派发' }
  if (['running', 'stopping', 'draining'].includes(queueMode.value)) return { label: `追加 ${n} 张`, hint: '当前这张跑完后按顺序生成' }
  return { label: `生成 ${n} 张`, hint: '队列空闲，提交后立即开始' }
})

export async function submit(front = false, start = true) {
  if (D.busy) return false
  if (draftBlockReason.value) { D.error = draftBlockReason.value; return false }
  if (!S.batch) { D.error = '请先在工作台顶部新建或选择批次'; return false }
  if (D.seedMode === 'fixed' && D.seed === '') { D.error = '请输入固定 Seed，或切回每张随机'; return false }
  if (!D.prompt.trim()) { D.error = '先写提示词'; return false }
  if (!Number.isInteger(D.count) || D.count < 1 || D.count > 32) { D.error = '张数须为 1 到 32 的整数'; return false }
  const fixedSeed = D.seedMode === 'fixed'
    ? (D.seed === '' ? null : Number(D.seed))
    : null
  if (fixedSeed !== null && !(Number.isInteger(fixedSeed) && fixedSeed >= 0)) {
    D.error = '固定 Seed 须为 0 或正整数'; return false
  }
  // 提交开始时锁定目标批次与草稿：等待参数写入期间切批，不能把这张投到别的批次
  const batch = S.batch
  const draft = {
    prompt: D.prompt, neg: D.neg, count: D.count,
    seed: fixedSeed, negDisabled: D.negMode === 'off', source: D.source,
  }
  const scope = S.scope
  const ids = [...S.selTasks]
  const revision = draftRevision
  D.busy = true
  D.error = ''
  try {
    if (!(await settleParams())) {
      D.error = paramWrite.error || '批次参数还没保存成功，请重试后再生成'
      return false
    }
    if (S.batch !== batch || revision !== draftRevision || S.scope !== scope || S.ws !== 'work' || draftBlockReason.value) {
      say('配置或目标批次已变化，未提交任务')
      return false
    }
    if (S.scopeData?.mixed?.includes('stripMetadata')) {
      D.error = '所选任务的配方混淆设置不同，请统一后再生成'
      return false
    }
    const result = await api.compose(batch, draft.prompt, draft.neg, draft.count, ratioNow.value, scope,
      draft.source, ids, front, {
        start,
        stripMetadata: S.scopeData?.effective.stripMetadata,
        seed: draft.seed,
        negDisabled: draft.negDisabled,
      })
    if (!result.ok || result.error) {
      D.error = `已创建 ${result.count ?? 0} 个任务，入队失败：${result.error || '请检查队列状态'}`
      return false
    }
    const message = !start
      ? `已加入队列 ${result.count} 张（不会自动开始）`
      : front
        ? `已插队 ${result.count} 张：当前这张跑完就轮到它`
        : result.appended
          ? `已追加 ${result.count} 个任务`
          : `已创建 ${result.count} 个任务并开始队列`
    say(message + (result.warn ? `。${result.warn}` : ''))
    return true
  } catch (error) {
    D.error = '提交失败：' + (error as Error).message
    return false
  } finally {
    if (S.batch === batch) await refresh()
    D.busy = false
  }
}
