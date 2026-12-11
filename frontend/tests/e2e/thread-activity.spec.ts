import { expect, test, type Page } from "@playwright/test";

import { mockLangGraphAPI, type MockThread } from "./utils/mock-api";
import { expectNoRawIdentifiers } from "./utils/readable";
import {
  liveMinuteTake,
  LOCALES,
  setLocaleCookie,
} from "./utils/scheduled-fixtures";

test.describe.configure({ mode: "serial" });

// 录音直播(fixtures/chedured/ live-minute.json:
// 每分钟聊天一次，并进行跑步2的谈话。 UI 在他们上面的两个地段运行。
const take = liveMinuteTake();

const COPY = {
  en: {
    scheduled: "Scheduled run",
    unread: "Unread",
    // 起源标记的标签保留在未读运行的行名中。
    unreadLabel: (title: string) => `Scheduled run, ${title}, unread`,
    feishu: "From Feishu",
    feishuChip: "Feishu",
    github: "From GitHub",
  },
  zh: {
    scheduled: "定时运行",
    unread: "未读",
    unreadLabel: (title: string) => `定时运行，${title}，未读`,
    feishu: "来自飞书",
    feishuChip: "飞书",
    github: "来自 GitHub",
  },
} as const;

const FEISHU_THREAD: MockThread = {
  thread_id: "4b0f3c55-0c1e-4f0a-9d7e-5f1f8f0b6e21",
  title: "Weekly numbers",
  updated_at: "2026-10-05T11:00:00Z",
  metadata: { channel_source: { type: "im_channel", provider: "feishu" } },
};

const GITHUB_THREAD: MockThread = {
  thread_id: "f7f4a0c2-6a43-4c55-b6a8-1bb2b8e2d3a9",
  title: "Review the docs PR",
  updated_at: "2026-10-05T10:00:00Z",
  metadata: {
    deerflow_origin: { kind: "github", provider: "github" },
    channel_source: { type: "im_channel", provider: "github" },
  },
};

/** 记录的跑步会话，被标为预定跑步。 */
const scheduledRun = (overrides: Partial<MockThread> = {}): MockThread => ({
  ...take.runThread,
  metadata: { deerflow_origin: { kind: "schedule" } },
  ...overrides,
});

const sidebar = (page: Page) => page.locator("[data-sidebar='sidebar']");
const sidebarRow = (page: Page, threadId: string) =>
  sidebar(page).locator(`a[href='/workspace/chats/${threadId}']`);

/** 活动信息请求(他们的查询字符串)和完整页面负载。 */
function trackRequests(page: Page) {
  const activity: string[] = [];
  const loads = { count: 0 };
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname === "/api/thread-activity") {
      activity.push(url.search);
    }
  });
  page.on("load", () => {
    loads.count += 1;
  });
  return { activity, loads };
}

for (const lang of LOCALES) {
  const copy = COPY[lang];
  const runTitle = take.runThread.title!;
  const runThreadId = take.runThread.thread_id;

  test(`${lang}: a new scheduled run appears in the sidebar unread, and opening it clears the dot`, async ({
    page,
  }) => {
    await page.clock.install();
    await setLocaleCookie(page, lang);
    const requests = trackRequests(page);
    const api = mockLangGraphAPI(page, {
      threads: [take.chatThread, FEISHU_THREAD, GITHUB_THREAD],
      features: { threadActivity: { available: true } },
    });
    await page.goto(`/workspace/chats/${take.chatThread.thread_id}`);
    await expect(sidebarRow(page, take.chatThread.thread_id)).toBeVisible({
      timeout: 15_000,
    });
    // 第一次民意测验只播下光标
    await expect.poll(() => requests.activity.length).toBeGreaterThan(0);
    expect(requests.activity[0]).not.toContain("cursor=");
    await expect(sidebarRow(page, runThreadId)).toHaveCount(0);

    // 用户在新运行时会话开始运行调度器
    // chat A.
    api.upsertThread({
      ...take.runThread,
      updated_at: "2099-01-01T00:00:00Z",
      metadata: {
        deerflow_origin: { kind: "schedule" },
        scheduled_task_id: take.task.id,
      },
      unread: true,
    });
    api.pushThreadActivity({ thread_id: runThreadId, status: "success" });
    const loadsBefore = requests.loads.count;
    await page.clock.fastForward(16_000);

    // 在一次投票中，没有重新装入。
    const row = sidebarRow(page, runThreadId);
    await expect(row).toBeVisible();
    expect(requests.loads.count).toBe(loadsBefore);
    await expect(row).toHaveAttribute("aria-label", copy.unreadLabel(runTitle));
    await expect(row).toContainText(runTitle);
    await expect(row.getByRole("img", { name: copy.scheduled })).toBeVisible();
    const dot = row.getByTestId("thread-unread-dot");
    await expect(dot).toBeVisible();
    await expect(dot).toHaveAttribute("title", copy.unread);
    await expectNoRawIdentifiers(sidebar(page));

    // IM 和 GitHub (会话也携带其出处，已读取。
    const feishu = sidebarRow(page, FEISHU_THREAD.thread_id);
    await expect(feishu.getByRole("img", { name: copy.feishu })).toBeVisible();
    await expect(feishu).toContainText(copy.feishuChip);
    await expect(feishu.getByTestId("thread-unread-dot")).toHaveCount(0);
    const github = sidebarRow(page, GITHUB_THREAD.thread_id);
    await expect(github.getByRole("img", { name: copy.github })).toBeVisible();

    // 打开它在服务器上读到的跑步标记，点就会消失。
    await row.click();
    await page.waitForURL(`**/workspace/chats/${runThreadId}`);
    await expect(row).toHaveAttribute("data-active", "true");
    await expect(row.getByTestId("thread-unread-dot")).toHaveCount(0);
    await page.clock.runFor(1_500);
    await expect.poll(() => api.readRequests).toEqual([runThreadId]);

    // 回放聊天A,运行会保留读取:缓存和服务器同意。
    await sidebarRow(page, take.chatThread.thread_id).click();
    await page.waitForURL(`**/workspace/chats/${take.chatThread.thread_id}`);
    await page.clock.fastForward(16_000);
    await expect(row).toBeVisible();
    await expect(row.getByTestId("thread-unread-dot")).toHaveCount(0);
    await expect(row).not.toHaveAttribute("aria-label", /./);
    expect(api.readRequests).toEqual([runThreadId]);
  });
}

test("a read on another device clears the dot after the next poll", async ({
  page,
}) => {
  await page.clock.install();
  const requests = trackRequests(page);
  const api = mockLangGraphAPI(page, {
    threads: [take.chatThread, scheduledRun({ unread: true })],
    features: { threadActivity: { available: true } },
  });
  await page.goto(`/workspace/chats/${take.chatThread.thread_id}`);
  const row = sidebarRow(page, take.runThread.thread_id);
  await expect(row.getByTestId("thread-unread-dot")).toBeVisible({
    timeout: 15_000,
  });
  await expect.poll(() => requests.activity.length).toBeGreaterThan(0);

  // 另一个设备打开了运行:服务器的
  // 读取时钟移动，会话读取在那里。
  api.upsertThread(scheduledRun({ unread: false }));
  api.bumpReadVersion();
  await page.clock.fastForward(16_000);
  await expect(row.getByTestId("thread-unread-dot")).toHaveCount(0);
  expect(api.readRequests).toEqual([]);
});

test("the chats page shows the same origin marker and unread dot", async ({
  page,
}) => {
  await setLocaleCookie(page, "zh");
  mockLangGraphAPI(page, {
    threads: [scheduledRun({ unread: true }), FEISHU_THREAD],
    features: { threadActivity: { available: true } },
  });
  await page.goto("/workspace/chats");
  const list = page.getByRole("tabpanel");
  const run = list.locator(
    `a[href='/workspace/chats/${take.runThread.thread_id}']`,
  );
  await expect(run).toHaveAttribute(
    "aria-label",
    COPY.zh.unreadLabel(take.runThread.title!),
    { timeout: 15_000 },
  );
  await expect(run.getByRole("img", { name: COPY.zh.scheduled })).toBeVisible();
  await expect(run.getByTestId("thread-unread-dot")).toBeVisible();
  // 标签取代行名。时间作为描述。
  const timeId = await run.getAttribute("aria-describedby");
  expect(timeId).toBeTruthy();
  await expect(run.locator(`[id="${timeId}"]`)).toBeVisible();
  const feishu = list.locator(
    `a[href='/workspace/chats/${FEISHU_THREAD.thread_id}']`,
  );
  await expect(feishu.getByRole("img", { name: COPY.zh.feishu })).toBeVisible();
  await expect(feishu.getByTestId("thread-unread-dot")).toHaveCount(0);
  await expectNoRawIdentifiers(list);
});

test("nothing polls thread activity when the Gateway does not offer it", async ({
  page,
}) => {
  await page.clock.install();
  const requests = trackRequests(page);
  const api = mockLangGraphAPI(page, {
    threads: [take.chatThread, scheduledRun()],
  });
  await page.goto(`/workspace/chats/${take.runThread.thread_id}`);
  const row = sidebarRow(page, take.runThread.thread_id);
  await expect(row.getByRole("img", { name: "Scheduled run" })).toBeVisible({
    timeout: 15_000,
  });
  await page.clock.fastForward(46_000);
  expect(requests.activity).toEqual([]);
  expect(api.readRequests).toEqual([]);
});
