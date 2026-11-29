<script setup lang="ts">
// 任务中心：批次总览 + 异常任务（失败/中断/待补存）+ 一键重试/补存
import { computed, onMounted, ref, watch } from 'vue'
import { S, say, refresh, pullState } from '../stores/useApp'
import { api, type Task } from '../api'

const issues = ref<Task[]>([])
const counts = ref<Record<string, number>>({})
const total = ref(0)
const filter = ref<'recent' | 'all' | 'failed' | 'interrupted' | 'save_failed'>('all')
const allTasks = ref<Task[]>([])
const busy = ref(false)
const showLog = ref(false)
const logs = ref<any[]>([])
const STATUS_TEXT: Record<string, string> = {
  draft: '草稿', pending: '等待', submitting: '提交中', submitted: '已提交',
  running: '生成中', saving: '保存中', completed: '完成', failed: '失败',
  interrupted: '中断', save_failed: '待补存', cancelled: '已取消',
  recovery_required: '需人工确认', unknown: '未知',
}
const stText = (v: string) => STATUS_TEXT[v] || v

async function loadLog() {
  try {
    const r = await api.genLog(300)
    logs.value = r.items
  } catch (e: any) { logs.value = [] }
}

async function load() {
  const r = await api.summary(S.batch)
  issues.value = r.issues
  counts.value = r.counts
  total.value = r.total
  try {
    const t = await api.tasks(S.batch)
    allTasks.value = (t.items || []).slice().reverse()
  } catch { allTasks.value = [] }
  // 没有异常时默认展示「全部任务」，避免空屏
  const bad = (r.counts.failed || 0) + (r.counts.save_failed || 0) + (r.counts.interrupted || 0)
  if (!bad && filter.value === 'all') filter.value = 'recent'
}
onMounted(load)
watch(() => S.batch, load)

const shown = computed(() => {
  if (filter.value === 'recent') return allTasks.value
  if (filter.value === 'all') return issues.value
  return issues.value.filter(t => t.status === filter.value)
})

const chips = computed(() => {
  const c = counts.value
  return [
    { k: 'completed', t: '完成', n: c.completed || 0, cls: 'ok' },
    { k: 'running', t: '运行', n: (c.running || 0) + (c.submitted || 0) + (c.saving || 0), cls: 'run' },
    { k: 'pending', t: '等待', n: (c.pending || 0) + (c.draft || 0), cls: '' },
    { k: 'failed', t: '失败', n: c.failed || 0, cls: 'bad' },
    { k: 'save_failed', t: '待补存', n: c.save_failed || 0, cls: 'warn' },
    { k: 'interrupted', t: '中断', n: c.interrupted || 0, cls: 'bad' },
  ]
})

async function retryAll() {
  const ids = issues.value.filter(t => t.status === 'failed' || t.status === 'interrupted').map(t => t.id)
  if (!ids.length) return say('没有可重试的任务')
  busy.value = true
  try {
    await api.retryBatch(ids)
    say(`已批量重试 ${ids.length} 个任务`)
    await load()
    await pullState()
  } finally { busy.value = false }
}

async function resaveAll() {
  busy.value = true
  try {
    const r = await fetch('/api/resave_batch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ batch: S.batch }),
    }).then(x => x.json())
    say(`补存完成：${r.saved}/${r.total}`)
    await load(); await refresh()
  } finally { busy.value = false }
}

async function retryOne(id: number) {
  await api.retry(id, S.batch)
  say(`已重试任务 #${id}`)
  await load(); await pullState()
}
async function resaveOne(id: number) {
  const r = await api.resave(id)
  say(r.saved ? `任务 #${id} 补存成功` : `任务 #${id} 补存失败`)
  await load(); await refresh()
}
</script>

<template>
  <main class="queue">
    <div class="bar">
      <b>任务中心</b>
      <span class="mono">{{ S.batches.find(b => b.id === S.batch)?.name || '—' }} · {{ total }} 个任务</span>
      <div class="grow"></div>
      <button :disabled="busy" @click="retryAll">仅重试失败项</button>
      <button :disabled="busy" @click="resaveAll">批量补存</button>
      <button class="ghost" @click="showLog = !showLog; if (showLog) loadLog()">生成日志</button>
    </div>

    <div class="chips">
      <span v-for="c in chips" :key="c.k" class="chip" :class="c.cls">
        {{ c.t }} <b>{{ c.n }}</b>
      </span>
    </div>

    <div class="filters">
      <button v-for="f in [{ k: 'recent', t: '全部任务' }, { k: 'all', t: '异常' }, { k: 'failed', t: '失败' }, { k: 'interrupted', t: '中断' }, { k: 'save_failed', t: '待补存' }]"
              :key="f.k" class="ghost" :class="{ on: filter === f.k }" @click="filter = f.k as any">{{ f.t }}</button>
      <div class="grow"></div>
      <span class="mono">{{ shown.length }} 条</span>
    </div>

    <div v-if="showLog" class="logpanel scroll">
      <div class="mono dim" style="padding:6px 12px">
        生成日志（输出目录 _studio_log.jsonl）· {{ logs.length }} 条
      </div>
      <div v-for="(l, i) in logs" :key="i" class="logline mono">
        <span class="dim">{{ l.ts || l.time || '' }}</span>
        <span>{{ l.msg || l.event || JSON.stringify(l) }}</span>
      </div>
      <div v-if="!logs.length" class="hint" style="padding:8px 12px">暂无日志</div>
    </div>

    <div class="body scroll">
      <table v-if="shown.length">
        <thead><tr><th>#</th><th>名字</th><th>状态</th><th>原因</th><th></th></tr></thead>
        <tbody>
          <tr v-for="t in shown" :key="t.id">
            <td class="mono">{{ t.id }}</td>
            <td class="nm">{{ t.name }}</td>
            <td><span class="st" :class="t.status">{{ stText(t.status) }}</span></td>
            <td class="mono why">{{ t.save_error || t.error || '—' }}</td>
            <td>
              <button v-if="t.status === 'save_failed'" class="ghost mini" @click="resaveOne(t.id)">补存</button>
              <button v-else class="ghost mini" @click="retryOne(t.id)">重试</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty">
        <b>{{ filter === 'recent' ? '这个批次还没有任务' : '没有异常任务' }}</b>
        <span>{{ filter === 'recent' ? '写下提示词并生成后，任务会出现在这里' : '失败、中断或待补存的任务会出现在这里' }}</span>
      </div>
    </div>
  </main>
</template>

<style scoped>
.logpanel{max-height:220px;border-bottom:1px solid var(--border-subtle);background:var(--bg-input)}
.logline{display:flex;gap:8px;padding:2px 12px;font-size:10.5px;color:var(--text-secondary)}
.logline .dim{color:var(--text-group);min-width:64px}
.queue{grid-row:2;grid-column:2/-1;background:var(--bg-canvas);display:flex;flex-direction:column;min-height:0}
.bar{display:flex;align-items:center;gap:10px;padding:8px 12px;background:var(--bg-surface);
  border-bottom:1px solid var(--border-subtle)}
.chips{display:flex;gap:8px;padding:10px 12px;flex-wrap:wrap}
.chip{font-size:11.5px;color:var(--text-group);border:1px solid var(--border-default);border-radius:999px;
  padding:2px 10px}
.chip b{color:var(--text-primary);margin-left:4px}
.chip.ok b{color:var(--success)}
.chip.bad b{color:var(--danger)}
.chip.warn b{color:var(--warning)}
.chip.run b{color:var(--accent)}
.filters{display:flex;align-items:center;gap:6px;padding:0 12px 8px}
.filters .ghost{font-size:11.5px;padding:2px 9px}
.filters .ghost.on{background:var(--bg-selected);color:var(--text-primary)}
.body{flex:1;overflow:auto;padding:0 12px 16px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;color:var(--text-group);font-size:11px;font-weight:600;padding:6px 8px;
  border-bottom:1px solid var(--border-subtle)}
td{padding:6px 8px;border-bottom:1px solid var(--border-subtle)}
tr:hover td{background:var(--bg-hover)}
.nm{max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.why{max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-group)}
.st{font-size:10.5px;padding:1px 6px;border:1px solid var(--border-default);border-radius:3px;color:var(--text-group)}
.st.failed,.st.interrupted,.st.recovery_required{color:var(--danger);border-color:rgba(215,124,124,.4)}
.st.save_failed{color:var(--warning);border-color:rgba(214,180,119,.4)}
.mini{padding:0 8px;font-size:11px}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:60px 0;color:var(--text-group)}
.empty b{color:var(--text-secondary);font-size:14px}
</style>
