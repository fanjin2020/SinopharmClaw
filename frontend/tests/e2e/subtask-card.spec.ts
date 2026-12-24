import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

import { expect, test, type Locator } from "@playwright/test";

import {
  mockLangGraphAPI,
  MOCK_RUN_ID,
  MOCK_THREAD_ID,
} from "./utils/mock-api";

const STOPPED_TASK_PROMPT =
  "Investigate why the stopped subtask card should not remain running after reload.";
const LONG_TASK_PROMPT =
  "你的任务：分析 bytedance/deer-flow 前端核心线程同步文件 `frontend/src/core/threads/hooks.ts`（约 108KB），提取其消息流同步机制的关键信息。背景：用户在 Sinopharm 前端发现子代理任务卡片标题过长，需要确认截断行为。请重点关注消息合并、流式节流与本地排序逻辑，并输出结构化结论。";
const LONG_RUNNING_STATUS =
  "Writing the quarterly infrastructure cost breakdown report to workspace/reports/q3-infra-cost-breakdown-final-v2.md";
const LONG_TASK_USER_TEXT =
  "Analyze the thread sync hooks and report how the subtask card renders.";

const stoppedSubtaskMessages = [
  {
    type: "human",
    id: "msg-human-stopped-subtask",
    content: [
      {
        type: "text",
        text: "Start a subtask and then stop before the task tool returns.",
      },
    ],
  },
  {
    type: "ai",
    id: "msg-ai-stopped-subtask",
    content: "",
    additional_kwargs: {},
    response_metadata: {},
    tool_calls: [
      {
        id: "call-stopped-subtask",
        name: "task",
        args: {
          subagent_type: "general-purpose",
          prompt: STOPPED_TASK_PROMPT,
        },
        type: "tool_call",
      },
    ],
    invalid_tool_calls: [],
  },
];

const longSubtaskThread = {
  thread_id: MOCK_THREAD_ID,
  title: "Long subtask title",
  updated_at: "2026-06-18T12:00:00Z",
  messages: [
    {
      // 重用已停止测试的信息 *shape*只:其人
      // 文文字叙述已停止的情景，这没有长标题测试练习。
      ...stoppedSubtaskMessages[0],
      id: "msg-human-long-subtask",
      content: [{ type: "text", text: LONG_TASK_USER_TEXT }],
    },
    {
      ...stoppedSubtaskMessages[1],
      id: "msg-ai-long-subtask",
      tool_calls: [
        {
          id: "call-long-subtask",
          name: "task",
          args: {
            subagent_type: "general-purpose",
            prompt: LONG_TASK_PROMPT,
          },
          type: "tool_call",
        },
      ],
    },
  ],
};

async function expectSingleLineEllipsis(title: Locator) {
  await expect(title).toHaveClass(/truncate/);

  const metrics = await title.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
    height: el.getBoundingClientRect().height,
  }));
  expect(metrics.scrollWidth).toBeGreaterThan(metrics.clientWidth);
  // 以像素预算代替 `parseFloat(lineHeight)`:
  // 以 `normal` 关键词向 NaN 解析， 并且以不透明的“
  // 接收 NaN ” 失败， 而不是指向布局。 1行 `text-sm`
  // 是 20px; 32px 留了懒惰， 却没有承认被包裹的第二行。
  expect(metrics.height).toBeLessThanOrEqual(32);
}

/**
 * SSE 发送一个 `values` 帧， 并带有未解决 `task`
 * 工具调用的服务器， 然后保持连接打开， 保持 `thread.isLoading`
 * true 因此子任务卡使其运行( 震荡) 分支。
 * 关闭通过 `closeAllConnections` 的测试拆解。
 */
async function startRunningSubtaskStream() {
  const aiMessage = {
    type: "ai",
    id: "msg-ai-running-subtask",
    content: "",
    additional_kwargs: {},
    response_metadata: {},
    tool_calls: [
      {
        id: "call-running-subtask",
        name: "task",
        args: {
          subagent_type: "general-purpose",
          prompt: LONG_TASK_PROMPT,
        },
        type: "tool_call",
      },
    ],
    invalid_tool_calls: [],
  };
  const server = createServer((request, response) => {
    let body = "";
    request.on("data", (chunk: Buffer) => {
      body += chunk.toString();
    });
    request.on("end", () => {
      let inputMessages: unknown[] = [];
      let bodyThreadId: string | undefined;
      try {
        const parsed = JSON.parse(body) as {
          input?: { messages?: unknown[] };
          thread_id?: string;
        };
        inputMessages = parsed.input?.messages ?? [];
        bodyThreadId = parsed.thread_id;
      } catch {
        inputMessages = [];
      }
      const threadId =
        /\/threads\/([^/]+)\/runs\/stream/.exec(request.url ?? "")?.[1] ??
        bodyThreadId ??
        MOCK_THREAD_ID;
      const frames = [
        {
          event: "metadata",
          data: { run_id: MOCK_RUN_ID, thread_id: threadId },
        },
        {
          event: "values",
          data: { messages: [...inputMessages, aiMessage] },
        },
        {
          // A `task_running` 步骤，其最后一步工具调用带有很长的
          // 描述:倒塌的头片状态药丸使其通过
          // `explainLastToolCall`,
          // 使右手集群通过窄卡的宽度。
          event: "custom",
          data: {
            type: "task_running",
            task_id: "call-running-subtask",
            message: {
              type: "ai",
              id: "msg-ai-running-subtask-step",
              content: "",
              additional_kwargs: {},
              response_metadata: {},
              tool_calls: [
                {
                  id: "call-running-subtask-step",
                  name: "write_file",
                  args: { description: LONG_RUNNING_STATUS },
                  type: "tool_call",
                },
              ],
              invalid_tool_calls: [],
            },
            message_index: 1,
          },
        },
      ]
        .map(
          (event) =>
            `event: ${event.event}\ndata: ${JSON.stringify(event.data)}\n\n`,
        )
        .join("");
      response.writeHead(200, {
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "no-cache",
        "Content-Type": "text/event-stream",
      });
      response.write(frames);
    });
  });

  await new Promise<void>((resolve, reject) => {
    const handleError = (error: Error) => reject(error);
    server.once("error", handleError);
    server.listen(0, "127.0.0.1", () => {
      server.off("error", handleError);
      resolve();
    });
  });

  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}/runs/stream`,
    async close() {
      server.closeAllConnections();
      await new Promise<void>((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()));
      });
    },
  };
}

test.describe("Subtask card", () => {
  test("shows failed after a stopped task thread is reloaded", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      threads: [
        {
          thread_id: MOCK_THREAD_ID,
          title: "Stopped subtask",
          updated_at: "2026-06-18T12:00:00Z",
          messages: stoppedSubtaskMessages,
        },
      ],
    });

    await page.goto(`/workspace/chats/${MOCK_THREAD_ID}`);
    await page.reload();

    await expect(page.getByText(STOPPED_TASK_PROMPT)).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByText("Subtask failed")).toBeVisible();
    await expect(page.getByText("Running subtask")).toHaveCount(0);
  });
  test("truncates a long task title to a single line", async ({ page }) => {
    mockLangGraphAPI(page, {
      threads: [longSubtaskThread],
    });

    await page.goto(`/workspace/chats/${MOCK_THREAD_ID}`);
    await page.reload();

    const title = page.getByTitle(LONG_TASK_PROMPT, { exact: true });
    await expect(title).toBeVisible({ timeout: 15_000 });
    await expectSingleLineEllipsis(title);
  });
  test("keeps the header inside the card on a 375px viewport", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    mockLangGraphAPI(page, {
      threads: [longSubtaskThread],
    });

    await page.goto(`/workspace/chats/${MOCK_THREAD_ID}`);
    await page.reload();

    const title = page.getByTitle(LONG_TASK_PROMPT, { exact: true });
    await expect(title).toBeVisible({ timeout: 15_000 });

    // 状态集群可收缩 `min-w-0`,每件
    // `truncate`,因此狭长的卡片会将
    // 集群椭圆，而不是将标题折叠为零宽并排出行。
    const row = title.locator(
      "xpath=ancestor::div[contains(@class,'justify-between')][1]",
    );
    const rowMetrics = await row.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
    expect(rowMetrics.scrollWidth).toBeLessThanOrEqual(rowMetrics.clientWidth);
    await expectSingleLineEllipsis(title);
  });
  test("truncates a running task title with the shimmer inline", async ({
    page,
  }) => {
    const streamServer = await startRunningSubtaskStream();
    mockLangGraphAPI(page, {
      runStreamHandler: (route) => route.continue({ url: streamServer.url }),
    });

    try {
      await page.goto("/workspace/chats/new");
      const textarea = page.getByPlaceholder(/how can i assist you/i);
      await expect(textarea).toBeVisible({ timeout: 15_000 });
      await textarea.fill("Run a subtask with a long title");
      await textarea.press("Enter");

      const title = page.getByTitle(LONG_TASK_PROMPT, { exact: true });
      await expect(title).toBeVisible({ timeout: 15_000 });

      // 闪光必须保持一个内线文本运行在切换间距内:
      // `as="span"` 避免了组件的默认"p"的巢，
      // `className="inline"` 也超越了它的
      // `inline-block`,因此母跨的现拉普/椭圆仍然适用。
      const shimmer = title.locator("span").first();
      await expect(shimmer).toHaveCSS("display", "inline");
      await expectSingleLineEllipsis(title);
    } finally {
      await streamServer.close();
    }
  });
  test("keeps a running card inside the row on a 375px viewport", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    const streamServer = await startRunningSubtaskStream();
    mockLangGraphAPI(page, {
      runStreamHandler: (route) => route.continue({ url: streamServer.url }),
    });

    try {
      await page.goto("/workspace/chats/new");
      const textarea = page.getByPlaceholder(/how can i assist you/i);
      await expect(textarea).toBeVisible({ timeout: 15_000 });
      await textarea.fill("Run a subtask with a long status");
      await textarea.press("Enter");

      // 长相 `task_running` 状态将右手集群的最
      // 大内容推过卡宽。集群必须用椭圆来吸收(`min-w-0`
      // 双打入后加每个项目 `truncate`),而不
      // 是通过将宽度用 `shrink-0` 并排出行。 标题
      // `min-w-24` 地板保持可见，而不是倒塌为零。
      const status = page.getByText(LONG_RUNNING_STATUS, { exact: true });
      await expect(status).toBeVisible({ timeout: 15_000 });
      const title = page.getByTitle(LONG_TASK_PROMPT, { exact: true });
      await expect(title).toBeVisible({ timeout: 15_000 });
      await expectSingleLineEllipsis(title);
      const pill = status.locator("xpath=..");
      const row = status.locator(
        "xpath=ancestor::div[contains(@class,'justify-between')][1]",
      );
      const metrics = await row.evaluate((el) => ({
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
      }));
      expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.clientWidth);

      const pillMetrics = await pill.evaluate((el) => ({
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
      }));
      expect(pillMetrics.scrollWidth).toBeGreaterThan(pillMetrics.clientWidth);
    } finally {
      await streamServer.close();
    }
  });
});
