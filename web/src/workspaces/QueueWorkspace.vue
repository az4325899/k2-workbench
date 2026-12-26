<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { S, say, refresh, pullState, onSelectionChanged } from '../stores/useApp'
import { settleParams } from '../stores/useDraft'
import { api, j, type RunResult, type Task } from '../api'
import { useDialogFocus } from '../stores/useDialog'

const batchFilter = ref(0)
const filter = ref('all')
const batchNames = computed(() => new Map(S.batches.map(b => [b.id, b.name])))
const batchName = (id: number) => batchNames.value.get(id) || `批次 #${id}`
type Selection = Pick<Task, 'id' | 'batch_id' | 'status' | 'priority'>
type TaskPage = {
  page: number; pages: number; total: number; pageSize: number
  counts: Record<string, number>; retryBatch: number | null; saveBatches: number[]
  items: Task[]; versions: Record<number, string>; order: number[]; selected: Selection[]
}
const shown = ref<Task[]>([])
const selection = ref(new Map<number, Selection>())
const page = ref(1)
const pages = ref(1)
const total = ref(0)
const pageSize = ref(100)
const counts = ref<Record<string, number>>({})
const retryBatch = ref<number | null>(null)
const saveBatches = ref<number[]>([])
let versions: Record<number, string> = {}
let debounce: number | undefined
const detailId = ref(0)
const detailPanel = ref<HTMLElement>()
const detailTask = computed(() => detailId.value ? shown.value.find(t => t.id === detailId.value) : undefined)
const detailPrompt = ref('')
const detailError = ref('')
const detailLoading = ref(false)
useDialogFocus(computed(() => !!detailTask.value), detailPanel, () => { detailId.value = 0 })
watch(detailId, async (id, _, cleanup) => {
  if (!id) return
  let current = true
  cleanup(() => { current = false })
  detailPrompt.value = detailError.value = ''
  detailLoading.value = true
  try {
    const { task } = await api.taskDetail(id)
    if (current) detailPrompt.value = task.prompt || ''
  } catch (error) {
    if (current) detailError.value = (error as Error).message
  } finally { if (current) detailLoading.value = false }
})
function taskAction(action: (task: Task) => void) {
  const task = detailTask.value
  detailId.value = 0
  if (task) action(task)
}
const loaded = ref(false)
const loading = ref(false)
const loadError = ref('')
const result = ref<{ text: string; error: boolean } | null>(null)
const busy = ref(false)
const showLog = ref(false)
const logs = ref<any[]>([])
const logError = ref('')
const logLoading = ref(false)
let request = 0
let listRequest: AbortController | undefined
let timer: number | undefined
let reloadPending = false
const STATUS_TEXT: Record<string, string> = {
  draft: '草稿', pending: '等待', submitting: '提交中', submitted: '已提交',
  running: '生成中', saving: '保存中', completed: '完成', failed: '失败',
  interrupted: '中断', save_failed: '待补存', cancelled: '已取消',
  recovery_required: '需人工确认', unknown: '未知',
}
const stText = (v: string) => STATUS_TEXT[v] || v

const ACTIVE = new Set(['submitting', 'submitted', 'running', 'saving'])
const repairable = (t: Selection) => ['draft', 'pending', 'failed', 'interrupted', 'cancelled'].includes(t.status)
const retryable = (t: Selection) => ['failed', 'interrupted'].includes(t.status)
const cancellable = (t: Selection) => ['pending', 'draft', 'running', 'submitted'].includes(t.status)
const deletable = (t: Selection) => !ACTIVE.has(t.status)
const selectable = (t: Selection) => !['submitting', 'saving'].includes(t.status)
const running = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(S.stat.mode))
const filters = [
  { key: 'all', label: '全部任务' },
  { key: 'needs_fix', label: '待修正' },
  { key: 'issues', label: '异常' },
  { key: 'active', label: '执行中' },
  ...['draft', 'pending', 'failed', 'interrupted', 'save_failed', 'recovery_required', 'completed', 'cancelled']
    .map(key => ({ key, label: stText(key) })),
]
const primaryKeys = ['all', 'pending', 'active', 'issues', 'completed', 'cancelled']
const primaryFilters = primaryKeys.map(key => filters.find(f => f.key === key)!)
const secondaryFilters = filters.filter(f => !primaryKeys.includes(f.key))
const chosen = computed(() => filters.find(f => f.key === filter.value) || filters[0]!)
const priorityOf = (t: Selection) => t.priority || 0
const priorityAvailable = computed(() => shown.value[0]?.priority !== undefined)
const priorityTitle = computed(() => priorityAvailable.value
  ? '等待任务优先派发，当前正在生成的任务继续执行'
  : '重启 Studio 加载新版后端后可用')
const search = ref('')
const selected = computed(() => [...S.selTasks].map(id => selection.value.get(id))
  .filter((t): t is Selection => !!t && selectable(t)))
const selectedRepair = computed(() => selected.value.filter(repairable))
const selectedCancel = computed(() => selected.value.filter(cancellable))
const selectedDelete = computed(() => selected.value.filter(deletable))
const retryCount = computed(() => (counts.value.failed || 0) + (counts.value.interrupted || 0))
const pendingTasks = computed(() => selected.value.filter(t => t.status === 'pending'))
function singleBatch(tasks: Selection[]) {
  const first = tasks[0]?.batch_id
  return first && tasks.every(task => task.batch_id === first) ? first : undefined
}
const pendingBatch = computed(() => singleBatch(pendingTasks.value))
const canClearPriority = computed(() => pendingTasks.value.some(task => priorityOf(task) > 0))
const shownSelectable = computed(() => shown.value.filter(selectable))
const allShownSelected = computed(() => shownSelectable.value.length > 0 && shownSelectable.value.every(t => S.selTasks.has(t.id)))

/* ---------------- 虚拟滚动：只渲染可视行，表格上千条也不卡 ---------------- */
const rowHeight = ref(40)
const headHeight = ref(36)
const rowProbe = ref<HTMLElement>()
const headProbe = ref<HTMLElement>()
let sizeObserver: ResizeObserver | undefined
onMounted(() => {
  sizeObserver = new ResizeObserver(entries => {
    for (const entry of entries) {
      const h = entry.borderBoxSize[0]?.blockSize || entry.contentRect.height
      if (h > 0) (entry.target === rowProbe.value ? rowHeight : headHeight).value = h
    }
  })
  if (rowProbe.value) sizeObserver.observe(rowProbe.value)
  if (headProbe.value) sizeObserver.observe(headProbe.value)
})
onUnmounted(() => sizeObserver?.disconnect())
const OVERSCAN = 8
const bodyEl = ref<HTMLElement>()
const scrollTop = ref(0)
const viewH = ref(0)

const range = computed(() => {
  const total = shown.value.length
  if (!viewH.value) return { start: 0, end: Math.min(total, 40) }
  const top = Math.max(0, scrollTop.value - headHeight.value)
  const page = Math.ceil(viewH.value / rowHeight.value)
  const start = Math.max(0, Math.min(total - page, Math.floor(top / rowHeight.value)) - OVERSCAN)
  const end = Math.min(total, start + page + OVERSCAN * 2)
  return { start, end }
})
const visible = computed(() => shown.value.slice(range.value.start, range.value.end))

function onBodyScroll(e: Event) {
  scrollTop.value = (e.target as HTMLElement).scrollTop
}
function resetScroll() {
  scrollTop.value = 0
  if (bodyEl.value) bodyEl.value.scrollTop = 0
}

async function loadLog() {
  logLoading.value = true
  logError.value = ''
  try { logs.value = (await api.genLog(300)).items }
  catch (e) { logError.value = (e as Error).message }
  finally { logLoading.value = false }
}

function taskParams() {
  return new URLSearchParams({ batch: String(batchFilter.value), status: chosen.value.key, q: search.value.trim() })
}

async function load(force = false, desiredPage = page.value) {
  const batch = batchFilter.value
  if (loading.value && !force) return
  window.clearTimeout(debounce)
  const rid = ++request
  listRequest?.abort()
  const controller = new AbortController()
  listRequest = controller
  loading.value = true
  try {
    const params = taskParams()
    params.set('page', String(desiredPage))
    const selectedIds = [...S.selTasks]
    const cache = loaded.value || selectedIds.length ? { known: versions, selected: selectedIds } : undefined
    const t = await j<TaskPage>('/api/tasks/page?' + params, cache, controller.signal)
    if (rid !== request || batch !== batchFilter.value) return
    const byId = new Map(shown.value.map(row => [row.id, row]))
    for (const item of t.items) byId.set(item.id, item)
    const rows = t.order.map(id => byId.get(id)!)
    if (rows.some(row => !row)) throw new Error('任务列表已变化，请刷新')
    if (t.page !== page.value) resetScroll()
    page.value = t.page
    pages.value = t.pages
    total.value = t.total
    pageSize.value = t.pageSize
    counts.value = t.counts
    retryBatch.value = t.retryBatch
    saveBatches.value = t.saveBatches
    versions = t.versions
    if (rows.length !== shown.value.length || rows.some((row, i) => shown.value[i] !== row)) shown.value = rows
    if (detailId.value && !detailTask.value) detailId.value = 0
    loaded.value = true
    loadError.value = ''
    // 只核验发出请求时已勾选的项，不能清掉响应到达前刚勾选的项。
    const valid = new Map(t.selected.map(row => [row.id, row]))
    let changed = false
    for (const id of selectedIds) {
      if (!S.selTasks.has(id)) continue
      const row = valid.get(id)
      if (row) selection.value.set(id, row)
      else { selection.value.delete(id); S.selTasks.delete(id); changed = true }
    }
    if (changed) void onSelectionChanged()
  } catch (e) {
    if (rid === request && batch === batchFilter.value) loadError.value = (e as Error).message
  } finally {
    if (rid === request) {
      loading.value = false
      listRequest = undefined
      if (reloadPending) refreshVisible()
    }
  }
}

function refreshVisible() {
  if (document.hidden || busy.value) return
  reloadPending = loading.value
  if (!loading.value) void load()
}
watch(() => [S.stat.current, S.stat.mode, JSON.stringify(S.stat.counts), JSON.stringify(S.stat.run_counts)].join(':'), refreshVisible)

watch(() => S.queueTarget, target => {
  if (!target) return
  batchFilter.value = target.batch
  filter.value = target.filter
  S.queueTarget = null
}, { immediate: true })
watch([filter, batchFilter, search], (_, old) => {
  ++request
  listRequest?.abort()
  window.clearTimeout(debounce)
  resetScroll()
  shown.value = []
  versions = {}
  page.value = pages.value = 1
  total.value = 0
  counts.value = {}
  retryBatch.value = null
  saveBatches.value = []
  loaded.value = false
  loading.value = true
  reloadPending = false
  loadError.value = ''
  if (old[1] !== batchFilter.value) result.value = null
  if (S.selTasks.size) clearSelection()
  if (old.length && old[2] !== search.value) debounce = window.setTimeout(() => { void load(true) }, 200)
  else void load(true)
}, { immediate: true })

function goPage(n: number) {
  if (!Number.isFinite(n) || busy.value || loading.value) return
  const next = Math.min(pages.value, Math.max(1, Math.floor(n)))
  if (next === page.value) return
  void load(true, next)
}
function jumpPage(event: Event) {
  const input = event.target as HTMLInputElement
  goPage(input.valueAsNumber)
  input.value = String(page.value)
}
let ro: ResizeObserver | undefined
onMounted(() => {
  timer = window.setInterval(refreshVisible, 30000)
  document.addEventListener('visibilitychange', refreshVisible)
  if (bodyEl.value) {
    viewH.value = bodyEl.value.clientHeight
    ro = new ResizeObserver(() => { if (bodyEl.value) viewH.value = bodyEl.value.clientHeight })
    ro.observe(bodyEl.value)
  }
})
onUnmounted(() => {
  request++
  window.clearTimeout(debounce)
  listRequest?.abort()
  document.removeEventListener('visibilitychange', refreshVisible)
  window.clearInterval(timer)
  ro?.disconnect()
  if (S.selTasks.size) clearSelection()
})

function clearSelection() {
  S.selTasks.clear()
  selection.value.clear()
  void onSelectionChanged()
}

function choose(t: Selection, on: boolean) {
  if (on) { S.selTasks.add(t.id); selection.value.set(t.id, t) }
  else { S.selTasks.delete(t.id); selection.value.delete(t.id) }
}

function toggle(task: Task) {
  choose(task, !S.selTasks.has(task.id))
  void onSelectionChanged()
}
function toggleAllShown() {
  const on = !allShownSelected.value
  for (const t of shownSelectable.value) choose(t, on)
  void onSelectionChanged()
}

async function selectMatches() {
  const params = taskParams()
  const before = request
  busy.value = true
  try {
    const { items } = await j<{ items: Selection[] }>('/api/tasks/selection?' + params)
    if (before !== request) return
    selection.value = new Map(items.map(row => [row.id, row]))
    S.selTasks.clear()
    for (const row of items) S.selTasks.add(row.id)
    void onSelectionChanged()
    say('已跨页勾选 ' + items.length + ' 个可选任务')
  } catch (e) { say('全选失败：' + (e as Error).message) }
  finally { busy.value = false }
}

function correct(task?: Task) {
  if (task) {
    S.selTasks.clear()
    selection.value.clear()
    choose(task, true)
  } else {
    const keep = new Set(selectedRepair.value.map(t => t.id))
    for (const id of [...S.selTasks]) if (!keep.has(id)) S.selTasks.delete(id)
  }
  if (!S.selTasks.size) return
  S.scope = 'task'
  S.inspMode = 'config'
  void onSelectionChanged()
}

async function action(label: string, work: () => Promise<string>) {
  if (busy.value) return
  const batch = batchFilter.value
  busy.value = true
  result.value = null
  try {
    const text = await work()
    if (batch === batchFilter.value) result.value = { text, error: false }
    say(text)
  } catch (e) {
    const text = `${label}失败：${(e as Error).message}`
    if (batch === batchFilter.value) result.value = { text, error: true }
    say(text)
  } finally {
    if (batch === batchFilter.value) await Promise.allSettled([load(true), refresh()])
    busy.value = false
  }
}

function requireRun(r: RunResult) {
  if (!r.ok) throw new Error(r.error || '服务未接受任务')
}

function retryAll() {
  const batch = retryBatch.value
  if (!batch) return
  void action('批量重试', async () => {
    const { items } = await j<{ items: Selection[] }>('/api/tasks/selection?mode=retry&batch=' + batch)
    if (!items.length) throw new Error('该批次已无可重试任务')
    const r = await api.retryBatch(items.map(t => t.id), batch, true)
    requireRun(r)
    return `已提交 ${r.count ?? 0} 个失败或中断任务重试`
  })
}

function resaveAll() {
  void action('批量补存', async () => {
    let saved = 0
    let total = 0
    const failures: string[] = []
    for (const batch of saveBatches.value) {
      try {
        const r = await api.resaveBatch(batch)
        saved += r.saved
        total += r.total
        if (!r.ok) failures.push(batchName(batch))
      } catch (e) { failures.push(`${batchName(batch)}：${(e as Error).message}`) }
    }
    if (failures.length) throw new Error(`已补存 ${saved} 个任务。未完成：${failures.join('、')}`)
    return `补存完成 ${saved}/${total}`
  })
}

function retryOne(t: Task) {
  void action('重试', async () => {
    requireRun(await api.retry(t.id, t.batch_id))
    return `已提交任务 #${t.id} 重试`
  })
}

function resaveOne(t: Task) {
  void action('补存', async () => {
    const r = await api.resave(t.id, t.batch_id)
    if (!r.ok) throw new Error(r.error || '任务仍待补存')
    return `任务 #${t.id} 补存成功`
  })
}

function confirmRecovery(t: Task) {
  const detail = t.prompt_id ? `\nComfyUI Prompt ID：${t.prompt_id}` : ''
  if (!window.confirm(`任务 #${t.id}${detail}\n请先检查 ComfyUI 的队列、历史和输出。确认任务未运行且没有可恢复成图后，才能将它标记为可手动重试。`)) return
  void action('人工确认', async () => {
    const r = await api.confirmRecovery(t.id, t.batch_id)
    if (!r.ok) throw new Error('服务未接受确认')
    if (batchFilter.value === 0 || batchFilter.value === t.batch_id) filter.value = 'cancelled'
    return `已确认任务 #${t.id}，可手动重试`
  })
}

function refreeze(ids: number[]) {
  void action('重新冻结', async () => {
    if (!await settleParams()) throw new Error('参数未保存，请重试后再重新冻结')
    const r = await api.refreeze(ids, batchFilter.value || undefined)
    if (!r.ok || !r.frozen) throw new Error('没有重建任何任务快照')
    return `已重新冻结 ${r.frozen} 个任务，可在等待列表生成`
  })
}

async function editPrompt(task: Task) {
  if (busy.value) return
  let current = task.prompt
  if (current == null) {
    try { current = (await api.taskDetail(task.id)).task.prompt || '' }
    catch (e) { say('读取任务提示词失败：' + (e as Error).message); return }
  }
  const prompt = window.prompt('修改提示词并重新冻结任务', current)?.trim()
  if (!prompt || prompt === current) return
  void action('更新提示词', async () => {
    if (!await settleParams()) throw new Error('参数未保存，请重试后再重新冻结')
    await api.updateTask(task.id, { prompt, refreeze: true })
    return `已修改任务 #${task.id} 的提示词并重新冻结`
  })
}

function runSelected() {
  const batch = pendingBatch.value
  if (!batch) return
  const ids = pendingTasks.value.map(t => t.id)
  void action('生成选中任务', async () => {
    requireRun(await api.run(batch, ids))
    return `已提交 ${ids.length} 个选中的等待任务`
  })
}

function setPriority(tasks: Selection[], prioritize: boolean) {
  if (!tasks.length || !priorityAvailable.value) return
  const label = prioritize ? '优先生成' : '取消优先'
  void action(label, async () => {
    const r = await api.taskPriority(tasks.map(task => task.id), prioritize)
    if (!r.updated) throw new Error('选中的任务已开始执行或不在等待状态')
    const skipped = r.skipped ? `，${r.skipped} 个任务已不在等待状态` : ''
    if (!prioritize) return `已取消 ${r.updated} 个任务的优先级${skipped}`
    const later = r.updated - r.inScope
    const next = later ? `，${later} 个在进入运行范围后生效` : ''
    return `已设 ${r.updated} 个任务优先生成${next}${skipped}`
  })
}

function stopQueue(interrupt: boolean) {
  if (interrupt && !window.confirm('将中断当前正在执行的 ComfyUI 任务并停止后续自动派发，继续？')) return
  void action(interrupt ? '中断当前任务' : '停止派发', async () => {
    const r = await api.stop(interrupt, interrupt ? 'current' : 'dispatch')
    await pullState()
    if (r.ok === false) throw new Error(r.error || r.note || '停止失败')
    return r.note || (interrupt ? '已取消当前任务' : '已停止派发')
  })
}

function cancelTasks(tasks: Selection[]) {
  if (!tasks.length) return
  const hasRunning = tasks.some(t => t.status === 'running' || t.status === 'submitted')
  if (hasRunning && !window.confirm(`选中任务包含运行中/已提交任务（共 ${tasks.length} 项），将向 ComfyUI 请求中断或移除排队，继续？`)) return
  const ids = tasks.map(t => t.id)
  void action('取消任务', async () => {
    const r = await api.cancelTasks(ids, batchFilter.value || undefined)
    for (const id of r.cancelled) S.selTasks.delete(id)
    void onSelectionChanged()
    await pullState()
    if (r.failed.length) {
      const head = r.failed[0]
      if (!r.cancelled.length) throw new Error(head.error)
      throw new Error(`已取消 ${r.cancelled.length} 个，${r.failed.length} 个失败（#${head.id}：${head.error}）`)
    }
    return `已取消 ${r.cancelled.length} 个任务` + (r.stoppedDispatch ? '，并停止后续自动派发' : '')
  })
}

function deleteTasks(tasks: Selection[]) {
  if (!tasks.length) return
  if (!window.confirm(`确定删除这 ${tasks.length} 条任务记录？（已生成的作品文件不会删除）`)) return
  const ids = tasks.map(t => t.id)
  void action('删除任务', async () => {
    await api.deleteTasks(ids, batchFilter.value || undefined)
    for (const id of ids) S.selTasks.delete(id)
    void onSelectionChanged()
    await pullState()
    return `已删除 ${ids.length} 条任务记录`
  })
}
</script>

<template>
  <main class="queue">
    <i aria-hidden="true" ref="rowProbe" class="measure row-measure"></i>
    <i aria-hidden="true" ref="headProbe" class="measure head-measure"></i>
    <div class="bar">
      <b class="ttl">任务中心</b>
      <select v-model.number="batchFilter" class="batch-filter" aria-label="筛选任务批次" :disabled="busy">
        <option :value="0">所有批次</option>
        <option v-if="batchFilter && !batchNames.has(batchFilter)" :value="batchFilter">{{ batchName(batchFilter) }}</option>
        <option v-for="b in S.batches" :key="b.id" :value="b.id">{{ batchName(b.id) }}{{ b.archived ? '（已归档）' : '' }}</option>
      </select>
      <input v-model="search" class="task-search" type="search" maxlength="512" aria-label="搜索任务" :disabled="busy"
             placeholder="#编号 / 名称 / 批次 / 错误" title="输入 #编号 精确定位任务，多个关键词用空格分隔（Ctrl+F）" />
      <div class="grow"></div>
      <template v-if="running">
        <button class="ghost" :disabled="busy" @click="stopQueue(false)">停止派发</button>
        <button class="ghost danger" :disabled="busy" @click="stopQueue(true)">中断并放回队列</button>
      </template>
      <button :disabled="busy || !!search.trim() || !retryBatch" :title="search.trim() ? '请清空搜索后再批量重试' : retryCount && !retryBatch ? '请先筛选一个批次再批量重试' : '包含该批次所有页面的失败和中断任务'"
              @click="retryAll">批量重试失败及中断</button>
      <button :disabled="busy || !!search.trim() || !saveBatches.length" :title="search.trim() ? '请清空搜索后再批量补存' : ''" @click="resaveAll">批量补存</button>
      <button class="ghost" :disabled="busy || loading" @click="load(true)">刷新</button>
      <button class="ghost" @click="showLog = !showLog; if (showLog) loadLog()">生成日志</button>
    </div>

    <div class="filters" role="group" aria-label="筛选任务状态">
      <button v-for="f in primaryFilters" :key="f.key" class="ghost" :class="{ on: filter === f.key }"
              :aria-pressed="filter === f.key" :disabled="busy" @click="filter = f.key">
        {{ f.label }} <b v-if="loaded">{{ counts[f.key] }}</b>
      </button>
      <select class="status-filter" :value="secondaryFilters.some(f => f.key === filter) ? filter : ''" aria-label="更多任务状态" :disabled="busy"
              @change="filter = ($event.target as HTMLSelectElement).value || 'all'">
        <option value="">更多状态</option>
        <option v-for="f in secondaryFilters" :key="f.key" :value="f.key">{{ f.label }} · {{ counts[f.key] || 0 }}</option>
      </select>
      <button v-if="pages > 1" class="ghost" :disabled="busy || loading" @click="selectMatches"
              title="跨页勾选当前筛选下所有可选任务，不包括提交中和保存中">全选筛选结果</button>
    </div>

    <div v-if="selected.length" class="selection">
      <span class="mono">已选 {{ selected.length }} 个任务</span>
      <button :disabled="busy || !selectedRepair.length" @click="correct()">修正选中参数</button>
      <button :disabled="busy || !selectedRepair.length" @click="refreeze(selectedRepair.map(t => t.id))">重新冻结选中</button>
      <button :disabled="busy || !pendingBatch" :title="pendingTasks.length && !pendingBatch ? '请选择同一批次的等待任务' : ''"
              @click="runSelected">生成选中等待项</button>
      <button v-if="pendingTasks.length" :disabled="busy || !priorityAvailable" :title="priorityTitle"
              @click="setPriority(pendingTasks, true)">优先生成选中</button>
      <button v-if="canClearPriority" class="ghost" :disabled="busy"
              @click="setPriority(pendingTasks.filter(t => priorityOf(t) > 0), false)">取消选中优先</button>
      <button class="ghost" :disabled="busy || !selectedCancel.length" @click="cancelTasks(selectedCancel)">取消生成 ({{ selectedCancel.length }})</button>
      <button class="ghost danger" :disabled="busy || !selectedDelete.length" @click="deleteTasks(selectedDelete)">删除选中 ({{ selectedDelete.length }})</button>
      <button class="ghost" :disabled="busy" @click="clearSelection">清除勾选</button>
      <span v-if="S.scope === 'task'" class="mono">修改右侧参数后，点击「重新冻结选中」应用到生成快照</span>
    </div>
    <p v-if="loadError" class="notice bad" role="alert">读取任务失败：{{ loadError }}{{ loaded ? '。列表显示上次刷新结果。' : '' }}</p>
    <p v-if="result" class="notice" :class="{ bad: result.error }" role="status">{{ result.text }}</p>

    <div v-if="showLog" class="logpanel scroll">
      <div class="mono dim" style="padding:6px 12px">
        生成日志（输出目录 _studio_log.jsonl）· {{ logs.length }} 条
      </div>
      <p v-if="logLoading" class="notice" role="status">正在读取生成日志…</p>
      <p v-else-if="logError" class="notice bad" role="alert">读取日志失败：{{ logError }}</p>
      <template v-else>
        <div v-for="(l, i) in logs" :key="i" class="logline mono">
          <span class="dim">{{ l.ts || l.time || '' }}</span>
          <span>{{ l.msg || l.event || JSON.stringify(l) }}</span>
        </div>
        <p v-if="!logs.length" class="notice">暂无日志</p>
      </template>
    </div>

    <div ref="bodyEl" class="body scroll" :aria-busy="loading" @scroll.passive="onBodyScroll">
      <table v-if="shown.length">
        <thead><tr>
          <th><input v-if="shownSelectable.length" type="checkbox" aria-label="全选当前页任务" title="全选当前页"
                     :indeterminate="!allShownSelected && shownSelectable.some(row => S.selTasks.has(row.id))"
                     :checked="allShownSelected" :disabled="busy" @change="toggleAllShown" /></th>
          <th>#</th><th>名字</th><th v-if="!batchFilter">所属批次</th><th>状态</th><th class="col-why">原因</th><th>操作</th>
        </tr></thead>
        <tbody>
          <tr v-if="range.start" class="pad top" aria-hidden="true"
              :style="{ height: range.start * rowHeight + 'px' }"><td :colspan="batchFilter ? 6 : 7"></td></tr>
          <tr v-for="t in visible" :key="t.id">
            <td><input v-if="selectable(t)" type="checkbox" :aria-label="`勾选任务 ${t.id}`"
                       :checked="S.selTasks.has(t.id)" :disabled="busy" @change="toggle(t)" /></td>
            <td class="mono">{{ t.id }}</td>
            <td class="nm" :title="t.name">{{ t.name }}</td>
            <td v-if="!batchFilter" class="batch-name" :title="batchName(t.batch_id)">{{ batchName(t.batch_id) }}</td>
            <td><span class="st" :class="t.status">{{ stText(t.status) }}</span>
              <span v-if="t.status === 'pending' && priorityOf(t)" class="prio">优先</span>
            </td>
            <td class="why" :title="t.save_error || t.recovery_reason || t.error || ''">
              <span>{{ t.save_error || t.recovery_reason || t.error || '—' }}</span>
              <small v-if="t.status === 'recovery_required' && t.prompt_id" class="mono">Prompt ID {{ t.prompt_id }}</small>
            </td>
            <td class="tools">
              <button v-if="t.status === 'pending'" class="ghost mini" :disabled="busy || !priorityAvailable"
                      :title="priorityTitle" @click="setPriority([t], !priorityOf(t))">
                {{ priorityOf(t) ? '取消优先' : '优先生成' }}
              </button>
              <button v-if="t.status === 'save_failed'" :disabled="busy" class="ghost mini" @click="resaveOne(t)">补存</button>
              <button v-if="t.status === 'recovery_required'" :disabled="busy" class="ghost mini" @click="confirmRecovery(t)">人工确认</button>
              <button v-if="retryable(t) || t.status === 'cancelled'" :disabled="busy" class="ghost mini" @click="retryOne(t)">重试</button>
              <button v-if="cancellable(t)" :disabled="busy" class="ghost mini" @click="cancelTasks([t])">
                {{ ['running', 'submitted'].includes(t.status) ? '中断取消' : '取消' }}
              </button>
              <button v-if="repairable(t)" :disabled="busy" class="ghost mini" @click="correct(t)">参数修正</button>
              <button class="ghost mini task-more" :disabled="busy" :aria-label="`任务 ${t.id} 的详情与操作`" aria-haspopup="dialog" @click="detailId = t.id">详情与操作</button>
            </td>
          </tr>
          <tr v-if="range.end < shown.length" class="pad bottom" aria-hidden="true"
              :style="{ height: (shown.length - range.end) * rowHeight + 'px' }"><td :colspan="batchFilter ? 6 : 7"></td></tr>
        </tbody>
      </table>
      <div v-else-if="!loaded && loading" class="empty" role="status">正在读取任务…</div>
      <div v-else-if="loaded" class="empty">
        <template v-if="search.trim()">当前筛选中没有匹配任务 <button class="ghost" @click="search = ''">清空搜索</button></template>
        <b v-else>{{ filter === 'all' ? (batchFilter ? '这个批次还没有任务' : '暂无任务') : `没有「${chosen.label}」任务` }}</b>
      </div>
    </div>
    <nav v-if="loaded && pages > 1" class="pager" aria-label="任务分页">
      <span class="mono" aria-live="polite">{{ (page - 1) * pageSize + 1 }}–{{ (page - 1) * pageSize + shown.length }} / {{ total }} 条</span>
      <div class="grow"></div>
      <button class="ghost tiny" :disabled="busy || loading || page <= 1" @click="goPage(page - 1)">上一页</button>
      <label class="mono"><input type="number" min="1" :max="pages" :value="page" aria-label="跳转任务页"
             :disabled="busy || loading" @change="jumpPage" @keydown.enter="($event.target as HTMLInputElement).blur()" /> / {{ pages }} 页</label>
      <button class="ghost tiny" :disabled="busy || loading || page >= pages" @click="goPage(page + 1)">下一页</button>
    </nav>
    <div v-if="detailTask" class="task-mask" @click.self="detailId = 0">
      <section class="task-panel scroll" role="dialog" aria-modal="true" aria-label="任务详情与操作" ref="detailPanel">
        <header class="row"><b>任务 #{{ detailTask.id }}</b><span class="hint">{{ stText(detailTask.status) }}</span><div class="grow"></div>
          <button class="ghost tiny" @click="detailId = 0">关闭</button></header>
        <p class="hint">{{ batchName(detailTask.batch_id) }} · {{ detailTask.name }}</p>
        <p v-if="detailTask.save_error || detailTask.recovery_reason || detailTask.error" class="danger">{{ detailTask.save_error || detailTask.recovery_reason || detailTask.error }}</p>
        <b>任务提示词</b>
        <p v-if="detailError" role="alert">{{ detailError }}</p>
        <p v-else class="task-prompt scroll">{{ detailLoading ? '正在读取…' : detailPrompt || '未记录提示词' }}</p>
        <div class="row">
          <button v-if="repairable(detailTask)" @click="taskAction(editPrompt)">改提示词</button>
          <button v-if="repairable(detailTask)" @click="taskAction(t => refreeze([t.id]))">重新冻结</button>
          <div class="grow"></div>
          <button class="ghost danger" v-if="deletable(detailTask)" @click="taskAction(t => deleteTasks([t]))">删除任务</button>
        </div>
      </section>
    </div>
  </main>
</template>

<style scoped>
.task-search{width:clamp(190px,18vw,320px);height:var(--studio-control);font-size:var(--fs-12)}
.logpanel{max-height:220px;border-bottom:1px solid var(--border-subtle);background:var(--bg-input)}
.logline{display:flex;gap:8px;padding:3px 12px;font-size:var(--fs-hint);color:var(--text-secondary)}
.logline .dim{color:var(--text-group);min-width:64px}
.queue{grid-row:2;grid-column:2;background:var(--bg-canvas);display:flex;flex-direction:column;min-height:0;min-width:0}
.bar{display:flex;align-items:center;flex-wrap:wrap;gap:10px;padding:8px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.selection,.filters{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:8px 12px}
.selection{border-bottom:1px solid var(--border-subtle)}
.notice{margin:0;padding:6px 12px;color:var(--text-secondary)}
.notice.bad{color:var(--danger)}
.filters .ghost{font-size:var(--fs-card);padding:0 10px;height:calc(30px * var(--ui-scale))}
.filters .ghost.on{background:var(--bg-selected);color:var(--text-primary)}
.ttl{font-size:var(--fs-page);font-weight:600;letter-spacing:-.015em;color:var(--text-primary)}
.body{flex:1;overflow:auto;padding:0 var(--sp3) var(--sp4)}
table{width:100%;border-collapse:collapse;font-size:var(--fs-12)}
th{text-align:left;color:var(--text-group);font-size:var(--fs-hint);font-weight:600;padding:0 10px;
  height:calc(36px * var(--ui-scale));position:sticky;top:0;z-index:2;background:var(--bg-canvas);
  border-bottom:1px solid var(--border-default);white-space:nowrap}
tbody tr{height:calc(40px * var(--ui-scale) * var(--density))}
td{padding:0 10px;border-bottom:1px solid var(--border-subtle);white-space:nowrap;vertical-align:middle;
  font-size:var(--fs-body)}
tr.pad td{padding:0;border:0}
tr.pad:hover td{background:transparent}
tr:hover td{background:var(--bg-hover)}
.batch-filter{width:clamp(150px,20vw,260px);min-width:0;text-overflow:ellipsis}
.nm,.batch-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.nm{max-width:280px}
.batch-name{max-width:clamp(100px,13vw,200px);color:var(--text-secondary)}
.why{max-width:400px;overflow:hidden;color:var(--text-secondary);text-overflow:ellipsis}
.why small{display:inline;margin-left:8px}
.tools{min-width:140px;position:sticky;right:0;background:var(--bg-canvas);
  box-shadow:-1px 0 0 var(--border-subtle)}
th:last-child{position:sticky;right:0;z-index:3;background:var(--bg-canvas)}
tr:hover td.tools{background:var(--bg-hover)}
@media(max-width:1180px){
  .queue th,.queue td{padding:0 5px}
  .nm{max-width:150px}
  .why{max-width:170px}
  .tools{min-width:118px}
}
@media(max-width:900px){
  .col-why,.why{display:none}
  .nm{max-width:120px}
  .batch-name{max-width:110px}
}
.tools button{margin:0 3px 0 0;height:calc(28px * var(--ui-scale));padding:0 8px;
  font-size:var(--fs-hint);background:var(--bg-input);border:1px solid var(--border-default);color:var(--text-secondary)}
.tools button:hover{background:var(--bg-hover);border-color:var(--border-selected);color:var(--text-primary)}
.st{font-size:var(--fs-hint);font-weight:500;padding:2px 7px;border:1px solid var(--border-default);
  border-radius:3px;color:var(--text-secondary)}
.prio{margin-left:6px;color:var(--accent);font-size:var(--fs-hint);font-weight:600}
.st.failed,.st.interrupted,.st.recovery_required{color:var(--danger);
  border-color:color-mix(in srgb,var(--danger) 45%,transparent)}
.st.save_failed{color:var(--warning);border-color:color-mix(in srgb,var(--warning) 45%,transparent)}
.danger{color:var(--danger)}
.mini{padding:0 8px;font-size:var(--fs-hint)}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:60px 0;color:var(--text-group)}
.empty b{color:var(--text-secondary);font-size:var(--fs-section)}
.queue{position:relative;--task-row:calc(40px * var(--ui-scale) * var(--density));--task-head:calc(36px * var(--ui-scale))}
.measure{position:absolute;visibility:hidden;pointer-events:none;width:1px;top:0;left:0}
.row-measure,.queue tbody tr:not(.pad){height:var(--task-row)}
.head-measure,.queue th{height:var(--task-head)}
.queue .status-filter{width:calc(136px * var(--ui-scale));height:var(--ctl-h-sm);min-height:var(--ctl-h-sm);font-size:var(--fs-card)}
.queue .filters{background:var(--bg-app);border-bottom:1px solid var(--border-subtle);gap:var(--sp2)}
.filters button b{color:var(--text-secondary);font-weight:500}
.queue .body{padding-inline:0;scrollbar-gutter:stable}
.queue th{background:var(--bg-surface)}
.queue .selection{padding-block:var(--sp2);background:var(--bg-elevated)}
.queue tr:has(input:checked) td{background:var(--bg-selected)}
.queue td.tools button{border-color:transparent;background:transparent}
.queue td.tools button:hover{background:var(--bg-selected)}
.queue .tools{width:1%;white-space:nowrap;text-align:right}
.queue th:last-child{text-align:right;padding-right:var(--sp4)}
.queue th:first-child,.queue th:nth-child(2){width:1%}
.queue .why{width:22%}
.task-mask{position:fixed;inset:0;z-index:98;display:grid;place-items:center;background:#050507a6}
.task-panel{background:var(--bg-surface);border:1px solid var(--border-default);width:min(610px,92vw);max-height:82vh;padding:var(--sp4);border-radius:var(--r-lg);overflow-wrap:anywhere}
.task-panel .hint{font-size:var(--fs-card);color:var(--text-secondary)}
.task-panel header{font-size:var(--fs-section)}
.task-prompt{white-space:pre-wrap;max-height:40vh;line-height:1.7;background:var(--bg-app);padding:var(--sp3)}
.queue .tools button.danger{color:var(--danger)}
.pager{display:flex;align-items:center;gap:var(--sp2);padding:var(--sp2) var(--sp3);font-size:var(--fs-card);
  color:var(--text-secondary);background:var(--bg-surface);border-top:1px solid var(--border-subtle)}
.pager input{width:calc(66px * var(--ui-scale));height:var(--ctl-h-sm);font-size:inherit;text-align:center}
</style>
