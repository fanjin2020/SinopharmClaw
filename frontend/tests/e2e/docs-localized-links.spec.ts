import { expect, test } from "@playwright/test";

test.describe("Localized documentation links", () => {
  test("keeps English card navigation in the English docs", async ({
    page,
  }) => {
    await page.goto("/en/docs/introduction/core-concepts");

    const card = page.locator("a.nextra-card", {
      hasText: "Why SinopharmClaw",
    });
    await expect(card).toHaveAttribute(
      "href",
      "/en/docs/introduction/why-sinopharm",
    );

    await card.click();
    await expect(page).toHaveURL(/\/en\/docs\/introduction\/why-sinopharm$/);
    await expect(page.locator("main h1")).toContainText("Why SinopharmClaw");
  });

  test("keeps Chinese card navigation in the Chinese docs", async ({
    page,
  }) => {
    await page.goto("/zh/docs/introduction/core-concepts");

    const card = page.locator("a.nextra-card", { hasText: "Harness 与应用" });
    await expect(card).toHaveAttribute(
      "href",
      "/zh/docs/introduction/harness-vs-app",
    );

    await card.click();
    await expect(page).toHaveURL(/\/zh\/docs\/introduction\/harness-vs-app$/);
    await expect(page.locator("main h1")).toContainText("Harness 与应用");
  });

  test("localizes regular Markdown links", async ({ page }) => {
    await page.goto("/en/docs/application/workspace-usage");

    const link = page
      .locator("main")
      .getByRole("link", { name: "Agents and Threads" })
      .first();
    await expect(link).toHaveAttribute(
      "href",
      "/en/docs/application/agents-and-threads",
    );

    await link.click();
    await expect(page).toHaveURL(
      /\/en\/docs\/application\/agents-and-threads$/,
    );
    await expect(page.locator("main h1")).toContainText("Agents and Threads");
  });

  test("localizes Chinese Markdown links in quick start", async ({ page }) => {
    await page.goto("/zh/docs/application/quick-start");

    const link = page
      .locator("main p")
      .getByRole("link", { name: "人力数据源与统计报表", exact: true });
    await expect(link).toHaveCount(1);
    await expect(link).toHaveAttribute(
      "href",
      "/zh/docs/application/configuration",
    );

    await link.click();
    await expect(page).toHaveURL(/\/zh\/docs\/application\/configuration$/);
    await expect(page.locator("main h1")).toContainText("人力数据源与统计报表");
  });

  test("excludes non-documentation app routes from the docs navigation", async ({
    page,
  }) => {
    await page.goto("/en/docs");

    const invalidDocsLinks = page.locator(
      ["auth", "blog", "login", "setup", "workspace"]
        .map((root) => `a[href^="/en/docs/${root}"]`)
        .join(", "),
    );
    await expect(invalidDocsLinks).toHaveCount(0);
  });

  test("文档页不再展示外部仓库反馈和编辑链接", async ({ page }) => {
    const response = await page.goto("/en/docs/application/quick-start");
    expect(response?.ok()).toBe(true);
    expect(await response?.text()).not.toContain("github.com");
    await expect(page.locator('a[href*="github.com"]')).toHaveCount(0);
  });
});
