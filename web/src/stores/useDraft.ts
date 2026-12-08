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
  error: '',
  /** 需要用户确认才覆盖的载入内容 */
  pendingFill: null as null | { prompt: string; neg: string; label: string; origin: any },
})

const past: Snapshot[] = []
const future: Snapshot[] = []
const snap = (): Snapshot => ({ prompt: D.prompt, neg: D.neg })

let coalesceTimer: number | undefined
let lastPushed = ''
function remember() {
  const current = JSON.stringify(snap())
  if (current === lastPushed) return
  past.push(snap())
  if (past.length > HISTORY_MAX) past.shift()
  lastPushed = current
  future.length = 0
}

export const canUndo = () => past.length > 0
export const canRedo = () => future.length > 0

export function undo() {
  const prev = past.pop()
  if (!prev) return
  future.push(snap())
  D.prompt = prev.prompt
  D.neg = prev.neg
  lastPushed = JSON.stringify(prev)
  syncNegMode()
}

export function redo() {
  const next = future.pop()
  if (!next) return
  past.push(snap())
  D.prompt = next.prompt
  D.neg = next.neg
  lastPushed = JSON.stringify(next)
  syncNegMode()
}

/** 输入停顿 600ms 归并成一步，避免每个字符都占一层撤销 */
watch(() => JSON.stringify(snap()), (value, previous) => {
  if (value === previous) return
  if (coalesceTimer) clearTimeout(coalesceTimer)
  const before = previous ? JSON.parse(previous) as Snapshot : null
  coalesceTimer = window.setTimeout(() => {
    if (before && JSON.stringify(before) !== value) {
      past.push(before)
      if (past.length > HISTORY_MAX) past.shift()
      future.length = 0
    }
    lastPushed = value
    saveDraft()
  }, 600)
}, { flush: 'sync' })

function syncNegMode() {
  if (D.negMode === 'off') D.negMode = D.neg.trim() ? 'custom' : 'inherit'
  else if (D.negMode === 'inherit' && D.neg.trim()) D.negMode = 'custom'
}

const draftKey = (batch: number) => `ks_draft_${batch}`

export function loadDraft(batch: number) {
  if (batch) remember()
  D.batch = batch
  D.error = ''
  D.pendingFill = null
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
  }
  lastPushed = JSON.stringify(snap())
  past.length = 0
  future.length = 0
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
export function requestFill(prompt: string, neg: string, label: string, origin: any = null) {
  const same = D.prompt === prompt && D.neg === (neg || '')
  if (!same && (D.prompt.trim() || D.neg.trim())) {
    D.pendingFill = { prompt, neg: neg || '', label, origin }
    return false
  }
  applyFill(prompt, neg, origin)
  return true
}

export function applyFill(prompt: string, neg: string, origin: any = null) {
  remember()
  D.prompt = prompt
  D.neg = neg || ''
  D.negMode = D.neg ? 'custom' : 'inherit'
  D.source = origin
  syncNegMode()
  saveDraft()
}

export function confirmFill() {
  const p = D.pendingFill
  if (!p) return
  D.pendingFill = null
  applyFill(p.prompt, p.neg, p.origin)
  say(`已载入${p.label ? '「' + p.label + '」' : ''}，确认参数后生成`)
}

export function clearDraft() {
  remember()
  D.prompt = ''
  D.neg = ''
  D.negMode = 'inherit'
  D.source = null
  saveDraft()
  say('已清空草稿')
}

/* ---------------- 参数写入：提交前必须全部落库 ---------------- */
export const paramWrite = reactive({ saving: '', error: '' })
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
      if (S.batch === batch) paramWrite.error = ''
      if (S.batch === batch) await loadScope()
    } catch (e: any) {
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
  return !paramWrite.error
}

/** 一次提交的生效参数，用于在提交前把「界面显示」和「实际写入」对齐 */
export const ratioNow = computed(() => String(S.scopeData?.effective?.ratio || S.settings.ratio || '2:3'))
export const pendingCount = computed(() => S.tasks.filter(t => t.status === 'pending' || t.status === 'draft').length)
export const queueMode = computed(() => String(S.stat.mode || 'idle'))
export const generating = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(queueMode.value))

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
  if (!S.batch) { D.error = '请先在作品画廊新建或选择批次'; return false }
  if (!D.prompt.trim()) { D.error = '先写提示词'; return false }
  if (!Number.isInteger(D.count) || D.count < 1 || D.count > 32) { D.error = '张数须为 1 到 32 的整数'; return false }
  if (D.seedMode === 'fixed' && !(Number.isInteger(Number(D.seed)) && Number(D.seed) >= 0)) {
    D.error = '固定 Seed 须为 0 或正整数'; return false
  }
  const batch = S.batch
  D.busy = true
  D.error = ''
  try {
    if (!(await settleParams())) {
      D.error = paramWrite.error || '批次参数还没保存成功，请重试后再生成'
      return false
    }
    const result = await api.compose(batch, D.prompt, D.neg, D.count, ratioNow.value, S.scope,
      D.source, [], front, {
        start,
        seed: D.seedMode === 'fixed' ? Number(D.seed) : null,
        negDisabled: D.negMode === 'off',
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
