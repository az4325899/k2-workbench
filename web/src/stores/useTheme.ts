import { ref } from 'vue'

export const themes = [
  { id: 'classic', label: 'Linear 中性' },
  { id: 'acid', label: 'Linear 酸橙' },
  { id: 'geist', label: 'Geist 纯黑' },
  { id: 'slate', label: 'Radix 石板' },
  { id: 'paper', label: '暖纸·朱砂' },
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
