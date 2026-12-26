import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

for (const width of [390, 1366]) {
  test(
    "数据库授权、验证、选表和停用会同步到当前连接 " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 768 });
      mockLangGraphAPI(page, {});
      const root = "**/api/v1/admin/applications";
      const source = root + "/hr/sources/primary";
      const address = { host: "db.test", port: 5433 };
      let grant = 0;
      let version = 1;
      let checked = false;
      let tables = ["hr"];
      const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
      // 应用基础页同时读取组织目录和账号列表，测试不得回源到开发网关。
      await page.route(/\/api\/v1\/admin\/directory(?:\?.*)?$/, (route) =>
        route.fulfill({
          json: { applications: [], units: [], roles: [], accounts: {} },
        }),
      );
      await page.route(/\/api\/v1\/admin\/users(?:\?.*)?$/, (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/v1/admin/agents", (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route(root, (route) =>
        route.fulfill({
          json: [
            {
              id: "hr",
              name: "人力资源",
              enabled: true,
              revision: 1,
              description: "",
              agents: {},
              keywords: [],
              user_ids: [],
              company_ids: [],
              database_targets: [
                {
                  ...address,
                  revision: grant,
                  enabled: grant === 1,
                  active: grant === 1,
                  blocked: false,
                },
              ],
              sources: [
                {
                  id: "primary",
                  kind: "database",
                  name: "人力主库",
                  connection: "postgresql",
                  ...address,
                  database: "hr",
                  db_schema: "public",
                  keywords: [],
                  enabled: true,
                  revision: version,
                  tables,
                  has_secret: true,
                  has_draft: false,
                  published: false,
                  last_check: checked
                    ? {
                        ok: true,
                        message: "连接成功",
                        checked_at: "2026-12-18T00:00:00Z",
                      }
                    : null,
                },
              ],
            },
          ],
        }),
      );

      // 授权和来源各自有版本号，页面必须使用刷新后的版本提交下一次操作。
      await page.route(root + "/hr/database-targets", async (route) => {
        expect(route.request().method()).toBe("PUT");
        expect(route.request().postDataJSON()).toEqual({
          ...address,
          enabled: grant === 0,
          revision: grant,
        });
        grant++;
        version++;
        checked = false;
        await route.fulfill({ json: { revision: grant } });
      });
      await page.route(source + "/verify", async (route) => {
        expect(grant).toBe(1);
        checked = true;
        await route.fulfill({ json: { ok: true, message: "连接成功" } });
      });
      await page.route(source + "/browse", (route) =>
        route.fulfill({
          json: {
            revision: version,
            db_schema: "public",
            saved_schema: "public",
            schemas: ["public"],
            selected: tables.filter((name) => name !== "hr"),
            missing: tables.filter((name) => name === "hr"),
            objects: [{ name: "员工视图", kind: "view" }],
          },
        }),
      );
      await page.route(source + "/selection", async (route) => {
        expect(route.request().postDataJSON()).toEqual({
          revision: 2,
          db_schema: "public",
          tables: ["员工视图"],
        });
        tables = ["员工视图"];
        await route.fulfill({ json: { revision: ++version } });
      });

      await page.goto("/workspace/admin/applications");
      await page
        .getByRole("navigation", { name: "应用配置步骤" })
        .getByRole("button", { name: /数据连接与选表/ })
        .click();
      const row = page.getByRole("article", { name: "人力主库" });
      await expect(row).toContainText("未获授权");
      await row.getByText("更多操作", { exact: true }).click();
      await expect(button("验证连接")).toBeDisabled();
      await expect(button("浏览并选表")).toBeDisabled();
      await expect(button("选择业务表")).toHaveCount(0);
      await expect(button("全量学习")).toBeDisabled();
      await row.getByRole("button", { name: "批准访问" }).click();
      page.once("dialog", (d) => d.accept());
      await page
        .getByRole("dialog", { name: "数据源访问授权" })
        .getByRole("button", { name: "批准访问" })
        .click();
      await expect(
        page.getByRole("dialog", { name: "数据源访问授权" }),
      ).toBeHidden();
      await expect(row).toContainText("未验证");
      if (!(await button("验证连接").isVisible()))
        await row.getByText("更多操作", { exact: true }).click();
      await button("验证连接").click();
      await expect(row).toContainText("连接正常");
      await button("浏览并选表").click();
      const dialog = page.getByRole("dialog", { name: "浏览并选表" });
      await expect(dialog).toContainText("「hr」");
      await dialog.getByRole("checkbox", { name: "员工视图" }).check();
      await button("保存选择").click();
      await expect(dialog).toBeHidden();
      expect(tables).toEqual(["员工视图"]);
      await button("浏览并选表").click();
      await expect(
        dialog.getByRole("checkbox", { name: "员工视图" }),
      ).toBeChecked();
      await expect(button("保存选择")).toBeDisabled();
      await button("关闭").click();
      await expect(dialog).toBeHidden();
      expect(version).toBe(3);
      if (!(await button("全量学习").isVisible()))
        await row.getByText("更多操作", { exact: true }).click();
      await expect(button("准备字典")).toBeEnabled();
      await expect(button("全量学习")).toBeEnabled();
      await expect(button("增量学习")).toBeDisabled();
      await button("管理访问地址").click();
      page.once("dialog", (d) => d.accept());
      await button("停用访问").click();
      await expect(
        page
          .getByRole("dialog", { name: "数据源访问授权" })
          .getByRole("button", { name: "批准访问" }),
      ).toBeEnabled();
      await button("完成").click();
      await expect(row).toContainText("未获授权");
      await expect(row).not.toContainText("连接正常");
      if (!(await button("验证连接").isVisible()))
        await row.getByText("更多操作", { exact: true }).click();
      await expect(button("验证连接")).toBeDisabled();
      await expect(button("全量学习")).toBeDisabled();
      expect(grant).toBe(2);
      expect(version).toBe(4);
    },
  );
}
