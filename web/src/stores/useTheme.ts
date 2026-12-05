import { ref } from 'vue'

export const themes = [
  { id: 'classic', label: '经典深色' },
  { id: 'graphite', label: '石墨蓝' },
  { id: 'titanium', label: '暖钛金' },
  { id: 'silver', label: '银白蓝' },
  { id: 'ink', label: '深海青' },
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
