import { defineConfig } from '@playwright/test'

// e2e 配置（阶段 3 启用）：baseURL 由环境变量覆盖，
// 默认连本机 dev server（vite 5173，代理 /api → 8000）。
export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  // 本地 e2e 共享同一后端实例（含 60 次/分钟/IP 限流）——并行 worker 会互相触发 429
  // 导致查询晚到覆盖注入状态/下载事件丢失；串行运行（v2.16 审核修复）
  workers: 1,
  fullyParallel: false,
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:5173',
    headless: true,
  },
})
