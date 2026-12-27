<script setup lang="ts">
// 全局导航：折叠(图标) / 展开(图标+名称)，宽度可拖、状态持久化，设置固定在底部
import { computed, ref } from 'vue'
import Icon from '../components/Icon.vue'
import { S, say } from '../stores/useApp'

const items = [
  { k: 'work', n: 'edit', t: '创作工作台', short: '创作' },
  { k: 'gallery', n: 'image', t: '作品画廊', short: '画廊' },
  { k: 'img2img', n: 'upload', t: '图生图', short: '图生图' },
  { k: 'hires', n: 'expand', t: '图片放大', short: '放大' },
  { k: 'repaint', n: 'brush', t: '图片重绘', short: '重绘' },
  { k: 'queue', n: 'queue', t: '任务中心', short: '任务' },
  { k: 'matrix', n: 'matrix', t: '风格实验室', short: '矩阵' },
  { k: 'lora', n: 'layers', t: '模型资源中心', short: '模型' },
  { k: 'library', n: 'library', t: '标签与提示词库', short: '词库' },
]
const open = ref(localStorage.getItem('ks_navOpen') === '1')
const width = ref(Number(localStorage.getItem('ks_navW') || 152))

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
    width.value = Math.min(240, Math.max(144, base + (ev.clientX - sx)))
    open.value = true
    apply()
  }
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
function go(k: string) {
  if (['work', 'gallery', 'img2img', 'hires', 'repaint', 'lora', 'library', 'matrix', 'queue'].includes(k)) S.ws = k as any
  else say('该工作区后续交付')
}
</script>

<template>
  <nav class="rail" :class="{ open }" :style="{ width: `calc(${w}px * var(--ui-scale, 1))` }">
    <button class="tgl" :title="open ? '折叠导航' : '展开导航'" @click="toggle">
      <Icon :n="open ? 'list' : 'grid'" :s="16" />
      <span v-if="open" class="txt">折叠</span>
    </button>

    <div class="items">
      <button v-for="it in items" :key="it.k" :class="{ on: S.ws === it.k }" :title="it.t" :aria-label="it.t"
              :aria-current="S.ws === it.k ? 'page' : undefined" @click="go(it.k)">
        <Icon :n="it.n" :s="18" />
        <span class="txt">{{ open ? it.t : it.short }}</span>
      </button>
    </div>

    <div class="bottom">
      <button title="快捷键一览（?）" aria-label="快捷键一览" @click="S.shortcutsOpen = true">
        <span class="help-mark">?</span><span v-if="open" class="txt">快捷键</span>
      </button>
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
  display:flex;flex-direction:column;padding:var(--sp2) 6px;gap:2px;position:relative;transition:width 120ms var(--ease)}
button{display:flex;align-items:center;gap:10px;height:calc(40px * var(--ui-scale) * var(--density));padding:0 10px;
  border:0;background:transparent;color:var(--text-secondary);border-radius:var(--r-sm);
  white-space:nowrap;overflow:hidden;font-size:var(--fs-nav);font-weight:500;justify-content:flex-start}
button:hover{background:var(--bg-hover);color:var(--text-primary)}
button.on{background:var(--bg-selected);color:var(--text-primary);box-shadow:inset 0 0 0 1px var(--border-selected);
  font-weight:600}
.tgl{color:var(--text-group);font-size:var(--fs-card);font-weight:400}
.txt{font-size:var(--fs-nav);overflow:hidden;text-overflow:ellipsis}
.items{display:flex;flex-direction:column;gap:2px;flex:1;margin-top:var(--sp2)}
.bottom{display:flex;flex-direction:column;border-top:1px solid var(--border-subtle);padding-top:var(--sp2)}
.resizer{position:absolute;top:0;right:-3px;bottom:0;width:6px;cursor:col-resize}
.resizer:hover{background:color-mix(in srgb, var(--accent) 30%, transparent)}
.rail{min-height:0;overflow-y:auto;scrollbar-width:thin}
.rail:not(.open) .items button{height:calc(56px * var(--ui-scale));flex-direction:column;justify-content:center;gap:5px;padding:0;flex-shrink:0}
.rail:not(.open) .txt{font-size:var(--fs-hint)}
.rail:not(.open) .tgl,.rail:not(.open) .bottom button{padding:0;justify-content:center}
.items button:nth-child(5){margin-bottom:var(--sp3)}
.items button.on{background:var(--bg-elevated);box-shadow:inset 2px 0 var(--text-secondary)}
.help-mark{display:grid;place-items:center;width:17px;height:17px;border-radius:50%;border:1px solid currentColor;font-size:12px}
.rail.open{overflow:visible}
@media(max-height:640px){.rail:not(.open) .items button{height:44px}}
</style>
