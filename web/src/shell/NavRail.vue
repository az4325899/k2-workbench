<script setup lang="ts">
// 全局导航：折叠(图标) / 展开(图标+名称)，宽度可拖、状态持久化，设置固定在底部
import { computed, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say } from '../stores/useApp'

const items = [
  { k: 'work', n: 'edit', t: '创作工作台' },
  { k: 'gallery', n: 'image', t: '作品画廊' },
  { k: 'lora', n: 'layers', t: '模型资源中心' },
  { k: 'library', n: 'tag', t: '标签与提示词库' },
  { k: 'matrix', n: 'matrix', t: '风格实验室' },
  { k: 'queue', n: 'queue', t: '任务中心' },
]
const open = ref(localStorage.getItem('ks_navOpen') === '1')
const width = ref(Number(localStorage.getItem('ks_navW') || 176))

const w = computed(() => (open.value ? width.value : 54))

function apply() {
  document.documentElement.style.setProperty('--nav-w', w.value + 'px')
  localStorage.setItem('ks_navOpen', open.value ? '1' : '0')
  localStorage.setItem('ks_navW', String(width.value))
}
apply()

function toggle() {
  open.value = !open.value
  apply()
}
function drag(e: PointerEvent) {
  const sx = e.clientX
  const base = width.value
  const move = (ev: PointerEvent) => {
    width.value = Math.min(240, Math.max(150, base + (ev.clientX - sx)))
    open.value = true
    apply()
  }
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
function go(k: string) {
  if (['work', 'gallery', 'lora', 'library', 'matrix', 'queue'].includes(k)) S.ws = k as any
  else say('该工作区后续交付')
}
</script>

<template>
  <nav class="rail" :class="{ open }" :style="{ width: w + 'px' }">
    <button class="tgl" :title="open ? '折叠导航' : '展开导航'" @click="toggle">
      <Icon :n="open ? 'list' : 'grid'" :s="16" />
      <span v-if="open" class="txt">折叠</span>
    </button>

    <div class="items">
      <button v-for="it in items" :key="it.k" :class="{ on: S.ws === it.k }" :title="it.t" @click="go(it.k)">
        <Icon :n="it.n" :s="18" />
        <span v-if="open" class="txt">{{ it.t }}</span>
      </button>
    </div>

    <div class="bottom">
      <button title="系统设置" :class="{ on: S.settingsOpen }" @click="S.settingsOpen = true">
        <Icon n="gear" :s="18" />
        <span v-if="open" class="txt">系统设置</span>
      </button>
    </div>

    <div v-if="open" class="resizer" title="拖动调整导航宽度" @pointerdown="drag"></div>
  </nav>
</template>

<style scoped>
.rail{grid-row:2;background:var(--bg-app);border-right:1px solid var(--border-subtle);
  display:flex;flex-direction:column;padding:6px 6px 8px;gap:2px;position:relative;transition:width 120ms var(--ease)}
button{display:flex;align-items:center;gap:10px;height:36px;padding:0 9px;border:0;background:transparent;
  color:var(--text-group);box-shadow:none;border-radius:var(--r-sm);white-space:nowrap;overflow:hidden}
button:hover{background:var(--bg-hover);color:var(--text-secondary)}
button.on{background:var(--bg-selected);color:var(--text-primary);box-shadow:0 0 0 1px var(--border-selected) inset}
.tgl{color:var(--text-group);font-size:var(--fs-11-5)}
.txt{font-size:var(--fs-12-5);overflow:hidden;text-overflow:ellipsis}
.items{display:flex;flex-direction:column;gap:2px;flex:1;margin-top:4px}
.bottom{display:flex;flex-direction:column;border-top:1px solid var(--border-subtle);padding-top:6px}
.resizer{position:absolute;top:0;right:-2px;bottom:0;width:4px;cursor:col-resize}
.resizer:hover{background:rgba(210,245,120,.2)}
</style>
