import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

test.describe("Agents feature disabled", () => {
  test("shows disabled message and issues no /api/agents requests when feature is off", async ({
    page,
  }) => {
    // 跟踪任何请求到智能体 API 确定比赛结果，只
    // 抓到真正的智能体路线(/api/agents,
    // /api/agents/check, /api/agents/{name}) and never a future unrelated
    // 路径，仅包含下弦。
    const AGENTS_API = /\/api\/agents(\/|$)/;
    const agentRequests: string[] = [];
    page.on("request", (req) => {
      if (AGENTS_API.test(new URL(req.url()).pathname)) {
        agentRequests.push(req.url());
      }
    });

    // 壳/甲等终点+智能体 API 模拟(永远不应该被击中).
    mockLangGraphAPI(page, { agents: [] });

    // 地物旗报告智能体 API 为残废。
    await page.route("**/api/features", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ agents_api: { enabled: false } }),
      }),
    );

    await page.goto("/workspace/agents");

    // 被禁用的消息会让用户在不泄露后端配置细节的情况下，给一个管
    // 理员(en- US 或zh- CN 复制)来制作并引导用户。
    await expect(
      page.getByText(/contact your administrator|联系管理员/i),
    ).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText(/config\.yaml|agents_api/i)).toHaveCount(0);

    // 门阻止了每智能体 API 通电，包括直接通航。
    expect(agentRequests).toEqual([]);
  });

  test("stays disabled (no 403 storm) when /api/features goes down after a known-disabled result", async ({
    page,
  }) => {
    const AGENTS_API = /\/api\/agents(\/|$)/;
    const agentRequests: string[] = [];
    page.on("request", (req) => {
      if (AGENTS_API.test(new URL(req.url()).pathname)) {
        agentRequests.push(req.url());
      }
    });

    mockLangGraphAPI(page, { agents: [] });

    // /api/features first reports disabled, then starts failing — simulating
    // 标记后， 特性结束点已知道。
    let featuresUp = true;
    await page.route("**/api/features", (route) =>
      featuresUp
        ? route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ agents_api: { enabled: false } }),
          })
        : route.fulfill({
            status: 500,
            contentType: "application/json",
            body: "{}",
          }),
    );

    // 第一次访问观察到一个明确的"残疾",并坚持下去。
    await page.goto("/workspace/agents");
    await expect(
      page.getByText(/contact your administrator|联系管理员/i),
    ).toBeVisible({ timeout: 15_000 });

    // 特性端点现在失败了。 重新装入必须 NOT 失败时允许
    // 访问) 并重载智能体页面( 这将重新触发 #3757 的
    // 403 风暴); 最后已知的" 残废" 值是粘性的。
    featuresUp = false;
    agentRequests.length = 0;
    await page.goto("/workspace/agents");
    await expect(
      page.getByText(/contact your administrator|联系管理员/i),
    ).toBeVisible({ timeout: 15_000 });
    expect(agentRequests).toEqual([]);
  });
});
