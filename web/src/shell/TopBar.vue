<script setup lang="ts">
import Icon from '../components/Icon.vue'
import { S, refresh, say } from '../stores/useApp'
defineEmits<{ (e: 'import'): void }>()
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
    <div class="status" :class="{ ok: S.comfy }">
      <i></i>{{ S.comfy ? 'ComfyUI 在线' : 'ComfyUI 离线' }}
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
</style>
