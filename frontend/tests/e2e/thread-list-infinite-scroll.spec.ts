import { expect, test, type Page } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

// 问题 #3482:侧栏"最近聊天"和 /workspace/chats
// 列表页曾于前50回会话停放而无道再加载。
// `useInfiniteThreads()`
// +每个列表底部附近的一个哨兵现在通过后端页面。

const TOTAL_THREADS = 120;
const PAGE_SIZE = 50;

const THREADS = Array.from({ length: TOTAL_THREADS }, (_, i) => {
  // 父索引这样标题会按字符串排序。 保持 updated_at
  // 单调下移， 以匹配后端的 updated_at -
  // desc 搜索顺序， 因此 page 边界是稳定的横跑。
  const index = String(i + 1).padStart(3, "0");
  return {
    thread_id: `00000000-0000-0000-0000-0000000${index.padStart(5, "0")}`,
    title: `Conversation ${index}`,
    updated_at: new Date(
      Date.UTC(2025, 5, 30, 12, 0, 0) - i * 60_000,
    ).toISOString(),
  };
});

const FIRST_PAGE_LAST = `Conversation ${String(PAGE_SIZE).padStart(3, "0")}`;
const SECOND_PAGE_FIRST = `Conversation ${String(PAGE_SIZE + 1).padStart(3, "0")}`;

// 侧式聊天从主列表中被隐藏，因此50个可见聊
// 天的一页跨出更多的服务器行。 前50行的3
// 个侧式聊天将第二页推向服务器以抵消 53.
const SIDECAR_INDEXES = new Set([4, 21, 38]);
const THREADS_WITH_SIDE_CHATS = THREADS.map((thread, i) =>
  SIDECAR_INDEXES.has(i)
    ? {
        ...thread,
        metadata: {
          deerflow_sidecar: true,
          parent_thread_id: THREADS[0]!.thread_id,
        },
      }
    : thread,
);
const SECOND_PAGE_OFFSET = PAGE_SIZE + SIDECAR_INDEXES.size;

function observeSearchOffsets(page: Page) {
  const offsets: number[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      /^\/api\/(?:langgraph\/)?threads\/search$/.test(
        new URL(request.url()).pathname,
      )
    ) {
      const body = request.postDataJSON() as { offset?: number } | null;
      offsets.push(body?.offset ?? 0);
    }
  });
  return offsets;
}

test.describe("Thread list infinite scroll (issue #3482)", () => {
  test("chats list page loads more threads when scrolling to the bottom", async ({
    page,
  }) => {
    const offsets = observeSearchOffsets(page);
    mockLangGraphAPI(page, { threads: THREADS });

    await page.goto("/workspace/chats");

    const main = page.locator("main");

    // 第一页就绪了
    await expect(main.getByText(FIRST_PAGE_LAST)).toBeVisible({
      timeout: 15_000,
    });
    // 尚未获取第一页上的项目。
    await expect(main.getByText(SECOND_PAGE_FIRST)).toHaveCount(0);

    // 将哨兵卷入视图会触发下页。
    const sentinel = page.getByTestId("chats-page-sentinel");
    await sentinel.scrollIntoViewIfNeeded();
    await expect.poll(() => offsets).toContain(PAGE_SIZE);

    // 跨越虚拟化阈值可以解载Conversation
    // 051,而滚动锚则会停留在扩展列表的下方。
    // 过滤取来行以验证下一页到达 UI。
    await page.getByPlaceholder("Search chats").fill(SECOND_PAGE_FIRST);
    await expect(main.getByText(SECOND_PAGE_FIRST)).toBeVisible({
      timeout: 15_000,
    });
  });

  test("sidebar recent chats loads more threads when scrolling to the bottom", async ({
    page,
  }) => {
    mockLangGraphAPI(page, { threads: THREADS });

    await page.goto("/workspace/chats/new");

    // 第50回会话(第一页的结尾)出现在侧边栏。
    await expect(page.getByText(FIRST_PAGE_LAST).first()).toBeVisible({
      timeout: 15_000,
    });
    // 51号还没有找到
    await expect(page.getByText(SECOND_PAGE_FIRST)).toHaveCount(0);

    // 将侧边栏的监视器滚动到视图中以触发下一页。
    const sentinel = page.getByTestId("recent-chat-list-sentinel");
    await sentinel.scrollIntoViewIfNeeded();

    await expect(page.getByText(SECOND_PAGE_FIRST).first()).toBeVisible({
      timeout: 15_000,
    });
  });

  test("chats list page does NOT auto-paginate while a search filter is active", async ({
    page,
  }) => {
    // 通过被动请求观察者进行数取搜索请求。 使用
    // page.route ( ) 这里会与 mockLangGraphAPI
    // 的实现路由 Playwright 相匹配，
    // 因此计数器可能错过真实请求。 page.on (“
    // 请求”) 是一个纯粹的观察者， 并且永远不会干扰路由。
    let searchRequestCount = 0;
    page.on("request", (request) => {
      // 存档-过滤列表直接使用网关。 SDK 呼叫者保留
      // LangGraph 代理路径。 观察两个搜索传输。
      if (
        request.method() === "POST" &&
        /^\/api\/(?:langgraph\/)?threads\/search$/.test(
          new URL(request.url()).pathname,
        )
      ) {
        searchRequestCount += 1;
      }
    });

    mockLangGraphAPI(page, { threads: THREADS });

    await page.goto("/workspace/chats");

    // 等待第一页的制作所以我们有基线数
    await expect(page.locator("main").getByText(FIRST_PAGE_LAST)).toBeVisible({
      timeout: 15_000,
    });
    const baselineRequests = searchRequestCount;
    expect(baselineRequests).toBeGreaterThan(0);

    // 输入一个查询，该查询与第一页的无相匹配
    // (而且完全没有，因为标题是决定性的)。
    await page
      .getByPlaceholder("Search chats")
      .fill("zzz-no-such-conversation");

    // 自动感应器必须消失。一个明确按钮取而代之。
    await expect(page.getByTestId("chats-page-sentinel")).toHaveCount(0);
    await expect(page.getByTestId("chats-page-load-more")).toBeVisible();

    // 给 IntersectionObserver 几帧，如果警卫退后，就会
    // 出现不端行为。没有额外的 /threads/search 电话应该开火。
    await page.waitForTimeout(500);
    expect(searchRequestCount).toBe(baselineRequests);

    // 明确按钮仍然作为出逃舱门发挥作用。
    await page.getByTestId("chats-page-load-more").click();
    await expect
      .poll(() => searchRequestCount, { timeout: 10_000 })
      .toBeGreaterThan(baselineRequests);
  });
  test("sidebar loads the next page past hidden side chats after a rename", async ({
    page,
  }) => {
    const offsets = observeSearchOffsets(page);
    mockLangGraphAPI(page, { threads: THREADS_WITH_SIDE_CHATS });

    await page.goto("/workspace/chats/new");

    const lastVisibleOnFirstPage = `Conversation ${String(
      SECOND_PAGE_OFFSET,
    ).padStart(3, "0")}`;
    await expect(page.getByText(lastVisibleOnFirstPage).first()).toBeVisible({
      timeout: 15_000,
    });

    // 重命名重写缓存页面。 下一页必
    // 须在侧面聊天后开始， 首页跳过。
    const firstItem = page
      .locator(
        `a[data-sidebar="menu-button"][href="/workspace/chats/${THREADS[0]!.thread_id}"]`,
      )
      .locator("xpath=..");
    await firstItem.hover();
    await firstItem.getByRole("button", { name: "More" }).click();
    await page.getByRole("menuitem", { name: "Rename" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("textbox").fill("Renamed conversation");
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog).toBeHidden();
    await expect(firstItem).toContainText("Renamed conversation");

    offsets.length = 0;
    await page
      .getByTestId("recent-chat-list-sentinel")
      .scrollIntoViewIfNeeded();

    const nextFirst = `Conversation ${String(SECOND_PAGE_OFFSET + 1).padStart(3, "0")}`;
    await expect(page.getByText(nextFirst).first()).toBeVisible({
      timeout: 15_000,
    });
    expect(offsets).toContain(SECOND_PAGE_OFFSET);
    expect(offsets).not.toContain(PAGE_SIZE);
  });
});
