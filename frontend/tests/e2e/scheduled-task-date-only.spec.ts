import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

// 取景者的区域与任务的不同，因此一个结果要么靠
// 上 UTC,要么浏览器区域显示为错误的时间。
test.use({ timezoneId: "Asia/Shanghai" });

test("a date-only run_at shows and edits as midnight in the task's zone", async ({
  page,
}) => {
  const patches: Record<string, unknown>[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "PATCH" &&
      new URL(request.url()).pathname.includes("/api/scheduled-tasks")
    ) {
      patches.push(request.postDataJSON() as Record<string, unknown>);
    }
  });
  mockLangGraphAPI(page, {
    threads: [],
    scheduledTasks: [
      {
        id: "date-only-task",
        thread_id: null,
        title: "Date-only task",
        prompt: "Summarize",
        schedule_type: "once",
        // 作为聊天所创建的任务可以存储。服务器运行时间为2027-12-07
        // 00:00 America/ New_York.
        schedule_spec: { run_at: "2027-12-07" },
        timezone: "America/New_York",
        status: "enabled",
        next_run_at: "2027-12-07T05:00:00Z",
        last_run_at: null,
        last_run_id: null,
        last_error: null,
        run_count: 0,
        created_at: "2026-09-01T00:00:00Z",
        updated_at: "2026-09-01T00:00:00Z",
      },
    ],
  });

  // 时刻表行将本年度内年份降为"同",并在最后一周转出
  // 相("明日"),因此在跑出之前就先把"现在"打入".
  await page.clock.setFixedTime(new Date("2026-10-01T00:00:00Z"));
  await page.goto("/workspace/scheduled-tasks");
  const detail = page.getByTestId("scheduled-task-detail");
  // 排行表本身，读自 run_at. 单独的下行从服务器
  // 的 next_run_at 中出行，甚至之前也是对的。
  await expect(
    detail.getByText("Once, Dec 7, 2027 00:00 (America/New_York)", {
      exact: true,
    }),
  ).toBeVisible();

  await detail.getByRole("button", { name: "Edit", exact: true }).click();
  const form = page.getByTestId("scheduled-task-form");
  await expect(form.getByLabel("Run at")).toHaveValue("2027-12-07T00:00");

  await form.getByLabel("Title", { exact: true }).fill("Renamed task");
  await form.getByRole("button", { name: "Save changes", exact: true }).click();
  await expect.poll(() => patches.length).toBe(1);
  // 只有标题被更改，所以所储存的 run_at 没有被重写。
  expect(patches[0]).not.toHaveProperty("schedule_spec");
});
