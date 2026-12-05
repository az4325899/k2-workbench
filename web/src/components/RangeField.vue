<script setup lang="ts">
// 双端范围滑块：两个手柄 + 精确输入，min 不得大于 max
import { computed } from 'vue'

const props = defineProps<{
  min: number; max: number; step?: number
  lo: number; hi: number
  label?: string; loLabel?: string; hiLabel?: string
}>()
const emit = defineEmits<{ 'update:lo': [v: number]; 'update:hi': [v: number] }>()

const st = computed(() => props.step ?? 0.01)
const span = computed(() => props.max - props.min || 1)
const pct = (v: number) => Math.max(0, Math.min(100, ((v - props.min) / span.value) * 100))
const fmt = (v: number) => Number(v.toFixed(2))

function drag(which: 'lo' | 'hi', e: PointerEvent) {
  const el = (e.currentTarget as HTMLElement).closest('.track') as HTMLElement
  const rect = el.getBoundingClientRect()
  const move = (ev: PointerEvent) => {
    const k = Math.max(0, Math.min(1, (ev.clientX - rect.left) / (rect.width || 1)))
    const raw = props.min + k * span.value
    const v = Math.round(raw / st.value) * st.value
    if (which === 'lo') emit('update:lo', fmt(Math.min(v, props.hi)))
    else emit('update:hi', fmt(Math.max(v, props.lo)))
  }
  move(e)
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
const bad = computed(() => props.lo > props.hi)
</script>

<template>
  <div class="rf" :class="{ bad }">
    <div class="lbl" v-if="label">{{ label }}
      <span class="mono dim">{{ lo }} – {{ hi }}</span>
    </div>
    <div class="track">
      <i class="rail"></i>
      <i class="fill" :style="{ left: pct(lo) + '%', width: (pct(hi) - pct(lo)) + '%' }"></i>
      <i class="handle" :style="{ left: pct(lo) + '%' }" @pointerdown="drag('lo', $event)"></i>
      <i class="handle" :style="{ left: pct(hi) + '%' }" @pointerdown="drag('hi', $event)"></i>
    </div>
    <div class="nums">
      <label class="n">
        <span>{{ loLabel || '下限' }}</span>
        <input type="number" :min="min" :max="max" :step="st" :value="lo"
               @input="emit('update:lo', Math.min(+($event.target as HTMLInputElement).value, hi))" />
      </label>
      <label class="n">
        <span>{{ hiLabel || '上限' }}</span>
        <input type="number" :min="min" :max="max" :step="st" :value="hi"
               @input="emit('update:hi', Math.max(+($event.target as HTMLInputElement).value, lo))" />
      </label>
    </div>
    <div v-if="bad" class="err mono">下限不能大于上限</div>
  </div>
</template>

<style scoped>
.rf{display:flex;flex-direction:column;gap:5px}
.lbl{display:flex;justify-content:space-between;font-size:var(--fs-12);color:var(--text-secondary)}
.dim{color:var(--text-group);font-size:var(--fs-10-5)}
.track{position:relative;height:22px;display:flex;align-items:center}
.rail{position:absolute;left:0;right:0;height:4px;border-radius:2px;background:var(--bg-input);
  box-shadow:inset 0 0 0 1px var(--border-default)}
.fill{position:absolute;height:4px;border-radius:2px;background:rgba(210,245,120,.55)}
.handle{position:absolute;width:10px;height:16px;margin-left:-5px;border-radius:2px;background:var(--text-secondary);
  border:1px solid var(--border-selected);cursor:ew-resize;box-shadow:var(--highlight-top);touch-action:none}
.handle:hover{background:var(--accent)}
.nums{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.n{display:flex;align-items:center;gap:4px;font-size:var(--fs-10-5);color:var(--text-group)}
.n input{height:22px;font-size:var(--fs-11)}
.err{font-size:var(--fs-10-5);color:var(--danger)}
.bad .fill{background:rgba(215,124,124,.5)}
</style>
