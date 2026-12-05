<script setup lang="ts">
import { computed, ref } from 'vue'
import { S, pullState } from '../stores/useApp'
const pct = computed(() => {
  const t = S.stat.total || 0
  return t ? Math.round(((S.stat.done + S.stat.fail) / t) * 100) : 0
})
const modeTxt = computed(() => ({ idle: '空闲', running: '运行中', paused: '已暂停', stopping: '停止中', draining: '收尾中' })[S.stat.mode] || '—')
const lastUpdate = computed(() => S.stateUpdatedAt ? new Date(S.stateUpdatedAt).toLocaleTimeString('zh-CN', { hour12: false }) : '')
const syncing = ref(false)
async function sync() {
  syncing.value = true
  try { await pullState() } finally { syncing.value = false }
}
const live = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(String(S.stat.mode)))
const fmt = (s: number) => s >= 60 ? `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, '0')}s` : `${Math.round(s || 0)}s`

</script>
<template>
  <footer class="foot">
    <span v-if="S.stateError" class="state-error" role="status" :title="S.stateError">状态更新失败 · {{ lastUpdate ? `数据截至 ${lastUpdate}` : '暂无数据' }}</span>
    <span class="k scope mono" title="当前创作批次的统计；任务中心列表顶部是所选范围的计数">当前批次</span>
    <div class="bar" :class="{ live: live && !S.stateError }"><i :style="{ width: pct + '%' }"></i></div>
    <span class="mono">{{ pct }}%</span>
    <span class="k">完成 <b>{{ S.stat.done || 0 }}</b></span>
    <span class="k">运行 <b>{{ S.stat.running || 0 }}</b></span>
    <span class="k">等待 <b>{{ S.stat.pending || 0 }}</b></span>
    <span class="k">失败 <b>{{ S.stat.fail || 0 }}</b></span>
    <div class="grow"></div>
    <span class="k mono">{{ modeTxt }}</span>
    <span class="k mono">用时 {{ fmt(S.stat.elapsed) }}</span>
    <span class="k mono">剩余 {{ S.stat.eta ? fmt(S.stat.eta) : '—' }}</span>
    <button class="ghost" :disabled="syncing || !S.ready" @click="sync">{{ syncing ? '更新中…' : S.stateError ? '重试更新' : '刷新状态' }}</button>
  </footer>
</template>
<style scoped>
.foot{grid-column:1/-1;height:30px;display:flex;align-items:center;gap:12px;padding:0 12px;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);font-size:var(--fs-11-5);color:var(--text-group)}
.bar{width:150px;height:4px;background:var(--bg-input);border-radius:2px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--text-secondary);transition:width 140ms var(--ease)}
.scope{color:var(--text-group)}
.bar.live i{background:var(--accent)}
.k b{color:var(--text-primary);font-weight:600}
.state-error{color:var(--warning);white-space:nowrap}
.foot button{padding:1px 8px;white-space:nowrap}
</style>
