import { ref } from 'vue'

export const themes = [
  { id: 'classic', label: '专业深色' },
  { id: 'light', label: '现代浅色' },
  { id: 'paper', label: '暖白' },
  { id: 'fire', label: 'Fire Dark 橙' },
  { id: 'navy', label: 'Deep Purple 蓝' },
  { id: 'forest', label: 'Forest 深绿' },
  { id: 'peach', label: 'Dark Peach 桃' },
] as const

type Theme = typeof themes[number]['id']
const storageKey = 'ks_theme'

function normalize(value: string | null): Theme {
  return themes.find(theme => theme.id === value)?.id ?? 'classic'
}

function savedTheme(): Theme {
  try { return normalize(localStorage.getItem(storageKey)) }
  catch { return 'classic' }
}

export const theme = ref<Theme>(savedTheme())

export function applyTheme() {
  document.documentElement.dataset.theme = theme.value
}

export function setTheme(value: string) {
  theme.value = normalize(value)
  applyTheme()
  try { localStorage.setItem(storageKey, theme.value) }
  catch { /* Storage may be unavailable in a restricted browser. */ }
}
