import { expect, test } from "@playwright/test";

test.use({ viewport: { width: 390, height: 700 }, hasTouch: true });

test("从首页移动菜单进入中文手册并查看下载入口", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "打开菜单" }).tap();
  await page.getByRole("dialog").getByRole("link", { name: "文档" }).tap();
  await expect(page).toHaveURL(/\/zh\/docs\/?$/);
  await expect(
    page.getByRole("heading", { level: 1, name: "SinopharmClaw 中文产品文档" }),
  ).toBeVisible();
  const link = page.getByRole("link", { name: "下载完整中文手册（Word）" });
  await expect(link).toHaveAttribute("href", "/handbook/SinopharmClaw-zh.docx");
  await expect(link).toHaveAttribute("download", "");
});

for (const lang of ["en", "zh"]) {
  const menuLabel = lang === "zh" ? "打开菜单" : "Open menu";
  test(`mobile ${lang} search results scroll and same-hash selection closes the menu`, async ({
    page,
    context,
  }) => {
    await page.goto(`/${lang}/docs#result-0`);
    await expect(page.locator("html")).toHaveAttribute(
      "lang",
      lang === "zh" ? "zh-CN" : "en-US",
    );
    // 保留真实的Nextra组合框，出入口,Radix模式和浏览器滚动。
    // 只有搜索引擎响应是决定性的。不需要生成索引。
    await page.evaluate((language) => {
      Object.defineProperty(window, "pagefind", {
        configurable: true,
        value: {
          debouncedSearch: async (
            _query: string,
            options?: { filters?: { lang?: string } },
          ) => ({
            results:
              options?.filters?.lang === language
                ? [
                    {
                      data: async () => ({
                        url: window.location.pathname,
                        meta: { title: "Documentation" },
                        sub_results: Array.from({ length: 40 }, (_, index) => ({
                          url: `${window.location.pathname}#result-${index}`,
                          title: `Result ${index}`,
                          excerpt:
                            "A matching documentation section about sandboxes.",
                        })),
                      }),
                    },
                  ]
                : [],
          }),
        },
      });
    }, lang);

    await page.getByRole("button", { name: menuLabel }).tap();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("combobox").fill("sandbox");
    const results = page.getByRole("listbox");
    await expect(results.getByRole("option")).toHaveCount(40);
    await expect(results).toBeVisible();
    expect(
      await results.evaluate((panel) =>
        Boolean(panel.closest('[role="dialog"]')),
      ),
    ).toBe(true);

    // 等待表/被检查板的开放过渡，然后手势。
    await results.hover({ position: { x: 20, y: 60 } });
    const bounds = (await results.boundingBox())!;
    await page.mouse.wheel(0, 300);
    await expect
      .poll(() => results.evaluate((panel) => panel.scrollTop))
      .toBeGreaterThan(0);

    const beforeTouch = await results.evaluate((panel) => panel.scrollTop);
    const client = await context.newCDPSession(page);
    const point = {
      x: bounds.x + bounds.width / 2,
      y: bounds.y + bounds.height - 60,
    };
    await client.send("Input.dispatchTouchEvent", {
      type: "touchStart",
      touchPoints: [point],
    });
    await client.send("Input.dispatchTouchEvent", {
      type: "touchMove",
      touchPoints: [{ ...point, y: point.y - 150 }],
    });
    await client.send("Input.dispatchTouchEvent", {
      type: "touchEnd",
      touchPoints: [],
    });
    // 先确认触屏滚动生效，再等惯性滚动停止，避免列表复位后继续滑动。
    let lastPosition = beforeTouch;
    await expect
      .poll(async () => {
        const position = await results.evaluate((panel) => panel.scrollTop);
        const settled = position > beforeTouch && position === lastPosition;
        lastPosition = position;
        return settled;
      })
      .toBe(true);
    await expect(dialog).toBeVisible();

    await results.evaluate((panel) => {
      panel.scrollTop = 0;
    });
    await expect(results.getByRole("option").first()).toBeInViewport();
    await results.getByRole("option", { name: /^Result 0\b/ }).tap();
    await expect(dialog).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`/${lang}/docs#result-0$`));

    await page.getByRole("button", { name: menuLabel }).tap();
    const input = dialog.getByRole("combobox");
    await input.fill("sandbox");
    await expect(results.getByRole("option")).toHaveCount(40);
    await input.press("ArrowDown");
    await input.press("Home");
    await expect(input).toHaveAttribute(
      "aria-activedescendant",
      (await results.getByRole("option").first().getAttribute("id"))!,
    );
    await input.press("Enter");
    await expect(dialog).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`/${lang}/docs#result-0$`));
  });
}
