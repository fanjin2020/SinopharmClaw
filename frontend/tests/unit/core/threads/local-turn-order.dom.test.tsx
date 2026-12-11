import type { Message } from "@langchain/langgraph-sdk";
import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";

import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import { isHiddenFromUIMessage } from "@/core/messages/utils";
import { DEFAULT_LOCAL_SETTINGS } from "@/core/settings/local";
import type { RunMessage } from "@/core/threads/types";

const streamMockState = rs.hoisted(() => ({
  isLoading: false,
  messages: [] as Message[],
  onFinish: undefined as
    | ((state: { values: { messages: Message[] } }) => void)
    | undefined,
  onError: undefined as ((error: unknown) => void) | undefined,
  onUpdateEvent: undefined as
    | ((data: unknown, options: { mutate: (updater: unknown) => void }) => void)
    | undefined,
  onCustomEvent: undefined as ((event: unknown) => void) | undefined,
  stop: rs.fn(async () => undefined),
  submit: rs.fn(async () => undefined),
}));

rs.mock("@langchain/langgraph-sdk/react", () => ({
  useStream: (options: {
    onFinish?: (state: { values: { messages: Message[] } }) => void;
    onError?: (error: unknown) => void;
    onUpdateEvent?: (
      data: unknown,
      options: { mutate: (updater: unknown) => void },
    ) => void;
    onCustomEvent?: (event: unknown) => void;
  }) => {
    streamMockState.onFinish = options.onFinish;
    streamMockState.onError = options.onError;
    streamMockState.onUpdateEvent = options.onUpdateEvent;
    streamMockState.onCustomEvent = options.onCustomEvent;
    return {
      isLoading: streamMockState.isLoading,
      messages: streamMockState.messages,
      stop: streamMockState.stop,
      submit: streamMockState.submit,
      values: {
        artifacts: [],
        messages: streamMockState.messages,
        title: "",
        todos: [],
      },
    };
  },
}));

function humanMessage(
  id: string,
  text: string,
  extra?: Record<string, unknown>,
): Message {
  return {
    id,
    type: "human",
    content: [{ type: "text", text }],
    ...(extra ? { additional_kwargs: extra } : {}),
  } as Message;
}

function aiMessage(
  id: string,
  text: string,
  extra?: { run_id?: string; seq?: number },
): Message {
  return {
    id,
    type: "ai",
    content: text,
    ...(extra?.run_id ? { run_id: extra.run_id } : {}),
    ...(extra?.seq !== undefined
      ? { additional_kwargs: { deerflow_seq: extra.seq } }
      : {}),
  } as Message;
}

function historyRow(seq: number, runId: string, content: Message): RunMessage {
  return {
    run_id: runId,
    seq,
    content,
    metadata: { caller: "" },
    created_at: "2026-09-08T00:00:00Z",
  } as RunMessage;
}

function historyPageResponse(rows: RunMessage[]): Response {
  return new Response(
    JSON.stringify({ data: rows, has_more: false, next_before_seq: null }),
    { status: 200, headers: { "Content-Type": "application/json" } },
  );
}

/** 通过包裹 API 取取取器，服务于每行本历史页。 */
function stubHistoryFetch(pagesByThread: Record<string, () => RunMessage[]>) {
  rs.stubGlobal("fetch", async (input: unknown) => {
    const url = String(input);
    const pageMatch = /\/api\/threads\/([^/]+)\/messages\/page/.exec(url);
    if (pageMatch) {
      return historyPageResponse(pagesByThread[pageMatch[1]!]?.() ?? []);
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });
}

function visibleMessageIds(messages: Message[]): string[] {
  return messages
    .filter((message) => !isHiddenFromUIMessage(message))
    .map((message) => String(message.id));
}

function createWrapper(queryClient: QueryClient) {
  return function ThreadStreamTestWrapper({
    children,
  }: {
    children: ReactNode;
  }) {
    return createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(
        I18nContext.Provider,
        {
          value: {
            locale: "en-US",
            setLocale: () => undefined,
            t: enUS,
          },
        },
        children,
      ),
    );
  };
}

async function flushFrames() {
  // React 查询通过 setTimeout (0)发送
  // 缓存更新，历史保留行效应又增加了另一个渲染周期，因此一
  // 阵冲出一阵冲出的时间0ms(80ms从未将冲出行走的冲
  // 出行走)并让渲染链平息——固定的轮数，永远不真正入睡。
  for (let index = 0; index < 6; index += 1) {
    await act(async () => {
      if (rs.isFakeTimers()) {
        await rs.advanceTimersByTimeAsync(0);
      }
    });
  }
}

beforeEach(() => {
  streamMockState.isLoading = false;
  streamMockState.messages = [];
  streamMockState.onFinish = undefined;
  streamMockState.onError = undefined;
  streamMockState.onUpdateEvent = undefined;
  streamMockState.onCustomEvent = undefined;
  streamMockState.stop.mockClear();
  streamMockState.submit.mockClear();
});

afterEach(() => {
  rs.useRealTimers();
  rs.unstubAllGlobals();
});

// 压缩了检查点尾巴到最近一转，而 REST 历史饲料仍然两地
// 交替:AQQ(1),H 60.2,H0(3),A0(4).
const EARLIER_ANSWER = aiMessage("earlier-answer", "Earlier answer");
const OLD_HUMAN = humanMessage("old-human", "An older request");
const RECENT_HUMAN = humanMessage("recent-human", "The recent request");
const RECENT_ANSWER = aiMessage("recent-answer", "The recent answer");

function seededHistoryRows(): RunMessage[] {
  return [
    historyRow(1, "run-earlier", EARLIER_ANSWER),
    historyRow(2, "run-old", OLD_HUMAN),
    historyRow(3, "run-recent", RECENT_HUMAN),
    historyRow(4, "run-recent", RECENT_ANSWER),
  ];
}

function checkpointMessages(): Message[] {
  return [
    {
      id: "recent-human",
      type: "human",
      content: [{ type: "text", text: "The recent request" }],
      additional_kwargs: { deerflow_seq: 3 },
    } as Message,
    aiMessage("recent-answer", "The recent answer", { seq: 4 }),
  ];
}

async function renderSeededThread(options?: {
  threadId?: string;
  isMock?: boolean;
  historyRows?: () => RunMessage[];
}) {
  const threadId = options?.threadId ?? "thread-1";
  if (!options?.isMock) {
    stubHistoryFetch({
      [threadId]: options?.historyRows ?? (() => []),
    });
  }
  const { useThreadStream } = await import("@/core/threads/hooks");
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const hook = renderHook(
    ({ currentThreadId }: { currentThreadId?: string } = {}) =>
      useThreadStream({
        context: DEFAULT_LOCAL_SETTINGS.context,
        isMock: options?.isMock ?? false,
        threadId: currentThreadId ?? threadId,
      }),
    { wrapper: createWrapper(queryClient) },
  );
  await flushFrames();
  return hook;
}

/** 提交一个可见的转动并返回显示和提交时共享的ID。 */
async function submitVisibleTurn(
  result: {
    current: {
      sendMessage: (
        threadId: string,
        message: { files: []; text: string },
      ) => Promise<unknown>;
      thread: { messages: Message[] };
    };
  },
  text = "Continue the work",
): Promise<string> {
  await act(async () => {
    await result.current.sendMessage("thread-1", { files: [], text });
  });
  const displayed = result.current.thread.messages.at(-1);
  const submittedId = displayed?.id;
  expect(typeof submittedId).toBe("string");
  // 提交模拟是未打字 rs.fn ();曾经投出过
  // 呼叫列表，所以在打字检查下会投出一团倒数索引。
  const submitCalls = streamMockState.submit.mock.calls as unknown as Array<
    [{ messages: Message[] }]
  >;
  const submittedInput = submitCalls.at(-1)?.[0];
  expect(submittedInput?.messages.at(-1)?.id).toBe(submittedId);
  return submittedId!;
}

test("keeps early streamed steps behind a local user message after finish", async () => {
  const { useThreadStream } = await import("@/core/threads/hooks");
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const { rerender, result } = renderHook(
    () =>
      useThreadStream({
        context: DEFAULT_LOCAL_SETTINGS.context,
        isMock: true,
        threadId: "thread-1",
      }),
    { wrapper: createWrapper(queryClient) },
  );

  const submittedId = await submitVisibleTurn(result, "Build a presentation");

  const earlyAssistantStep = {
    id: "early-assistant-step",
    type: "ai",
    content: "Reading the presentation skill",
  } as Message;
  // 服务器保留客户端提交代号，运行时将可见副本注入
  // `<id>__user`;两者都正常地输入同一身份。
  const injectedHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Build a presentation",
  } as Message;
  streamMockState.messages = [earlyAssistantStep, injectedHuman];
  streamMockState.isLoading = true;
  rerender();

  expect(result.current.thread.messages).toEqual([
    injectedHuman,
    earlyAssistantStep,
  ]);

  act(() => {
    streamMockState.onFinish?.({
      values: { messages: streamMockState.messages },
    });
    streamMockState.isLoading = false;
    rerender();
  });

  expect(result.current.thread.messages).toEqual([
    injectedHuman,
    earlyAssistantStep,
  ]);
});

test.each([false, true])(
  "keeps a new chat's first turn ordered when the server thread is confirmed: %s",
  async (confirmed) => {
    rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const { useThreadStream } = await import("@/core/threads/hooks");
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const { rerender, result } = renderHook(
      ({ created }: { created: boolean }) =>
        useThreadStream({
          context: DEFAULT_LOCAL_SETTINGS.context,
          isMock: true,
          threadId: created ? "thread-1" : undefined,
          displayThreadId: "thread-1",
        }),
      {
        initialProps: { created: false },
        wrapper: createWrapper(queryClient),
      },
    );
    const submittedId = await submitVisibleTurn(result);
    if (confirmed) {
      // ChatPage 's onStart 确认现有谈话
      // 草案，而未重挂或更改 displayThreadId.
      rerender({ created: true });
    }
    streamMockState.messages = [aiMessage("first-step", "Searching the web")];
    streamMockState.isLoading = true;
    rerender({ created: confirmed });
    expect(visibleMessageIds(result.current.thread.messages)).toEqual([
      submittedId,
      "first-step",
    ]);
    const serverHuman = humanMessage(
      `${submittedId}__user`,
      "Continue the work",
    );
    streamMockState.messages = [
      ...streamMockState.messages,
      {
        type: "tool",
        id: "search-result",
        tool_call_id: "search",
        content: "Found news",
      } as Message,
      serverHuman,
    ];
    rerender({ created: confirmed });
    await act(async () => {
      await rs.advanceTimersByTimeAsync(100);
    });
    expect(visibleMessageIds(result.current.thread.messages)).toEqual([
      serverHuman.id,
      "first-step",
      "search-result",
    ]);
    act(() => {
      streamMockState.onFinish?.({
        values: { messages: streamMockState.messages },
      });
      streamMockState.isLoading = false;
      rerender({ created: confirmed });
    });
    expect(visibleMessageIds(result.current.thread.messages)).toEqual([
      serverHuman.id,
      "first-step",
      "search-result",
    ]);
  },
);

test("keeps established history order while the submitted human is outside the render snapshot", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  let rows = seededHistoryRows();
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  // 框架0:超过检查点基线的历史按饲料顺序排列。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
  ]);

  const submittedId = await submitVisibleTurn(result);
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    submittedId,
  ]);

  // 框架 1 (前锋-后冲):新转弯的第一
  // 步 AI 在服务器回声人类输入之前到达。
  const newStep = aiMessage("new-step", "Working on the follow-up", {
    run_id: "run-new",
  });
  streamMockState.messages = [RECENT_HUMAN, RECENT_ANSWER, newStep];
  streamMockState.isLoading = true;
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    submittedId,
    "new-step",
  ]);

  // 框架2:服务器人类复制件到达了未被按下键的状态 SDK,
  // 但~80ms渲染快照尚无法看到。 已建立的历史必
  // 须保持其秩序，本地输入必须保持可见——任何帧都不得掉
  // 下当前转弯的人或只迁移历史 `old-human`.
  const serverHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Continue the work",
    run_id: "run-new",
  } as Message;
  streamMockState.messages = [
    RECENT_HUMAN,
    RECENT_ANSWER,
    newStep,
    serverHuman,
  ];
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    submittedId,
    "new-step",
  ]);

  // 框架3:被节拍快照追上。确认的
  // 服务器副本完全占据同一身份一次。
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);

  // 框架4:完成触发历史回溯。 宽度页现
  // 在将整个转弯， 显示会向下顺序汇合。
  rows = [
    ...seededHistoryRows(),
    historyRow(5, "run-new", serverHuman),
    historyRow(6, "run-new", newStep),
  ];
  await act(async () => {
    streamMockState.onFinish?.({
      values: { messages: streamMockState.messages },
    });
    streamMockState.isLoading = false;
  });
  rerender();
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);
});

test("keeps a pre-submit older-turn rescue above the submitted human", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const rescuedOldHuman = {
    id: "rescued-old-human",
    type: "human",
    content: "Older request",
    run_id: "run-old",
    additional_kwargs: { deerflow_seq: 1 },
  } as Message;
  const rescuedOldAnswer = aiMessage("rescued-old-answer", "Older answer", {
    run_id: "run-old",
    seq: 2,
  });
  const recentHuman = {
    id: "recent-human",
    type: "human",
    content: "Recent request",
    run_id: "run-recent",
    additional_kwargs: { deerflow_seq: 3 },
  } as Message;
  const recentAnswer = aiMessage("recent-answer", "Recent answer", {
    run_id: "run-recent",
    seq: 4,
  });
  const rows = [
    historyRow(3, "run-recent", recentHuman),
    historyRow(4, "run-recent", recentAnswer),
  ];
  streamMockState.messages = [
    rescuedOldHuman,
    rescuedOldAnswer,
    recentHuman,
    recentAnswer,
  ];
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  const removeAll = {
    id: "__remove_all__",
    type: "remove",
    content: "",
  } as Message;
  const hiddenSummary = humanMessage("summary-old", "Conversation summary", {
    hide_from_ui: true,
  });
  act(() => {
    streamMockState.onUpdateEvent?.(
      {
        "DeerFlowSummarizationMiddleware.before_model": {
          messages: [removeAll, hiddenSummary, recentHuman, recentAnswer],
        },
      },
      { mutate: () => undefined },
    );
    streamMockState.messages = [hiddenSummary, recentHuman, recentAnswer];
    rerender();
  });
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "rescued-old-human",
    "rescued-old-answer",
    "recent-human",
    "recent-answer",
  ]);

  await act(async () => {
    await result.current.sendMessage("thread-1", {
      files: [],
      text: "Continue the work",
    });
  });
  const submitCalls = streamMockState.submit.mock.calls as unknown as Array<
    [{ messages: Message[] }]
  >;
  const submittedId = submitCalls.at(-1)?.[0].messages.at(-1)?.id;
  expect(typeof submittedId).toBe("string");
  const serverHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Continue the work",
    run_id: "run-current",
  } as Message;
  const currentStep = aiMessage("current-step", "Current step", {
    run_id: "run-current",
  });
  streamMockState.messages = [
    hiddenSummary,
    recentHuman,
    recentAnswer,
    serverHuman,
    currentStep,
  ];
  streamMockState.isLoading = true;
  rerender();
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });

  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "rescued-old-human",
    "rescued-old-answer",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "current-step",
  ]);
});

test("keeps a transiently rescued current-turn step behind its submitted human", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const previousHuman = humanMessage("previous-human", "Previous request");
  const previousAnswer = aiMessage("previous-answer", "Previous answer", {
    run_id: "run-previous",
  });
  const rows = [
    historyRow(1, "run-previous", previousHuman),
    historyRow(2, "run-previous", previousAnswer),
  ];
  streamMockState.messages = [previousHuman, previousAnswer];
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  const submittedId = await submitVisibleTurn(result);
  const serverHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Continue the work",
    run_id: "run-current",
  } as Message;
  // 故意省略 run_id:这是流出地
  // 步，其所有权尚未被犬科历史所恢复。
  const rescuedStep = aiMessage("rescued-step", "First current step");
  const retainedStep = aiMessage("retained-step", "Latest current step", {
    run_id: "run-current",
  });
  streamMockState.messages = [serverHuman, rescuedStep, retainedStep];
  streamMockState.isLoading = true;
  rerender();
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "previous-human",
    "previous-answer",
    `${submittedId}__user`,
    "rescued-step",
    "retained-step",
  ]);

  const removeAll = {
    id: "__remove_all__",
    type: "remove",
    content: "",
  } as Message;
  const hiddenSummary = humanMessage(
    "summary-current",
    "Conversation summary",
    { hide_from_ui: true },
  );
  act(() => {
    streamMockState.onUpdateEvent?.(
      {
        "DeerFlowSummarizationMiddleware.before_model": {
          messages: [removeAll, hiddenSummary, serverHuman, retainedStep],
        },
      },
      { mutate: () => undefined },
    );
    streamMockState.messages = [hiddenSummary, serverHuman, retainedStep];
    rerender();
  });
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });

  // 被救出的步骤是短暂的当前-转弯状态，而不是
  // 犬科的旧历史，所以它必须留在提交人类的后方。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "previous-human",
    "previous-answer",
    `${submittedId}__user`,
    "rescued-step",
    "retained-step",
  ]);
});

test("does not move a later externally submitted answer ahead of the retained local anchor", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const previousHuman = humanMessage("previous-human", "Previous request");
  const previousAnswer = aiMessage("previous-answer", "Previous answer", {
    run_id: "run-previous",
  });
  let rows = [
    historyRow(1, "run-previous", previousHuman),
    historyRow(2, "run-previous", previousAnswer),
  ];
  streamMockState.messages = [previousHuman, previousAnswer];
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  const submittedId = await submitVisibleTurn(result);
  const localHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Continue the work",
    run_id: "run-local",
  } as Message;
  const localAnswer = aiMessage("local-answer", "Local answer", {
    run_id: "run-local",
  });
  streamMockState.messages = [localHuman, localAnswer];
  streamMockState.isLoading = true;
  rerender();
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });

  const remoteHuman = humanMessage("remote-human", "Later request elsewhere");
  const remoteAnswer = aiMessage("remote-answer", "Later external answer", {
    run_id: "run-remote",
  });
  rows = [
    historyRow(1, "run-previous", previousHuman),
    historyRow(2, "run-previous", previousAnswer),
    historyRow(3, "run-local", localHuman),
    historyRow(4, "run-local", localAnswer),
    historyRow(5, "run-remote", remoteHuman),
    historyRow(6, "run-remote", remoteAnswer),
  ];
  await act(async () => {
    streamMockState.onFinish?.({
      values: { messages: streamMockState.messages },
    });
    streamMockState.isLoading = false;
  });
  rerender();
  await flushFrames();

  // 本地主播生存下来只是为了修复自己的转弯而完成。 由另一个客
  // 户端稍后提交的Canonical消息必须保留其给定的给定。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "previous-human",
    "previous-answer",
    `${submittedId}__user`,
    "local-answer",
    "remote-human",
    "remote-answer",
  ]);
});

test("hidden human-input reply never borrows an older visible human as its turn anchor", async () => {
  const rows = seededHistoryRows();
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  // 澄清答复是隐性的:对于这一
  // 转折，根本没有人明显乐观。
  await act(async () => {
    await result.current.sendMessage(
      "thread-1",
      { files: [], text: "For your clarification, my answer is: staging" },
      undefined,
      { additionalKwargs: { hide_from_ui: true } },
    );
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
  ]);

  const hiddenReply = humanMessage(
    "hidden-reply",
    "For your clarification, my answer is: staging",
    { hide_from_ui: true },
  );
  const replyStep = aiMessage("reply-step", "Applying the answer", {
    run_id: "run-reply",
  });
  streamMockState.messages = [
    RECENT_HUMAN,
    RECENT_ANSWER,
    hiddenReply,
    replyStep,
  ];
  streamMockState.isLoading = true;
  rerender();

  // 隐藏的转弯不能重起炉灶上 `old-human`:可见
  // 的历史顺序已经正确，并且没有被触及，后端有新的阶下附。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    "reply-step",
  ]);
});

test("keeps the new turn in place when the history page resolves after submit", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  let resolveHistory: ((response: Response) => void) | undefined;
  rs.stubGlobal(
    "fetch",
    () =>
      new Promise<Response>((resolve) => {
        resolveHistory = resolve;
      }),
  );
  streamMockState.messages = checkpointMessages();
  const { useThreadStream } = await import("@/core/threads/hooks");
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const { rerender, result } = renderHook(
    () =>
      useThreadStream({
        context: DEFAULT_LOCAL_SETTINGS.context,
        isMock: false,
        threadId: "thread-1",
      }),
    { wrapper: createWrapper(queryClient) },
  );
  await flushFrames();

  // 历史仍在加载:只有检查点尾部可见。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "recent-human",
    "recent-answer",
  ]);

  const submittedId = await submitVisibleTurn(result);
  const newStep = aiMessage("new-step", "Working on the follow-up", {
    run_id: "run-new",
  });
  streamMockState.messages = [RECENT_HUMAN, RECENT_ANSWER, newStep];
  streamMockState.isLoading = true;
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "recent-human",
    "recent-answer",
    submittedId,
    "new-step",
  ]);

  // 页面解决了中转:更古老的转会时间段
  // 在固定锚地上前行而不会干扰飞行中转。
  await act(async () => {
    resolveHistory?.(historyPageResponse(seededHistoryRows()));
  });
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    submittedId,
    "new-step",
  ]);
});

test("clears the local turn anchor when switching threads before the pending flush", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const thread2Human = humanMessage("t2-human", "Another thread request");
  const thread2Answer = aiMessage("t2-answer", "Another thread answer");
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => seededHistoryRows(),
  });

  const submittedId = await submitVisibleTurn(result);
  const newStep = aiMessage("new-step", "Working on the follow-up", {
    run_id: "run-new",
  });
  streamMockState.messages = [RECENT_HUMAN, RECENT_ANSWER, newStep];
  streamMockState.isLoading = true;
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toContain(
    submittedId,
  );

  // 切换会话尾端的相接冲压仍然有待解决。
  // 会话'视图不能继承此转盘的主机或信件。
  stubHistoryFetch({
    "thread-1": () => seededHistoryRows(),
    "thread-2": () => [
      historyRow(1, "run-t2", thread2Human),
      historyRow(2, "run-t2", thread2Answer),
    ],
  });
  streamMockState.messages = [thread2Human, thread2Answer];
  streamMockState.isLoading = false;
  rerender({ currentThreadId: "thread-2" });
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "t2-human",
    "t2-answer",
  ]);

  // 上一行会话的待决定时器也不得
  // 将它的信息重新漆入这个视图中。
  await act(async () => {
    await rs.advanceTimersByTimeAsync(200);
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "t2-human",
    "t2-answer",
  ]);
});

test("releases the in-flight turn state when the submit fails", async () => {
  const rows = seededHistoryRows();
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  streamMockState.submit.mockRejectedValueOnce(new Error("network down"));
  await act(async () => {
    await result.current
      .sendMessage("thread-1", { files: [], text: "This send fails" })
      .catch(() => undefined);
  });

  // 失败的输入被撤回， 并且不能通过任何分类账停留。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
  ]);

  // 空降后卫被放出:下个发送者收益并锚
  // 在自己新身份上，从未被放入失败者上。
  const nextId = await submitVisibleTurn(result, "Retry the request");
  const newStep = aiMessage("new-step", "Working on the retry", {
    run_id: "run-retry",
  });
  streamMockState.messages = [RECENT_HUMAN, RECENT_ANSWER, newStep];
  streamMockState.isLoading = true;
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    nextId,
    "new-step",
  ]);
});

test("anchors an edit-regenerate replay on the replacement human identity", async () => {
  const threadHuman = humanMessage("srv-h1", "Original question");
  const threadAnswer = aiMessage("srv-a1", "Original answer");
  const rows = [
    historyRow(1, "run-1", threadHuman),
    historyRow(2, "run-1", threadAnswer),
  ];
  streamMockState.messages = [threadHuman, threadAnswer];

  const replacementHuman = humanMessage("repl-h1", "Edited question");
  rs.stubGlobal("fetch", async (input: unknown, _init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/runs/edit-regenerate/prepare")) {
      return new Response(
        JSON.stringify({
          input: { messages: [replacementHuman] },
          checkpoint: {
            checkpoint_ns: "",
            checkpoint_id: "cp-1",
            checkpoint_map: null,
          },
          metadata: {},
          target_run_id: "run-1",
          replacement_human_message_id: "repl-h1",
          source_message_ids: ["srv-h1", "srv-a1"],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.includes("/messages/page")) {
      return historyPageResponse(rows);
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const { useThreadStream } = await import("@/core/threads/hooks");
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const { rerender, result } = renderHook(
    () =>
      useThreadStream({
        context: DEFAULT_LOCAL_SETTINGS.context,
        isMock: false,
        threadId: "thread-1",
      }),
    { wrapper: createWrapper(queryClient) },
  );
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "srv-h1",
    "srv-a1",
  ]);

  await act(async () => {
    await result.current.editAndRegenerateMessage(
      "thread-1",
      "srv-h1",
      "Edited question",
    );
  });

  // 被取代的转弯被蒙上面具。准备反应中被替
  // 换的人以其服务器指定的身份被乐观地显示。
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "repl-h1",
  ]);

  // 重播的第一步在替换出人回声之前就已经到来:重
  // 播主播在准备身份上，而不是任何更年长的人类上。
  const replayStep = aiMessage("repl-step", "Recomputing the answer", {
    run_id: "run-2",
  });
  streamMockState.messages = [replayStep];
  streamMockState.isLoading = true;
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "repl-h1",
    "repl-step",
  ]);

  // 一旦服务器复制到地，同一身份
  // 就一一显示，乐观的复制被取出。
  const serverReplacement = {
    id: "repl-h1__user",
    type: "human",
    content: "Edited question",
    run_id: "run-2",
  } as Message;
  streamMockState.messages = [replayStep, serverReplacement];
  streamMockState.isLoading = false;
  rerender();
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "repl-h1__user",
    "repl-step",
  ]);
});

test("drops the local turn anchor after a stream replay gap", async () => {
  const rows = seededHistoryRows();
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  const submittedId = await submitVisibleTurn(result);
  expect(visibleMessageIds(result.current.thread.messages)).toContain(
    submittedId,
  );

  // 重放漏洞会使每个本地持续订购的假设无效。
  act(() => {
    streamMockState.onCustomEvent?.({ type: "stream_replay_gap" });
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
  ]);

  // 之后，重新连接语义适用:一个到达的步子，没
  // 有本地锚位的左出，决不能重排已建立的历史。
  const newStep = aiMessage("new-step", "Working on the follow-up", {
    run_id: "run-new",
  });
  streamMockState.messages = [RECENT_HUMAN, RECENT_ANSWER, newStep];
  streamMockState.isLoading = true;
  rerender();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    "new-step",
  ]);
});

test("keeps the submitted turn anchored through stop and the final history refresh", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  let rows = seededHistoryRows();
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  const submittedId = await submitVisibleTurn(result);
  const newStep = aiMessage("new-step", "Working on the follow-up", {
    run_id: "run-new",
  });
  const serverHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Continue the work",
    run_id: "run-new",
  } as Message;
  streamMockState.messages = [
    RECENT_HUMAN,
    RECENT_ANSWER,
    newStep,
    serverHuman,
  ];
  streamMockState.isLoading = true;
  rerender();
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);

  // 停止将变换为条形历史。 刷
  // 新必须与已经显示的流相汇合。
  rows = [
    ...seededHistoryRows(),
    historyRow(5, "run-new", serverHuman),
    historyRow(6, "run-new", newStep),
  ];
  await act(async () => {
    await result.current.thread.stop();
    streamMockState.isLoading = false;
  });
  rerender();
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);

  // 延迟定稿的回溯没有改变什么。
  await act(async () => {
    await rs.advanceTimersByTimeAsync(1600);
  });
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);
});

test("keeps history stable when the stream errors after the human was confirmed", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  let rows = seededHistoryRows();
  streamMockState.messages = checkpointMessages();
  const { rerender, result } = await renderSeededThread({
    historyRows: () => rows,
  });

  const submittedId = await submitVisibleTurn(result);
  const newStep = aiMessage("new-step", "Working on the follow-up", {
    run_id: "run-new",
  });
  const serverHuman = {
    id: `${submittedId}__user`,
    type: "human",
    content: "Continue the work",
    run_id: "run-new",
  } as Message;
  streamMockState.messages = [
    RECENT_HUMAN,
    RECENT_ANSWER,
    newStep,
    serverHuman,
  ];
  streamMockState.isLoading = true;
  rerender();
  await act(async () => {
    await rs.advanceTimersByTimeAsync(100);
  });
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);

  // 流出错误。出错路径会使历史失效，刷新的条形
  // 文字页面会把转折完全保留在用户所看到的地方。
  rows = [
    ...seededHistoryRows(),
    historyRow(5, "run-new", serverHuman),
    historyRow(6, "run-new", newStep),
  ];
  await act(async () => {
    streamMockState.onError?.(new Error("stream broke"));
    streamMockState.isLoading = false;
  });
  rerender();
  await flushFrames();
  expect(visibleMessageIds(result.current.thread.messages)).toEqual([
    "earlier-answer",
    "old-human",
    "recent-human",
    "recent-answer",
    `${submittedId}__user`,
    "new-step",
  ]);
});
