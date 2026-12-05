<script setup lang="ts">
// 一体化数值滑槽：拖拽微调 / 单击输入 / 方向键 / 双击复位（方案 §1.4-1）
import { computed, ref } from 'vue'
const props = withDefaults(defineProps<{
  modelValue: number; min?: number; max?: number; step?: number; label?: string; unit?: string
}>(), { min: 0, max: 100, step: 1, label: '', unit: '' })
const emit = defineEmits<{ 'update:modelValue': [v: number] }>()
const editing = ref(false)
const txt = ref('')
const pct = computed(() => Math.max(0, Math.min(100,
  ((props.modelValue - props.min) / (props.max - props.min || 1)) * 100)))

function clamp(v: number) {
  const s = props.step
  const snapped = Math.round(v / s) * s
  return +Math.min(props.max, Math.max(props.min, snapped)).toFixed(4)
}
function start(e: PointerEvent) {
  const el = e.currentTarget as HTMLElement
  el.setPointerCapture(e.pointerId)
  const move = (ev: PointerEvent) => {
    const r = el.getBoundingClientRect()
    const k = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width))
    emit('update:modelValue', clamp(props.min + k * (props.max - props.min)))
  }
  move(e)
  const up = () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up) }
  el.addEventListener('pointermove', move)
  el.addEventListener('pointerup', up)
}
function commit() {
  const v = parseFloat(txt.value)
  if (!isNaN(v)) emit('update:modelValue', clamp(v))
  editing.value = false
}
</script>
<template>
  <div class="scrub" @pointerdown="start" @dblclick="editing = true" :title="`${label} 双击输入精确值`">
    <span class="name">{{ label }}</span>
    <span class="fill" :style="{ width: pct + '%' }"></span>
    <input v-if="editing" class="edit mono" v-model="txt" @blur="commit" @keyup.enter="commit"
           @keydown.esc="editing = false" autofocus />
    <span v-else class="val mono">{{ modelValue }}<i v-if="unit">{{ unit }}</i></span>
  </div>
</template>
<style scoped>
.scrub{position:relative;height:28px;border:1px solid var(--border-default);border-radius:var(--r-sm);
  background:var(--bg-input);display:flex;align-items:center;justify-content:space-between;
  padding:0 8px;cursor:ew-resize;overflow:hidden;user-select:none;box-shadow:var(--highlight-top)}
.scrub:hover{border-color:var(--border-selected)}
.fill{position:absolute;left:0;top:0;bottom:0;background:rgba(255,255,255,.07);}
.name{position:relative;font-size:var(--fs-12);color:var(--text-secondary)}
.val{position:relative;color:var(--text-primary)}
.val i{color:var(--text-group);font-style:normal;margin-left:2px}
.edit{position:absolute;inset:1px;width:auto;padding:0 8px;text-align:right;border:0;background:var(--bg-elevated)}
</style>
