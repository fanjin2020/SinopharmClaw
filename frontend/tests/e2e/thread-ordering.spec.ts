import { expect, test, type Page, type Route } from "@playwright/test";

import {
  mockLangGraphAPI,
  MOCK_THREAD_ID,
  MOCK_RUN_ID,
} from "./utils/mock-api";

/**
 * 浏览器级成份回归到消息排序合同(设计§5.3)
 * :一个定心测试夹具，有超过一页的饲料页(>
 * 50行),多转弯，和两个过去的收缩(隐藏的简列)
 * ,然后在新提交的转弯期间进行活的第三收缩。
 *
 * 请求发生在阶段障碍:人类消息和步骤的相对
 * DOM 顺序，可见消息集，以及工具卡的
 * 关联——然后重新装入和比较相同的服务器数
 * 据，虚拟列表是通过滚动/外线导航来行使的，
 * 而不是假设每条消息同时出现在 DOM.
 */

const PAGE_SIZE = 50;
const THREAD = {
  thread_id: MOCK_THREAD_ID,
  title: "Ordering conversation",
  updated_at: "2026-09-08T12:00:00Z",
};

type FeedMessage = Record<string, unknown>;

function turnMessages(turn: number): FeedMessage[] {
  return [
    {
      type: "human",
      id: `h-turn-${turn}`,
      content: `turn-${turn} question`,
    },
    { type: "ai", id: `a-turn-${turn}`, content: `turn-${turn} answer` },
  ];
}

function hiddenSummary(id: string, text: string): FeedMessage {
  return {
    type: "ai",
    id,
    name: "summary",
    content: text,
    additional_kwargs: { hide_from_ui: true },
  };
}

/** 68行:33转外加从过去收缩中隐藏出的两个快行。 */
function buildFixtureMessages(): FeedMessage[] {
  const messages: FeedMessage[] = [];
  for (let turn = 0; turn <= 9; turn += 1) {
    messages.push(...turnMessages(turn));
  }
  // 第一次压缩使上面的一切都变成了这个隐藏的总结
  messages.push(hiddenSummary("summary-1", "context summary one"));
  for (let turn = 10; turn <= 19; turn += 1) {
    messages.push(...turnMessages(turn));
  }
  // 第二结。
  messages.push(hiddenSummary("summary-2", "context summary two"));
  for (let turn = 20; turn <= 29; turn += 1) {
    messages.push(...turnMessages(turn));
  }
  // 工具使用转动使得工具卡关联可以被验证。 有两个工
  // 具调用将 web_search 上方的 LAST
  // 步子放入倒塌的"更出步"区域，所以下面的请求数据
  // 检查会锻炼真正的扩展互动而不是总是开放的后继步骤。
  messages.push({
    type: "human",
    id: "h-turn-30",
    content: "turn-30 question",
  });
  messages.push({
    type: "ai",
    id: "a-turn-30",
    content: "",
    tool_calls: [
      {
        id: "call-turn-30",
        name: "web_search",
        args: { query: "turn-30 lookup" },
        type: "tool_call",
      },
      {
        id: "call-turn-30-b",
        name: "web_fetch",
        args: { url: "https://example.test/turn-30" },
        type: "tool_call",
      },
    ],
  });
  messages.push({
    type: "tool",
    id: "t-turn-30",
    tool_call_id: "call-turn-30",
    name: "web_search",
    // web_search 步骤使解析出搜索结果项目，
    // 所以请求数据是 JSON -弦数组，真实工具生成。
    content: JSON.stringify([
      { url: "https://example.test/turn-30", title: "tool-30 result payload" },
    ]),
  });
  messages.push({
    type: "tool",
    id: "t-turn-30-b",
    tool_call_id: "call-turn-30-b",
    name: "web_fetch",
    content: "fetched page body",
  });
  messages.push({
    type: "ai",
    id: "a-turn-30-final",
    content: "turn-30 answer",
  });
  messages.push(...turnMessages(31));
  return messages;
}

type FeedRow = {
  run_id: string;
  seq: number;
  content: FeedMessage;
  metadata: { caller: string };
  created_at: string;
};

function toFeedRows(messages: FeedMessage[]): FeedRow[] {
  return messages.map((message, index) => ({
    run_id: `run-${MOCK_THREAD_ID}`,
    seq: index + 1,
    content: message,
    metadata: { caller: "lead_agent" },
    created_at: `2026-09-08T00:${String(Math.floor(index / 60)).padStart(2, "0")}:${String(index % 60).padStart(2, "0")}Z`,
  }));
}

/** 注册由可变的种子行支撑的起动 `/messages/page`. */
async function mockPaginatedFeed(page: Page, rows: FeedRow[]) {
  await page.route(/\/api\/threads\/[^/]+\/messages\/page/, (route) => {
    if (route.request().method() !== "GET") {
      return route.fallback();
    }
    const url = new URL(route.request().url());
    const beforeSeqParam = url.searchParams.get("before_seq");
    const eligible =
      beforeSeqParam === null
        ? rows
        : rows.filter((row) => row.seq < Number(beforeSeqParam));
    const pageRows = eligible.slice(-PAGE_SIZE);
    const hasMore = eligible.length > pageRows.length;
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        data: pageRows,
        has_more: hasMore,
        next_before_seq: hasMore ? pageRows[0]!.seq : null,
      }),
    });
  });
}

/** 已渲染的信件组索引必须按递增 DOM 的顺序出现。 */
async function expectGroupIndicesAscending(page: Page) {
  const indices = await page
    .locator("[data-message-group-index]")
    .evaluateAll((elements) =>
      elements.map((element) =>
        Number(element.getAttribute("data-message-group-index")),
      ),
    );
  expect(indices.length).toBeGreaterThan(0);
  const sorted = [...indices].sort((left, right) => left - right);
  expect(indices).toEqual(sorted);
}

async function jumpToChapter(page: Page, title: string | RegExp) {
  await page.getByTestId("conversation-outline-trigger").click();
  // 菜单位于一个平稳滚动的虚拟列表之上。 后各
  // 章需要一份菜单中卷轴， 它可以饿死可操作性检
  // 查。 这个项目已经解决并附着， 所以单击。
  await page.getByRole("menuitem", { name: title }).click({ force: true });
}

async function loadAllHistoryPages(page: Page) {
  const loadMore = page.getByRole("button", { name: "Load more" });
  // 每次点击都会预插一页。 继续点击直到用
  // 尽。 近顶哨兵可能已经自动加载了一页，
  // 因此不能保证每通关卡上都有一个按钮。
  for (let attempt = 0; attempt < 10; attempt += 1) {
    // 点击菜单项会关闭下放，所以每道通关从一
    // 个已关闭的菜单开始:打开它，读取最早
    // 已加载的章节，再用同样的点击来跳到它。
    await page.getByTestId("conversation-outline-trigger").click();
    const firstItem = page.getByRole("menuitem").first();
    const firstTitle = (await firstItem.textContent()) ?? "";
    await firstItem.click();
    if (firstTitle.includes("turn-0 question")) {
      return;
    }
    if (!(await loadMore.isVisible())) {
      // 哨兵自动载荷正在飞行中。给予它一拍以降落。
      await page.waitForResponse(
        (response) => response.url().includes("/messages/page"),
        { timeout: 5_000 },
      );
      continue;
    }
    const pageResponse = page.waitForResponse((response) =>
      response.url().includes("/messages/page"),
    );
    await loadMore.click();
    await pageResponse;
  }
  throw new Error("turn-0 chapter never became reachable");
}
test.describe("Thread message ordering", () => {
  // 长对话相接并虚拟化。通过大纲导
  // 航加重载需要的超过30s默认。
  test.setTimeout(90_000);

  test("paginated long history renders turns in feed order and survives refresh", async ({
    page,
  }) => {
    const rows = toFeedRows(buildFixtureMessages());
    mockLangGraphAPI(page, {
      threads: [{ ...THREAD, messages: rows.map((row) => row.content) }],
    });
    await mockPaginatedFeed(page, rows);

    await page.goto(`/workspace/chats/${MOCK_THREAD_ID}`);

    // 最新的页面加载先行，视图从下方开始。
    await expect(page.getByText("turn-31 answer")).toBeVisible({
      timeout: 15_000,
    });
    await expectGroupIndicesAscending(page);
    // 隐藏的紧凑摘要永远不会产生。
    await expect(page.getByText("context summary one")).toHaveCount(0);
    await expect(page.getByText("context summary two")).toHaveCount(0);

    // 通过 pagination + 大纲导航
    // 到对话的首端。虚拟列表只使访问窗口成为
    // 被访问窗口。行走结束于回合- 0 分会。
    await loadAllHistoryPages(page);
    // 消息列表的范围:大纲菜单中包含相同的文本。
    await expect(
      page.getByTestId("main-message-list").getByText("turn-0 question"),
    ).toBeVisible();
    await expectGroupIndicesAscending(page);

    // 工具转会保持了卡片的相接性: web_search
    // 步坐落在倒塌的"更出步"区域，因此其中间结果请求
    // 数据被隐藏到这个区域被扩大——并且必须在那里之后。
    await jumpToChapter(page, /turn-30 question/);
    const mainList = page.getByTestId("main-message-list");
    await expect(mainList.getByText("turn-30 answer")).toBeVisible();
    const payload = mainList.getByText("tool-30 result payload");
    await expect(payload).not.toBeVisible();
    await mainList.getByRole("button", { name: "1 more step" }).click();
    await expect(payload).toBeVisible();

    // 刷新后相同的服务器数据重建相同的顺序。
    await page.reload();
    await expect(page.getByText("turn-31 answer")).toBeVisible({
      timeout: 15_000,
    });
    await expectGroupIndicesAscending(page);
    await loadAllHistoryPages(page);
    await expect(
      page.getByTestId("main-message-list").getByText("turn-0 question"),
    ).toBeVisible();
  });

  test("a live compaction during submit keeps history order and appends the new turn", async ({
    page,
  }) => {
    const messages = buildFixtureMessages();
    const rows = toFeedRows(messages);
    mockLangGraphAPI(page, {
      threads: [{ ...THREAD, messages: [...messages] }],
    });
    await mockPaginatedFeed(page, rows);

    // 以真实框架格式运行的流:元数据，总和更新
    // RemoveMessage ALL + 隐藏
    // 摘要+保留尾巴),被保留的尾巴再作为消息-
    // 图帧重排，再以流接后答案和跑道结束。 种子由
    // 新转折而增长，这样完成历史回溯就观察到了。
    const compactionStream = async (route: Route) => {
      const submitted = (
        route.request().postDataJSON() as {
          input?: { messages?: FeedMessage[] };
        }
      )?.input?.messages;
      const submittedHuman = (submitted ?? []).find(
        (message) => message.type === "human",
      );
      // 电话运行时将刚刚提交的人类留在协议后检查点
      // 状态—— SDK- 人类边倒数只有溪流回
      // 响才有进步，这也是乐观的复制品的隐藏之处。
      const serverHuman: FeedMessage = {
        type: "human",
        id: "h-turn-32",
        content: submittedHuman?.content ?? "final-turn question",
      };
      const retainedTail = [...turnMessages(31)];
      const removeAll = { id: "__remove_all__", type: "remove" };
      const summary3 = hiddenSummary("summary-3", "context summary three");
      const answer = {
        type: "ai",
        id: "a-turn-32",
        content: "final-turn answer",
      };
      const frames = [
        {
          event: "metadata",
          data: { run_id: MOCK_RUN_ID, thread_id: MOCK_THREAD_ID },
        },
        // 汇总中件更新了前端的收缩救生键，取出:
        // RemoveMessage ALL +隐藏摘
        // 要+保留尾巴，刚刚提交的人类仍然处于状态。
        {
          event: "updates",
          data: {
            "DeerFlowSummarizationMiddleware.before_model": {
              messages: [removeAll, summary3, ...retainedTail, serverHuman],
            },
          },
        },
        // B. 竞争后的行动检查点批发，作为既定
        // handleRunStream 模拟公约交付:
        // 隐藏摘要、保留尾巴、提交人类和流出答案。
        {
          event: "values",
          data: {
            messages: [summary3, ...retainedTail, serverHuman, answer],
          },
        },
        { event: "end", data: {} },
      ];
      // 持续回馈会由新转弯增长所以完成历史的回
      // 溯观察它， 反映真正的后端的日记冲出。
      const base = rows.length;
      const newTurn: FeedMessage[] = [serverHuman, answer];
      rows.push(
        ...newTurn.map((message, index) => ({
          run_id: `run-${MOCK_THREAD_ID}`,
          seq: base + index + 1,
          content: message,
          metadata: { caller: "lead_agent" },
          created_at: "2026-09-08T01:00:00Z",
        })),
      );
      const body = frames
        .map(
          (frame) =>
            `event: ${frame.event}\ndata: ${JSON.stringify(frame.data)}\n\n`,
        )
        .join("");
      return route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body,
      });
    };
    await page.route("**/api/langgraph/threads/*/runs/stream", (route) =>
      compactionStream(route),
    );
    await page.route("**/api/langgraph/runs/stream", (route) =>
      compactionStream(route),
    );

    await page.goto(`/workspace/chats/${MOCK_THREAD_ID}`);
    await expect(page.getByText("turn-31 answer")).toBeVisible({
      timeout: 15_000,
    });

    const textarea = page.getByPlaceholder(/how can i assist you/i);
    await textarea.fill("final-turn question");
    await textarea.press("Enter");

    // 流出式回答问题以下的土地。 注: 计数乐
    // 观清理不会在收缩 SDK 人数低于其报出
    // 前价值(一个已知的限制随转弯所有权工作跟
    // 踪)时起火，所以可以留下一个落后的乐观双
    // 胞胎。 这里所称的订单合同是关于犬科的。
    // 服务器复制。
    await expect(page.getByText("final-turn answer")).toBeVisible({
      timeout: 15_000,
    });
    // DOM 相接顺序，不是取景口坐标:相接相接的从下而上平
    // 滑滚动使相接的两个相接 boundingBox 读相接。
    // 压缩和完成历史回溯可以短暂地替换这些节点。 重读时，
    // 将两个节点都写成一个 DOM, 直到它们和解。
    await expect
      .poll(() =>
        page.evaluate(() => {
          const list = document.querySelector(
            '[data-testid="main-message-list"]',
          );
          if (!list) {
            return null;
          }
          const leaf = (text: string) =>
            [...list.querySelectorAll("div, p")].find(
              (element) =>
                element.children.length === 0 && element.textContent === text,
            );
          const question = leaf("final-turn question");
          const answer = leaf("final-turn answer");
          if (!question || !answer) {
            return null;
          }
          return (
            (question.compareDocumentPosition(answer) &
              Node.DOCUMENT_POSITION_FOLLOWING) !==
            0
          );
        }),
      )
      .toBe(true);

    // 完成回推观察了扩展的饲料。既定的
    // 顺序——包括收缩头——没有变化。
    await expectGroupIndicesAscending(page);
    await expect(page.getByText("turn-31 answer")).toBeVisible();
    await expect(page.getByText("context summary three")).toHaveCount(0);

    await loadAllHistoryPages(page);
    await expect(
      page.getByTestId("main-message-list").getByText("turn-0 question"),
    ).toBeVisible();

    // 以相同的服务器数据刷新:相同的顺序。
    await page.reload();
    await expect(page.getByText("final-turn answer")).toBeVisible({
      timeout: 15_000,
    });
    await expectGroupIndicesAscending(page);
  });

  test("custom agent chat shares the same ordering across pagination and refresh", async ({
    page,
  }) => {
    // Custom智能体路线使同 ChatPage
    // /消息管道相同。这把共享的连接接
    // 上，因此订购合同不能只在一个路径上倒退。
    const rows = toFeedRows(buildFixtureMessages());
    mockLangGraphAPI(page, {
      agents: [
        {
          name: "ordering-agent",
          description: "Agent for the ordering regression",
        },
      ],
      threads: [
        {
          ...THREAD,
          agent_name: "ordering-agent",
          messages: rows.map((row) => row.content),
        },
      ],
    });
    await mockPaginatedFeed(page, rows);

    await page.goto(`/workspace/agents/ordering-agent/chats/${MOCK_THREAD_ID}`);

    await expect(page.getByText("turn-31 answer")).toBeVisible({
      timeout: 15_000,
    });
    await expectGroupIndicesAscending(page);

    await loadAllHistoryPages(page);
    await expect(
      page.getByTestId("main-message-list").getByText("turn-0 question"),
    ).toBeVisible();
    await expectGroupIndicesAscending(page);

    await page.reload();
    await expect(page.getByText("turn-31 answer")).toBeVisible({
      timeout: 15_000,
    });
    await expectGroupIndicesAscending(page);
  });
});
