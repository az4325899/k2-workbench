<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps<{ label: '宽' | '高'; value: number; readonly: boolean }>()
const emit = defineEmits<{ preview: [value: number]; commit: [] }>()
const input = ref<HTMLInputElement>()
// 直接键入时保留未写完的数字，不能让上一次保存的回包替换光标下的文本。
const text = ref<string>()
const arrows = [{ delta: 8, action: '增加' }, { delta: -8, action: '减小' }]
let timer: number | undefined

function finishText() {
  if (text.value === undefined) return
  const raw = input.value!.valueAsNumber
  text.value = undefined
  if (!Number.isFinite(raw)) return
  emit('preview', raw)
  emit('commit')
}

function start(delta: number, event: PointerEvent | KeyboardEvent) {
  if (props.readonly || timer !== undefined) return
  if (event instanceof PointerEvent) {
    if (!event.isPrimary || event.button !== 0) return
    const button = event.currentTarget as HTMLButtonElement
    button.setPointerCapture(event.pointerId)
    input.value?.focus({ preventScroll: true })
  } else if (event.repeat) return
  const step = () => {
    const raw = input.value!.valueAsNumber
    text.value = undefined
    emit('preview', (Number.isFinite(raw) ? raw : props.value) + delta)
  }
  step()
  timer = window.setTimeout(function repeat() {
    step()
    timer = window.setTimeout(repeat, 65)
  }, 300)
}

function stop() {
  if (timer === undefined) return
  window.clearTimeout(timer)
  timer = undefined
  emit('commit')
}
watch(() => props.readonly, disabled => { if (disabled) stop() })
onMounted(() => window.addEventListener('blur', stop))
onUnmounted(() => {
  window.clearTimeout(timer)
  window.removeEventListener('blur', stop)
})
</script>

<template>
  <div class="dimension">
    <label>{{ label }}<input ref="input" type="number" min="64" max="4096" step="8"
      :value="text ?? value" :readonly="readonly"
      @input="text = ($event.target as HTMLInputElement).value" @change="finishText"
      @keydown.enter.prevent="input?.blur()" @blur="stop"
      @keydown.up.prevent="start(8, $event)" @keydown.down.prevent="start(-8, $event)"
      @keyup.up.down="stop" /></label>
    <span class="arrows">
      <button v-for="a in arrows" :key="a.delta" type="button" tabindex="-1" :disabled="readonly"
              :aria-label="a.action + label + '度'" :title="a.action + label + '度 8 px，长按连续调整'"
              @pointerdown.prevent="start(a.delta, $event)" @pointerup="stop"
              @pointercancel="stop" @lostpointercapture="stop" @contextmenu.prevent
              @click="if ($event.detail === 0) { emit('preview', value + a.delta); emit('commit') }">
        <i aria-hidden="true"></i>
      </button>
    </span>
  </div>
</template>

<style scoped>
.dimension{position:relative;flex:1;min-width:0}
label{display:flex;align-items:center;gap:var(--sp1);font-size:var(--fs-12);white-space:nowrap}
.dimension label input[type=number]{flex:1;min-width:0;height:var(--studio-control);text-align:right;
  font-size:var(--fs-value);font-variant-numeric:tabular-nums;padding:0 calc(25px * var(--ui-scale)) 0 4px;appearance:textfield}
input::-webkit-inner-spin-button,input::-webkit-outer-spin-button{-webkit-appearance:none;margin:0}
.arrows{position:absolute;right:2px;top:2px;bottom:2px;display:grid;grid-template-rows:1fr 1fr;width:calc(20px * var(--ui-scale))}
.arrows button{height:100%;min-height:0;padding:0;border:0;border-radius:2px;box-shadow:none;
  color:var(--text-secondary);background:transparent;touch-action:none;user-select:none}
.arrows button:hover{color:var(--text-primary);background:var(--bg-hover)}
.arrows button:active{color:var(--accent);background:var(--bg-selected)}
.arrows i{border:4px solid transparent;border-top:0;border-bottom-color:currentColor;pointer-events:none}
.arrows button:last-child i{transform:rotate(180deg)}
</style>
