import { createApp } from 'vue'
import './tokens.css'
import App from './App.vue'
import { applyTheme } from './stores/useTheme'

applyTheme()
createApp(App).mount('#app')
