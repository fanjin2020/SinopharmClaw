import { defineConfig, devices } from "@playwright/test";

/**
 * RECORD - 穿行者配置(Plan A):将 REAL 前端对准 a REAL
 * -model网关并捕捉出每个型号调用，因此测试夹具的输入完全匹配前端生产的内容。 Manuary,
 * needs OPENAI_API_KEY / OPENAI_API_BASE
 * + DEERFLOW_RECORD_OUT 在环境上——从未运行在 CI.
 *
 * 未作为测试运行而执行。 `tests/e2e-record/` 持有驱动程序规格。
 */
export default defineConfig({
  testDir: "./tests/e2e-record",
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  timeout: 200_000,
  use: { baseURL: "http://localhost:3000", trace: "off" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: "uv run python scripts/record_gateway.py",
      cwd: "../backend",
      url: "http://localhost:8012/health",
      reuseExistingServer: false,
      timeout: 180_000,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        RECORD_PORT: "8012",
        RECORD_MODEL: process.env.RECORD_MODEL ?? "gpt-5.5",
        // 从引用的外壳中转发。从未被硬编码。 只有在实际设定时才通过，
        // 所以 record_gateway.py 引起一个明显的"
        // 漏出内脏"错误而不会收到"(它会写到Path (""))".
        ...(process.env.DEERFLOW_RECORD_OUT
          ? { DEERFLOW_RECORD_OUT: process.env.DEERFLOW_RECORD_OUT }
          : {}),
        ...(process.env.OPENAI_API_KEY
          ? { OPENAI_API_KEY: process.env.OPENAI_API_KEY }
          : {}),
        ...(process.env.OPENAI_API_BASE
          ? { OPENAI_API_BASE: process.env.OPENAI_API_BASE }
          : {}),
      },
    },
    {
      command: "pnpm build && pnpm start",
      url: "http://localhost:3000",
      reuseExistingServer: false,
      timeout: 240_000,
      env: {
        SKIP_ENV_VALIDATION: "1",
        DEER_FLOW_AUTH_DISABLED: "1",
        BETTER_AUTH_SECRET: "local-dev-secret",
        DEER_FLOW_INTERNAL_GATEWAY_BASE_URL: "http://127.0.0.1:8012",
      },
    },
  ],
});
