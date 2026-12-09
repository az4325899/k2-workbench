import { createApp } from 'vue'
import './tokens.css'
import App from './App.vue'
import { applyTheme } from './stores/useTheme'
import { applyAppearance } from './stores/useAppearance'

applyTheme()
applyAppearance()
createApp(App).mount('#app')
