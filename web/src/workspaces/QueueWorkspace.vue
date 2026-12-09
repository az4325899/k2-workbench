<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { S, say, refresh, pullState, onSelectionChanged } from '../stores/useApp'
import { api, type RunResult, type Task } from '../api'

const batchFilter = ref(0)
const filter = ref('all')
const batchNames = computed(() => new Map(S.batches.map(b => [b.id, b.name])))
const batchName = (id: number) => batchNames.value.get(id) || `批次 #${id}`
const allTasks = ref<Task[]>([])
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
const repairable = (t: Task) => ['draft', 'pending', 'failed', 'interrupted', 'cancelled'].includes(t.status)
const retryable = (t: Task) => ['failed', 'interrupted'].includes(t.status)
const cancellable = (t: Task) => ['pending', 'draft', 'running', 'submitted'].includes(t.status)
const deletable = (t: Task) => !ACTIVE.has(t.status)
const selectable = (t: Task) => !['submitting', 'saving'].includes(t.status)
const needsFix = (t: Task) => retryable(t) || t.status === 'draft' || (t.status === 'pending' && !!t.error)
const running = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(S.stat.mode))
const filters = [
  { key: 'all', label: '全部任务', matches: (_: Task) => true },
  { key: 'needs_fix', label: '待修正', matches: needsFix },
  { key: 'issues', label: '异常', matches: (t: Task) => needsFix(t) || ['save_failed', 'recovery_required'].includes(t.status) },
  { key: 'active', label: '执行中', matches: (t: Task) => ACTIVE.has(t.status) },
  ...['draft', 'pending', 'failed', 'interrupted', 'save_failed', 'recovery_required', 'completed', 'cancelled']
    .map(key => ({ key, label: stText(key), matches: (t: Task) => t.status === key })),
]
const chosen = computed(() => filters.find(f => f.key === filter.value) || filters[0]!)
const priorityOf = (t: Task) => t.priority || 0
const priorityAvailable = computed(() => allTasks.value[0]?.priority !== undefined)
const priorityTitle = computed(() => priorityAvailable.value
  ? '等待任务优先派发，当前正在生成的任务继续执行'
  : '重启 Studio 加载新版后端后可用')
const shown = computed(() => {
  const matches = allTasks.value.filter(chosen.value.matches)
  return filter.value === 'pending' && priorityAvailable.value ? matches.sort((a, b) =>
    priorityOf(b) - priorityOf(a) || a.idx - b.idx || a.id - b.id) : matches
})
const counts = computed(() => Object.fromEntries(filters.map(f => [f.key, allTasks.value.filter(f.matches).length])))
const selected = computed(() => allTasks.value.filter(t => S.selTasks.has(t.id) && selectable(t)))
const selectedRepair = computed(() => selected.value.filter(repairable))
const selectedCancel = computed(() => selected.value.filter(cancellable))
const selectedDelete = computed(() => selected.value.filter(deletable))
const retryTasks = computed(() => allTasks.value.filter(retryable))
const saveBatches = computed(() => [...new Set(allTasks.value.filter(t => t.status === 'save_failed').map(t => t.batch_id))])
const pendingTasks = computed(() => selected.value.filter(t => t.status === 'pending'))
function singleBatch(tasks: Task[]) {
  const first = tasks[0]?.batch_id
  return first && tasks.every(task => task.batch_id === first) ? first : undefined
}
const retryBatch = computed(() => singleBatch(retryTasks.value))
const pendingBatch = computed(() => singleBatch(pendingTasks.value))
const canClearPriority = computed(() => pendingTasks.value.some(task => priorityOf(task) > 0))
const shownSelectable = computed(() => shown.value.filter(selectable))
const allShownSelected = computed(() => shownSelectable.value.length > 0 && shownSelectable.value.every(t => S.selTasks.has(t.id)))

/* ---------------- 虚拟滚动：只渲染可视行，表格上千条也不卡 ---------------- */
const ROW_H = 36          // 与下方 CSS 的 tbody tr 高度一致
const HEAD_H = 32         // 表头高度
const OVERSCAN = 8
const bodyEl = ref<HTMLElement>()
const scrollTop = ref(0)
const viewH = ref(0)

const range = computed(() => {
  const total = shown.value.length
  if (!viewH.value) return { start: 0, end: Math.min(total, 40) }
  const top = Math.max(0, scrollTop.value - HEAD_H)
  const start = Math.max(0, Math.floor(top / ROW_H) - OVERSCAN)
  const end = Math.min(total, start + Math.ceil(viewH.value / ROW_H) + OVERSCAN * 2)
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
watch([filter, batchFilter], resetScroll)

async function loadLog() {
  logLoading.value = true
  logError.value = ''
  try { logs.value = (await api.genLog(300)).items }
  catch (e) { logError.value = (e as Error).message }
  finally { logLoading.value = false }
}

async function load(force = false) {
  const batch = batchFilter.value
  if (loading.value && !force) return
  const rid = ++request
  listRequest?.abort()
  const controller = new AbortController()
  listRequest = controller
  loading.value = true
  try {
    const t = await api.tasks(batch || undefined, true, true, controller.signal)
    if (rid !== request || batch !== batchFilter.value) return
    allTasks.value = batch ? t.items.reverse() : t.items
    loaded.value = true
    loadError.value = ''
    const ids = new Set(t.items.filter(selectable).map(row => row.id))
    let changed = false
    for (const id of S.selTasks) {
      if (!ids.has(id)) { S.selTasks.delete(id); changed = true }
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
watch(() => [S.stat.current, S.stat.mode, JSON.stringify(S.stat.counts || {})].join(':'), refreshVisible)

watch(() => S.queueTarget, target => {
  if (!target) return
  batchFilter.value = target.batch
  filter.value = target.filter
  S.queueTarget = null
}, { immediate: true })
watch(batchFilter, () => {
  allTasks.value = []
  loaded.value = false
  loadError.value = ''
  result.value = null
  if (S.selTasks.size) clearSelection()
  void load(true)
}, { immediate: true })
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
  listRequest?.abort()
  document.removeEventListener('visibilitychange', refreshVisible)
  window.clearInterval(timer)
  ro?.disconnect()
  if (S.selTasks.size) clearSelection()
})

function clearSelection() {
  S.selTasks.clear()
  void onSelectionChanged()
}

function toggle(id: number) {
  S.selTasks.has(id) ? S.selTasks.delete(id) : S.selTasks.add(id)
  void onSelectionChanged()
}
function toggleAllShown() {
  if (allShownSelected.value) {
    for (const t of shownSelectable.value) S.selTasks.delete(t.id)
  } else {
    for (const t of shownSelectable.value) S.selTasks.add(t.id)
  }
  void onSelectionChanged()
}

function correct(task?: Task) {
  if (task) {
    S.selTasks.clear()
    S.selTasks.add(task.id)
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
    const r = await api.retryBatch(retryTasks.value.map(t => t.id), batch, true)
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

function setPriority(tasks: Task[], prioritize: boolean) {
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

function cancelTasks(tasks: Task[]) {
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

function deleteTasks(tasks: Task[]) {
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
    <div class="bar">
      <b class="ttl">任务中心</b>
      <select v-model.number="batchFilter" class="batch-filter" aria-label="筛选任务批次" :disabled="busy">
        <option :value="0">所有批次</option>
        <option v-if="batchFilter && !batchNames.has(batchFilter)" :value="batchFilter">{{ batchName(batchFilter) }}</option>
        <option v-for="b in S.batches" :key="b.id" :value="b.id">{{ batchName(b.id) }}{{ b.archived ? '（已归档）' : '' }}</option>
      </select>
      <div class="grow"></div>
      <template v-if="running">
        <button class="ghost" :disabled="busy" @click="stopQueue(false)">停止派发</button>
        <button class="ghost danger" :disabled="busy" @click="stopQueue(true)">中断并放回队列</button>
      </template>
      <button :disabled="busy || !retryBatch" :title="retryTasks.length && !retryBatch ? '请先筛选一个批次再批量重试' : ''"
              @click="retryAll">批量重试失败及中断</button>
      <button :disabled="busy || !saveBatches.length" @click="resaveAll">批量补存</button>
      <button class="ghost" :disabled="busy || loading" @click="load(true)">刷新</button>
      <button class="ghost" @click="showLog = !showLog; if (showLog) loadLog()">生成日志</button>
    </div>

    <div class="filters">
      <button v-for="f in filters" :key="f.key" class="ghost" :class="{ on: filter === f.key }"
              :aria-pressed="filter === f.key" @click="filter = f.key">
        {{ f.label }} <b v-if="loaded">{{ counts[f.key] }}</b>
      </button>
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
          <th><input v-if="shownSelectable.length" type="checkbox" aria-label="全选当前列表任务"
                     :checked="allShownSelected" :disabled="busy" @change="toggleAllShown" /></th>
          <th>#</th><th>名字</th><th v-if="!batchFilter">所属批次</th><th>状态</th><th class="col-why">原因</th><th>操作</th>
        </tr></thead>
        <tbody>
          <tr v-if="range.start" class="pad top" aria-hidden="true"
              :style="{ height: range.start * ROW_H + 'px' }"><td :colspan="batchFilter ? 6 : 7"></td></tr>
          <tr v-for="t in visible" :key="t.id">
            <td><input v-if="selectable(t)" type="checkbox" :aria-label="`勾选任务 ${t.id}`"
                       :checked="S.selTasks.has(t.id)" :disabled="busy" @change="toggle(t.id)" /></td>
            <td class="mono">{{ t.id }}</td>
            <td class="nm" :title="t.name">{{ t.name }}</td>
            <td v-if="!batchFilter" class="batch-name" :title="batchName(t.batch_id)">{{ batchName(t.batch_id) }}</td>
            <td><span class="st" :class="t.status">{{ stText(t.status) }}</span>
              <span v-if="t.status === 'pending' && priorityOf(t)" class="prio">优先</span>
            </td>
            <td class="why">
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
              <template v-if="repairable(t)">
                <button :disabled="busy" class="ghost mini" @click="correct(t)">参数修正</button>
                <button :disabled="busy" class="ghost mini" @click="refreeze([t.id])">重新冻结</button>
                <button :disabled="busy" class="ghost mini" @click="editPrompt(t)">改提示词</button>
              </template>
              <button v-if="deletable(t)" :disabled="busy" class="ghost mini danger" @click="deleteTasks([t])">删除</button>
            </td>
          </tr>
          <tr v-if="range.end < shown.length" class="pad bottom" aria-hidden="true"
              :style="{ height: (shown.length - range.end) * ROW_H + 'px' }"><td :colspan="batchFilter ? 6 : 7"></td></tr>
        </tbody>
      </table>
      <div v-else-if="!loaded && loading" class="empty" role="status">正在读取任务…</div>
      <div v-else-if="loaded" class="empty">
        <b>{{ filter === 'all' ? (batchFilter ? '这个批次还没有任务' : '暂无任务') : `没有「${chosen.label}」任务` }}</b>
      </div>
    </div>
  </main>
</template>

<style scoped>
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
</style>
