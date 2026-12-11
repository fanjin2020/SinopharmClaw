import { expect, test, type Route } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

const THREAD_ID = "00000000-0000-0000-0000-000000003788";
const RUN_ID = "00000000-0000-0000-0000-000000003789";
const ARTIFACT_PATH = "/artifact-fixtures/report.md";
const THREAD_MESSAGES = [
  {
    type: "human",
    id: "msg-human-artifact",
    content: [{ type: "text", text: "Create a markdown report" }],
  },
  {
    type: "ai",
    id: "msg-ai-artifact",
    content: "Created a markdown report.",
  },
];
const FOLLOW_UP_MESSAGES = [
  {
    type: "human",
    id: "msg-human-artifact-follow-up",
    content: [{ type: "text", text: "Continue" }],
  },
  {
    type: "ai",
    id: "msg-ai-artifact-follow-up",
    content: "Updated response while the artifact list is omitted.",
  },
];

function streamWithoutArtifacts(route: Route) {
  const events = [
    {
      event: "metadata",
      data: { run_id: RUN_ID, thread_id: THREAD_ID },
    },
    {
      event: "values",
      data: {
        messages: FOLLOW_UP_MESSAGES,
      },
    },
  ];

  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    body: events
      .map((event) => {
        return `event: ${event.event}\ndata: ${JSON.stringify(event.data)}\n\n`;
      })
      .join(""),
  });
}

test("keeps artifact trigger after stream values omit artifacts", async ({
  page,
}) => {
  mockLangGraphAPI(page, {
    threads: [
      {
        thread_id: THREAD_ID,
        title: "Artifact stream state",
        artifacts: [ARTIFACT_PATH],
        messages: THREAD_MESSAGES,
      },
    ],
  });

  // 真实的网关将运行的消息固定，故 SDK'运行结束状态
  // retract 返回它们。 此 spec' slow
  // 路由绕过共享模拟's 会话上行，否则会像跑道从
  // 未发生过一样离开运行后的状态，而这种无法完成的后端状
  // 态只能是同一条图案的渲染。一旦跑道开始，就继续转弯;
  // 流值仍然省略了产物，这是测试中的不变量。
  let runStarted = false;
  await page.route("**/api/langgraph/threads/*/history", (route) => {
    if (!runStarted) {
      return route.fallback();
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([
        {
          values: {
            title: "Artifact stream state",
            goal: null,
            messages: [...THREAD_MESSAGES, ...FOLLOW_UP_MESSAGES],
            artifacts: [ARTIFACT_PATH],
          },
          next: [],
          metadata: {},
          created_at: "2025-01-01T00:00:00Z",
          parent_config: null,
        },
      ]),
    });
  });
  await page.route(/\/api\/threads\/([^/]+)\/messages\/page/, (route) => {
    if (!runStarted) {
      return route.fallback();
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        data: [...THREAD_MESSAGES, ...FOLLOW_UP_MESSAGES].map(
          (message, index) => ({
            run_id: RUN_ID,
            seq: index + 1,
            content: message,
            metadata: { caller: "lead_agent" },
            created_at: `2025-01-01T00:00:${String(index).padStart(2, "0")}Z`,
          }),
        ),
        has_more: false,
        next_before_seq: null,
      }),
    });
  });
  await page.route("**/api/langgraph/threads/*/runs/stream", (route) => {
    runStarted = true;
    return streamWithoutArtifacts(route);
  });

  await page.goto(`/workspace/chats/${THREAD_ID}`);

  const artifactTrigger = page.getByRole("button", { name: /artifacts/i });
  await expect(artifactTrigger).toBeVisible({ timeout: 15_000 });

  const textarea = page.getByPlaceholder(/how can i assist you/i);
  await textarea.fill("Continue");
  await textarea.press("Enter");

  await expect(
    page.getByText("Updated response while the artifact list is omitted."),
  ).toBeVisible({ timeout: 10_000 });
  await expect(artifactTrigger).toBeVisible();

  await artifactTrigger.click();

  const artifactsPanel = page.locator("#artifacts");
  await expect(artifactsPanel.getByText("report.md")).toBeVisible();
  await artifactsPanel.getByText("report.md").click();

  await expect(artifactsPanel.getByRole("combobox")).toContainText("report.md");
});
