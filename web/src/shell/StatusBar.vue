<script setup lang="ts">
// 底部状态栏：全局唯一的队列控制台，明确区分「暂停派发 / 停止派发 / 中断当前任务」。
import { computed, ref, watch } from 'vue'
import Icon from '../components/Icon.vue'
import { S, pullState, say, openBatchTasks } from '../stores/useApp'
import { api } from '../api'
import { P } from '../stores/useProgress'

/** 正在生成的是另一个批次时，底部计数切到那个批次，避免显示已完成批次的 100% */
const cross = computed(() => {
  const id = Number((S.stat as any).run_batch || 0)
  const counts = (S.stat as any).run_counts
  if (!id || id === S.batch || !counts) return null
  const n = (k: string) => Number(counts[k] || 0)
  const done = n('completed')
  const fail = n('failed') + n('interrupted')
  const pending = n('pending') + n('draft')
  const running = n('running') + n('submitted') + n('saving') + n('submitting')
  return { id, done, fail, pending, running, total: done + fail + pending + running }
})
const scope = computed(() => cross.value
  ? { done: cross.value.done, fail: cross.value.fail, pending: cross.value.pending, running: cross.value.running, total: cross.value.total }
  : { done: S.stat.done || 0, fail: S.stat.fail || 0, pending: S.stat.pending || 0,
      running: S.stat.running || 0, total: S.stat.total || 0 })
const pct = computed(() => {
  const t = scope.value.total || 0
  return t ? Math.round((scope.value.done + scope.value.fail) / t * 100) : 0
})
const mode = computed(() => String(S.stat.mode || 'idle'))
const modeTxt = computed(() => ({ idle: '空闲', running: '运行中', paused: '已暂停', stopping: '收尾中', draining: '收尾中' } as Record<string, string>)[mode.value] || '—')
const lastUpdate = computed(() => S.stateUpdatedAt ? new Date(S.stateUpdatedAt).toLocaleTimeString('zh-CN', { hour12: false }) : '')
const syncing = ref(false)
const busy = ref(false)
const live = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(mode.value))
const fmt = (s: number) => s >= 60 ? `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, '0')}s` : `${Math.round(s || 0)}s`
const currentTask = computed(() => {
  const id = S.stat.current
  if (!id) return ''
  const t = S.tasks.find(x => x.id === id)
  return t ? `#${t.id} ${t.name}` : `#${id}`
})
type ActiveNode = { class_type: string; inputs: Record<string, unknown> }
const graph = ref<Record<string, ActiveNode>>({})
watch(() => S.stat.current, async (id, _, onCleanup) => {
  graph.value = {}
  if (!id) return
  let active = true
  onCleanup(() => { active = false })
  try {
    const { task } = await api.taskDetail(id)
    if (active) graph.value = JSON.parse(task.snapshot || '{}').workflow || {}
  } catch { /* 当前任务暂不可读时，只显示实际步数 */ }
}, { immediate: true })
const currentProgress = computed(() => !!S.stat.prompt_id && P.pid === S.stat.prompt_id)
const stepTxt = computed(() => currentProgress.value && P.total ? `${P.step}/${P.total}` : '')
const stageTxt = computed(() => {
  if (!currentProgress.value) return ''
  const node = graph.value[P.node]
  if (!node) return stepTxt.value ? '采样中' : ''
  if (node.class_type.startsWith('VAE')) return node.class_type.startsWith('VAEDecode') ? '解码' : '编码'
  if (node.class_type === 'SaveImage') return '保存'
  if (node.class_type.includes('Upscale')) return '放大'
  if (!node.class_type.startsWith('KSampler')) return stepTxt.value ? '采样中' : ''
  const visited = new Set<string>()
  let samplingPass = 0
  const visit = (id: string) => {
    const item = graph.value[id]
    if (!item || visited.has(id)) return
    visited.add(id)
    if (item.class_type.startsWith('KSampler')) samplingPass++
    for (const value of Object.values(item.inputs)) {
      if (Array.isArray(value) && typeof value[0] === 'string' && typeof value[1] === 'number') visit(value[0])
    }
  }
  visit(P.node)
  return `第 ${samplingPass} 次采样`
})

async function sync() {
  syncing.value = true
  try { await pullState() } finally { syncing.value = false }
}
async function control(kind: 'pause' | 'resume' | 'stop' | 'interrupt') {
  if (busy.value) return
  if (kind === 'interrupt' && !window.confirm('中断当前正在 GPU 执行的任务，并停止后续派发？正在生成的这张会作废。')) return
  busy.value = true
  try {
    if (kind === 'pause') { await api.pause(); say('已暂停派发：当前这张会跑完并保存') }
    if (kind === 'resume') { await api.resume(); say('已继续派发') }
    if (kind === 'stop') { const r = await api.stop(false); say(r.note || '已停止派发：当前这张会跑完并保存') }
    if (kind === 'interrupt') { const r = await api.stop(true, 'current'); say(r.note || '已中断当前任务') }
    await pullState()
  } catch (e: any) { say('操作失败：' + e.message) } finally { busy.value = false }
}
</script>

<template>
  <footer class="foot">
    <span v-if="S.stateError" class="state-error" role="status" :title="S.stateError">状态更新失败 · {{ lastUpdate ? `数据截至 ${lastUpdate}` : '暂无数据' }}</span>
    <span class="k mode mono" :class="mode" :title="'队列模式'">{{ modeTxt }}</span>
    <span v-if="currentTask" class="k now" :title="currentTask">当前 <b>{{ currentTask }}</b>
      <span v-if="cross" class="mono dim"> · 批次 #{{ cross.id }}</span>
      <span v-if="stageTxt" class="mono dim"> · {{ stageTxt }}</span>
      <span v-if="stepTxt" class="mono dim"> STEP {{ stepTxt }}</span>
    </span>
    <div class="bar" :class="{ live: live && !S.stateError }"><i :style="{ width: pct + '%' }"></i></div>
    <span class="mono dim" :title="cross ? `批次 #${cross.id} 的进度` : '当前工作台批次进度'">{{ pct }}%</span>
    <span class="k">完成 <b>{{ scope.done }}</b></span>
    <span class="k">等待 <b>{{ scope.pending }}</b></span>
    <span class="k">运行 <b>{{ scope.running }}</b></span>
    <span class="k">失败 <b>{{ scope.fail }}</b></span>
    <span class="k mono dim">用时 {{ cross ? '—' : fmt(S.stat.elapsed) }}</span>
    <span class="k mono dim">剩余 {{ !cross && S.stat.eta ? fmt(S.stat.eta) : '—' }}</span>
    <div class="grow"></div>
    <div class="ctl" role="group" aria-label="队列控制">
      <button v-if="mode === 'running'" class="ghost" :disabled="busy || !!S.stateError"
              title="暂停派发：当前这张跑完并保存，之后不再派发" @click="control('pause')">
        <Icon n="pause" :s="13" />暂停派发
      </button>
      <button v-else-if="mode === 'paused'" class="ghost" :disabled="busy || !!S.stateError"
              title="继续派发" @click="control('resume')">
        <Icon n="play" :s="13" />继续派发
      </button>
      <button class="ghost" :disabled="busy || !!S.stateError || !live"
              title="停止派发：当前这张跑完并保存，队列结束" @click="control('stop')">
        <Icon n="stop" :s="13" />停止派发
      </button>
      <button class="ghost danger" :disabled="busy || !!S.stateError || mode !== 'running'"
              title="中断当前 GPU 任务（会丢弃这张），并停止后续派发" @click="control('interrupt')">中断当前</button>
    </div>
    <button class="ghost" :disabled="syncing || !S.ready" @click="sync">{{ syncing ? '更新中…' : '刷新状态' }}</button>
    <button class="ghost" :disabled="!S.ready" @click="openBatchTasks(S.batch, 'all')">任务中心</button>
  </footer>
</template>

<style scoped>
.foot{grid-column:1/-1;height:var(--status-h,34px);display:flex;align-items:center;gap:var(--sp3);
  padding:0 var(--sp3);overflow:hidden;background:var(--bg-surface);border-top:1px solid var(--border-subtle);
  font-size:var(--fs-status);font-weight:500;color:var(--text-secondary);white-space:nowrap}
.bar{width:132px;flex:none;height:6px;background:var(--bg-input);border-radius:3px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--text-secondary);transition:width 140ms var(--ease)}
.bar.live i{background:var(--accent)}
.k{color:var(--text-secondary)}.k b{color:var(--text-primary);font-weight:600;font-size:var(--fs-value)}
.k.now{min-width:0;overflow:hidden;text-overflow:ellipsis}
.k.now b{max-width:22em;overflow:hidden;text-overflow:ellipsis;display:inline-block;vertical-align:bottom}
.mode.running{color:var(--accent)}
.mode.paused{color:var(--warning)}
.state-error{color:var(--warning)}
.ctl{display:flex;align-items:center;gap:2px;flex:none}
.ctl button{display:inline-flex;align-items:center;gap:4px;padding:1px 7px}
.foot button{height:calc(26px * var(--ui-scale));padding:0 10px;font-size:var(--fs-card);white-space:nowrap}
.danger{color:var(--danger)}
.grow{flex:1}
.dim{color:var(--text-group);font-weight:400}
</style>
