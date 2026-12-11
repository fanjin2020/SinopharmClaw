import { expect, test, type Page } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

/**
 * 会话最终点到工作空间的空壳投票
 * `mockLangGraphAPI` 不被遮住，他们被蒙住网关
 * 当一个恰好在本地运行时，它的401反弹页面
 * /login 在工艺版面板打开之前。 用同样的
 * 5xx 来回答缺失的后端， 这些版面板已经容忍了。
 */
async function stubUnmockedThreadEndpoints(page: Page, threadId: string) {
  for (const suffix of ["token-usage", "mcp-tasks**"]) {
    await page.route(`**/api/threads/${threadId}/${suffix}`, (route) =>
      route.fulfill({
        status: 500,
        contentType: "application/json",
        body: "{}",
      }),
    );
  }
}

const MARKDOWN_ARTIFACT_PATH = "/mnt/user-data/outputs/presented-report.md";
const HTML_ARTIFACT_PATH = "/mnt/user-data/outputs/presented-report.html";
const MARKDOWN_THREAD_ID = "00000000-0000-0000-0000-000000003130";
const HTML_THREAD_ID = "00000000-0000-0000-0000-000000003131";
const EXPIRED_THREAD_ID = "00000000-0000-0000-0000-000000003132";
const ARTIFACT_VIEWER_PATH = "/artifacts/view";

function presentFilesMessages(path: string) {
  return [
    {
      type: "human",
      id: "msg-human-present-file",
      content: [{ type: "text", text: "Create a report" }],
    },
    {
      type: "ai",
      id: "msg-ai-present-file",
      content: "The report has been written. Now let me present the file.",
      tool_calls: [
        {
          id: "present-file-artifact",
          name: "present_files",
          args: { filepaths: [path] },
        },
      ],
    },
  ];
}

test.describe("Artifact viewer window", () => {
  test("renders a markdown artifact instead of its source in the new window", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: MARKDOWN_THREAD_ID,
          title: "Markdown artifact viewer window",
          messages: presentFilesMessages(MARKDOWN_ARTIFACT_PATH),
          artifacts: [MARKDOWN_ARTIFACT_PATH],
        },
      ],
    });
    await stubUnmockedThreadEndpoints(page, MARKDOWN_THREAD_ID);
    // 上下文注册，不是页:已脱去的取景窗
    // 口取出同一件产物而页面路径无法到达。
    await page
      .context()
      .route(
        `**/api/threads/${MARKDOWN_THREAD_ID}/artifacts/mnt/user-data/outputs/presented-report.md`,
        (route) =>
          route.fulfill({
            status: 200,
            contentType: "text/markdown",
            body: "# Quarterly Report\n\n测试内容 1\n",
          }),
      );

    await page.goto(`/workspace/chats/${MARKDOWN_THREAD_ID}`);
    await expect(page.getByText("presented-report.md")).toBeVisible({
      timeout: 15_000,
    });
    await page.getByText("presented-report.md").first().click();

    const artifactsPanel = page.locator("#artifacts");
    await expect(artifactsPanel.getByText("Quarterly Report")).toBeVisible();

    const viewerPromise = page.context().waitForEvent("page");
    await artifactsPanel
      .getByRole("button", { name: "Open in new window" })
      .click();
    const viewer = await viewerPromise;
    await viewer.waitForLoadState("domcontentloaded");

    await expect
      .poll(() => new URL(viewer.url(), "http://localhost").pathname)
      .toBe("/artifacts/view");
    const params = new URL(viewer.url()).searchParams;
    expect(params.get("path")).toBe(MARKDOWN_ARTIFACT_PATH);
    expect(params.get("thread_id")).toBe(MARKDOWN_THREAD_ID);

    await expect(
      viewer.getByRole("heading", { name: "Quarterly Report" }),
    ).toBeVisible({ timeout: 15_000 });
    await expect(viewer.getByText("测试内容 1")).toBeVisible();
    // 原始的标记下源不能是窗口显示的。
    await expect(viewer.getByText("# Quarterly Report")).toHaveCount(0);
    await expect(viewer).toHaveTitle(/presented-report\.md/);

    await viewer.close();
  });

  test("keeps html artifacts on the gateway URL so they stay downloads", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: HTML_THREAD_ID,
          title: "Html artifact viewer window",
          messages: presentFilesMessages(HTML_ARTIFACT_PATH),
          artifacts: [HTML_ARTIFACT_PATH],
        },
      ],
    });
    await stubUnmockedThreadEndpoints(page, HTML_THREAD_ID);
    await page
      .context()
      .route(
        `**/api/threads/${HTML_THREAD_ID}/artifacts/mnt/user-data/outputs/presented-report.html`,
        (route) =>
          route.fulfill({
            status: 200,
            contentType: "text/html",
            body: "<!doctype html><html><body><h1>Report draft</h1></body></html>",
          }),
      );

    await page.goto(`/workspace/chats/${HTML_THREAD_ID}`);
    await expect(page.getByText("presented-report.html")).toBeVisible({
      timeout: 15_000,
    });
    await page.getByText("presented-report.html").first().click();

    const artifactsPanel = page.locator("#artifacts");
    await expect(
      artifactsPanel.locator('iframe[title="Artifact preview"]'),
    ).toBeVisible();

    const openedPromise = page.context().waitForEvent("page");
    await artifactsPanel
      .getByRole("button", { name: "Open in new window" })
      .click();
    const opened = await openedPromise;

    await expect
      .poll(() => new URL(opened.url(), "http://localhost").pathname)
      .toBe(
        `/api/threads/${HTML_THREAD_ID}/artifacts/mnt/user-data/outputs/presented-report.html`,
      );

    await opened.close();
  });

  test("returns to the same artifact after an expired session", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: EXPIRED_THREAD_ID,
          title: "Expired session viewer window",
          messages: presentFilesMessages(MARKDOWN_ARTIFACT_PATH),
          artifacts: [MARKDOWN_ARTIFACT_PATH],
        },
      ],
    });
    await stubUnmockedThreadEndpoints(page, EXPIRED_THREAD_ID);
    // 面板的会话对面板有效，并被脱开的
    // 窗口失效，按下请求框键，这样面板
    // 自己的回放无法为401进行比赛。
    await page
      .context()
      .route(
        `**/api/threads/${EXPIRED_THREAD_ID}/artifacts/mnt/user-data/outputs/presented-report.md`,
        (route) =>
          route.request().frame().url().includes(ARTIFACT_VIEWER_PATH)
            ? route.fulfill({
                status: 401,
                contentType: "application/json",
                body: JSON.stringify({ detail: "Not authenticated" }),
              })
            : route.fulfill({
                status: 200,
                contentType: "text/markdown; charset=utf-8",
                body: "# Quarterly Report\n",
              }),
      );

    // 记录弹出弹出式的导航 * 请求 *, 而不是它承诺的 URL。 这个被
    // 带带与 DEER_FLOW_AUTH_DISABLED 运行， 因此
    // `(auth)/layout` 将窗口当作一个签名的和答案 /login,
    // 服务器的重定向从未执行过 —— 请求是重定向目标唯一可见的地方。
    const navigated: string[] = [];
    page.context().on("page", (opened) => {
      opened.on("request", (request) => {
        if (request.isNavigationRequest()) {
          navigated.push(request.url());
        }
      });
    });

    await page.goto(`/workspace/chats/${EXPIRED_THREAD_ID}`);
    await expect(page.getByText("presented-report.md")).toBeVisible({
      timeout: 15_000,
    });
    await page.getByText("presented-report.md").first().click();

    const artifactsPanel = page.locator("#artifacts");
    await expect(artifactsPanel.getByText("Quarterly Report")).toBeVisible();

    const viewerPromise = page.context().waitForEvent("page");
    await artifactsPanel
      .getByRole("button", { name: "Open in new window" })
      .click();
    const viewer = await viewerPromise;

    // `about:blank` 可以出现在这里，
    // `new URL` 扔入一空弦上，所以从防御角度来
    // 解释——否则民意测验的上游错误出局，而不是重试。
    const findLogin = () =>
      navigated.find((url) => {
        try {
          return new URL(url).pathname === "/login";
        } catch {
          return false;
        }
      });

    await expect.poll(findLogin, { timeout: 15_000 }).toBeDefined();

    const loginUrl = new URL(findLogin()!);
    const next = loginUrl.searchParams.get("next");
    expect(next).not.toBe(null);
    // 整个取景器地址通过登录——包括查询字符串——进行旅
    // 行，所以用户回到了这个产物，而不是默认的工作空间。
    const returned = new URL(next!, loginUrl.origin);
    expect(returned.pathname).toBe(ARTIFACT_VIEWER_PATH);
    expect(returned.searchParams.get("path")).toBe(MARKDOWN_ARTIFACT_PATH);
    expect(returned.searchParams.get("thread_id")).toBe(EXPIRED_THREAD_ID);

    await viewer.close();
  });
});
