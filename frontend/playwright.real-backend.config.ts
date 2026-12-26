import { defineConfig, devices } from "@playwright/test";

const frontendPort = process.env.E2E_FRONTEND_PORT ?? "3000";
const gatewayPort = process.env.E2E_GATEWAY_PORT ?? "8011";
const frontendUrl = `http://localhost:${frontendPort}`;
const gatewayUrl = `http://localhost:${gatewayPort}`;
const gatewayInternalUrl = `http://127.0.0.1:${gatewayPort}`;

/**
 * 记录/重放e2e的第2层:由 REAL Next.js 前端渲染a
 * REAL (网关)数据，其 LLM 是定心 `ReplayChatModel`
 * (无 API 密钥),与 `playwright.config.ts`
 * (后端为模拟对象是分开的，因此模拟套房没有被触及。
 *
 * 开始使用两个 webServers:重播网关和前端指
 * 向它。 Auth-disabled模式在两个服务器
 * 上启用，因此没有cookiee合同被覆盖。需要会话
 * cookie的规格仍然注册一个丢弃测试账户在运行时。
 */
export default defineConfig({
  testDir: "./tests/e2e-real-backend",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: process.env.CI ? "github" : "html",
  timeout: 90_000,

  use: {
    baseURL: frontendUrl,
    trace: "on-first-retry",
  },

  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],

  webServer: [
    {
      command: `uv run python scripts/run_replay_gateway.py --port ${gatewayPort} --cors ${frontendUrl}`,
      cwd: "../backend",
      url: `${gatewayUrl}/health`,
      reuseExistingServer: !process.env.CI,
      timeout: 180_000,
      stdout: "pipe",
      stderr: "pipe",
      // 挂载 multi-run-order.spec.ts
      // #3352使用的仅测试运行/消息播音器。
      // 结尾只存在于此重播网关上，从未出现在制作应用中。
      env: {
        DEERFLOW_ENABLE_TEST_SEED: "1",
        SINOPHARM_AUTH_DISABLED: "1",
      },
    },
    {
      command: "pnpm build && pnpm start",
      url: frontendUrl,
      reuseExistingServer: !process.env.CI,
      timeout: 240_000,
      env: {
        PORT: frontendPort,
        SKIP_ENV_VALIDATION: "1",
        SINOPHARM_AUTH_DISABLED: "1",
        BETTER_AUTH_SECRET: "local-dev-secret",
        // leave NEXT_PUBLIC_ * 未设置， 因此
        // 前端使用内置 next.config 重写(同源代用)
        // 而不是与网关交叉发端的相通——交叉发端取来去掉认证饼干。
        // 重新播放时指那个代理网关
        SINOPHARM_INTERNAL_GATEWAY_BASE_URL: gatewayInternalUrl,
      },
    },
  ],
});
