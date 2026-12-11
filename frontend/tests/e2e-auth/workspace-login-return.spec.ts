import { expect, test } from "@playwright/test";

/**
 * 工作空间页面打开时没有会话——过期的饼干，或稍
 * 后打开的通知链接——必须在用户签名输入后返回同
 * 一页面，包括查询字符串。工作空间布局无法读取服
 * 务器上的请求 URL,所以弹出发生在浏览器中。
 */
test.describe("workspace login bounce", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/auth/providers", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ providers: [] }),
      }),
    );
    await page.route("**/api/v1/auth/setup-status", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ needs_setup: false }),
      }),
    );
  });

  test("keeps the deep link's query string in next", async ({ page }) => {
    await page.goto("/workspace/scheduled-tasks?task_id=task-1");

    await expect(page).toHaveURL(
      "/login?next=%2Fworkspace%2Fscheduled-tasks%3Ftask_id%3Dtask-1",
    );
    await expect(page.getByRole("button", { name: "Sign In" })).toBeVisible();
  });

  test("keeps a nested workspace path in next", async ({ page }) => {
    await page.goto("/workspace/chats/thread-1");

    await expect(page).toHaveURL("/login?next=%2Fworkspace%2Fchats%2Fthread-1");
  });

  test("keeps the fragment in next", async ({ page }) => {
    // 服务器从不看到碎片。只有浏览器可以反弹保存。
    await page.goto("/workspace/chats/thread-1#message-3");

    await expect(page).toHaveURL(
      "/login?next=%2Fworkspace%2Fchats%2Fthread-1%23message-3",
    );
  });

  test("does not mount workspace pages before the bounce", async ({ page }) => {
    // 版式只使重定向，所以其下方的聊天页面必须永
    // 远不能开始为访问者装入数据而无需一个会话。
    const workspaceRequests: string[] = [];
    page.on("request", (request) => {
      const { pathname } = new URL(request.url());
      if (
        pathname.startsWith("/api/") &&
        !pathname.startsWith("/api/v1/auth/")
      ) {
        workspaceRequests.push(pathname);
      }
    });

    await page.goto("/workspace/chats/thread-1");
    await expect(page).toHaveURL(/\/login\?next=/);
    await expect(page.getByRole("button", { name: "Sign In" })).toBeVisible();

    expect(workspaceRequests).toEqual([]);
  });

  test("does not leave the bounce page in history", async ({ page }) => {
    await page.goto("/login");
    await page.goto("/workspace/scheduled-tasks?task_id=task-1");
    await expect(page).toHaveURL(/\/login\?next=/);

    await page.goBack();

    await expect(page).toHaveURL("/login");
  });
});
