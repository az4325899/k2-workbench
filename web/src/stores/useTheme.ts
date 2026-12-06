import { ref } from 'vue'

export const themes = [
  { id: 'classic', label: '经典深色' },
  { id: 'amber', label: '炭灰·琥珀' },
  { id: 'slate', label: '冷石板·天青' },
  { id: 'moss', label: '炭黑·苔绿' },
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
