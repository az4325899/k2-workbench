// 创作草稿与提交：左侧编辑、右侧生成按钮共用同一份状态，避免两处副本互相覆盖。
import { computed, reactive, watch } from 'vue'
import { S, say, refresh, loadScope } from './useApp'
import { api } from '../api'

export type NegMode = 'inherit' | 'custom' | 'off'
export type SeedMode = 'random' | 'fixed'

type Snapshot = { prompt: string; neg: string }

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

const past: Snapshot[] = []
const future: Snapshot[] = []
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

const snap = (): Snapshot => ({ prompt: D.prompt, neg: D.neg })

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

export const canUndo = () => past.length > 0 || !!pendingBefore
export const canRedo = () => future.length > 0

function restoreHistory(value: Snapshot) {
  const restoredNegative = D.neg !== value.neg && value.neg.trim().length > 0
  assignSnapshot(value.prompt, value.neg)
  // 文字历史不会撤销用户显式选择的「禁用」。恢复了反向文字时才需要切到自定义。
  if (D.negMode === 'inherit' && restoredNegative) D.negMode = 'custom'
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
  } finally {
    muteWatch = false
  }
  past.length = 0
  future.length = 0
  pendingBefore = null
}

export function saveDraft() {
  if (!D.batch) return
  D.savedAt = Date.now()
  try {
    localStorage.setItem(draftKey(D.batch), JSON.stringify({
      prompt: D.prompt, neg: D.neg, negMode: D.negMode, seedMode: D.seedMode,
      seed: D.seed, count: D.count, source: D.source, savedAt: D.savedAt,
    }))
  } catch { /* 本地存储不可用时仍可编辑，只是不自动保存 */ }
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

export async function saveParam(key: string, value: any) {
  if (!S.batch) { say('先选择用于创作的批次'); return }
  if (typeof value === 'number' && !Number.isFinite(value)) return
  if (S.scope === 'task' && !S.selTasks.size) { say('切到「任务」作用域并勾选任务后，才能改单任务参数'); return }
  const batch = S.batch
  paramWrite.saving = key
  const job = (async () => {
    try {
      await api.setParam(key, value, { scope: S.scope, batch, ids: [...S.selTasks] })
      paramWrite.failed = paramWrite.failed.filter(item => item !== key)
      if (!paramWrite.failed.length) paramWrite.error = ''
      if (S.batch === batch) await loadScope()
    } catch (e: any) {
      if (!paramWrite.failed.includes(key)) paramWrite.failed.push(key)
      paramWrite.error = `参数「${key}」保存失败：${e.message}`
      say(paramWrite.error)
    }
  })()
  inflight.add(job)
  try { await job } finally {
    inflight.delete(job)
    if (paramWrite.saving === key) paramWrite.saving = ''
  }
}

async function settleParams() {
  while (inflight.size) await Promise.allSettled([...inflight])
  return !paramWrite.failed.length && !paramWrite.error
}

/** 一次提交的生效参数，用于在提交前把「界面显示」和「实际写入」对齐 */
export const ratioNow = computed(() => String(S.scopeData?.effective?.ratio || S.settings.ratio || '2:3'))
export const pendingCount = computed(() => S.tasks.filter(t => t.status === 'pending' || t.status === 'draft').length)
export const queueMode = computed(() => String(S.stat.mode || 'idle'))
export const generating = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(queueMode.value))

export const draftBlockReason = computed(() => {
  if (D.loadingFill) return '正在载入复用内容'
  if (D.pendingFill) return '请先替换草稿或保留当前'
  if (S.handoff?.prompt !== undefined) return '请先处理画廊或矩阵送来的提示词'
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
  if (!S.batch) { D.error = '请先在作品画廊新建或选择批次'; return false }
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
  const ratio = ratioNow.value
  D.busy = true
  D.error = ''
  try {
    if (!(await settleParams())) {
      D.error = paramWrite.error || '批次参数还没保存成功，请重试后再生成'
      return false
    }
    if (S.batch !== batch) {
      D.error = '目标批次已切换，本次没有提交；请在新批次重新点生成'
      return false
    }
    const result = await api.compose(batch, draft.prompt, draft.neg, draft.count, ratio, scope,
      draft.source, ids, front, {
        start,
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
