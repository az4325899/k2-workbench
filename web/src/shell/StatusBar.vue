<script setup lang="ts">
import { computed } from 'vue'
import { S, pullState } from '../stores/useApp'
const pct = computed(() => {
  const t = S.stat.total || 0
  return t ? Math.round(((S.stat.done + S.stat.fail) / t) * 100) : 0
})
const modeTxt = computed(() => ({ idle: '空闲', running: '运行中', paused: '已暂停', stopping: '停止中' } as any)[S.stat.mode] || '—')
const live = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(String(S.stat.mode)))
const fmt = (s: number) => s >= 60 ? `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, '0')}s` : `${Math.round(s || 0)}s`
</script>
<template>
  <footer class="foot">
    <div class="bar" :class="{ live }"><i :style="{ width: pct + '%' }"></i></div>
    <span class="mono">{{ pct }}%</span>
    <span class="k">完成 <b>{{ S.stat.done || 0 }}</b></span>
    <span class="k">运行 <b>{{ S.stat.running || 0 }}</b></span>
    <span class="k">等待 <b>{{ S.stat.pending || 0 }}</b></span>
    <span class="k">失败 <b>{{ S.stat.fail || 0 }}</b></span>
    <div class="grow"></div>
    <span class="k mono">{{ modeTxt }}</span>
    <span class="k mono">用时 {{ fmt(S.stat.elapsed) }}</span>
    <span class="k mono">剩余 {{ S.stat.eta ? fmt(S.stat.eta) : '—' }}</span>
    <button class="ghost" @click="pullState()">对账</button>
  </footer>
</template>
<style scoped>
.foot{grid-column:1/-1;height:30px;display:flex;align-items:center;gap:12px;padding:0 12px;
  background:var(--bg-surface);border-top:1px solid var(--border-subtle);font-size:11.5px;color:var(--text-group)}
.bar{width:150px;height:4px;background:var(--bg-input);border-radius:2px;overflow:hidden}
.bar i{display:block;height:100%;background:rgba(255,255,255,.26);transition:width 140ms var(--ease)}
.bar.live i{background:var(--accent)}
.k b{color:var(--text-primary);font-weight:600}
.foot button{padding:1px 8px}
</style>
