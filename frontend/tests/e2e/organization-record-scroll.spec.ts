import { expect, test } from "@playwright/test";

import type { OrganizationSourceField } from "@/core/organization/api";

import { mockLangGraphAPI } from "./utils/mock-api";

const field = (
  name: string,
  label: string,
  group: OrganizationSourceField["group"],
): OrganizationSourceField => ({
  name,
  label,
  group,
  source_type: "VARCHAR2",
  length: 255,
  required: false,
  identity: false,
});

const fields = [
  field("descr", "Name", "basic"),
  ...Array.from({ length: 24 }, (_, index) =>
    field(`management_${index}`, `Management field ${index}`, "detail"),
  ),
  field("source_system", "Source system", "source"),
  field("reserved_value", "Reserved value", "extension"),
];

for (const { kind, route, viewport } of [
  {
    kind: "company",
    route: "companies",
    viewport: { width: 1280, height: 720 },
  },
  {
    kind: "department",
    route: "departments",
    viewport: { width: 390, height: 640 },
  },
]) {
  test(`${kind} details and edit dialogs scroll to the final field`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    mockLangGraphAPI(page, {});
    const name = `Test ${kind}`;
    const id = "org-1";
    await page.route("**/api/v1/admin/organization/directory?*", (request) =>
      request.fulfill({
        json: {
          items: [
            {
              id,
              code: "001",
              name,
              set_id: null,
              active: true,
              parent_name: null,
              company_name: null,
            },
          ],
          next_offset: null,
        },
      }),
    );
    await page.route(`**/api/v1/admin/organization/fields/${kind}`, (request) =>
      request.fulfill({ json: fields }),
    );
    await page.route(
      `**/api/v1/admin/organization/records/${kind}/${id}`,
      (request) =>
        request.fulfill({
          json: { id, fields: { descr: name, reserved_value: "Final value" } },
        }),
    );
    await page.goto(`/workspace/admin/${route}`);
    await expect(
      page.getByRole("link", { name: "Back to workspace" }),
    ).toBeVisible();
    await expect(page.locator('[data-slot="sidebar-wrapper"]')).toHaveCount(0);
    if (viewport.width < 768) {
      await page.getByRole("button", { name: "Organization tree" }).click();
      const tree = page.getByRole("dialog", { name: "Organization tree" });
      await expect(tree).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(tree).toBeHidden();
    } else {
      await page.getByRole("button", { name: "Collapse tree" }).click();
      await page.getByRole("button", { name: "Expand tree" }).click();
    }

    for (const action of ["View", "Edit"]) {
      await page.getByRole("button", { name: `${action} ${name}` }).click();
      const dialog = page.getByRole("dialog");
      const lastGroup = dialog
        .locator("summary")
        .filter({ hasText: "Reserved fields" });
      await dialog.locator("summary").first().hover();
      await expect(lastGroup).not.toBeInViewport();
      await page.mouse.wheel(0, 5_000);
      await expect(lastGroup).toBeInViewport({ ratio: 1 });
      await lastGroup.click();
      await page.mouse.wheel(0, 5_000);
      if (action === "Edit") {
        const input = dialog.getByRole("textbox", {
          name: "Reserved value (reserved_value)",
        });
        await expect(input).toBeInViewport({ ratio: 1 });
        await input.fill("Updated final value");
        await expect(
          dialog.getByRole("button", { name: "Save" }),
        ).toBeEnabled();
        await expect(
          dialog.getByRole("button", { name: "Save" }),
        ).toBeInViewport({ ratio: 1 });
      } else {
        await expect(
          dialog.getByText("Final value", { exact: true }),
        ).toBeInViewport({ ratio: 1 });
      }
      await expect(dialog.getByRole("heading")).toBeInViewport({ ratio: 1 });
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
    }
  });
}
