<script setup lang="ts">
import Icon from '../components/Icon.vue'
import { S, say } from '../stores/useApp'
const items = [
  { k: 'work', n: 'image', t: '创作工作台' },
  { k: 'lora', n: 'layers', t: 'LoRA 资产库' },
  { k: 'gallery', n: 'grid', t: '作品画廊' },
  { k: 'matrix', n: 'matrix', t: 'X/Y 矩阵实验室' },
  { k: 'queue', n: 'queue', t: '任务中心' },
]
</script>
<template>
  <nav class="rail">
    <button v-for="it in items" :key="it.k" :class="{ on: S.ws === it.k }" :title="it.t"
            @click="(['work', 'lora', 'gallery', 'queue', 'matrix'].includes(it.k)) ? (S.ws = it.k as any) : say(it.t + '：后续阶段交付，不提供空壳入口')">
      <Icon :n="it.n" :s="18" />
    </button>
  </nav>
</template>
<style scoped>
.rail{grid-row:2;width:54px;background:var(--bg-app);border-right:1px solid var(--border-subtle);
  display:flex;flex-direction:column;align-items:center;padding-top:8px;gap:4px}
.rail button{width:38px;height:38px;display:grid;place-items:center;background:transparent;border:0;
  color:var(--text-group);box-shadow:none;border-radius:var(--r-sm)}
.rail button:hover{background:var(--bg-hover);color:var(--text-secondary)}
.rail button.on{color:var(--text-primary);background:var(--bg-selected);box-shadow:0 0 0 1px var(--border-selected) inset}
</style>
