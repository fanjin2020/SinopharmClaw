import { expect, test } from "@playwright/test";

import { handleRunStream, mockLangGraphAPI } from "./utils/mock-api";

/**
 * 退后 https://github.com/bytedance/deer-flow/issues/2746.
 *
 * 一次全新的聊天中， LangGraph SDK's useStream 急
 * 切地取来 `/threads/{id}/history` 即是它收到一个会
 * 话 ID,前端的自有的 `useThreadRuns` 火灾
 * `GET /threads/{id}/runs` 都以同样的理由来假设会话已存在于后端;
 * 如果前端转发了 `POST /runs/stream`
 * id 之前的(客户生成的)会话 id,则
 * 两者都创建了会话，它们都称404为生产。这个测试将
 * 命令请求固定在了位置，因此回归不能静默地再出现。
 */
test.describe("Chat: thread API request ordering on first send", () => {
  test("does not call /history or GET /runs before /runs/stream is initiated", async ({
    page,
  }) => {
    type EventLog = {
      phase: "sent" | "done";
      url: string;
      method: string;
      seq: number;
    };
    const events: EventLog[] = [];
    // 音序号—— Date.now ()
    // 是毫秒分辨，并让两个请求共享一个时间
    // 戳，这样会挫败下面的严格顺序说法。
    let nextSeq = 0;

    page.on("request", (req) => {
      events.push({
        phase: "sent",
        url: req.url(),
        method: req.method(),
        seq: nextSeq++,
      });
    });
    page.on("requestfinished", (req) => {
      events.push({
        phase: "done",
        url: req.url(),
        method: req.method(),
        seq: nextSeq++,
      });
    });

    mockLangGraphAPI(page);

    // 慢下来 /runs/stream,所以任何预创
    // /history 或 /runs 的请求都会在溪流回
    // 流元数据之前降落，拓宽了被虫子用来开发的赛跑窗口。
    await page.route(
      "**/api/langgraph/threads/*/runs/stream",
      async (route) => {
        await new Promise((r) => setTimeout(r, 250));
        return handleRunStream(route);
      },
    );
    await page.route("**/api/langgraph/runs/stream", async (route) => {
      await new Promise((r) => setTimeout(r, 250));
      return handleRunStream(route);
    });

    await page.goto("/workspace/chats/new");

    const textarea = page.getByPlaceholder(/how can i assist you/i);
    await expect(textarea).toBeVisible({ timeout: 15_000 });
    await textarea.fill("Hello");
    await textarea.press("Enter");

    // 等待流回的响应，所以所有请求都有机会开火。
    await expect(page.getByText("Hello from Sinopharm!")).toBeVisible({
      timeout: 15_000,
    });

    const isHistory = (url: string) =>
      /\/api\/langgraph\/threads\/[^/]+\/history/.test(url);
    const isRunsList = (url: string, method: string) =>
      method === "GET" &&
      /\/api\/langgraph\/threads\/[^/]+\/runs(\?|$)/.test(url);
    const isRunsStream = (url: string, method: string) =>
      method === "POST" && /\/runs\/stream(\?|$)/.test(url);

    const runsStreamSent = events.find(
      (e) => e.phase === "sent" && isRunsStream(e.url, e.method),
    );
    expect(
      runsStreamSent,
      "Expected POST /runs/stream to be issued during send",
    ).toBeDefined();

    const earlyHistory = events.filter(
      (e) =>
        e.phase === "sent" && isHistory(e.url) && e.seq < runsStreamSent!.seq,
    );
    const earlyRunsList = events.filter(
      (e) =>
        e.phase === "sent" &&
        isRunsList(e.url, e.method) &&
        e.seq < runsStreamSent!.seq,
    );

    expect(
      earlyHistory.map((e) => e.url),
      "GET /history must not be issued before POST /runs/stream — see issue #2746",
    ).toEqual([]);
    expect(
      earlyRunsList.map((e) => e.url),
      "GET /runs must not be issued before POST /runs/stream — see issue #2746",
    ).toEqual([]);
  });
});
