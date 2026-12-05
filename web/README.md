# Studio 前端

Vue 3 + TypeScript + Vite，构建为静态文件，由 Studio 后端直接托管。

```bash
npm ci
npm run build   # 输出到 ../dist，含 vue-tsc 类型检查
```

开发时可用 `npm run dev`（Vite 默认 5173），请求需指向运行中的 Studio 后端。
