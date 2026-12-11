import type { Message } from "@langchain/langgraph-sdk";
import { expect, rs, test } from "@rstest/core";
import { InfiniteQueryObserver, QueryClient } from "@tanstack/react-query";

import { getMessageRunId } from "@/core/messages/run-duration";
import {
  buildThreadMessagesPageUrl,
  buildVisibleHistoryMessages,
  areOptimisticMessagesConfirmed,
  computeSummarizationTransientMessages,
  countHumanMessagesExcludingSuperseded,
  flattenThreadHistoryPages,
  getCurrentTurnRunIds,
  getSummarizationMiddlewareMessages,
  getThreadHistoryNextPageParam,
  getVisibleOptimisticMessages,
  mergeRenderedMessageLedger,
  mergeTransientHistoryBridge,
  mergeTransientHistoryBridgeOrder,
  mergeMessages,
  parseThreadMessagesPageResponse,
  pruneConfirmedTransientMessages,
  reconcileThreadHistoryRows,
  removeSetItems,
  resolveThreadTransientHistoryBridge,
  resolveTransientHistoryBridge,
  restoreLocalTurnMessageOrder,
  restoreReconnectedTurnMessageOrder,
  type ThreadMessagesPageResponse,
} from "@/core/threads/hooks";
import type { RunMessage } from "@/core/threads/types";

function runMessage(seq: number): RunMessage {
  return {
    run_id: "run-1",
    seq,
    content: {} as Message,
    metadata: { caller: "" },
    created_at: "2026-05-22T00:00:00Z",
  };
}

test("mergeMessages removes duplicate messages already present in history", () => {
  const human = {
    id: "human-1",
    type: "human",
    content: "Design an agent",
  } as Message;
  const ai = {
    id: "ai-1",
    type: "ai",
    content: "Let's design it.",
  } as Message;

  expect(mergeMessages([human, ai, human, ai], [], [])).toEqual([human, ai]);
});

test("mergeMessages keeps a protected early message before the first shared anchor instead of dropping it", () => {
  // #4065规定，通过总结挽救的早期信息不
  // 得附在尾巴上:它的犬齿位置更早，尾巴明
  // 显是错误的。 完全将其压制在了该固定的另
  // 外一半，而第一历史页再也无法回通后#
  // 4666,用户自己的问题如何从长会话消失。
  //
  // 这两种关切同时存在:信息停留在第一个共享锚地(
  // 从来不留尾巴)之前，这是检查点和随后各行各业历
  // 史都同意的一站。 与已卸页的缺口依然存在，但通
  // 过呼救可以恢复空白 — — 被丢弃的信息不是。
  const protectedEarly = {
    id: "protected-early",
    type: "human",
    content: "写一个算法PDF",
  } as Message;
  const latestHuman = {
    id: "latest-human",
    type: "human",
    content: "写一本超级小说",
  } as Message;
  const latestAi = {
    id: "latest-ai",
    type: "ai",
    content: "latest answer",
  } as Message;

  expect(
    mergeMessages([latestHuman, latestAi], [protectedEarly, latestHuman], []),
  ).toEqual([protectedEarly, latestHuman, latestAi]);
});

test("mergeMessages lets live thread messages replace overlapping history", () => {
  const oldHuman = {
    id: "human-1",
    type: "human",
    content: "old",
  } as Message;
  const liveHuman = {
    id: "human-1",
    type: "human",
    content: "live",
  } as Message;
  const oldAi = {
    id: "ai-1",
    type: "ai",
    content: "old",
  } as Message;
  const liveAi = {
    id: "ai-1",
    type: "ai",
    content: "live",
  } as Message;

  expect(mergeMessages([oldHuman, oldAi], [liveHuman, liveAi], [])).toEqual([
    liveHuman,
    liveAi,
  ]);
});

test("mergeMessages preserves historical run metadata on a live checkpoint replacement", () => {
  const skillUsages = [{ name: "report", content: "Original snapshot" }];
  const persistedAi = {
    id: "ai-1",
    type: "ai",
    content: "persisted",
    additional_kwargs: { turn_duration: 114, skill_usages: skillUsages },
  } as Message;
  const history = buildVisibleHistoryMessages(
    [
      {
        run_id: "run-1",
        seq: 1,
        content: persistedAi,
        metadata: { caller: "lead_agent" },
        created_at: "2026-07-21T00:00:00Z",
      },
    ],
    new Set(),
  );
  const checkpointAi = {
    id: "ai-1",
    type: "ai",
    content: "live checkpoint",
  } as Message;

  expect(mergeMessages(history, [checkpointAi], [])).toEqual([
    {
      ...checkpointAi,
      run_id: "run-1",
      // 替换者将信任的种子位置与跑道元数据并列: 下降
      // deerflow_seq 这里有缺陷 R3.
      additional_kwargs: {
        turn_duration: 114,
        deerflow_seq: 1,
        skill_usages: skillUsages,
      },
    },
  ]);
});

test("mergeMessages keeps a protected pre-compression input at its canonical position", () => {
  const canonicalInput = {
    id: "input-1",
    type: "human",
    content: "写一个算法PDF",
  } as Message;
  const checkpointInput = {
    id: "input-1",
    type: "human",
    content: [{ type: "text", text: "写一个算法PDF" }],
  } as Message;
  const clarificationCard = {
    id: "clarification-card",
    type: "tool",
    tool_call_id: "clarification-call",
    content: "Create a new PDF",
  } as Message;
  const directionAnswer = {
    id: "input-3",
    type: "human",
    content: "二叉树相关的即可",
  } as Message;
  const canonicalRetainedTail = {
    id: "retained-ai",
    type: "ai",
    content: "persisted tail",
  } as Message;
  const checkpointRetainedTail = {
    id: "retained-ai",
    type: "ai",
    content: "live tail",
  } as Message;

  expect(
    mergeMessages(
      [
        canonicalInput,
        clarificationCard,
        directionAnswer,
        canonicalRetainedTail,
      ],
      [checkpointInput, checkpointRetainedTail],
      [],
    ),
  ).toEqual([
    checkpointInput,
    clarificationCard,
    directionAnswer,
    checkpointRetainedTail,
  ]);
});

test("mergeMessages keeps source order when history and live tail do not overlap", () => {
  const historyAi = {
    id: "history-ai",
    type: "ai",
    content: "persisted",
  } as Message;
  const liveHuman = {
    id: "live-human",
    type: "human",
    content: "live",
  } as Message;

  expect(mergeMessages([historyAi], [liveHuman], [])).toEqual([
    historyAi,
    liveHuman,
  ]);
});

test("mergeMessages appends a trailing live-only segment after newer canonical rows", () => {
  const message = (id: string) =>
    ({ id, type: "human", content: id }) as Message;
  const [a, b, c, d, y] = ["a", "b", "c", "d", "y"].map(message) as [
    Message,
    Message,
    Message,
    Message,
    Message,
  ];

  expect(mergeMessages([a, b, c, d], [b, y], [])).toEqual([a, b, c, d, y]);
});

test("mergeMessages keeps live-only messages between shared anchors in place", () => {
  const message = (id: string) =>
    ({ id, type: "human", content: id }) as Message;
  const [a, b, c, d, x, y] = ["a", "b", "c", "d", "x", "y"].map(message) as [
    Message,
    Message,
    Message,
    Message,
    Message,
    Message,
  ];

  expect(mergeMessages([a, b, c, d], [b, x, d, y], [])).toEqual([
    a,
    b,
    c,
    x,
    d,
    y,
  ]);
});

test("mergeMessages deduplicates tool messages by tool_call_id", () => {
  const oldTool = {
    id: "tool-message-old",
    type: "tool",
    tool_call_id: "call-1",
    content: "old",
  } as Message;
  const liveTool = {
    id: "tool-message-live",
    type: "tool",
    tool_call_id: "call-1",
    content: "live",
  } as Message;

  expect(mergeMessages([oldTool], [liveTool], [])).toEqual([liveTool]);
});

test("mergeMessages keeps a visible history message when a hidden live message reuses its id", () => {
  const historyHuman = {
    id: "human-1",
    type: "human",
    content: "visible user prompt",
  } as Message;
  const hiddenReminder = {
    id: "human-1",
    type: "human",
    content: "<system-reminder>hidden</system-reminder>",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const liveAi = {
    id: "ai-1",
    type: "ai",
    content: "live answer",
  } as Message;

  expect(mergeMessages([historyHuman], [hiddenReminder, liveAi], [])).toEqual([
    historyHuman,
    liveAi,
  ]);
});

test("mergeMessages lets a visible live message replace overlapping hidden history", () => {
  const hiddenHistoryHuman = {
    id: "human-1",
    type: "human",
    content: "<system-reminder>hidden</system-reminder>",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const liveHuman = {
    id: "human-1",
    type: "human",
    content: "visible user prompt",
  } as Message;

  expect(mergeMessages([hiddenHistoryHuman], [liveHuman], [])).toEqual([
    liveHuman,
  ]);
});

test("getSummarizationMiddlewareMessages matches DeerFlow summarization update keys", () => {
  const removeAll = {
    id: "__remove_all__",
    type: "remove",
    content: "",
  } as Message;
  const summary = {
    id: "summary-1",
    type: "human",
    name: "summary",
    content: "summary",
  } as Message;

  expect(
    getSummarizationMiddlewareMessages({
      "DeerFlowSummarizationMiddleware.before_model": {
        messages: [removeAll, summary],
      },
    }),
  ).toEqual([removeAll, summary]);
});

test("getSummarizationMiddlewareMessages matches base LangChain summarization update keys", () => {
  const summary = {
    id: "summary-1",
    type: "human",
    name: "summary",
    content: "summary",
  } as Message;

  expect(
    getSummarizationMiddlewareMessages({
      "SummarizationMiddleware.before_model": {
        messages: [summary],
      },
    }),
  ).toEqual([summary]);
});

test("getSummarizationMiddlewareMessages ignores unrelated suffix-sharing update keys", () => {
  const summary = {
    id: "summary-1",
    type: "human",
    name: "summary",
    content: "summary",
  } as Message;

  expect(
    getSummarizationMiddlewareMessages({
      "OtherSummarizationMiddleware.before_model": {
        messages: [summary],
      },
    }),
  ).toBeUndefined();
});

test("getVisibleOptimisticMessages hides optimistic user input after server human arrives", () => {
  const optimisticHuman = {
    id: "opt-human-1",
    type: "human",
    content: "hello",
  } as Message;

  expect(getVisibleOptimisticMessages([optimisticHuman], 0, 1)).toEqual([]);
});

test("mergeMessages shows server human instead of optimistic duplicate after first response", () => {
  const serverHuman = {
    id: "server-human-1",
    type: "human",
    content: "hello",
  } as Message;
  const optimisticHuman = {
    id: "opt-human-1",
    type: "human",
    content: "hello",
  } as Message;
  const visibleOptimistic = getVisibleOptimisticMessages(
    [optimisticHuman],
    0,
    1,
  );

  expect(mergeMessages([], [serverHuman], visibleOptimistic)).toEqual([
    serverHuman,
  ]);
});

test("edit replay of the only turn hides the optimistic copy once the server human arrives", () => {
  // 重键运行时重键 a会话的第一个用户消息，因此
  // 坚持的替换从未与乐观的ID相匹配，只有计数才
  // 能确认。 遮住被取代的转折将活计数降为0先。
  const supersededHuman = {
    id: "human-1__user",
    type: "human",
    content: "introduce Li Bai",
  } as Message;
  const optimisticHuman = {
    id: "replacement-1",
    type: "human",
    content: "introduce Du Fu",
  } as Message;
  const serverHuman = {
    id: "replacement-1__user",
    type: "human",
    content: "introduce Du Fu",
  } as Message;

  const baseline = countHumanMessagesExcludingSuperseded(
    [supersededHuman],
    ["human-1__user", "ai-1"],
  );
  expect(baseline).toBe(0);

  expect(getVisibleOptimisticMessages([optimisticHuman], baseline, 0)).toEqual([
    optimisticHuman,
  ]);
  expect(getVisibleOptimisticMessages([optimisticHuman], baseline, 1)).toEqual(
    [],
  );
  expect(mergeMessages([], [serverHuman], [])).toEqual([serverHuman]);
});

test("countHumanMessagesExcludingSuperseded keeps turns the replay does not supersede", () => {
  const keptHuman = { id: "human-1", type: "human", content: "one" } as Message;
  const supersededHuman = {
    id: "human-2",
    type: "human",
    content: "two",
  } as Message;
  const ai = { id: "ai-1", type: "ai", content: "answer" } as Message;

  expect(
    countHumanMessagesExcludingSuperseded(
      [keptHuman, ai, supersededHuman],
      ["human-2", "ai-2"],
    ),
  ).toBe(1);
});

test("getVisibleOptimisticMessages keeps optimistic user input until server human arrives", () => {
  const optimisticHuman = {
    id: "opt-human-1",
    type: "human",
    content: "hello",
  } as Message;

  expect(getVisibleOptimisticMessages([optimisticHuman], 0, 0)).toEqual([
    optimisticHuman,
  ]);
});

test("getVisibleOptimisticMessages keeps non-human optimistic status messages", () => {
  const optimisticAi = {
    id: "opt-ai-1",
    type: "ai",
    content: "Uploading files...",
  } as Message;

  expect(getVisibleOptimisticMessages([optimisticAi], 0, 1)).toEqual([
    optimisticAi,
  ]);
});

test("getVisibleOptimisticMessages hides the upload optimistic pair after server human arrives", () => {
  const optimisticHuman = {
    id: "opt-human-1",
    type: "human",
    content: "upload this",
  } as Message;
  const optimisticUploadingAi = {
    id: "opt-ai-uploading",
    type: "ai",
    content: "Uploading files...",
  } as Message;

  expect(
    getVisibleOptimisticMessages(
      [optimisticHuman, optimisticUploadingAi],
      0,
      1,
    ),
  ).toEqual([]);
});

test("getVisibleOptimisticMessages hides optimistic user input after later server turns", () => {
  const optimisticHuman = {
    id: "opt-human-2",
    type: "human",
    content: "follow up",
  } as Message;

  expect(getVisibleOptimisticMessages([optimisticHuman], 3, 4)).toEqual([]);
  expect(getVisibleOptimisticMessages([optimisticHuman], 3, 3)).toEqual([
    optimisticHuman,
  ]);
});

test("areOptimisticMessagesConfirmed returns true when server messages contain every optimistic id", () => {
  const optimisticHuman = {
    id: "replacement-human-1",
    type: "human",
    content: "edited question",
  } as Message;
  const serverHuman = {
    id: "replacement-human-1",
    type: "human",
    content: "edited question",
  } as Message;
  const serverAi = {
    id: "replacement-ai-1",
    type: "ai",
    content: "new answer",
  } as Message;

  expect(
    areOptimisticMessagesConfirmed([optimisticHuman], [serverHuman, serverAi]),
  ).toBe(true);
});

test("areOptimisticMessagesConfirmed ignores optimistic messages without stable ids", () => {
  const optimisticHuman = {
    type: "human",
    content: "edited question",
  } as Message;

  expect(areOptimisticMessagesConfirmed([optimisticHuman], [])).toBe(false);
});

test("buildThreadMessagesPageUrl encodes the thread and backward cursor", () => {
  expect(
    buildThreadMessagesPageUrl(
      "https://api.example.test/",
      "thread/with space",
      18,
    ),
  ).toBe(
    "https://api.example.test/api/threads/thread%2Fwith%20space/messages/page?before_seq=18",
  );
});

test("buildThreadMessagesPageUrl omits before_seq for the latest page", () => {
  expect(
    buildThreadMessagesPageUrl("https://api.example.test", "thread-1"),
  ).toBe("https://api.example.test/api/threads/thread-1/messages/page");
});

test("buildThreadMessagesPageUrl returns a relative URL behind nginx", () => {
  expect(buildThreadMessagesPageUrl("", "thread-1", 42)).toBe(
    "/api/threads/thread-1/messages/page?before_seq=42",
  );
});

test("parseThreadMessagesPageResponse accepts a valid history page", () => {
  const response = {
    data: [runMessage(1), runMessage(2)],
    has_more: true,
    next_before_seq: 1,
  };

  expect(parseThreadMessagesPageResponse(response)).toBe(response);
});

test.each([
  ["missing", undefined],
  ["non-numeric", "2"],
  ["fractional", 2.5],
  ["unsafe", Number.MAX_SAFE_INTEGER + 1],
])(
  "parseThreadMessagesPageResponse rejects a %s row seq",
  (_description, seq) => {
    expect(() =>
      parseThreadMessagesPageResponse({
        data: [{ ...runMessage(1), seq }],
        has_more: false,
        next_before_seq: null,
      }),
    ).toThrow("invalid seq");
  },
);

test("parseThreadMessagesPageResponse rejects duplicate row seq values", () => {
  expect(() =>
    parseThreadMessagesPageResponse({
      data: [runMessage(1), runMessage(1)],
      has_more: false,
      next_before_seq: null,
    }),
  ).toThrow("duplicate seq");
});

test("parseThreadMessagesPageResponse rejects an invalid pagination cursor", () => {
  expect(() =>
    parseThreadMessagesPageResponse({
      data: [runMessage(1)],
      has_more: true,
      next_before_seq: null,
    }),
  ).toThrow("invalid next_before_seq");
});

test("flattenThreadHistoryPages prepends backward pages in global seq order", () => {
  expect(
    flattenThreadHistoryPages([
      {
        data: [runMessage(5), runMessage(6)],
        has_more: true,
        next_before_seq: 5,
      },
      {
        data: [runMessage(3), runMessage(4)],
        has_more: true,
        next_before_seq: 3,
      },
      {
        data: [runMessage(1), runMessage(2)],
        has_more: false,
        next_before_seq: null,
      },
    ]).map((message) => message.seq),
  ).toEqual([1, 2, 3, 4, 5, 6]);
});

test("flattenThreadHistoryPages retains backward pages when the latest page refreshes", () => {
  const olderPage = {
    data: [runMessage(1), runMessage(2)],
    has_more: false,
    next_before_seq: null,
  };

  expect(
    flattenThreadHistoryPages([
      {
        data: [runMessage(3), runMessage(4), runMessage(5)],
        has_more: true,
        next_before_seq: 3,
      },
      olderPage,
    ]).map((message) => message.seq),
  ).toEqual([1, 2, 3, 4, 5]);
});

test("reconcileThreadHistoryRows retains rows displaced from a moving latest page", () => {
  const previousRows = Array.from({ length: 50 }, (_, index) =>
    runMessage(index + 1),
  );
  const currentRows = Array.from({ length: 50 }, (_, index) =>
    runMessage(index + 51),
  );

  expect(
    reconcileThreadHistoryRows(previousRows, currentRows, false).map(
      (message) => message.seq,
    ),
  ).toEqual(Array.from({ length: 100 }, (_, index) => index + 1));
});

test("reconcileThreadHistoryRows refreshes overlapping rows without moving them", () => {
  const stale = runMessage(50);
  const refreshed = {
    ...runMessage(50),
    content: {
      id: "message-50",
      type: "ai",
      content: "final response",
      additional_kwargs: { turn_duration: 704 },
    } as Message,
  };

  const reconciled = reconcileThreadHistoryRows(
    [runMessage(49), stale],
    [refreshed, runMessage(51)],
    false,
  );

  expect(reconciled.map((message) => message.seq)).toEqual([49, 50, 51]);
  expect(reconciled[1]).toBe(refreshed);
});

test("reconcileThreadHistoryRows trusts a complete snapshot and prunes missing rows", () => {
  const currentRows = [runMessage(2), runMessage(3)];

  expect(
    reconcileThreadHistoryRows(
      [runMessage(1), ...currentRows],
      currentRows,
      true,
    ),
  ).toEqual(currentRows);
});

test("reconcileThreadHistoryRows preserves existing history when a row seq is invalid", () => {
  const previousRows = [runMessage(1), runMessage(2)];
  const invalidRow = {
    ...runMessage(3),
    seq: undefined,
  } as unknown as RunMessage;
  const consoleError = rs
    .spyOn(console, "error")
    .mockImplementation(() => undefined);

  expect(reconcileThreadHistoryRows(previousRows, [invalidRow], false)).toBe(
    previousRows,
  );
  expect(consoleError).toHaveBeenCalledOnce();

  consoleError.mockRestore();
});

test("reconcileThreadHistoryRows keeps insertion order on an invalid initial snapshot", () => {
  const first = {
    ...runMessage(1),
    seq: undefined,
    content: { id: "first", type: "human", content: "first" } as Message,
  } as unknown as RunMessage;
  const second = {
    ...runMessage(2),
    seq: undefined,
    content: { id: "second", type: "ai", content: "second" } as Message,
  } as unknown as RunMessage;
  const consoleError = rs
    .spyOn(console, "error")
    .mockImplementation(() => undefined);

  const currentRows = [first, second];

  expect(reconcileThreadHistoryRows([], currentRows, false)).toBe(currentRows);
  expect(consoleError).toHaveBeenCalledOnce();

  consoleError.mockRestore();
});

test("infinite history refetch recalculates older-page cursors from the refreshed newest page", async () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const queryKey = ["thread-messages", "thread-1"] as const;
  const requestedCursors: Array<number | null> = [];
  let availableSeqs = Array.from({ length: 9 }, (_, index) => index + 1);

  const observer = new InfiniteQueryObserver(queryClient, {
    queryKey,
    initialPageParam: null as number | null,
    queryFn: ({ pageParam }): ThreadMessagesPageResponse => {
      requestedCursors.push(pageParam);
      const eligible = availableSeqs.filter(
        (seq) => pageParam === null || seq < pageParam,
      );
      const pageSeqs = eligible.slice(-3);
      return {
        data: pageSeqs.map(runMessage),
        has_more: eligible.length > pageSeqs.length,
        next_before_seq:
          eligible.length > pageSeqs.length ? (pageSeqs[0] ?? null) : null,
      };
    },
    getNextPageParam: getThreadHistoryNextPageParam,
  });
  const unsubscribe = observer.subscribe(() => undefined);

  await observer.refetch();
  await observer.fetchNextPage();
  expect(requestedCursors).toEqual([null, 7]);

  availableSeqs = Array.from({ length: 12 }, (_, index) => index + 1);
  requestedCursors.length = 0;
  await queryClient.invalidateQueries({ queryKey });

  expect(requestedCursors).toEqual([null, 10]);
  expect(
    observer
      .getCurrentResult()
      .data?.pages.map((page) => page.data.map((message) => message.seq)),
  ).toEqual([
    [10, 11, 12],
    [7, 8, 9],
  ]);
  expect(observer.getCurrentResult().data?.pageParams).toEqual([null, 10]);

  unsubscribe();
  queryClient.clear();
});

test("infinite history stops and warns when has_more has no cursor", async () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const requestedCursors: Array<number | null> = [];
  const warnSpy = rs.spyOn(console, "warn").mockImplementation(() => ({}));
  const observer = new InfiniteQueryObserver(queryClient, {
    queryKey: ["thread-messages", "invalid-cursor"],
    initialPageParam: null as number | null,
    queryFn: ({ pageParam }): ThreadMessagesPageResponse => {
      requestedCursors.push(pageParam);
      return { data: [], has_more: true, next_before_seq: null };
    },
    getNextPageParam: getThreadHistoryNextPageParam,
  });
  const unsubscribe = observer.subscribe(() => undefined);

  try {
    await observer.refetch();
    await observer.fetchNextPage();

    expect(requestedCursors).toEqual([null]);
    expect(observer.getCurrentResult().hasNextPage).toBe(false);
    expect(warnSpy).toHaveBeenCalledWith(
      "Thread history returned has_more without next_before_seq; pagination cannot continue.",
    );
  } finally {
    unsubscribe();
    warnSpy.mockRestore();
    queryClient.clear();
  }
});

test("removeSetItems removes pending superseded ids after submit failure", () => {
  expect(
    removeSetItems(new Set(["run-old", "run-other"]), ["run-old"]),
  ).toEqual(new Set(["run-other"]));
});

test("buildVisibleHistoryMessages filters superseded runs but keeps regenerated run", () => {
  const oldHuman = {
    id: "human-1",
    type: "human",
    content: "question",
  } as Message;
  const oldAi = {
    id: "ai-old",
    type: "ai",
    content: "old answer",
  } as Message;
  const newHuman = {
    id: "human-1",
    type: "human",
    content: "question",
  } as Message;
  const newAi = {
    id: "ai-new",
    type: "ai",
    content: "new answer",
  } as Message;
  const rows: RunMessage[] = [
    {
      run_id: "run-old",
      seq: 1,
      content: oldHuman,
      metadata: { caller: "lead_agent" },
      created_at: "2026-06-18T00:00:00Z",
    },
    {
      run_id: "run-old",
      seq: 2,
      content: oldAi,
      metadata: { caller: "lead_agent" },
      created_at: "2026-06-18T00:00:01Z",
    },
    {
      run_id: "run-new",
      seq: 3,
      content: newHuman,
      metadata: { caller: "lead_agent" },
      created_at: "2026-06-18T00:00:02Z",
    },
    {
      run_id: "run-new",
      seq: 4,
      content: newAi,
      metadata: { caller: "lead_agent" },
      created_at: "2026-06-18T00:00:03Z",
    },
  ];

  // run_id 被带入每个内容消息( E)#3779)
  // 所以历史子任务卡可以获取他们坚持的步道历史来进行扩展。
  expect(buildVisibleHistoryMessages(rows, new Set(["run-old"]))).toEqual([
    { ...newHuman, run_id: "run-new", additional_kwargs: { deerflow_seq: 3 } },
    { ...newAi, run_id: "run-new", additional_kwargs: { deerflow_seq: 4 } },
  ]);
});

test("buildVisibleHistoryMessages attaches run_id to each content message (#3779)", () => {
  const rows: RunMessage[] = [
    {
      run_id: "run-1",
      seq: 1,
      content: { id: "ai-1", type: "ai", content: "answer" } as Message,
      metadata: { caller: "lead_agent" },
      created_at: "2026-06-26T00:00:00Z",
    },
  ];

  const result = buildVisibleHistoryMessages(rows, new Set());

  expect((result[0] as { run_id?: string }).run_id).toBe("run-1");
});

// 退缩覆盖率 #3825: 上下文摘要后， 后端会发出
// RemoveMessage(ALL+ 摘要+保留，以及
// onUpdateEvent 将删除的信息保存到当前流中转桥。
// 桥只填补了日记冲出/补出空格，并且从未变异犬科历史页面。

const summarizationHuman1 = {
  id: "human-1",
  type: "human",
  content: "round 1 question",
} as Message;
const summarizationAi1 = {
  id: "ai-1",
  type: "ai",
  content: "round 1 answer",
} as Message;
const summarizationHuman2 = {
  id: "human-2",
  type: "human",
  content: "round 2 question",
} as Message;
const summarizationAi2 = {
  id: "ai-2",
  type: "ai",
  content: "round 2 answer (retained)",
} as Message;
const summarizationMovedMessages = [
  summarizationHuman1,
  summarizationAi1,
  summarizationHuman2,
];

test("resolveTransientHistoryBridge keeps rescued messages while history state is stale", () => {
  const staleHistory: Message[] = [];

  expect(
    resolveTransientHistoryBridge(staleHistory, summarizationMovedMessages),
  ).toEqual(summarizationMovedMessages);
});

test("resolveTransientHistoryBridge appends rescued messages after canonical history", () => {
  const olderLoadedHuman = {
    id: "older-human",
    type: "human",
    content: "older loaded turn",
  } as Message;

  expect(
    resolveTransientHistoryBridge(
      [olderLoadedHuman],
      summarizationMovedMessages,
    ),
  ).toEqual([olderLoadedHuman, ...summarizationMovedMessages]);
});

test("resolveTransientHistoryBridge does not collapse an unloaded gap before its first canonical anchor", () => {
  // 真实回归形状来自会话)4e81444d-c6ce-471e-93fd-b6ddb18dc938:
  // 默认历史页起始于事件下=35,而澄清对话则停
  // 留在事件下=2.14。背景压缩既捕捉了旧的转
  // 折，又捕捉了与相重叠的后发消息。旧的转折必须
  // 被压制，直到其加载到相容的取出。否则所卸的后
  // 发=15.34个空隙在页面锁定之前视同崩溃。
  const clarificationRequest = {
    id: "clarification-request",
    type: "ai",
    content: "Which PDF should I create?",
  } as Message;
  const clarificationCard = {
    id: "clarification-card",
    tool_call_id: "clarification-call",
    type: "tool",
    content: "Create a new algorithm PDF",
  } as Message;
  const clarificationAnswer = {
    id: "clarification-answer",
    type: "human",
    content: "Create a new algorithm PDF",
  } as Message;
  const directionQuestion = {
    id: "direction-question",
    type: "ai",
    content: "Which topic?",
  } as Message;
  const directionAnswer = {
    id: "direction-answer",
    type: "human",
    content: "Binary trees",
  } as Message;
  const pageAnchor = {
    id: "event-seq-35",
    type: "tool",
    tool_call_id: "event-seq-35-call",
    content: "first message on the latest history page",
  } as Message;
  const latestAnswer = {
    id: "event-seq-88",
    type: "ai",
    content: "latest answer",
  } as Message;
  const captured = [
    summarizationHuman1,
    clarificationRequest,
    clarificationCard,
    clarificationAnswer,
    directionQuestion,
    directionAnswer,
    pageAnchor,
  ];
  const canonical = [pageAnchor, latestAnswer];
  const missingAfterCanonicalRefetch = pruneConfirmedTransientMessages(
    captured,
    canonical,
  );
  const bridgeOrder = mergeTransientHistoryBridgeOrder([], captured);

  expect(
    resolveTransientHistoryBridge(
      canonical,
      missingAfterCanonicalRefetch,
      bridgeOrder,
    ).map((message) => message.id),
  ).toEqual(["event-seq-35", "event-seq-88"]);
});

test("resolveTransientHistoryBridge restores a prefix that was already rendered", () => {
  const protectedPrompt = {
    id: "protected-prompt",
    type: "human",
    content: "/ppt-master 帮我做个ppt",
  } as Message;
  const intermediateReply = {
    id: "intermediate-reply",
    type: "ai",
    content: "正在生成页面",
  } as Message;
  const pageAnchor = {
    id: "page-anchor",
    type: "ai",
    content: "继续导出 SVG",
  } as Message;
  const latestAnswer = {
    id: "latest-answer",
    type: "ai",
    content: "任务仍在执行",
  } as Message;
  const captured = [protectedPrompt, intermediateReply, pageAnchor];
  const bridgeOrder = mergeTransientHistoryBridgeOrder([], captured);
  const previouslyRenderedOrder = [
    protectedPrompt,
    intermediateReply,
    pageAnchor,
    latestAnswer,
  ]
    .map((message) => `message:${message.id}`)
    .filter((identity): identity is string => Boolean(identity));

  expect(
    resolveTransientHistoryBridge(
      [pageAnchor, latestAnswer],
      captured,
      bridgeOrder,
      previouslyRenderedOrder,
    ).map((message) => message.id),
  ).toEqual([
    "protected-prompt",
    "intermediate-reply",
    "page-anchor",
    "latest-answer",
  ]);
});

test("resolveTransientHistoryBridge does not duplicate once canonical history catches up", () => {
  expect(
    resolveTransientHistoryBridge(
      summarizationMovedMessages,
      summarizationMovedMessages,
    ),
  ).toEqual(summarizationMovedMessages);
});

test("resolveTransientHistoryBridge returns history unchanged when the bridge is empty", () => {
  const history = [summarizationHuman1, summarizationAi1];
  expect(resolveTransientHistoryBridge(history, [])).toBe(history);
});

test("resolveThreadTransientHistoryBridge never leaks a bridge across threads", () => {
  const canonical = [
    { id: "older-human", type: "human", content: "older" } as Message,
  ];
  expect(
    resolveThreadTransientHistoryBridge(
      canonical,
      summarizationMovedMessages,
      "thread-a",
      "thread-b",
    ),
  ).toBe(canonical);
  expect(
    resolveThreadTransientHistoryBridge(
      canonical,
      summarizationMovedMessages,
      null,
      null,
    ),
  ).toBe(canonical);
  expect(
    resolveThreadTransientHistoryBridge(
      canonical,
      summarizationMovedMessages,
      "thread-a",
      "thread-a",
    ),
  ).toEqual([canonical[0], ...summarizationMovedMessages]);
});

test("mergeTransientHistoryBridge preserves chronology across repeated compression", () => {
  const human3 = {
    id: "human-3",
    type: "human",
    content: "round 3 question",
  } as Message;
  const firstBridge = mergeTransientHistoryBridge(
    [],
    [summarizationHuman1, summarizationAi1],
  );
  const secondBridge = mergeTransientHistoryBridge(firstBridge, [
    summarizationAi1,
    summarizationHuman2,
    human3,
  ]);

  expect(secondBridge.map((message) => message.id)).toEqual([
    "human-1",
    "ai-1",
    "human-2",
    "human-3",
  ]);
});

test("mergeTransientHistoryBridge does not move a protected input recaptured by later compression", () => {
  const protectedInput = {
    id: "protected-input",
    type: "human",
    content: "写一个算法PDF",
  } as Message;
  const clarification = {
    id: "clarification",
    type: "ai",
    content: "Which kind?",
  } as Message;
  const laterTail = {
    id: "later-tail",
    type: "ai",
    content: "Working on the PDF",
  } as Message;

  const firstBridge = mergeTransientHistoryBridge(
    [],
    [protectedInput, clarification],
  );
  const secondBridge = mergeTransientHistoryBridge(firstBridge, [
    { ...protectedInput, content: [{ type: "text", text: "写一个算法PDF" }] },
    laterTail,
  ]);

  expect(secondBridge.map((message) => message.id)).toEqual([
    "protected-input",
    "clarification",
    "later-tail",
  ]);
  expect(secondBridge[0]?.content).toEqual([
    { type: "text", text: "写一个算法PDF" },
  ]);
});

test("mergeTransientHistoryBridgeOrder retains confirmed overlap as a non-rendering anchor", () => {
  const firstOrder = mergeTransientHistoryBridgeOrder(
    [],
    [summarizationHuman1, summarizationAi1, summarizationHuman2],
  );
  const secondOrder = mergeTransientHistoryBridgeOrder(firstOrder, [
    summarizationHuman2,
    summarizationAi2,
  ]);

  expect(secondOrder).toEqual([
    "message:human-1",
    "message:ai-1",
    "message:human-2",
    "message:ai-2",
  ]);
});

test("mergeTransientHistoryBridgeOrder returns the same array when nothing is new", () => {
  const order = mergeTransientHistoryBridgeOrder(
    [],
    [summarizationHuman1, summarizationAi1],
  );

  // 身份，而不仅仅是平等:在桥通时，每条指向每个指向，
  // 并供养被接合的指向备忘录#4409,第1阶段。
  expect(mergeTransientHistoryBridgeOrder(order, [summarizationAi1])).toBe(
    order,
  );
  expect(
    mergeTransientHistoryBridgeOrder(order, [
      summarizationHuman1,
      summarizationAi1,
    ]),
  ).toBe(order);
  expect(mergeTransientHistoryBridgeOrder(order, [])).toBe(order);
  expect(
    mergeTransientHistoryBridgeOrder(order, [summarizationHuman2]),
  ).not.toBe(order);
});

test("mergeTransientHistoryBridgeOrder keeps a recaptured protected prefix in place", () => {
  const protectedInput = {
    id: "protected-input",
    type: "human",
    content: "first",
  } as Message;
  const oldTail = {
    id: "old-tail",
    type: "ai",
    content: "old",
  } as Message;
  const newTail = {
    id: "new-tail",
    type: "ai",
    content: "new",
  } as Message;

  const firstOrder = mergeTransientHistoryBridgeOrder(
    [],
    [protectedInput, oldTail],
  );
  const secondOrder = mergeTransientHistoryBridgeOrder(firstOrder, [
    protectedInput,
    newTail,
  ]);

  expect(secondOrder).toEqual([
    "message:protected-input",
    "message:old-tail",
    "message:new-tail",
  ]);
});

test("merge keeps the full conversation across summarization even when visibleHistory lags (regression for #3825)", () => {
  // 隐藏摘要(取名QQ"摘要")+保留了最新答案是所有现场
  // 会话所携带的后传 RemoveMessage ALL.
  const hiddenSummary = {
    id: "summary-1",
    type: "human",
    name: "summary",
    content: "conversation summary",
  } as Message;
  const postSummaryThread = [hiddenSummary, summarizationAi2];

  // 差的渲染: visibleHistory 仍然是空的，所以没有
  // 缓冲器，被救出回回回1/2的消息就存在于两个输入中，并且丢失了。
  const effectiveHistory = resolveTransientHistoryBridge(
    [],
    summarizationMovedMessages,
  );
  const merged = mergeMessages(effectiveHistory, postSummaryThread, []);

  expect(merged.map((m) => m.id)).toEqual([
    "human-1",
    "ai-1",
    "human-2",
    "summary-1",
    "ai-2",
  ]);
});

test("pruneConfirmedTransientMessages drops canonical identities but keeps the rest", () => {
  // 历史只赶上了前两条被拯救的信息。
  expect(
    pruneConfirmedTransientMessages(summarizationMovedMessages, [
      summarizationHuman1,
      summarizationAi1,
    ]),
  ).toEqual([summarizationHuman2]);
});

test("pruneConfirmedTransientMessages keeps entries while canonical history is stale", () => {
  expect(
    pruneConfirmedTransientMessages(summarizationMovedMessages, []),
  ).toEqual(summarizationMovedMessages);
});

test("resolveTransientHistoryBridge prefers canonical copy over stale transient copy", () => {
  // 相同身份，但缓冲副本是更古老的快照。 活历史副
  // 本 e.g. 已定稿的答案必须取胜——缓冲只能
  // 填补空白，它绝不能覆盖一个已经显示的信息历史。
  const staleBuffered = {
    id: "ai-1",
    type: "ai",
    content: "streaming partial",
  } as Message;
  const liveFinal = {
    id: "ai-1",
    type: "ai",
    content: "finalized answer",
  } as Message;

  expect(resolveTransientHistoryBridge([liveFinal], [staleBuffered])).toEqual([
    liveFinal,
  ]);
});

test("computeSummarizationTransientMessages captures live turns dropped before the retained boundary", () => {
  const removeAll = {
    id: "__remove_all__",
    type: "remove",
    content: "",
  } as Message;
  const hiddenSummary = {
    id: "summary-1",
    type: "human",
    name: "summary",
    content: "conversation summary",
  } as Message;
  const liveThreadBeforeSummary = [
    summarizationHuman1,
    summarizationAi1,
    summarizationHuman2,
    summarizationAi2,
  ];
  // 总结出 RemoveMessage ALL + 隐藏摘要+ 保留答案。
  const summarizationMessages = [removeAll, hiddenSummary, summarizationAi2];

  expect(
    computeSummarizationTransientMessages(
      liveThreadBeforeSummary,
      summarizationMessages,
      new Set([hiddenSummary.id!]),
    ),
  ).toEqual([summarizationHuman1, summarizationAi1, summarizationHuman2]);
});

test("computeSummarizationTransientMessages rescues rendered processing steps missing from a stale live snapshot", () => {
  const processingMessages = Array.from({ length: 10 }, (_, index) => {
    const step = index + 1;
    return {
      id: `processing-${step}`,
      type: step % 2 === 0 ? "tool" : "ai",
      ...(step % 2 === 0 ? { tool_call_id: `call-${step - 1}` } : {}),
      content: `step ${step}`,
    } as Message;
  });
  // SDK 已经推进到10元后相接窗口，而
  // UI 之前承诺的帧仍然包含有步骤1.10.
  const staleLiveSnapshot = processingMessages.slice(4);
  const summarizationMessages = [
    {
      id: "__remove_all__",
      type: "remove",
      content: "",
    } as Message,
    ...staleLiveSnapshot,
  ];

  expect(
    computeSummarizationTransientMessages(
      staleLiveSnapshot,
      summarizationMessages,
      new Set(),
      processingMessages,
    ),
  ).toEqual(processingMessages.slice(0, 4));
});

test("computeSummarizationTransientMessages rescues steps between a protected input and retained tail", () => {
  const protectedInput = {
    id: "protected-input",
    type: "human",
    content: "Run a long sequential research task",
  } as Message;
  const removedSteps = Array.from({ length: 4 }, (_, index) => ({
    id: `protected-window-step-${index + 1}`,
    type: "ai",
    content: `completed ${index + 1}`,
  })) as Message[];
  const retainedTail = {
    id: "retained-tail",
    type: "tool",
    tool_call_id: "retained-call",
    content: "latest search result",
  } as Message;
  const renderedMessages = [protectedInput, ...removedSteps, retainedTail];
  const retainedWindow = [protectedInput, retainedTail];

  expect(
    computeSummarizationTransientMessages(
      retainedWindow,
      [
        {
          id: "__remove_all__",
          type: "remove",
          content: "",
        } as Message,
        ...retainedWindow,
      ],
      new Set(),
      renderedMessages,
    ),
  ).toEqual(removedSteps);
});

test("repeated compaction keeps every previously rendered processing step in order", () => {
  const processingMessages = Array.from({ length: 12 }, (_, index) => {
    const step = index + 1;
    return {
      id: `repeat-processing-${step}`,
      type: step % 2 === 0 ? "tool" : "ai",
      ...(step % 2 === 0 ? { tool_call_id: `repeat-call-${step - 1}` } : {}),
      content: `step ${step}`,
    } as Message;
  });
  const removeAll = {
    id: "__remove_all__",
    type: "remove",
    content: "",
  } as Message;

  const firstTail = processingMessages.slice(4, 10);
  const firstMoved = computeSummarizationTransientMessages(
    firstTail,
    [removeAll, ...firstTail],
    new Set(),
    processingMessages.slice(0, 10),
  );
  const firstBridge = mergeTransientHistoryBridge([], firstMoved);
  const firstMerged = mergeMessages(firstBridge, firstTail, []);

  const secondTail = processingMessages.slice(6);
  const secondMoved = computeSummarizationTransientMessages(
    secondTail,
    [removeAll, ...secondTail],
    new Set(),
    processingMessages,
  );
  const secondBridge = mergeTransientHistoryBridge(firstBridge, secondMoved);
  const secondMerged = mergeMessages(secondBridge, secondTail, []);

  expect(firstMerged.map((message) => message.id)).toEqual(
    processingMessages.slice(0, 10).map((message) => message.id),
  );
  expect(secondMerged.map((message) => message.id)).toEqual(
    processingMessages.map((message) => message.id),
  );
});

test("rendered message ledger survives rolling live windows before repeated compaction", () => {
  const processingMessages = Array.from({ length: 23 }, (_, index) => {
    const step = index + 1;
    return {
      id: `rolling-processing-${step}`,
      type: "ai",
      content: `completed ${step}/26`,
    } as Message;
  });
  const firstVisibleWindow = processingMessages.slice(0, 13);
  const secondVisibleWindow = processingMessages.slice(8, 18);
  const thirdVisibleWindow = processingMessages.slice(13);

  const firstLedger = mergeRenderedMessageLedger([], firstVisibleWindow);
  const secondLedger = mergeRenderedMessageLedger(
    firstLedger,
    secondVisibleWindow,
  );
  const thirdLedger = mergeRenderedMessageLedger(
    secondLedger,
    thirdVisibleWindow,
  );

  expect(thirdLedger.map((message) => message.id)).toEqual(
    processingMessages.map((message) => message.id),
  );

  // 后期的收缩只保留了19.23. 累积的显示分类账
  // 仍须向桥提供14.18(和每个更古老的显示步骤).
  const retainedTail = processingMessages.slice(18);
  const moved = computeSummarizationTransientMessages(
    retainedTail,
    [
      {
        id: "__remove_all__",
        type: "remove",
        content: "",
      } as Message,
      ...retainedTail,
    ],
    new Set(),
    thirdLedger,
  );

  expect(moved.map((message) => message.id)).toEqual(
    processingMessages.slice(0, 18).map((message) => message.id),
  );
});

test("rendered message ledger replaces a submitted user message with its injected server copy", () => {
  const submittedHuman = {
    id: "request-1",
    type: "human",
    content: "Build a presentation",
  } as Message;
  const injectedSystemReminder = {
    id: "request-1",
    type: "system",
    content: "<system-reminder>today</system-reminder>",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const injectedMemory = {
    id: "request-1__memory",
    type: "human",
    content: "<memory>context</memory>",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const injectedHuman = {
    id: "request-1__user",
    type: "human",
    content: "Build a presentation",
    name: "user-input",
  } as Message;
  const assistantStep = {
    id: "assistant-step-1",
    type: "ai",
    content: "Reading the presentation skill",
  } as Message;

  const firstLedger = mergeRenderedMessageLedger([], [submittedHuman]);
  const nextFrame = mergeMessages(
    [submittedHuman],
    [injectedSystemReminder, injectedMemory, injectedHuman, assistantStep],
    [],
  ).filter((message) => message.additional_kwargs?.hide_from_ui !== true);
  const nextLedger = mergeRenderedMessageLedger(firstLedger, nextFrame);

  expect(nextLedger).toEqual([injectedHuman, assistantStep]);
  expect(nextLedger.filter((message) => message.type === "human")).toHaveLength(
    1,
  );
});

test("local turn order keeps early streamed steps behind the user message", () => {
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Previous request",
  } as Message;
  const previousAssistant = {
    id: "previous-assistant",
    type: "ai",
    content: "Previous answer",
  } as Message;
  const earlyAssistantStep = {
    id: "early-assistant-step",
    type: "ai",
    content: "Reading the presentation skill",
  } as Message;
  const optimisticHuman = {
    id: "opt-human-current",
    type: "human",
    content: "Build a presentation",
  } as Message;
  const injectedHuman = {
    id: "current-request__user",
    type: "human",
    content: "Build a presentation",
  } as Message;
  const injectedMemory = {
    id: "current-request__memory",
    type: "human",
    content: "<memory>context</memory>",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const laterAssistantStep = {
    id: "later-assistant-step",
    type: "ai",
    content: "Writing the presentation plan",
  } as Message;
  const baselineIdentities = new Set([
    "message:previous-human",
    "message:previous-assistant",
  ]);

  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, previousAssistant, earlyAssistantStep, optimisticHuman],
      baselineIdentities,
    ),
  ).toEqual([
    previousHuman,
    previousAssistant,
    optimisticHuman,
    earlyAssistantStep,
  ]);

  expect(
    restoreLocalTurnMessageOrder(
      [
        previousHuman,
        previousAssistant,
        earlyAssistantStep,
        injectedMemory,
        injectedHuman,
        laterAssistantStep,
      ],
      baselineIdentities,
    ),
  ).toEqual([
    previousHuman,
    previousAssistant,
    injectedMemory,
    injectedHuman,
    earlyAssistantStep,
    laterAssistantStep,
  ]);
});

test("local turn order keeps an existing clarification card with its original turn", () => {
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research today's market",
  } as Message;
  const previousAnswer = {
    id: "previous-answer",
    type: "ai",
    content: "Here is the completed report",
  } as Message;
  const clarificationCard = {
    id: "clarification-card",
    type: "tool",
    name: "ask_clarification",
    tool_call_id: "clarification-call",
    content: "Which market should I research?",
  } as Message;
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Summarize the report",
  } as Message;
  const currentStep = {
    id: "current-step",
    type: "ai",
    content: "Reading the report",
  } as Message;
  const baselineIdentities = new Set([
    "message:previous-human",
    "message:previous-answer",
    "tool:clarification-call",
  ]);

  // 活检查点尾可被编织出新坚持的人类
  // 信息，尽管卡片在提交前已经可见。
  expect(
    restoreLocalTurnMessageOrder(
      [
        previousHuman,
        previousAnswer,
        currentHuman,
        clarificationCard,
        currentStep,
      ],
      baselineIdentities,
    ),
  ).toEqual([
    previousHuman,
    previousAnswer,
    clarificationCard,
    currentHuman,
    currentStep,
  ]);
});

test("local turn order preserves relative order across displaced message sources", () => {
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research today's market",
  } as Message;
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Summarize the report",
  } as Message;
  const historyOnlyCard = {
    id: "history-only-card",
    type: "tool",
    name: "ask_clarification",
    tool_call_id: "history-only-call",
    content: "Which market should I research?",
  } as Message;
  const baselineAnswer = {
    id: "baseline-answer",
    type: "ai",
    content: "Here is the completed report",
  } as Message;
  const currentStep = {
    id: "current-step",
    type: "ai",
    content: "Reading the report",
  } as Message;

  expect(
    restoreLocalTurnMessageOrder(
      [
        previousHuman,
        currentHuman,
        historyOnlyCard,
        baselineAnswer,
        currentStep,
      ],
      new Set(["message:previous-human", "message:baseline-answer"]),
      new Set(["tool:history-only-call"]),
    ),
  ).toEqual([
    previousHuman,
    historyOnlyCard,
    baselineAnswer,
    currentHuman,
    currentStep,
  ]);
});

test("current turn run id derivation selects only visible unconfirmed steps", () => {
  const baselineStep = {
    id: "baseline-step",
    type: "ai",
    content: "Previous answer",
    run_id: "run-previous",
  } as Message;
  const currentStep = {
    id: "current-step",
    type: "ai",
    content: "Current progress",
    run_id: "run-current",
  } as Message;
  const runlessStep = {
    id: "runless-step",
    type: "tool",
    content: "Pending metadata",
    tool_call_id: "runless-call",
  } as Message;
  const hiddenStep = {
    id: "hidden-step",
    type: "ai",
    content: "Internal control",
    run_id: "run-hidden",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const confirmedHistoryStep = {
    id: "confirmed-history-step",
    type: "tool",
    content: "Previously persisted result",
    tool_call_id: "confirmed-history-call",
    run_id: "run-history",
  } as Message;

  expect(
    getCurrentTurnRunIds(
      [
        baselineStep,
        currentStep,
        runlessStep,
        hiddenStep,
        confirmedHistoryStep,
      ],
      new Set(["message:baseline-step"]),
      new Set(["tool:confirmed-history-call"]),
    ),
  ).toEqual(new Set(["run-current"]));
  expect(
    getCurrentTurnRunIds([runlessStep], new Set(["message:baseline-step"])),
  ).toEqual(new Set());
  expect(getCurrentTurnRunIds([currentStep], null)).toEqual(new Set());
});

test("history-confirmed live cards are not derived as current-run steps", () => {
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research today's market",
  } as Message;
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Summarize the report",
    run_id: "run-current",
  } as Message;
  const oldHistoryCard = {
    id: "old-history-card",
    type: "tool",
    name: "ask_clarification",
    tool_call_id: "old-history-call",
    content: "Which market should I research?",
    run_id: "run-previous",
  } as Message;
  const baselineIdentities = new Set(["message:previous-human"]);
  const historyIdentities = new Set(["tool:old-history-call"]);
  const currentTurnRunIds = getCurrentTurnRunIds(
    [oldHistoryCard],
    baselineIdentities,
    historyIdentities,
  );

  expect(currentTurnRunIds).toEqual(new Set());
  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, currentHuman, oldHistoryCard],
      baselineIdentities,
      historyIdentities,
      currentTurnRunIds,
    ),
  ).toEqual([previousHuman, oldHistoryCard, currentHuman]);
});

test("local turn order repairs a displaced suffix when the human is first", () => {
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Summarize the report",
    run_id: "run-current",
  } as Message;
  const oldHistoryCard = {
    id: "old-history-card",
    type: "tool",
    name: "ask_clarification",
    tool_call_id: "old-history-call",
    content: "Which market should I research?",
    run_id: "run-previous",
  } as Message;

  expect(
    restoreLocalTurnMessageOrder(
      [currentHuman, oldHistoryCard],
      new Set(),
      new Set(["tool:old-history-call"]),
    ),
  ).toEqual([oldHistoryCard, currentHuman]);
});

test("local turn order anchors on the latest non-baseline human after compaction", () => {
  // 简略检查点可能会忽略一个在犬科史上还留
  // 下的老人类。 最新的非基线人类是在服务
  // 器指定身份之前提交的转弯。选择第一个可
  // 以识别的人将固定的干预转弯绕出老人类。
  const oldHistoryHuman = {
    id: "old-history-human",
    type: "human",
    content: "An earlier request omitted by the checkpoint",
  } as Message;
  const oldHistoryAnswer = {
    id: "old-history-answer",
    type: "ai",
    content: "An earlier answer",
  } as Message;
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "The immediately previous request",
  } as Message;
  const previousAnswer = {
    id: "previous-answer",
    type: "ai",
    content: "The immediately previous answer",
  } as Message;
  const currentHuman = {
    type: "human",
    content: "The newly submitted request",
  } as Message;
  const currentStep = {
    id: "current-step",
    type: "ai",
    content: "Current streamed progress",
  } as Message;

  expect(
    restoreLocalTurnMessageOrder(
      [
        oldHistoryHuman,
        oldHistoryAnswer,
        previousHuman,
        previousAnswer,
        currentHuman,
        currentStep,
      ],
      new Set(["message:previous-human", "message:previous-answer"]),
      new Set(["message:old-history-answer"]),
    ),
  ).toEqual([
    oldHistoryHuman,
    oldHistoryAnswer,
    previousHuman,
    previousAnswer,
    currentHuman,
    currentStep,
  ]);
});

test("history-confirmed current steps still move behind their human", () => {
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research the robot sector",
  } as Message;
  const currentStep = {
    id: "current-step",
    type: "ai",
    content: "Searching for catalysts",
    run_id: "run-current",
  } as Message;
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Continue tracking the robot sector",
    run_id: "run-current",
  } as Message;

  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, currentStep, currentHuman],
      new Set(["message:previous-human"]),
      new Set(["message:current-step"]),
    ),
  ).toEqual([previousHuman, currentHuman, currentStep]);
});

test("local turn order keeps the current run's persisted steps after the new human", () => {
  // 中断/停止后，当前已经执行的步子被冲入了犬科
  // 历史。它们属于新的人类投入 AFTER,尽管
  // 历史现在证实了它们——把它们当作被转移的旧信息，
  // 将推动当前跑步本身的进步超越拥有它的信息。
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research the robot sector",
  } as Message;
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Continue tracking the robot sector",
    run_id: "run-current",
  } as Message;
  const currentAnsweredStep = {
    id: "current-step",
    type: "ai",
    content: "Searching for catalysts",
    run_id: "run-current",
  } as Message;
  const currentToolStep = {
    id: "current-tool",
    type: "tool",
    content: "results",
    tool_call_id: "call-current",
    run_id: "run-current",
  } as Message;
  const baselineIdentities = new Set(["message:previous-human"]);
  const historyIdentities = new Set([
    "message:previous-human",
    "message:current-human",
    "message:current-step",
    "tool:call-current",
  ]);

  // 人类已经处于正确位置，然后是自己的步骤。
  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, currentHuman, currentAnsweredStep, currentToolStep],
      baselineIdentities,
      historyIdentities,
      new Set(["run-current"]),
    ),
  ).toEqual([
    previousHuman,
    currentHuman,
    currentAnsweredStep,
    currentToolStep,
  ]);

  // 空的显式套装会锻炼待发人 run_id
  // 锚地，仍能保护被持续执行的当前步骤。
  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, currentHuman, currentAnsweredStep, currentToolStep],
      baselineIdentities,
      historyIdentities,
      new Set(),
    ),
  ).toEqual([
    previousHuman,
    currentHuman,
    currentAnsweredStep,
    currentToolStep,
  ]);

  // 即使现在的转弯人缺失了 run_id,明确
  // 的倒转跑道代号仍然将它的步子保持在人下方。
  const humanWithoutRun = {
    id: "current-human",
    type: "human",
    content: "Continue tracking the robot sector",
  } as Message;
  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, humanWithoutRun, currentAnsweredStep, currentToolStep],
      baselineIdentities,
      historyIdentities,
      new Set(["run-current"]),
    ),
  ).toEqual([
    previousHuman,
    humanWithoutRun,
    currentAnsweredStep,
    currentToolStep,
  ]);
});

test("local turn order restores a clarification card that only canonical history confirmed", () => {
  // 该卡可以通过 REST 历史页到达合并名单，而从
  // 未进入活检查点 `messages` 值，因此
  // 它不在提交前的基准中，仍然必须作为既定的后转回信
  // 息(不是飞行中等待步骤)对待，并停留在新人上方。
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research today's market",
  } as Message;
  const previousAnswer = {
    id: "previous-answer",
    type: "ai",
    content: "Here is the completed report",
  } as Message;
  const clarificationCard = {
    id: "clarification-card",
    type: "tool",
    name: "ask_clarification",
    tool_call_id: "clarification-call",
    content: "Which market should I research?",
  } as Message;
  const currentHuman = {
    id: "current-human",
    type: "human",
    content: "Summarize the report",
  } as Message;
  const currentStep = {
    id: "current-step",
    type: "ai",
    content: "Reading the report",
  } as Message;
  // 提交时捕获的基线:上个转弯就在那里，
  // 但卡片尚未到达活检查点，所以没有。
  const baselineIdentities = new Set([
    "message:previous-human",
    "message:previous-answer",
  ]);
  // 警棍队已经把身份证身份交出来
  const historyIdentities = new Set([
    "message:previous-human",
    "message:previous-answer",
    "tool:clarification-call",
  ]);

  // 合并名单有新人后所编出(从历史)的卡。
  expect(
    restoreLocalTurnMessageOrder(
      [
        previousHuman,
        previousAnswer,
        currentHuman,
        clarificationCard,
        currentStep,
      ],
      baselineIdentities,
      historyIdentities,
    ),
  ).toEqual([
    previousHuman,
    previousAnswer,
    clarificationCard,
    currentHuman,
    currentStep,
  ]);
});

test("reconnected turn order moves same-run steps back behind the user message", () => {
  // 重装中跑:重放 `messages-tuple` 步
  // 骤在转弯的人类消息(被保留的再播放缓冲器可能已经丢
  // 弃)之前到达合并列表。 仅活的人类被编织到下一个共享
  // 主播之前，让相同的运行步骤在他们所属的用户消息上方。
  const stepA1 = {
    id: "step-a1",
    type: "ai",
    content: "Searching the web",
    tool_calls: [{ id: "tc-a1", name: "web_search", args: {} }],
    run_id: "run-r",
  } as unknown as Message;
  const stepA2 = {
    id: "step-a2",
    type: "tool",
    content: "search results",
    tool_call_id: "tc-a2",
    run_id: "run-r",
  } as Message;
  const human = {
    id: "human-r",
    type: "human",
    content: "Analyze deerflow",
  } as Message;
  const stepB1 = {
    id: "step-b1",
    type: "ai",
    content: "Reading the source",
    run_id: "run-r",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([stepA1, stepA2, human, stepB1]),
  ).toEqual([human, stepA1, stepA2, stepB1]);
});

test("reconnected turn order leaves a resent turn after an interrupted run untouched", () => {
  // 合法布局:一个中断的左行步骤，没有最后的
  // 答案，然后用户发送了新的消息。 先前的跑
  // 步 NOT 必须被拉到新的人类消息下面。
  const interruptedStep = {
    id: "step-old",
    type: "ai",
    content: "Interrupted run step",
    run_id: "run-1",
  } as Message;
  const human = {
    id: "human-2",
    type: "human",
    content: "Same question again",
    run_id: "run-2",
  } as Message;
  const newStep = {
    id: "step-new",
    type: "ai",
    content: "New run step",
    run_id: "run-2",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([interruptedStep, human, newStep]),
  ).toEqual([interruptedStep, human, newStep]);
});

test("reconnected turn order keeps interrupted uniform-run history in its original turn", () => {
  // 分会种子和模拟的种子可以用一 run_id 来给每条消息盖上印章。
  // 没有终端答案，这个合成的id无法证
  // 明更古老的工具步骤属于更新的人转弯。
  const human1 = {
    id: "human-1",
    type: "human",
    content: "First question",
    run_id: "run-x",
  } as Message;
  const interruptedStep = {
    id: "step-1",
    type: "ai",
    content: "Working on the first question",
    tool_calls: [{ id: "tc-1", name: "web_search", args: {} }],
    run_id: "run-x",
  } as unknown as Message;
  const human2 = {
    id: "human-2",
    type: "human",
    content: "Second question",
    run_id: "run-x",
  } as Message;
  const step2 = {
    id: "step-2",
    type: "ai",
    content: "Working on the second question",
    run_id: "run-x",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      human1,
      interruptedStep,
      human2,
      step2,
    ]),
  ).toEqual([human1, interruptedStep, human2, step2]);
});

test("reconnected turn order only moves steps of the sandwiched run in multi-turn history", () => {
  const human1 = { id: "human-1", type: "human", content: "First" } as Message;
  const step1 = {
    id: "step-1",
    type: "ai",
    content: "First run step",
    run_id: "run-1",
  } as Message;
  const answer1 = {
    id: "answer-1",
    type: "ai",
    content: "First answer",
    run_id: "run-1",
  } as Message;
  const misplacedStep = {
    id: "step-misplaced",
    type: "ai",
    content: "Second run step above the human",
    tool_calls: [{ id: "tc-misplaced", name: "read_file", args: {} }],
    run_id: "run-2",
  } as unknown as Message;
  const human2 = {
    id: "human-2",
    type: "human",
    content: "Second",
  } as Message;
  const step2 = {
    id: "step-2",
    type: "ai",
    content: "Second run step below the human",
    run_id: "run-2",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      human1,
      step1,
      answer1,
      misplacedStep,
      human2,
      step2,
    ]),
  ).toEqual([human1, step1, answer1, human2, misplacedStep, step2]);
});

test("reconnected turn order moves live-only steps before any history loads", () => {
  // 重新连接之后， 历史页面还没有登陆: 每条直播信息
  // 都缺少 run_id. A run_id - 人类
  // 以下的低阶证明直播溪流已经过了转弯起跑期， 因此
  // run_id - 人类之上的低阶属于同一重接跑道。
  const earlyStep = {
    id: "live-early",
    type: "ai",
    content: "Replayed step",
    tool_calls: [{ id: "tc-early", name: "web_search", args: {} }],
  } as unknown as Message;
  const human = {
    id: "live-human",
    type: "human",
    content: "Question",
  } as Message;
  const laterStep = {
    id: "live-later",
    type: "ai",
    content: "Fresh step",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([earlyStep, human, laterStep]),
  ).toEqual([human, earlyStep, laterStep]);
});

test("reconnected turn order keeps run_id-less steps when no run_id-less step follows the human", () => {
  // A run_id —人类上下行走的一步只能归因于
  // 当前运行 run_id —人类下行走的一行无活溪。
  // 人类下行的每条信息(不同)都带有 run_id,
  // 而走的一行可能属于更老的一行，必须停留在原地。
  const human1 = { id: "human-1", type: "human", content: "First" } as Message;
  const step1 = {
    id: "step-1",
    type: "ai",
    content: "First run step",
    run_id: "run-1",
  } as Message;
  const strayStep = {
    id: "stray",
    type: "ai",
    content: "Ambiguous step",
  } as Message;
  const human2 = {
    id: "human-2",
    type: "human",
    content: "Second",
    run_id: "run-2",
  } as Message;
  const step2 = {
    id: "step-2",
    type: "ai",
    content: "Second run step",
    run_id: "run-2",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      human1,
      step1,
      strayStep,
      human2,
      step2,
    ]),
  ).toEqual([human1, step1, strayStep, human2, step2]);
});

test("reconnected turn order keeps hidden control messages and older-run orphans in place", () => {
  const orphanStep = {
    id: "orphan",
    type: "ai",
    content: "Pagination orphan from an older run",
    tool_calls: [{ id: "tc-orphan", name: "web_search", args: {} }],
    run_id: "run-0",
  } as unknown as Message;
  const hiddenControl = {
    id: "control",
    type: "human",
    content: "<memory>context</memory>",
    additional_kwargs: { hide_from_ui: true },
  } as Message;
  const misplacedStep = {
    id: "misplaced",
    type: "ai",
    content: "Same-run step",
    tool_calls: [{ id: "tc-misplaced", name: "read_file", args: {} }],
    run_id: "run-r",
  } as unknown as Message;
  const human = {
    id: "human-r",
    type: "human",
    content: "Question",
  } as Message;
  const laterStep = {
    id: "later",
    type: "ai",
    content: "Later same-run step",
    run_id: "run-r",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      orphanStep,
      hiddenControl,
      misplacedStep,
      human,
      laterStep,
    ]),
  ).toEqual([orphanStep, hiddenControl, human, misplacedStep, laterStep]);
});

test("reconnected turn order is a no-op when the human message already leads its turn", () => {
  const human = {
    id: "human-r",
    type: "human",
    content: "Question",
  } as Message;
  const step = {
    id: "step",
    type: "ai",
    content: "Step",
    run_id: "run-r",
  } as Message;

  expect(restoreReconnectedTurnMessageOrder([human, step])).toEqual([
    human,
    step,
  ]);
  expect(restoreReconnectedTurnMessageOrder([step])).toEqual([step]);
  expect(restoreReconnectedTurnMessageOrder([])).toEqual([]);
});

test("reconnected turn order keeps a completed turn's answer above the next human message", () => {
  // 分行行走e2e形状的回转:历史反馈，每条消息共
  // 享一个 run_id (分支种子会话， 模拟的)
  // . 终端解答完成后会完成回转，即使天真同运行
  // 的检查会匹配，也绝不能被拉到下一条人类信息下。
  const human1 = {
    id: "human-1",
    type: "human",
    content: "First question",
    run_id: "run-x",
  } as Message;
  const answer1 = {
    id: "ai-1",
    type: "ai",
    content: "First answer",
    run_id: "run-x",
  } as Message;
  const human2 = {
    id: "human-2",
    type: "human",
    content: "Second question",
    run_id: "run-x",
  } as Message;
  const intermediate = {
    id: "ai-2",
    type: "ai",
    content: "Intermediate answer",
    run_id: "run-x",
  } as Message;
  const toolCalling = {
    id: "ai-3",
    type: "ai",
    content: "",
    tool_calls: [{ id: "tc-1", name: "write_todos", args: {} }],
    run_id: "run-x",
  } as unknown as Message;
  const toolResult = {
    id: "tool-1",
    type: "tool",
    tool_call_id: "tc-1",
    content: "Todos updated",
    run_id: "run-x",
  } as Message;
  const final = {
    id: "ai-4",
    type: "ai",
    content: "Final answer",
    run_id: "run-x",
  } as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      human1,
      answer1,
      human2,
      intermediate,
      toolCalling,
      toolResult,
      final,
    ]),
  ).toEqual([
    human1,
    answer1,
    human2,
    intermediate,
    toolCalling,
    toolResult,
    final,
  ]);
});

test("reconnected turn order treats a content-only streaming text as a boundary", () => {
  // 接受瞬间#4304:一个静流的文本步骤看起来
  // 就像一个终端答案，直到它工具调用到达，所以
  // 它停留在人类之上，直到犬科历史愈合了命令。
  // 上次这样的边界之后的工具调用步骤仍然被恢复。
  const streamingText = {
    id: "streaming-text",
    type: "ai",
    content: "Let me analyze this",
    run_id: "run-r",
  } as Message;
  const toolStep = {
    id: "tool-step",
    type: "ai",
    content: "",
    tool_calls: [{ id: "tc-1", name: "read_file", args: {} }],
    run_id: "run-r",
  } as unknown as Message;
  const human = {
    id: "human-r",
    type: "human",
    content: "Question",
  } as Message;
  const laterStep = {
    id: "later",
    type: "ai",
    content: "",
    tool_calls: [{ id: "tc-2", name: "write_file", args: {} }],
    run_id: "run-r",
  } as unknown as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      streamingText,
      toolStep,
      human,
      laterStep,
    ]),
  ).toEqual([streamingText, human, toolStep, laterStep]);
});

test("reconnected turn order does not treat Anthropic thinking blocks as a completed answer", () => {
  const thinkingStep = {
    id: "thinking-step",
    type: "ai",
    content: [{ type: "thinking", thinking: "Still analyzing" }],
    run_id: "run-r",
  } as unknown as Message;
  const toolStep = {
    id: "tool-step",
    type: "ai",
    content: "",
    tool_calls: [{ id: "tc-1", name: "read_file", args: {} }],
    run_id: "run-r",
  } as unknown as Message;
  const human = {
    id: "human-r",
    type: "human",
    content: "Question",
  } as Message;
  const laterStep = {
    id: "later",
    type: "ai",
    content: "",
    tool_calls: [{ id: "tc-2", name: "write_file", args: {} }],
    run_id: "run-r",
  } as unknown as Message;

  expect(
    restoreReconnectedTurnMessageOrder([
      thinkingStep,
      toolStep,
      human,
      laterStep,
    ]),
  ).toEqual([human, thinkingStep, toolStep, laterStep]);
});

test("rendered message ledger does not retain explicitly superseded messages", () => {
  const retained = {
    id: "retained-answer",
    type: "ai",
    content: "keep me",
  } as Message;
  const superseded = {
    id: "superseded-answer",
    type: "ai",
    content: "replace me",
  } as Message;

  expect(
    mergeRenderedMessageLedger(
      [retained, superseded],
      [retained],
      new Set([superseded.id!]),
    ),
  ).toEqual([retained]);
});

test("computeSummarizationTransientMessages excludes already-summarized control messages", () => {
  const priorSummary = {
    id: "summary-0",
    type: "human",
    name: "summary",
    content: "earlier summary",
  } as Message;
  const liveThreadBeforeSummary = [
    priorSummary,
    summarizationHuman1,
    summarizationAi1,
    summarizationAi2,
  ];
  const summarizationMessages = [
    { id: "__remove_all__", type: "remove", content: "" } as Message,
    {
      id: "summary-1",
      type: "human",
      name: "summary",
      content: "new summary",
    } as Message,
    summarizationAi2,
  ];

  // priorSummary 为集后集，故不得入通通通通通。
  expect(
    computeSummarizationTransientMessages(
      liveThreadBeforeSummary,
      summarizationMessages,
      new Set([priorSummary.id!, "summary-1"]),
    ),
  ).toEqual([summarizationHuman1, summarizationAi1]);
});

test("full summarization rescue pipeline keeps the conversation when history state lags (regression for #3825)", () => {
  // 练习钩子所运行的整个救援算法: 获取被移
  // 动的消息，缓冲它们，然后与后摘要会话相并并
  // 用，而犬科运行事件页仍然被僵化(空出).
  const removeAll = {
    id: "__remove_all__",
    type: "remove",
    content: "",
  } as Message;
  const hiddenSummary = {
    id: "summary-1",
    type: "human",
    name: "summary",
    content: "conversation summary",
  } as Message;
  const liveThreadBeforeSummary = [
    summarizationHuman1,
    summarizationAi1,
    summarizationHuman2,
    summarizationAi2,
  ];
  const summarizationMessages = [removeAll, hiddenSummary, summarizationAi2];

  const moved = computeSummarizationTransientMessages(
    liveThreadBeforeSummary,
    summarizationMessages,
    new Set([hiddenSummary.id!]),
  );
  const staleHistory: Message[] = [];
  const postSummaryThread = [hiddenSummary, summarizationAi2];

  const merged = mergeMessages(
    resolveTransientHistoryBridge(staleHistory, moved),
    postSummaryThread,
    [],
  );

  expect(merged.map((m) => m.id)).toEqual([
    "human-1",
    "ai-1",
    "human-2",
    "summary-1",
    "ai-2",
  ]);
});

test("refresh reconstructs the same 1-to-6 order from run events without a bridge", () => {
  const canonical = Array.from({ length: 6 }, (_, index) => ({
    id: `message-${index + 1}`,
    type: index % 2 === 0 ? "human" : "ai",
    content: String(index + 1),
  })) as Message[];
  const checkpointTail = canonical.slice(4);

  expect(
    mergeMessages(canonical, checkpointTail, []).map(
      (message) => message.content,
    ),
  ).toEqual(["1", "2", "3", "4", "5", "6"]);
});

test("a compacted checkpoint's protected user message survives a history page window that misses it (#4666)", () => {
  // 从真正的两轮长跑中被抓住:一经会话通过50-行
  // `/messages/page` 窗口 AND
  // 上下文收紧起火，两个来源就停止了头部重叠。 历史
  // 第一页从中跑起，而收紧的检查点仍然背负着转弯的第
  // 一个用户信息(摘要拯救了动态-收紧的三重通訊).
  //
  // 信息是用户自己提出的问题。 压制它是因为其虚构的姿势
  // 坐落在被卸下一页， 使它从记录中完全消失—— “ ”
  // 报告在 #4666/ #4508/ #4363 中。
  const reminder = {
    id: "u1",
    type: "system",
    content: "<system-reminder><current_date>…</current_date>",
    additional_kwargs: { hide_from_ui: true, dynamic_context_reminder: true },
  } as unknown as Message;
  const firstUserMessage = {
    id: "u1__user",
    type: "human",
    content: "MARK-FIRST-QUESTION",
  } as Message;
  const recentStep = {
    id: "step-40",
    type: "ai",
    content: "step 40",
  } as Message;
  const laterUserMessage = {
    id: "u2",
    type: "human",
    content: "SECOND-QUESTION",
  } as Message;

  // 第一历史页:起中跑， has_more = true ——无第一位用户信息。
  const canonicalWindow = [recentStep, laterUserMessage];
  // 收缩检查点:提醒+已救出首个用户消息+最近尾。
  const compactedCheckpoint = [reminder, firstUserMessage, recentStep];

  const merged = mergeMessages(canonicalWindow, compactedCheckpoint, []);

  expect(merged.map((message) => message.content)).toContain(
    "MARK-FIRST-QUESTION",
  );
});

test("a checkpoint message earlier than the loaded window is placed by its seq (#4666)", () => {
  // 由两侧的 `deerflow_seq` 设置停止为
  // 猜想。 被捕获的形状:收缩后检查点仍然持有转弯的第
  // 一个用户信息(seq=2),而第一个历史页则起于下
  // 行=29,所以旧规则唯一可用的锚坐入了窗口25行。
  const withSeq = (message: Message, seq: number) =>
    ({
      ...message,
      additional_kwargs: { ...message.additional_kwargs, deerflow_seq: seq },
    }) as Message;

  const firstUserMessage = withSeq(
    {
      id: "u1__user",
      type: "human",
      content: "MARK-FIRST-QUESTION",
    } as Message,
    2,
  );
  const windowStep = withSeq(
    { id: "step-29", type: "ai", content: "…step 29" } as Message,
    29,
  );
  const laterUserMessage = withSeq(
    { id: "u2", type: "human", content: "SECOND-QUESTION" } as Message,
    41,
  );

  const anchorStep = withSeq(
    { id: "step-58", type: "ai", content: "…step 58" } as Message,
    58,
  );

  // 锚必须坐到窗口上 INSIDE,就像被捕获跑道
  // (被俘50跑道#25道))一样:在锚上前编织
  // 是将信息放入中间的，只有后方才能说它属于头部。
  const canonicalWindow = [windowStep, laterUserMessage, anchorStep];
  const compactedCheckpoint = [firstUserMessage, anchorStep];

  expect(
    mergeMessages(canonicalWindow, compactedCheckpoint, []).map(
      (m) => m.content,
    ),
  ).toEqual(["MARK-FIRST-QUESTION", "…step 29", "SECOND-QUESTION", "…step 58"]);
});

test("buildVisibleHistoryMessages carries each row's seq onto the message", () => {
  const rows = [
    {
      run_id: "run-1",
      seq: 7,
      content: { id: "m1", type: "human", content: "hi" } as Message,
      metadata: { caller: "" },
      created_at: "2026-08-04T00:00:00Z",
    },
  ] as RunMessage[];

  expect(
    buildVisibleHistoryMessages(rows, new Set())[0]!.additional_kwargs
      ?.deerflow_seq,
  ).toBe(7);
});

test("a checkpoint message earlier than the loaded window is placed by its seq even when the two sides share no anchor (#4666)", () => {
  // 用户打开一个已经概括的旧对话并发送了新消息，这段内
  // 容是怎样的点击。 已装入的页面是 BEFORE 中
  // 最新的一行， 转接。 压缩的检查点仅保存了已救的第
  // 一个用户信息加上新运行的步骤， 但这些步骤尚未在种
  // 子中。 因此， 双方完全没有身份， 锚行从不运行。
  // 整个窗口(在复制跑道上50行中衡量)之后，又被
  // 附加了被拯救的转弯，尽管其后继部分是一直已知的。
  const withSeq = (message: Message, seq: number) =>
    ({
      ...message,
      additional_kwargs: { ...message.additional_kwargs, deerflow_seq: seq },
    }) as Message;

  const rescuedFirstTurn = withSeq(
    {
      id: "u1__user",
      type: "human",
      content: "MARK-FIRST-QUESTION",
    } as Message,
    2,
  );
  const loadedWindow = [
    withSeq(
      { id: "step-172", type: "ai", content: "…step 172" } as Message,
      172,
    ),
    withSeq(
      { id: "step-174", type: "ai", content: "…step 174" } as Message,
      174,
    ),
  ];
  // 运行步骤用户刚刚开始: 仍然流出， 所以
  // 还没有， 和屏幕上的页面没有共同的特性。
  const newRunSteps = [
    { id: "step-new-1", type: "ai", content: "…new step 1" } as Message,
    { id: "step-new-2", type: "ai", content: "…new step 2" } as Message,
  ];

  expect(
    mergeMessages(loadedWindow, [rescuedFirstTurn, ...newRunSteps], []).map(
      (m) => m.content,
    ),
  ).toEqual([
    "MARK-FIRST-QUESTION",
    "…step 172",
    "…step 174",
    "…new step 1",
    "…new step 2",
  ]);
});

test("local turn order anchors on the exact submitted human identity (X__user normalized)", () => {
  // 提交时记录的锚点名称为一身份。服务器的可见副本以
  // `<id>__user` 形式到达，并正常登入。
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research the robot sector",
  } as Message;
  const previousAnswer = {
    id: "previous-answer",
    type: "ai",
    content: "Done",
  } as Message;
  const earlyStep = {
    id: "early-step",
    type: "ai",
    content: "Searching for catalysts",
    run_id: "run-new",
  } as Message;
  const serverHumanCopy = {
    id: "new-human__user",
    type: "human",
    content: "Continue tracking",
    run_id: "run-new",
  } as Message;

  expect(
    restoreLocalTurnMessageOrder(
      [previousHuman, previousAnswer, earlyStep, serverHumanCopy],
      new Set(["message:previous-human", "message:previous-answer"]),
      new Set(["message:previous-human", "message:previous-answer"]),
      new Set(["run-new"]),
      "message:new-human",
    ),
  ).toEqual([previousHuman, previousAnswer, serverHumanCopy, earlyStep]);
});

test("local turn order keeps established history while the anchored human is absent", () => {
  // R2:检查点基线只涵盖最近的转弯，而犬科历史
  // 则保留了更古老的转弯。 在被提交人类到达剖
  // 面快照之前，不可能出现再排序的情况——一个仅
  // 位于基线之外的历史人类并不能证明目前的转弯。
  const earlierAnswer = {
    id: "earlier-answer",
    type: "ai",
    content: "Earlier answer",
  } as Message;
  const oldHuman = {
    id: "old-human",
    type: "human",
    content: "An older request",
  } as Message;
  const recentHuman = {
    id: "recent-human",
    type: "human",
    content: "The recent request",
  } as Message;
  const recentAnswer = {
    id: "recent-answer",
    type: "ai",
    content: "The recent answer",
  } as Message;
  const newStep = {
    id: "new-step",
    type: "ai",
    content: "Working on the follow-up",
    run_id: "run-new",
  } as Message;
  const display = [earlierAnswer, oldHuman, recentHuman, recentAnswer, newStep];
  const baseline = new Set(["message:recent-human", "message:recent-answer"]);
  const confirmed = new Set([
    "message:earlier-answer",
    "message:old-human",
    "message:recent-human",
    "message:recent-answer",
  ]);

  expect(
    restoreLocalTurnMessageOrder(
      display,
      baseline,
      confirmed,
      new Set(["run-new"]),
      "message:new-human",
    ),
  ).toEqual(display);
});

test("local turn order with a null anchor never borrows a history-only human", () => {
  // 隐藏的人类输入回放和再生再出游戏不会提交任何可
  // 见的人类，因此任何人类身份都不可能将修复锚地。
  const earlierAnswer = {
    id: "earlier-answer",
    type: "ai",
    content: "Earlier answer",
  } as Message;
  const oldHuman = {
    id: "old-human",
    type: "human",
    content: "An older request",
  } as Message;
  const recentHuman = {
    id: "recent-human",
    type: "human",
    content: "The recent request",
  } as Message;
  const replyStep = {
    id: "reply-step",
    type: "ai",
    content: "Applying the answer",
    run_id: "run-reply",
  } as Message;
  const display = [earlierAnswer, oldHuman, recentHuman, replyStep];

  expect(
    restoreLocalTurnMessageOrder(
      display,
      new Set(["message:recent-human"]),
      new Set(["message:earlier-answer", "message:old-human"]),
      new Set(["run-reply"]),
      null,
    ),
  ).toEqual(display);
});

test("local turn order repair is idempotent across repeated deliveries", () => {
  const previousHuman = {
    id: "previous-human",
    type: "human",
    content: "Research the robot sector",
  } as Message;
  const earlyStep = {
    id: "early-step",
    type: "ai",
    content: "Searching for catalysts",
    run_id: "run-new",
  } as Message;
  const submittedHuman = {
    id: "local-human-1",
    type: "human",
    content: "Continue tracking",
  } as Message;
  const displaced = [previousHuman, earlyStep, submittedHuman];
  const baseline = new Set(["message:previous-human"]);
  const args = [
    baseline,
    new Set(["message:previous-human"]),
    new Set(["run-new"]),
    "message:local-human-1",
  ] as const;

  const once = restoreLocalTurnMessageOrder(displaced, ...args);
  expect(once).toEqual([previousHuman, submittedHuman, earlyStep]);
  // 重现相同的被修复的快照与相同的顺序一致
  expect(restoreLocalTurnMessageOrder(once, ...args)).toEqual(once);
  expect(restoreLocalTurnMessageOrder(displaced, ...args)).toEqual(once);
});

test("mergeMessages preserves canonical seq when a live copy without seq replaces the content (R3)", () => {
  // 内容替换不能丢弃信任的订单元数据:活
  // 字检查点复制件刷新了文本，但线程-全
  // 局位置已建立的信息保留在合并消息上。
  const history = buildVisibleHistoryMessages(
    [
      {
        run_id: "run-1",
        seq: 1,
        content: { id: "h1", type: "human", content: "question" } as Message,
        metadata: { caller: "lead_agent" },
        created_at: "2026-09-08T00:00:00Z",
      },
      {
        run_id: "run-1",
        seq: 2,
        content: { id: "a1", type: "ai", content: "draft" } as Message,
        metadata: { caller: "lead_agent" },
        created_at: "2026-09-08T00:00:01Z",
      },
    ],
    new Set(),
  );
  const live = [
    { id: "h1", type: "human", content: "question" } as Message,
    { id: "a1", type: "ai", content: "final answer" } as Message,
  ];

  const merged = mergeMessages(history, live, []);

  expect(merged.map((message) => message.content)).toEqual([
    "question",
    "final answer",
  ]);
  expect(
    merged.map((message) => message.additional_kwargs?.deerflow_seq),
  ).toEqual([1, 2]);
  expect(merged.map((message) => getMessageRunId(message))).toEqual([
    "run-1",
    "run-1",
  ]);
});

test("mergeMessages places a live message with seq inside the loaded window by position (R4)", () => {
  // 身份主播单在 NEXT 共享主播之前编织了待发的活口信，倒
  // 置服务器已经确定的位置:历史 H-第一(1),A-第二(3),
  // A-最后(5)外加活口 H-第二(2),A-最后(5)出
  // 自1,3,2,5. 被信任的后继骨架必须出出1,2,3,5.
  const withSeq = (message: Message, seq: number) =>
    ({
      ...message,
      additional_kwargs: { ...message.additional_kwargs, deerflow_seq: seq },
    }) as Message;

  const history = [
    withSeq({ id: "h-first", type: "human", content: "first" } as Message, 1),
    withSeq({ id: "a-second", type: "ai", content: "second" } as Message, 3),
    withSeq({ id: "a-last", type: "ai", content: "last" } as Message, 5),
  ];
  const live = [
    withSeq(
      { id: "h-second", type: "human", content: "second q" } as Message,
      2,
    ),
    withSeq({ id: "a-last", type: "ai", content: "last" } as Message, 5),
  ];

  const merged = mergeMessages(history, live, []);

  expect(
    merged.map((message) => message.additional_kwargs?.deerflow_seq),
  ).toEqual([1, 2, 3, 5]);
});
