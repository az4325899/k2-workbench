<script setup lang="ts">
// 模型感知的数值控件：单击直接输入 / 拖动超过 4px 才改值
import { computed, onUnmounted, ref, watch } from 'vue'

export type ParamCfg = {
  min: number; max: number; step: number; precision?: number
  common?: [number, number]; def?: number; recommended?: number | string
}

const props = defineProps<{
  modelValue: number; cfg: ParamCfg; label: string; unit?: string; disabled?: boolean
  overridden?: boolean
  /** 参数来源：global 继承 / batch 本批覆盖 / task 单任务锁定；点击标签恢复继承 */
  layer?: 'global' | 'batch' | 'task'
}>()
const emit = defineEmits<{ 'update:modelValue': [v: number]; unlock: [] }>()

const wide = ref(false)
const editing = ref(false)
const hover = ref(false)
const txt = ref('')
const draftValue = ref<number>()
const shownValue = computed(() => draftValue.value ?? props.modelValue)
let endDrag: (() => void) | undefined
onUnmounted(() => endDrag?.())

const lo = computed(() => (wide.value || !props.cfg.common ? props.cfg.min : props.cfg.common[0]))
const hi = computed(() => (wide.value || !props.cfg.common ? props.cfg.max : props.cfg.common[1]))
const prec = computed(() => props.cfg.precision ?? 2)
const fmt = (v: number) => Number(v.toFixed(prec.value))

const pct = computed(() => {
  const span = hi.value - lo.value || 1
  return Math.max(0, Math.min(100, ((shownValue.value - lo.value) / span) * 100))
})
const outOfCommon = computed(() => !!props.cfg.common && (props.modelValue < props.cfg.common[0] || props.modelValue > props.cfg.common[1]))

function clamp(v: number) {
  const st = props.cfg.step || 0.01
  const snapped = Math.round(v / st) * st
  return fmt(Math.min(props.cfg.max, Math.max(props.cfg.min, snapped)))
}
function set(v: number) { emit('update:modelValue', clamp(v)) }

/** 按下先不动作；移动超过 4px 才算拖拽，否则抬手进入精确输入 */
function down(e: PointerEvent) {
  if (props.disabled || editing.value || e.button !== 0 || endDrag) return
  const el = e.currentTarget as HTMLElement
  const r = el.getBoundingClientRect()
  const { clientX: x0, clientY: y0, pointerId } = e
  const move = (ev: PointerEvent) => {
    if (ev.pointerId !== pointerId) return
    if (draftValue.value === undefined && Math.abs(ev.clientX - x0) < 4 && Math.abs(ev.clientY - y0) < 4) return
    const k = Math.max(0, Math.min(1, (ev.clientX - r.left) / (r.width || 1)))
    draftValue.value = clamp(lo.value + k * (hi.value - lo.value))
  }
  const up = (ev: PointerEvent) => {
    if (ev.pointerId !== pointerId) return
    const value = draftValue.value
    endDrag?.()
    if (value === undefined) begin()
    else if (value !== props.modelValue) set(value)
  }
  const cancel = (ev: PointerEvent) => { if (ev.pointerId === pointerId) endDrag?.() }
  endDrag = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', cancel)
    draftValue.value = undefined
    endDrag = undefined
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  window.addEventListener('pointercancel', cancel)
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
  if (e.key === 'Enter') { e.preventDefault(); begin() }
}
watch(() => props.modelValue, () => { if (!editing.value) txt.value = String(props.modelValue) })
</script>

<template>
  <div class="pf" :class="{ off: disabled }" @mouseenter="hover = true" @mouseleave="hover = false">
    <label class="lbl">
      <i v-if="layer" class="lv" :class="[layer, { static: layer === 'global' }]"
         :title="layer === 'global' ? '继承全局默认值（没有上层可恢复）' : layer === 'batch' ? '本批次覆盖，点击恢复继承全局' : '单任务锁定，点击恢复继承'"
         @click.stop="layer !== 'global' && emit('unlock')">{{ layer === 'global' ? '全' : layer === 'batch' ? '批' : '锁' }}</i>
      <i v-else-if="overridden" class="ov" title="已被上层覆盖，点击恢复继承" @click.stop="emit('unlock')"></i>
      <span>{{ label }}</span>
      <span class="tools">
        <template v-if="hover">
          <button v-if="cfg.common" class="ghost tiny" :class="{ on: wide }" @click="wide = !wide">{{ wide ? '常用' : '扩展' }}</button>
          <button class="ghost tiny" @click="reset">默认</button>
        </template>
        <span v-else-if="cfg.recommended !== undefined" class="rec mono">推荐 {{ cfg.recommended }}</span>
        <span v-else-if="outOfCommon" class="warn mono">超范围</span>
      </span>
    </label>

    <div class="track" role="slider" :tabindex="disabled ? -1 : 0" :aria-label="label" :aria-disabled="!!disabled"
         :aria-valuemin="cfg.min" :aria-valuemax="cfg.max" :aria-valuenow="shownValue" @pointerdown="down" @keydown="key">
      <i class="fill" :style="{ width: pct + '%' }"></i>
      <i v-if="cfg.common" class="mark" :style="{ left: ((cfg.recommended as number) !== undefined ? ((Number(cfg.recommended) - lo) / (hi - lo) * 100) : 0) + '%' }"></i>
      <input v-if="editing" class="num mono" v-model="txt" @blur="commit" @keyup.enter="commit"
             @keydown.esc="editing = false" @keydown.stop autofocus />
      <span v-else class="val mono">{{ shownValue }}<i v-if="unit">{{ unit }}</i></span>
    </div>
  </div>
</template>

<style scoped>
.pf{display:flex;flex-direction:column;gap:4px;position:relative}
.lbl{display:flex;justify-content:space-between;position:relative;align-items:baseline;gap:6px;font-size:var(--fs-12);color:var(--text-secondary);
  min-height:16px}
.rec{font-size:var(--fs-10);color:var(--text-group)}
.warn{font-size:var(--fs-10);color:var(--warning)}
.tools{display:flex;gap:2px;flex:none}
.track{position:relative;height:28px;background:var(--bg-input);border:1px solid var(--border-default);
  border-radius:var(--r-sm);display:flex;align-items:center;justify-content:flex-end;padding:0 8px;
  cursor:ew-resize;overflow:hidden;box-shadow:var(--highlight-top);outline:none}
.track:focus-visible{border-color:var(--border-selected)}
.fill{position:absolute;left:0;top:0;bottom:0;background:rgba(255,255,255,.10);
  border-right:1px solid rgba(255,255,255,.32);transition:width 80ms linear}
.mark{position:absolute;top:0;bottom:0;width:1px;background:rgba(255,255,255,.18)}
.val{position:relative;color:var(--text-primary);font-size:var(--fs-12)}
.val i{color:var(--text-group);font-style:normal;margin-left:2px}
.num{position:absolute;inset:1px;width:auto;text-align:right;border:0;background:var(--bg-elevated);padding:0 8px}
.tiny{padding:0 5px;font-size:var(--fs-10);line-height:15px;background:transparent;border-color:transparent;box-shadow:none;
  color:var(--text-group)}
.tiny:hover{color:var(--text-primary);background:var(--bg-hover)}
.tiny.on{color:var(--accent)}
.ov{position:absolute;left:-9px;top:5px;width:4px;height:4px;border-radius:50%;background:var(--accent);
  cursor:pointer;opacity:.9}
.lv{position:absolute;left:-11px;top:1px;font-style:normal;font-size:var(--fs-9-5);line-height:13px;
  width:14px;text-align:center;border-radius:2px;cursor:pointer;color:var(--text-group);
  border:1px solid var(--border-subtle);background:var(--bg-input)}
.lv.static{cursor:default}
.lv.batch{color:var(--text-primary);border-color:var(--border-selected)}
.lv.task{color:var(--warning);border-color:rgba(214,180,119,.5)}
.lv:hover{border-color:var(--text-secondary)}
.ov:hover{box-shadow:0 0 0 3px rgba(210,245,120,.18)}
.off{opacity:.5;pointer-events:none}
</style>
