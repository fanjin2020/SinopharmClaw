import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

test("the first project file reference keeps subsequent typing after the chip across thread handoff", async ({
  page,
}) => {
  mockLangGraphAPI(page, {
    skills: [{ name: "research", description: "Research", enabled: true }],
    projects: [{ id: "proj-1", name: "Research project" }],
    projectDocuments: [
      { id: "doc-1", project_id: "proj-1", name: "report.pdf", size_bytes: 10 },
    ],
  });
  await page.goto("/workspace/chats/new?project=proj-1");
  const input = page.getByRole("textbox", { name: /how can i assist you/i });
  await input.fill("Read @report");
  await page.getByRole("option", { name: "report.pdf", exact: true }).click();
  await expect(page.getByTestId("project-attachment-chip")).toContainText(
    "report.pdf",
  );
  await input.pressSequentially("summarize");
  await expect(input).toHaveText("Read ▤report.pdf summarize");
  await expect(page).not.toHaveURL(/\/new/);
  await page.reload();
  await expect(input).toHaveText("Read ▤report.pdf summarize");
  await expect(page.getByTestId("project-attachment-chip")).toContainText(
    "report.pdf",
  );
});

test("project attachment accepts keystrokes while the first history page is pending", async ({
  page,
}) => {
  mockLangGraphAPI(page, {
    skills: [{ name: "research", description: "Research", enabled: true }],
    projects: [{ id: "proj-1", name: "Research project" }],
    projectDocuments: [
      { id: "doc-1", project_id: "proj-1", name: "report.pdf", size_bytes: 10 },
    ],
  });
  await page.goto("/workspace/chats/new?project=proj-1");
  // 暂缓新会话的首屏历史响应，在同一个输入框里验证输入、焦点和首字符。
  let resumeHistory!: () => void;
  const held = new Promise<void>((resolve) => {
    resumeHistory = resolve;
  });
  const history = /\/api\/threads\/[^/]+\/messages\/page/;
  await page.route(
    history,
    async (route) => {
      await held;
      await route.fallback();
    },
    { times: 1 },
  );
  const input = page.getByRole("textbox", { name: /how can i assist you/i });
  await input.fill("Read @report");
  const requested = page.waitForRequest(history);
  try {
    await page.getByRole("option", { name: "report.pdf", exact: true }).click();
    await requested;
    await expect(input).toBeEditable();
    await expect(input).toBeFocused();
    await page.keyboard.type("next");
    await expect(input).toHaveText("Read ▤report.pdf next");
  } finally {
    resumeHistory();
  }
});
