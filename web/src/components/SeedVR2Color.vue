<script setup lang="ts">
import { computed, ref } from 'vue'
import { colorModes, type SeedColor, type SeedColors } from '../upscale'

const props = defineProps<{
  settings: SeedColors
  save: (key: keyof SeedColors, value: SeedColor | number) => void | Promise<void>
  disabled?: boolean
}>()

// 拖动只更新本地读数，松手后才提交；回读期间也保持最后一次输入。
const selecting = ref<SeedColor>()
const preview = ref<number>()
const pending = ref<number>()
const mode = computed(() => selecting.value ?? props.settings.seedvrColor)
const strength = computed(() => mode.value === 'none' ? 0 :
  preview.value ?? pending.value ?? props.settings.seedvrStrength)

async function changeMode(event: Event) {
  const value = (event.target as HTMLSelectElement).value as SeedColor
  selecting.value = value
  try { await props.save('seedvrColor', value) }
  finally { if (selecting.value === value) selecting.value = undefined }
}
let revision = 0
async function changeStrength(event: Event) {
  if (mode.value === 'none') return
  const id = ++revision
  const value = (event.target as HTMLInputElement).valueAsNumber
  pending.value = value
  preview.value = undefined
  try { await props.save('seedvrStrength', value) }
  finally { if (revision === id) pending.value = undefined }
}
</script>

<template>
  <div class="seed-color" role="group" aria-label="SeedVR2 校色">
    <label class="mode">
      校色方式
      <select aria-label="校色方式" :value="mode" :disabled="disabled" @change="changeMode">
        <option v-for="(name, key) in colorModes" :key="key" :value="key">{{ name }}</option>
      </select>
    </label>
    <label class="strength">
      色彩保持强度
      <output class="mono">{{ strength }}%</output>
      <input type="range" aria-label="色彩保持强度" min="0" max="100" step="1"
             :value="strength" :aria-valuetext="strength + '%'" :disabled="disabled || mode === 'none'"
             @input="preview = ($event.target as HTMLInputElement).valueAsNumber"
             @change="changeStrength" @pointercancel="preview = undefined" @blur="preview = undefined" />
    </label>
    <span class="hint">{{ mode === 'none' ? '使用放大模型原色，不校色。' : '0% 不校色，越高越保留原图色调。' }}</span>
  </div>
</template>

<style scoped>
.seed-color{display:grid;gap:var(--sp1);font-size:var(--fs-label);color:var(--text-secondary);min-width:0}
.mode{display:grid;grid-template-columns:4.4em minmax(0,1fr);align-items:center;gap:var(--sp2)}
.mode select{width:100%;min-width:0}
.strength{display:grid;grid-template-columns:1fr auto;align-items:center;gap:2px;margin-top:var(--sp1)}
.strength output{font-variant-numeric:tabular-nums;color:var(--text-primary)}
.strength input{grid-column:1/-1;width:100%;height:18px;margin:0;accent-color:var(--accent);cursor:pointer}
.strength input:disabled{cursor:not-allowed;opacity:.5}
.hint{font-size:var(--fs-hint);line-height:1.4;color:var(--text-group)}
</style>
