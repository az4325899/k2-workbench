<script setup lang="ts">
// 模型感知的数值控件：常用范围精细滑轨 + 扩展范围 + 精确输入 + 恢复默认
import { computed, ref, watch } from 'vue'

export type ParamCfg = {
  min: number; max: number; step: number; precision?: number
  common?: [number, number]; def?: number; recommended?: number | string
}

const props = defineProps<{
  modelValue: number; cfg: ParamCfg; label: string; unit?: string; disabled?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [v: number] }>()

const wide = ref(false)
const editing = ref(false)
const txt = ref('')

const lo = computed(() => (wide.value || !props.cfg.common ? props.cfg.min : props.cfg.common[0]))
const hi = computed(() => (wide.value || !props.cfg.common ? props.cfg.max : props.cfg.common[1]))
const prec = computed(() => props.cfg.precision ?? 2)
const fmt = (v: number) => Number(v.toFixed(prec.value))

const pct = computed(() => {
  const span = hi.value - lo.value || 1
  return Math.max(0, Math.min(100, ((props.modelValue - lo.value) / span) * 100))
})
const outOfCommon = computed(() => !!props.cfg.common && (props.modelValue < props.cfg.common[0] || props.modelValue > props.cfg.common[1]))

function clamp(v: number) {
  const st = props.cfg.step || 0.01
  const snapped = Math.round(v / st) * st
  return fmt(Math.min(props.cfg.max, Math.max(props.cfg.min, snapped)))
}
function set(v: number) { emit('update:modelValue', clamp(v)) }

function drag(e: PointerEvent) {
  if (props.disabled) return
  const el = e.currentTarget as HTMLElement
  const r = el.getBoundingClientRect()
  const apply = (cx: number) => {
    const k = Math.max(0, Math.min(1, (cx - r.left) / (r.width || 1)))
    set(lo.value + k * (hi.value - lo.value))
  }
  apply(e.clientX)
  const move = (ev: PointerEvent) => apply(ev.clientX)
  const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
function begin() { editing.value = true; txt.value = String(props.modelValue) }
function commit() {
  const v = parseFloat(txt.value)
  if (!Number.isNaN(v)) set(v)
  editing.value = false
}
function reset() { set(props.cfg.def ?? props.cfg.recommended as number ?? props.cfg.min) }
function key(e: KeyboardEvent) {
  const st = props.cfg.step || 0.01
  if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { e.preventDefault(); set(props.modelValue + st) }
  if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { e.preventDefault(); set(props.modelValue - st) }
  if (e.key === 'Home') { e.preventDefault(); set(props.cfg.def ?? props.cfg.min) }
}
watch(() => props.modelValue, () => { if (!editing.value) txt.value = String(props.modelValue) })
</script>

<template>
  <div class="pf" :class="{ off: disabled }">
    <label class="lbl">
      <span>{{ label }}</span>
      <span v-if="cfg.recommended !== undefined" class="rec mono">推荐 {{ cfg.recommended }}</span>
    </label>

    <div class="track" tabindex="0" @pointerdown="drag" @keydown="key" @dblclick="begin">
      <i class="fill" :style="{ width: pct + '%' }"></i>
      <i v-if="cfg.common" class="mark" :style="{ left: ((cfg.recommended as number) !== undefined ? ((Number(cfg.recommended) - lo) / (hi - lo) * 100) : 0) + '%' }"></i>
      <input v-if="editing" class="num mono" v-model="txt" @blur="commit" @keyup.enter="commit"
             @keydown.esc="editing = false" autofocus />
      <span v-else class="val mono">{{ modelValue }}<i v-if="unit">{{ unit }}</i></span>
    </div>

    <div class="under">
      <span class="mono range">{{ lo }}–{{ hi }}</span>
      <span v-if="outOfCommon" class="mono warn">超出常用范围</span>
      <button class="ghost tiny" :class="{ on: wide }" @click="wide = !wide">{{ wide ? '常用' : '扩展' }}</button>
      <button class="ghost tiny" @click="reset">默认</button>
    </div>
  </div>
</template>

<style scoped>
.pf{display:flex;flex-direction:column;gap:4px}
.lbl{display:flex;justify-content:space-between;align-items:baseline;font-size:12px;color:var(--text-secondary)}
.rec{font-size:10px;color:var(--text-group)}
.track{position:relative;height:28px;background:var(--bg-input);border:1px solid var(--border-default);
  border-radius:var(--r-sm);display:flex;align-items:center;justify-content:flex-end;padding:0 8px;
  cursor:ew-resize;overflow:hidden;box-shadow:var(--highlight-top);outline:none}
.track:focus-visible{border-color:var(--accent)}
.fill{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,rgba(210,245,120,.10),rgba(210,245,120,.22));
  border-right:1px solid rgba(210,245,120,.55);transition:width 80ms linear}
.mark{position:absolute;top:0;bottom:0;width:1px;background:rgba(255,255,255,.18)}
.val{position:relative;color:var(--text-primary);font-size:12px}
.val i{color:var(--text-group);font-style:normal;margin-left:2px}
.num{position:absolute;inset:1px;width:auto;text-align:right;border:0;background:var(--bg-elevated);padding:0 8px}
.under{display:flex;align-items:center;gap:6px;font-size:10px;color:var(--text-group)}
.range{margin-right:auto}
.warn{color:var(--warning)}
.tiny{padding:0 5px;font-size:10px;line-height:16px;background:transparent;border-color:var(--border-subtle);box-shadow:none}
.tiny.on{color:var(--accent);border-color:rgba(210,245,120,.4)}
.off{opacity:.5;pointer-events:none}
</style>
