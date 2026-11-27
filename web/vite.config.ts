import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 构建产物直接给 Python 托管：studio/dist
export default defineConfig({
  base: './',
  plugins: [vue()],
  // esbuild 压缩会把 useApp 的 S 绑定与渲染闭包搅在一起（TDZ），改用 terser
  build: { outDir: '../dist', emptyOutDir: true, minify: 'terser' },
  server: {
    port: 5273,
    proxy: {
      '/api': 'http://127.0.0.1:8788',
      '/lora_sample': 'http://127.0.0.1:8788',
    },
  },
})
