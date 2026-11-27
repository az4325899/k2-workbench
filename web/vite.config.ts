import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 构建产物直接给 Python 托管：studio/dist
export default defineConfig({
  base: './',
  plugins: [vue()],
  build: { outDir: '../dist', emptyOutDir: true },
  server: {
    port: 5273,
    proxy: {
      '/api': 'http://127.0.0.1:8788',
      '/lora_sample': 'http://127.0.0.1:8788',
    },
  },
})
