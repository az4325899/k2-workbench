<script setup lang="ts">
import { computed } from 'vue'
import Icon from '../components/Icon.vue'
import { S, refresh, say } from '../stores/useApp'
defineEmits<{ (e: 'import'): void }>()
const online = computed(() => S.stat.comfy ?? S.comfy)
const busy = computed(() => ['running', 'paused', 'stopping', 'draining'].includes(S.stat.mode))
const pct = computed(() => S.stat.total
  ? Math.round(((S.stat.done || 0) + (S.stat.fail || 0)) / S.stat.total * 100) : 0)
</script>
<template>
  <header class="top">
    <button v-if="!S.wide" class="ghost railbtn" title="批次面板" @click="S.panel = !S.panel">
      <Icon n="list" :s="16" />
    </button>
    <div class="brand">KREA<span>STUDIO</span></div>
    <div class="sep"></div>
    <div class="proj">{{ S.batches.find(b => b.id === S.batch)?.name || '未选择批次' }}</div>
    <div class="grow"></div>
    <!-- 全局生成进度 / 队列状态：任何页面都能看到 -->
    <button class="prog" :class="{ live: busy }" title="打开任务中心" @click="S.ws = 'queue'">
      <i></i>
      <span v-if="busy">{{ S.stat.mode === 'paused' ? '已暂停' : '生成中' }} {{ S.stat.done }}/{{ S.stat.total }}</span>
      <span v-else>空闲</span>
      <span v-if="S.stat.total" class="bar"><b :style="{ width: pct + '%' }"></b></span>
    </button>
    <div class="status" :class="{ ok: online }">
      <i></i>{{ online ? 'ComfyUI 在线' : 'ComfyUI 离线' }}
    </div>
    <div class="status mono" v-if="S.stat.vram?.total">
      显存 {{ S.stat.vram.free }} / {{ S.stat.vram.total }} MB
    </div>
    <button class="ghost" title="刷新" @click="refresh().then(() => say('已刷新'))"><Icon n="layers" /></button>
    <button @click="$emit('import')"><Icon n="upload" /> 导入</button>
  </header>
</template>
<style scoped>
.top{grid-column:1/-1;display:flex;align-items:center;gap:12px;padding:0 12px;height:44px;
  background:var(--bg-surface);border-bottom:1px solid var(--border-subtle)}
.brand{font-weight:700;letter-spacing:.12em;font-size:12px;color:var(--text-primary)}
.brand span{color:var(--text-group);margin-left:6px;letter-spacing:.18em}
.sep{width:1px;height:16px;background:var(--border-default)}
.railbtn{padding:4px 6px}
.proj{font-size:12px;color:var(--text-secondary);max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.status{display:flex;align-items:center;gap:6px;font-size:11.5px;color:var(--text-group)}
.status i{width:6px;height:6px;border-radius:50%;background:var(--danger)}
.status.ok i{background:var(--accent)}
.prog{display:flex;align-items:center;gap:6px;font-size:11px;padding:3px 9px;background:var(--bg-input);
  border:1px solid var(--border-subtle);border-radius:var(--r-sm);color:var(--text-group);box-shadow:none}
.prog i{width:6px;height:6px;border-radius:50%;background:var(--text-group)}
.prog.live{color:var(--accent);border-color:rgba(210,245,120,.35)}
.prog.live i{background:var(--accent)}
.prog .bar{width:54px;height:3px;background:rgba(255,255,255,.1);border-radius:2px;overflow:hidden}
.prog .bar b{display:block;height:100%;background:var(--accent);transition:width .3s}
</style>
