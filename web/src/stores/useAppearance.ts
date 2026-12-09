// 外观偏好：界面缩放、信息密度、提示词字号/字体。全部走 CSS 变量，不使用 transform。
import { computed, ref, watch } from 'vue'

export type Scale = 90 | 100 | 110 | 120 | 125
export type Density = 'compact' | 'comfortable' | 'roomy'
export type PromptFont = 'sans' | 'mono'

export const SCALES: Scale[] = [90, 100, 110, 120, 125]
export const DENSITIES: { id: Density; label: string }[] = [
  { id: 'compact', label: '紧凑' },
  { id: 'comfortable', label: '舒适' },
  { id: 'roomy', label: '宽松' },
]

const KEY = 'ks_appearance'
type Prefs = { scale: Scale; density: Density; promptFs: number; promptFont: PromptFont }

const DEFAULTS: Prefs = { scale: 100, density: 'comfortable', promptFs: 15, promptFont: 'sans' }

function clampScale(v: unknown): Scale {
  const n = Number(v)
  return (SCALES.includes(n as Scale) ? n : 100) as Scale
}
function clampFs(v: unknown) {
  const n = Math.round(Number(v))
  return Number.isFinite(n) ? Math.min(20, Math.max(13, n)) : 15
}
function clampDensity(v: unknown): Density {
  return DENSITIES.some(d => d.id === v) ? v as Density : 'comfortable'
}

function load(): Prefs {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '{}')
    return {
      scale: clampScale(raw.scale), density: clampDensity(raw.density),
      promptFs: clampFs(raw.promptFs), promptFont: raw.promptFont === 'mono' ? 'mono' : 'sans',
    }
  } catch { return { ...DEFAULTS } }
}

const initial = load()
export const scale = ref<Scale>(initial.scale)
export const density = ref<Density>(initial.density)
export const promptFs = ref(initial.promptFs)
export const promptFont = ref<PromptFont>(initial.promptFont)

export function applyAppearance() {
  const root = document.documentElement
  root.style.setProperty('--ui-scale', String(scale.value / 100))
  root.dataset.density = density.value
  root.style.setProperty('--prompt-fs', `${promptFs.value}px`)
  root.style.setProperty('--prompt-font', promptFont.value === 'mono' ? 'var(--prompt-mono)' : 'var(--prompt-sans)')
  root.dataset.promptFont = promptFont.value
}

function persist() {
  try {
    localStorage.setItem(KEY, JSON.stringify({
      scale: scale.value, density: density.value, promptFs: promptFs.value, promptFont: promptFont.value,
    }))
  } catch { /* 隐私模式下忽略 */ }
}

watch([scale, density, promptFs, promptFont], () => { applyAppearance(); persist() }, { flush: 'sync' })

export const isDefault = computed(() => scale.value === DEFAULTS.scale && density.value === DEFAULTS.density
  && promptFs.value === DEFAULTS.promptFs && promptFont.value === DEFAULTS.promptFont)

export function resetAppearance() {
  scale.value = DEFAULTS.scale
  density.value = DEFAULTS.density
  promptFs.value = DEFAULTS.promptFs
  promptFont.value = DEFAULTS.promptFont
}
