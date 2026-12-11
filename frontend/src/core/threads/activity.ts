import {
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";

import { GatewayApiError, throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
import { useThreadActivityFeature } from "@/core/features/hooks";

import {
  INFINITE_THREADS_QUERY_KEY_PREFIX,
  mapInfiniteThreadsCache,
  type InfiniteThreadsData,
} from "./hooks";
import { isThreadOriginKind, type ThreadOriginKind } from "./origin";
import type { AgentThread } from "./types";

/**
 * 会话活性:服务器创建会话(计划， IM,
 * GitHub,扩展)如何到达一个没有再装入的开口侧边栏，
 * 以及打开 a会话如何清除每个设备上未读取的点。
 *
 * `useThreadActivity` 民意调查
 * `GET /api/thread-activity` 带有不透明的光标， 覆盖
 * 运行时钟。 第一个响应只种子光标。 在此之后， 指定服务器来源
 * 的页面会话，切换页，或更高用户 `read_version` (
 * 在另一个设备上读取) 使会话列表一次。 已排定会话也刷新预定任务
 * 查询。闲置的民意调查不会改变任何东西。
 *
 * `useMarkThreadRead` 帖子 `POST /api/threads/{id}/read`
 * 并补上被缓存的 `unread` 旗。它得到的 `read_version`
 * 被存放在民意测验比较的地方，因此一个标签自己的读取从不翻转自己的列表。
 */

export const THREAD_ACTIVITY_QUERY_KEY = ["threads", "activity"] as const;
export const THREAD_ACTIVITY_POLL_MS = 15_000;
export const THREAD_ACTIVITY_PAGE_LIMIT = 200;
export const MARK_THREAD_READ_DEBOUNCE_MS = 1_000;

const THREAD_SEARCH_QUERY_KEY = ["threads", "search"] as const;
const SCHEDULED_TASKS_QUERY_KEY = ["scheduled-tasks"] as const;

export type ThreadActivityEntry = {
  thread_id: string;
  /** 服务器拥有的源头是会话最新更改的运行。从未从当前后端 null. */
  origin_kind: ThreadOriginKind | null;
  status: string;
};

export type ThreadActivityResponse = {
  cursor: string;
  threads: ThreadActivityEntry[];
  truncated: boolean;
  read_version: number;
};

export type ThreadReadResponse = {
  unread: false;
  read_version: number;
};

/**
 * 活动钩和 `useMarkThreadRead`,每张
 * QueryClient应用软件 QueryClient 超过一个退出(
 * 它是模块单子，而注册/退出是客户端导航),所以
 * `useThreadActivity` 当工作空间侧边栏卸载时重新设置此状态 :
 * 下个账户种子它自己的光标并读取时钟。
 */
export type ThreadActivityState = {
  /** `null` 直到第一次反应时才播下它。 */
  cursor: string | null;
  /** 本分页所见或出产的最高分 `read_version`; `null` 先于种子。 */
  readVersion: number | null;
};

const activityStates = new WeakMap<QueryClient, ThreadActivityState>();

export function threadActivityState(
  queryClient: QueryClient,
): ThreadActivityState {
  let state = activityStates.get(queryClient);
  if (!state) {
    state = { cursor: null, readVersion: null };
    activityStates.set(queryClient, state);
  }
  return state;
}

/** 忘记光标并读取时钟。 下一次投票种子再次被删除。 */
export function resetThreadActivityState(queryClient: QueryClient) {
  const state = threadActivityState(queryClient);
  state.cursor = null;
  state.readVersion = null;
}

function readNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function parseActivityResponse(body: unknown): ThreadActivityResponse {
  const record = (body ?? {}) as Record<string, unknown>;
  const threads = Array.isArray(record.threads) ? record.threads : [];
  return {
    cursor: typeof record.cursor === "string" ? record.cursor : "",
    threads: threads.flatMap((entry): ThreadActivityEntry[] => {
      if (!entry || typeof entry !== "object") {
        return [];
      }
      const item = entry as Record<string, unknown>;
      if (typeof item.thread_id !== "string" || !item.thread_id) {
        return [];
      }
      return [
        {
          thread_id: item.thread_id,
          origin_kind: isThreadOriginKind(item.origin_kind)
            ? item.origin_kind
            : null,
          status: typeof item.status === "string" ? item.status : "",
        },
      ];
    }),
    truncated: record.truncated === true,
    read_version: readNumber(record.read_version),
  };
}

export async function fetchThreadActivity(
  cursor: string | null,
  { signal }: { signal?: AbortSignal } = {},
): Promise<ThreadActivityResponse> {
  const params = new URLSearchParams({
    limit: String(THREAD_ACTIVITY_PAGE_LIMIT),
  });
  if (cursor !== null) {
    params.set("cursor", cursor);
  }
  const response = await fetch(
    `${getBackendBaseURL()}/api/thread-activity?${params}`,
    { signal, cache: "no-store" },
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to load thread activity: ${response.statusText}`,
    );
  }
  return parseActivityResponse(await response.json());
}

export async function postThreadRead(
  threadId: string,
): Promise<ThreadReadResponse> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/threads/${encodeURIComponent(threadId)}/read`,
    { method: "POST" },
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to mark the conversation read: ${response.statusText}`,
    );
  }
  const body = (await response.json()) as Record<string, unknown>;
  return { unread: false, read_version: readNumber(body.read_version) };
}

function invalidateThreadLists(queryClient: QueryClient) {
  void queryClient.invalidateQueries({ queryKey: THREAD_SEARCH_QUERY_KEY });
  void queryClient.invalidateQueries({
    queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
  });
}

export type ThreadActivityOutcome = {
  seeded: boolean;
  /** 清单会话被作废。 */
  threads: boolean;
  /** 预定任务查询无效。 */
  scheduledTasks: boolean;
};

/**
 * 将一个活动响应推入民意调查状态， 并宣布所改
 * 变的东西无效。 纯粹除了状态更新和无效之外。
 */
export function applyThreadActivity(
  queryClient: QueryClient,
  state: ThreadActivityState,
  response: ThreadActivityResponse,
): ThreadActivityOutcome {
  if (state.cursor === null) {
    state.cursor = response.cursor;
    state.readVersion = Math.max(state.readVersion ?? 0, response.read_version);
    // 单子上载，也许在跑之前，这些种子已经算数。
    // 以后的民意调查从它开始，所以现在再刷新一次。
    invalidateThreadLists(queryClient);
    return { seeded: true, threads: true, scheduledTasks: false };
  }
  // 防御:一个更古老的后端可能仍然列出交互式(null-起源)行。
  const relevant = response.threads.filter(
    (entry) => entry.origin_kind !== null,
  );
  // `read_version` 只增长。在本标签本身读
  // 取(低于 POST 返回的)之前计算的答复不是变化。
  const readChanged = response.read_version > (state.readVersion ?? 0);
  state.cursor = response.cursor || state.cursor;
  state.readVersion = Math.max(state.readVersion ?? 0, response.read_version);

  const threads = relevant.length > 0 || response.truncated || readChanged;
  if (threads) {
    invalidateThreadLists(queryClient);
  }
  const scheduledTasks = relevant.some(
    (entry) => entry.origin_kind === "schedule",
  );
  if (scheduledTasks) {
    void queryClient.invalidateQueries({ queryKey: SCHEDULED_TASKS_QUERY_KEY });
  }
  return { seeded: false, threads, scheduledTasks };
}

function isInvalidCursor(error: unknown): boolean {
  return (
    error instanceof GatewayApiError &&
    error.status === 422 &&
    error.code === "invalid_cursor"
  );
}

/** 一项民意调查:从所储存的光标取出并应用结果。 */
export async function pollThreadActivity(
  queryClient: QueryClient,
  { signal }: { signal?: AbortSignal } = {},
): Promise<ThreadActivityResponse> {
  const state = threadActivityState(queryClient);
  try {
    const response = await fetchThreadActivity(state.cursor, { signal });
    applyThreadActivity(queryClient, state, response);
    return response;
  } catch (error) {
    if (state.cursor === null || !isInvalidCursor(error)) {
      throw error;
    }
    // 服务器不再接受光标: 种子。 Seeding
    // 重排列表一次， 覆盖旧光标无法列出的更改。
    state.cursor = null;
    const response = await fetchThreadActivity(null, { signal });
    applyThreadActivity(queryClient, state, response);
    return response;
  }
}

export function threadActivityQueryOptions(
  queryClient: QueryClient,
  { enabled }: { enabled: boolean },
) {
  return {
    queryKey: THREAD_ACTIVITY_QUERY_KEY,
    queryFn: ({ signal }: { signal?: AbortSignal }) =>
      pollThreadActivity(queryClient, { signal }),
    enabled,
    staleTime: 0,
    refetchInterval: THREAD_ACTIVITY_POLL_MS,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    retry: false,
  } as const;
}

/**
 * 保留服务器创建的会话列表会话。 挂载一次( 工作空间侧栏);
 * 当 `features.thread_activity` 无法
 * 使用时， 它不做任何事情。 卸载( 退出工作空间， e.g。
 * 签名退出) 重新显示民调状态， 因此本页面上的另一个账户从不
 * 使用这个用户的光标进行民调， 也从它的读取时钟进行比较。 会话
 * 列表中反弹到重载时， 因此没有遗漏任何内容。
 */
export function useThreadActivity() {
  const queryClient = useQueryClient();
  const feature = useThreadActivityFeature();
  useEffect(() => () => resetThreadActivityState(queryClient), [queryClient]);
  return useQuery(
    threadActivityQueryOptions(queryClient, { enabled: feature.available }),
  );
}

/**
 * 缓存 `unread` 旗帜( A) 会话横跨已装入的会话列表 :
 * `true` 如果有名单显示没有读取 `false` 如果名单知道，没有人知
 * 道， `undefined` 当没有列表时会话或无人知道`null`).
 */
export function cachedThreadUnread(
  queryClient: QueryClient,
  threadId: string,
): boolean | undefined {
  let known: boolean | undefined;
  const visit = (thread: AgentThread) => {
    if (thread.thread_id !== threadId || typeof thread.unread !== "boolean") {
      return;
    }
    known = known === true || thread.unread;
  };
  for (const [, data] of queryClient.getQueriesData<AgentThread[]>({
    queryKey: THREAD_SEARCH_QUERY_KEY,
  })) {
    if (Array.isArray(data)) {
      data.forEach(visit);
    }
  }
  for (const [, data] of queryClient.getQueriesData<InfiniteThreadsData>({
    queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
  })) {
    data?.pages.forEach((page) => page.threads.forEach(visit));
  }
  return known;
}

/** 设置 `unread` 于会话 a上，无论会话列出缓存的地方。 */
export function setThreadUnreadInCaches(
  queryClient: QueryClient,
  threadId: string,
  unread: boolean,
) {
  const patch = (thread: AgentThread) =>
    thread.thread_id === threadId && thread.unread !== unread
      ? { ...thread, unread }
      : thread;
  queryClient.setQueriesData<AgentThread[]>(
    { queryKey: THREAD_SEARCH_QUERY_KEY, exact: false },
    (data) => (Array.isArray(data) ? data.map(patch) : data),
  );
  queryClient.setQueriesData<InfiniteThreadsData>(
    { queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX, exact: false },
    (data) => mapInfiniteThreadsCache(data, patch),
  );
}

/**
 * 标记 a会话现在读取: 乐观地补丁缓存， 张贴读取
 * 并记录返回的 `read_version` 因此，
 * 下一次民调不会为这个标签页自己读取重新绘制列表。
 * 读取其他设备的版本也覆盖了重新绘制这些列表。 如果失
 * 败， 列表会被重新绘制， 服务器的状态将再次显示。
 */
export async function markThreadRead(
  queryClient: QueryClient,
  threadId: string,
): Promise<void> {
  setThreadUnreadInCaches(queryClient, threadId, false);
  try {
    const { read_version } = await postThreadRead(threadId);
    const state = threadActivityState(queryClient);
    const previous = state.readVersion;
    // 返回的时钟是用户的，而不是这个读取的: 跳过这个
    // 读取的时钟包括在其他设备上读取，其会话非波罗列表
    // 可能仍然显示未读取，所以刷新它们而不是跳过这些。
    if (previous !== null && read_version > previous + 1) {
      invalidateThreadLists(queryClient);
    }
    state.readVersion = Math.max(previous ?? 0, read_version);
  } catch {
    invalidateThreadLists(queryClient);
  }
}

/**
 * 返回 `markRead()`,标记 `threadId` 读
 * 取于1 s 防抖之后。当 `features.thread_activity`
 * 无法读取时，则不开放会话，当缓存 `unread`
 * 是 `false` (缓存值为 `true` 或未知
 * 时， e.g 是会话。在防抖结束之前，未载入清单的会话将取消。
 */
export function useMarkThreadRead(threadId: string | null | undefined) {
  const queryClient = useQueryClient();
  const { available } = useThreadActivityFeature();
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) {
        clearTimeout(timer.current);
        timer.current = null;
      }
    },
    [threadId],
  );

  return useCallback(() => {
    if (!available || !threadId) {
      return;
    }
    if (cachedThreadUnread(queryClient, threadId) === false) {
      return;
    }
    if (timer.current !== null) {
      clearTimeout(timer.current);
    }
    timer.current = setTimeout(() => {
      timer.current = null;
      // 重查:防抖期间的列表可重新查看，可能已经读取了。
      if (cachedThreadUnread(queryClient, threadId) === false) {
        return;
      }
      void markThreadRead(queryClient, threadId);
    }, MARK_THREAD_READ_DEBOUNCE_MS);
  }, [available, queryClient, threadId]);
}
