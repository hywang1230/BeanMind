# BeanMind Frontend (v5.0.1)

Vue 3 + TypeScript + Tailwind CSS v4 + Reka UI + Pinia + Vue Router + Vite PWA 前端（双端自适应、单机无登录、零 AI、零浮点金额运算，依赖版本与脚本以 `package.json` 为准）。

## 常用命令

```bash
npm ci
npm run dev       # http://localhost:5173（自动代理 /api 与 /health 到本机 8000）
npm run test:run  # Vitest（含前端架构不变量测试）
npm run build     # vue-tsc + vite build + scripts/verify-pwa.mjs
```

开发模式如需自定义代理的后端地址，设置环境变量 `VITE_API_PROXY_TARGET`（默认 `http://127.0.0.1:8000`）；生产与 Docker 一体化镜像直接使用同源相对路径。
