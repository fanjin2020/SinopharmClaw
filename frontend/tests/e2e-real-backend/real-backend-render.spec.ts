import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

const here = dirname(fileURLToPath(import.meta.url));

/**
 * 第2层:将 REAL 前端驱动于 REAL 网关(重放
 * 模式，号为 API 密钥)并断言浏览器使后端的数据正确。
 *
 * 提示从同一个字读取测试夹具编号网关重放， 因此输入
 * 散列匹配和录制的模型会转录到决定性的重播。 默认
 * 自动标题是本地的。 回退状态，不是重放的模型转弯。
 */
// 通过前端源(同源代理)注册，所以认证饼干是存
// 储并发送到浏览器源——通过 next.config
// 重写到达网关，从来不从浏览器中交叉出。
const APP =
  process.env.E2E_APP_URL ??
  `http://localhost:${process.env.E2E_FRONTEND_PORT ?? "3000"}`;
const fixture = JSON.parse(
  readFileSync(
    join(
      here,
      "../../../backend/tests/fixtures/replay/write_read_file.ultra.json",
    ),
    "utf-8",
  ),
) as {
  prompt: string;
  turns: Array<{ output: { data: { content?: unknown } } }>;
};

const PROMPT = fixture.prompt;
const FALLBACK_TITLE_MAX_CHARS = 50;

function fallbackTitle(userMsg: string): string {
  if (!userMsg) return "New Conversation";
  if (userMsg.length <= FALLBACK_TITLE_MAX_CHARS) return userMsg;
  return `${userMsg.slice(0, FALLBACK_TITLE_MAX_CHARS).trimEnd()}...`;
}

// 仍然来自被记录的模型测试夹具的建议。 默认标题不再存在:
// TitleMiddleware 当 title.model_name
// 未被设定时，使用本地标题回退，所以从提示中得出预期标题。
const textTurns = fixture.turns
  .map((t) => t.output?.data?.content)
  .filter((c): c is string => typeof c === "string" && c.trim().length > 0);
const suggestionsRaw = textTurns.find((c) => c.trim().startsWith("["));
// 被守护的剖面:一个括号前缀的转弯，不具有有效性 JSON 字符串阵
// 列倒回"",所以下面的 `not.toBe("")` 断言以一个
// 清晰的信息而失败，而不是一个通称 JSON.parse srow.
const EXPECTED_SUGGESTION = ((): string => {
  if (!suggestionsRaw) return "";
  try {
    const arr: unknown = JSON.parse(suggestionsRaw);
    return Array.isArray(arr) && typeof arr[0] === "string" ? arr[0] : "";
  } catch {
    return "";
  }
})();
const EXPECTED_TITLE = fallbackTitle(PROMPT);

test.describe("real backend render (replay, no API key)", () => {
  test.beforeEach(async ({ context }) => {
    // 丢弃测试账户:收件机 access_token + csrf_token
    // cookie 在浏览器上下文(被主机扫描到 localhost,共享到跨端
    // 口),因此前端的 SDK 凭据:包含+X- CSRF -Token)认证。
    const email = `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.com`;
    const resp = await context.request.post(`${APP}/api/v1/auth/register`, {
      data: { email, password: "very-strong-password-123" },
    });
    expect(resp.status(), await resp.text()).toBe(201);
  });

  test("renders the local auto-title + replayed suggestions from a real backend", async ({
    page,
  }) => {
    // 超模式， 所以前端发送的上下文( Q)is_plan_mode +
    // subagent_enabled) 与记录匹配测试夹具。否则重放输入散列会错过。
    await page.addInitScript(() => {
      window.localStorage.setItem(
        "deerflow.local-settings",
        JSON.stringify({ context: { mode: "ultra" } }),
      );
    });

    await page.goto("/workspace/chats/new");

    const textarea = page.getByPlaceholder(/how can i assist you/i);
    await expect(textarea).toBeVisible({ timeout: 30_000 });
    await textarea.fill(PROMPT);
    await textarea.press("Enter");

    // 标题是默认本地回退，而建议则是在
    // 提示中缺少的重放模型输出。它们
    // 共同证明了后端状态更新和重放的后
    // 答模型通过真实前端调用两种效果。
    expect(
      EXPECTED_TITLE,
      "default local fallback title should be derived from the prompt",
    ).not.toBe("");
    expect(
      EXPECTED_SUGGESTION,
      "fixture should contain a suggestions turn (re-record; the record spec waits for /suggestions)",
    ).not.toBe("");
    const chat = page.locator("#chat");
    await expect(chat.getByText(EXPECTED_TITLE)).toBeVisible({
      timeout: 60_000,
    });
    await expect(chat.getByText(EXPECTED_SUGGESTION)).toBeVisible({
      timeout: 30_000,
    });

    // 视觉回归是 OS -敏感(a macOS 基线将不匹配
    // CI Linux的渲染),所以它只是局部的地德克门。在
    // CI 中，我们把渲染物作为人类审查的产物，而不是硬塞取出一
    // 个横跨 OS 基线。 上面 DOM 的说法是 CI 大门。
    if (process.env.CI) {
      await page.screenshot({
        path: "test-results/real-backend-render.png",
        fullPage: true,
      });
    } else {
      await expect(page).toHaveScreenshot("real-backend-render.png", {
        maxDiffPixelRatio: 0.02,
        fullPage: true,
      });
    }
  });
});
