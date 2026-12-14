"use client";

import {
  Client as LangGraphClient,
  RunsClient,
} from "@langchain/langgraph-sdk/client";

import { getLangGraphBaseURL } from "../config";
import { isStaticWebsiteOnly } from "../static-mode";
import {
  loadStaticDemoThread,
  loadStaticDemoThreads,
  staticDemoThreadState,
} from "../threads/static-demo";
import type { AgentThreadState } from "../threads/types";

import { isStateChangingMethod, readCsrfCookie } from "./fetcher";
import { forceChatRunStreamOptions } from "./stream-mode";

/**
 * SDK ``onRequest`` 钩子，从活口取出 ``X-CSRF-Token``
 * 头片 ``csrf_token`` 饼干之前，每片出道取出。
 *
 * 阅读饼干每份要求(而不是烘焙到 SDK's ``defaultHeaders`` )
 * 以透明方式处理登录/登录/密码更改 cookie 旋转。
 * ``/api/langgraph/*`` SDK 路径和直线 REST 结束点在
 * ``fetcher.ts:fetchWithAuth`` 共享: 已关闭 :`readCsrfCookie`
 * 和: 康斯特:`STATE_CHANGING_METHODS` 这么说
 * 合同会一直锁着
 */
function injectCsrfHeader(_url: URL, init: RequestInit): RequestInit {
  if (!isStateChangingMethod(init.method ?? "GET")) {
    return init;
  }
  const token = readCsrfCookie();
  if (!token) return init;
  const headers = new Headers(init.headers);
  if (!headers.has("X-CSRF-Token")) {
    headers.set("X-CSRF-Token", token);
  }
  return { ...init, headers };
}

// 运行状态已到达终端状态， 无法进行再流。 重新连接( R) ``joinStream``),去这种跑道或409s,或等后端的入室出行回流桥被收割后再去取出。``worker.py`` 调用
// ``publish_end`` 无条件，包括中断跑道，然后在60多后收获大桥，永久地以排水条件变量为屏障——.
// 平接 ``isLoading`` true 因此，提交按钮会
// 保留一个停止按钮，重装后的第一个消息从不发送。短路下方的
// ``joinStream`` 包裹器会把这些* 连接到* 之前。
//
// ``interrupted`` 是包含在内，因为在 SinopharmClaw 中，它只有
// ``RunManager.cancel()`` 的写法(用户发起的停站);可重复的人工环
// 路使用 ``Command(goto=END)`` ``ClarificationMiddleware``,
// 它以 ``success`` 而不是 ``interrupted``
// 结束运行。 因此中断运行没有留下任何可流的痕迹——它在检查点中的生活，被取走。
// 由 ``useThreadHistory`` 独立，恢复表示新鲜 ``submit``.
//
// ``error`` / ``timeout`` 也是终端，所以~
// 60s桥-后起倒取窗口内的再装入不再通过 ``onError`` —
// —即倒取瞬间出错的土司 ``getStreamErrorMessage``
// 来回回放缓发出错事，持续出错状态仍然从检查点到
// ``useThreadHistory``,所以只丢掉土司。这是故意的，因为
// 每次重装时都用沉淀出一个错误的土司来表示噪音而不是信号
const TERMINAL_RUN_STATUSES = new Set([
  "success",
  "error",
  "timeout",
  "interrupted",
]);

// 这是一个重新加入的预算:原来的流不计算，
// 因此耗尽了5个恢复尝试可以消耗总共6个流。
const MAX_STREAM_GAP_RECOVERIES = 5;

export type StreamReplayGapData = {
  code: "stream_replay_gap";
  run_id: string;
  requested_event_id: string | null;
  earliest_available_event_id: string | null;
  latest_available_event_id: string | null;
  recovery: "reload_durable_state";
};

type StreamPart = {
  id?: unknown;
  event: string;
  data: unknown;
};

type ReconnectInputSnapshot = Record<string, unknown> & {
  messages: unknown[];
};

function streamOptionSignal(options: unknown): AbortSignal | undefined {
  if (typeof AbortSignal === "undefined") {
    return undefined;
  }
  if (options instanceof AbortSignal) {
    return options;
  }
  if (typeof options !== "object" || options === null) {
    return undefined;
  }
  const signal = Reflect.get(options, "signal");
  return signal instanceof AbortSignal ? signal : undefined;
}

/**
 * 在重放活动运行前恢复所提交输入。 递增聊天流故意省略
 * `values`, 因此在人类信息到达持久历史种子之前， 页面
 * 重载可以收到运行的 AI / 工具块。 初始流直接提供已
 * 消化 `submittedInput`, 避免读取运行元数
 * 据。 否则， 使用 `kwargs.input` from
 * 运行记录，返回到 `runs.get` 当
 * 需要时。将输入合并到一个合成快照的最新持
 * 久值。任何读取失败都会被故意忽略，因此重新
 * 连接语义学对于不运行的部署保持不变元数据。
 */
async function loadReconnectInputSnapshot(
  client: LangGraphClient,
  threadId: string,
  runId: string,
  run?: Awaited<ReturnType<LangGraphClient["runs"]["get"]>>,
  durableValues?: unknown,
  signal?: AbortSignal,
  submittedInput?: unknown,
): Promise<ReconnectInputSnapshot | undefined> {
  try {
    let input = submittedInput;
    if (input === undefined) {
      const resolvedRun =
        run ?? (await client.runs.get(threadId, runId, { signal }));
      const runKwargs = Reflect.get(resolvedRun, "kwargs");
      input =
        typeof runKwargs === "object" && runKwargs !== null
          ? Reflect.get(runKwargs, "input")
          : undefined;
    }
    const inputMessages =
      typeof input === "object" && input !== null
        ? Reflect.get(input, "messages")
        : undefined;
    if (!Array.isArray(inputMessages) || inputMessages.length === 0) {
      return undefined;
    }

    const resolvedDurableValues =
      durableValues ??
      (await client.threads.getState(threadId, undefined, { signal })).values;
    const normalizedDurableValues =
      typeof resolvedDurableValues === "object" &&
      resolvedDurableValues !== null
        ? resolvedDurableValues
        : {};
    const durableMessages = Array.isArray(
      Reflect.get(normalizedDurableValues, "messages"),
    )
      ? (Reflect.get(normalizedDurableValues, "messages") as unknown[])
      : [];
    const seenIds = new Set(
      durableMessages.flatMap((message) => {
        const id =
          typeof message === "object" && message !== null
            ? Reflect.get(message, "id")
            : undefined;
        return typeof id === "string" && id.length > 0 ? [id] : [];
      }),
    );
    const messages = [
      ...durableMessages,
      ...inputMessages.filter((message) => {
        const id =
          typeof message === "object" && message !== null
            ? Reflect.get(message, "id")
            : undefined;
        if (typeof id !== "string" || id.length === 0) return true;
        if (seenIds.has(id)) return false;
        seenIds.add(id);
        return true;
      }),
    ];
    return { ...normalizedDurableValues, messages } as ReconnectInputSnapshot;
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") {
      throw error;
    }
    return undefined;
  }
}

export class StreamReplayGapError extends Error {
  constructor(
    readonly gap: StreamReplayGapData,
    readonly recoveryAttempts: number,
    readonly recoveryCause?: unknown,
  ) {
    super(
      `Unable to recover SSE history after ${recoveryAttempts} attempts (requested ${gap.requested_event_id ?? "initial stream"}, earliest ${gap.earliest_available_event_id ?? "none"})`,
    );
    this.name = "StreamReplayGapError";
  }
}

function parseStreamReplayGap(data: unknown): StreamReplayGapData {
  if (typeof data !== "object" || data === null) {
    throw new Error("Invalid stream replay gap payload.");
  }

  const value = data as Record<string, unknown>;
  const requestedEventId = value.requested_event_id;
  const earliestAvailableEventId = value.earliest_available_event_id;
  const latestAvailableEventId = value.latest_available_event_id;
  if (
    value.code !== "stream_replay_gap" ||
    typeof value.run_id !== "string" ||
    (requestedEventId !== null && typeof requestedEventId !== "string") ||
    (earliestAvailableEventId !== null &&
      typeof earliestAvailableEventId !== "string") ||
    (latestAvailableEventId !== null &&
      typeof latestAvailableEventId !== "string") ||
    value.recovery !== "reload_durable_state"
  ) {
    throw new Error("Invalid stream replay gap payload.");
  }

  return value as StreamReplayGapData;
}

/**
 * 共享匹配器用于网关)409个冲突响应。 SDK 的表出非-2xx的响应为
 * ``HTTPError { status, message }`` ) ``message``
 * 所在 ``"HTTP 409: {\"detail\":\"...\"}"``,因此
 * 可以通过数字 ``status`` 或下弦 ``message`` 检测出409个。
 *
 * 每经 ``needles`` 子弦必须存在。这个 AND
 * 语义是让一个被呼叫者用短语 e.g 区分兄弟姐妹冲突分支的(.
 * ) 终端-状态取消分支与仍然活-在-其他-工人分支).
 *
 * 匹配字符串直到 API 暴露出结构化错误代码。 真理的来源是
 * ``_cancel_conflict_detail`` / 仅存储的响应 in
 * ``backend/app/gateway/routers/thread_runs.py``.
 */
function isRunConflictError(error: unknown, ...needles: string[]): boolean {
  const status =
    typeof error === "object" && error !== null
      ? Reflect.get(error, "status")
      : undefined;
  const message =
    typeof error === "string"
      ? error
      : error instanceof Error
        ? error.message
        : typeof error === "object" && error !== null
          ? String(Reflect.get(error, "message") ?? "")
          : "";

  return (
    (status === 409 || message.includes("HTTP 409")) &&
    needles.every((needle) => message.includes(needle))
  );
}

// 仅存储跑不能被流(这个后台任务上没有内出水的相接小道桥):重接没有东西可以重新接通。
export function isInactiveRunStreamError(error: unknown): boolean {
  return isRunConflictError(
    error,
    "not active on this worker",
    "cannot be streamed",
  );
}

/**
 * 匹配网关终端状态取消冲突， 由 ``_cancel_conflict_detail`` 内
 * ``backend/app/gateway/routers/thread_runs.py`` 作为
 * ``Run X is not cancellable (status: success|error|timeout)``
 * 当 ``RunManager.cancel`` 拒绝已经完成的运行。
 *
 * 兄弟姐妹会 ``"not active on this worker and cannot be cancelled"``
 * 分支(在多场部署中运
 * 行/运行在另一个工人身上)是有意的 NOT 相匹配的——这是一次直播中真正
 * 的取消失败，必须保持可见。 只有终端-状态分支是 true no-op.
 */
export function isRunNotCancellableError(error: unknown): boolean {
  return isRunConflictError(error, "is not cancellable");
}

/**
 * 飞行前重联， 并在读取时返回运行记录。
 * 缺少记录或请求失败返回 ``undefined``,
 * 因此合法活动的重联会回
 * 到原连接， 终端状态检查仍为呼叫者所有。
 *
 * 任何错误(404 用于被拆卸的记录，网络
 * blip, authccup,...) 都回到原
 * 加入，所以合法活动的再连接从不会被默默地压制。
 */
async function getReconnectRun(
  client: LangGraphClient,
  threadId: string,
  runId: string,
  signal?: AbortSignal,
): Promise<Awaited<ReturnType<LangGraphClient["runs"]["get"]>> | undefined> {
  try {
    return await client.runs.get(threadId, runId, { signal });
  } catch {
    return undefined;
  }
}

export function clearReconnectRun(
  threadId: string | null | undefined,
  runId: string,
): void {
  if (typeof window === "undefined" || !threadId) return;

  const key = `lg:stream:${threadId}`;
  try {
    const storage = window.sessionStorage;
    if (storage.getItem(key) === runId) {
      storage.removeItem(key);
    }
  } catch {
    // 忽略存储访问失败， 因此重新连接清理永远不会丢出。
  }
}

function rememberReconnectRun(
  threadId: string | null | undefined,
  runId: string,
): void {
  if (typeof window === "undefined" || !threadId) return;

  try {
    const storage = window.sessionStorage;
    const key = `lg:stream:${threadId}`;
    const rememberedRunId = storage.getItem(key);
    // 另一个运行可能在耐用状态加载时要求指针。
    if (rememberedRunId !== null && rememberedRunId !== runId) return;
    storage.setItem(key, runId);
  } catch {
    // 忽略存储访问失败， 漏洞恢复仍然可用。
  }
}

async function* recoverStreamReplayGaps({
  client,
  threadId,
  expectedRunId,
  initialStream,
  resume,
  signal,
  reconnectRun,
  submittedInput,
}: {
  client: LangGraphClient;
  threadId: string | null | undefined;
  expectedRunId: () => string | undefined;
  initialStream: AsyncIterable<StreamPart>;
  resume: (runId: string, lastEventId?: string) => AsyncIterable<StreamPart>;
  signal?: AbortSignal;
  reconnectRun?: Awaited<ReturnType<LangGraphClient["runs"]["get"]>>;
  submittedInput?: unknown;
}): AsyncGenerator<StreamPart> {
  let stream = initialStream;
  let recoveryAttempts = 0;

  while (true) {
    let gap: StreamReplayGapData | undefined;
    for await (const entry of stream) {
      if (entry.event === "gap") {
        gap = parseStreamReplayGap(entry.data);
        break;
      }
      yield entry;
    }

    if (!gap) {
      return;
    }

    const runId = expectedRunId() ?? gap.run_id;
    if (!threadId || gap.run_id !== runId) {
      throw new Error(
        "Stream replay gap does not match the active thread run.",
      );
    }
    if (recoveryAttempts >= MAX_STREAM_GAP_RECOVERIES) {
      throw new StreamReplayGapError(gap, recoveryAttempts);
    }
    recoveryAttempts += 1;

    // SDK 将忽略未知事件 `gap`,并报告正常完
    // 成。 表面显示自定义控制事件到 SinopharmClaw
    // 的钩子， 重新装入耐用值， 并在保留尾巴存在后恢
    // 复( 或者如果缓冲器为空则重新返回而不带光标)。
    clearReconnectRun(threadId, runId);
    yield {
      event: "custom",
      data: { type: "stream_replay_gap", ...gap },
    };

    const durableState = await client.threads
      .getState(threadId, undefined, { signal })
      .catch((error: unknown) => {
        if (error instanceof Error && error.name === "AbortError") {
          throw error;
        }
        throw new StreamReplayGapError(gap, recoveryAttempts, error);
      });
    if (durableState.values != null) {
      // 初始水合框架之后但输入到达检查点之前， 缺
      // 口可以到达。 重建从提交或保存的运行输入
      // 中获取的快照， 从而恢复不能覆盖人类信息。
      const recoveredSnapshot =
        reconnectRun || submittedInput !== undefined
          ? await loadReconnectInputSnapshot(
              client,
              threadId,
              runId,
              reconnectRun,
              durableState.values,
              signal,
              submittedInput,
            )
          : undefined;
      yield {
        event: "values",
        data: recoveredSnapshot ?? durableState.values,
      };
    }

    rememberReconnectRun(threadId, runId);
    stream = resume(runId, gap.latest_available_event_id ?? undefined);
  }
}

async function* handleInactiveRunStream({
  threadId,
  expectedRunId,
  stream,
}: {
  threadId: string | null | undefined;
  expectedRunId: () => string | undefined;
  stream: AsyncIterable<StreamPart>;
}): AsyncGenerator<StreamPart> {
  try {
    yield* stream;
  } catch (error) {
    const runId = expectedRunId();
    if (runId && isInactiveRunStreamError(error)) {
      clearReconnectRun(threadId, runId);
      return;
    }
    throw error;
  }
}

// 重用 SDK 重试预算，后置和 HTTP 错
// 误处理，用于运行创建客户端已经准备的回收请求。
class StreamRecoveryClient extends RunsClient {
  fetchWithRetries(...args: Parameters<typeof fetch>): Promise<Response> {
    return this.asyncCaller.fetch(...args);
  }
}

function createCompatibleClient(isMock?: boolean): LangGraphClient {
  if (isStaticWebsiteOnly() && !isMock) {
    return createStaticClient();
  }

  const apiUrl = getLangGraphBaseURL(isMock);
  const client = new LangGraphClient({
    apiUrl,
    onRequest: injectCsrfHeader,
  });

  // 创建任务不重试，避免重复提交。读取历史事件的 GET 请求仍允许重试。
  const streamRecoveryClient = new StreamRecoveryClient({ apiUrl });
  const runCreationClient = new RunsClient({
    apiUrl,
    callerOptions: {
      maxRetries: 0,
      fetch: (...args: Parameters<typeof fetch>) =>
        args[1]?.method === "GET"
          ? streamRecoveryClient.fetchWithRetries(...args)
          : fetch(...args),
    },
    onRequest: injectCsrfHeader,
  });
  const originalRunStream = runCreationClient.stream.bind(runCreationClient);
  const originalJoinStream = client.runs.joinStream.bind(client.runs);
  // 保持惰性迭代，首次读取事件时才创建运行。
  client.runs.stream = async function* (threadId, assistantId, payload) {
    const sanitizedPayload = forceChatRunStreamOptions(payload);
    const originalOnRunCreated = sanitizedPayload?.onRunCreated;
    let runId: string | undefined;
    const options = {
      ...sanitizedPayload,
      onRunCreated(
        meta: Parameters<NonNullable<typeof originalOnRunCreated>>[0],
      ) {
        runId = meta.run_id;
        originalOnRunCreated?.(meta);
      },
    };
    // 无会话运行与持久会话使用不同的 SDK 重载，不能用空字符串替代 null。
    const initialStream =
      threadId === null
        ? originalRunStream(null, assistantId, options)
        : originalRunStream(threadId, assistantId, options);

    const recoveredStream = recoverStreamReplayGaps({
      client,
      threadId,
      expectedRunId: () => runId,
      initialStream,
      signal: streamOptionSignal(sanitizedPayload),
      reconnectRun: undefined,
      submittedInput: sanitizedPayload?.input,
      resume: (resolvedRunId, lastEventId) => {
        // 即使创建回调未触发，也能按恢复事件中的运行编号继续读取。
        runId = resolvedRunId;
        return originalJoinStream(threadId, resolvedRunId, {
          lastEventId,
          signal: sanitizedPayload?.signal,
          streamMode: sanitizedPayload?.streamMode,
        });
      },
    });
    yield* handleInactiveRunStream({
      threadId,
      expectedRunId: () => runId,
      stream: recoveredStream,
    });
  } as typeof client.runs.stream;

  const originalCancel = client.runs.cancel.bind(client.runs);
  client.runs.cancel = (async (threadId, runId, wait, action, options) => {
    try {
      return await originalCancel(threadId, runId, wait, action, options);
    } catch (error) {
      if (isRunNotCancellableError(error)) {
        // 运行已经到达终端状态，所以取消是无操作状态。吞下
        // 409,在完成窗口期间点击停止(后端翻转到
        // ``success``,但 SSE 流没有排出)作为无操作
        // 的拒绝来表面，清除现在的重接键。
        // clearReconnectRun 只有在仍然关闭时才会删除密钥。
        // 匹配此 runId, 因此新运行的密钥永远不会被触碰。
        clearReconnectRun(threadId, runId);
        return;
      }
      throw error;
    }
  }) as typeof client.runs.cancel;

  client.runs.joinStream = async function* (threadId, runId, options) {
    // 短路再接通已完成的运行:否则后端的溪桥后再接再接会被接通
    // 的块会永远被收成一个被排出的状况变量，被接通
    // ``isLoading`` true,所以第一个再接通后发回的信息被
    // 接通 ``stop`` 而不再接通 ``submit``.
    const reconnectSignal = streamOptionSignal(options);
    const reconnectRun = threadId
      ? await getReconnectRun(client, threadId, runId, reconnectSignal)
      : undefined;
    if (reconnectRun && TERMINAL_RUN_STATUSES.has(reconnectRun.status)) {
      clearReconnectRun(threadId, runId);
      return;
    }
    if (threadId && reconnectRun) {
      const reconnectSnapshot = await loadReconnectInputSnapshot(
        client,
        threadId,
        runId,
        reconnectRun,
        undefined,
        reconnectSignal,
      );
      if (reconnectSnapshot) {
        // 这是一个内部水合框架。 请求的网络流仍然
        // 是递增的。 在重放消息- tuple
        // AI / table 块之前， SDK 接
        // 收当前输入， 并用消息 id 来复制它。
        yield { event: "values", data: reconnectSnapshot };
      }
    }
    const sanitizedOptions = forceChatRunStreamOptions(options);
    yield* handleInactiveRunStream({
      threadId,
      expectedRunId: () => runId,
      stream: recoverStreamReplayGaps({
        client,
        threadId,
        expectedRunId: () => runId,
        initialStream: originalJoinStream(threadId, runId, sanitizedOptions),
        signal: reconnectSignal,
        reconnectRun,
        resume: (resolvedRunId, lastEventId) =>
          originalJoinStream(threadId, resolvedRunId, {
            ...sanitizedOptions,
            lastEventId,
          }),
      }),
    });
  } as typeof client.runs.joinStream;

  return client;
}

function createStaticClient(): LangGraphClient {
  const apiUrl =
    typeof window === "undefined"
      ? "http://localhost:3000"
      : window.location.origin;
  const client = new LangGraphClient({ apiUrl });

  client.threads.search = (async (query) => {
    return loadStaticDemoThreads(query);
  }) as typeof client.threads.search;

  client.threads.get = (async (threadId) => {
    return loadStaticDemoThread(threadId);
  }) as typeof client.threads.get;

  client.threads.getState = (async (threadId) => {
    return staticDemoThreadState(await loadStaticDemoThread(threadId));
  }) as typeof client.threads.getState;

  client.threads.getHistory = (async (threadId) => {
    return [staticDemoThreadState(await loadStaticDemoThread(threadId))];
  }) as typeof client.threads.getHistory;

  client.threads.update = (async (threadId) => {
    return loadStaticDemoThread(threadId);
  }) as typeof client.threads.update;

  client.runs.list = (async () => []) as typeof client.runs.list;
  client.runs.stream = async function* () {
    /* empty */
  } as typeof client.runs.stream;
  client.runs.joinStream = async function* () {
    /* empty */
  } as typeof client.runs.joinStream;

  return client as LangGraphClient<AgentThreadState>;
}

const _clients = new Map<string, LangGraphClient>();
export function getAPIClient(isMock?: boolean): LangGraphClient {
  const cacheKey = isMock ? "mock" : "default";
  let client = _clients.get(cacheKey);

  if (!client) {
    client = createCompatibleClient(isMock);
    _clients.set(cacheKey, client);
  }

  return client;
}
