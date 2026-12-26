// 管理会话查询、缓存和会话操作。

import type { Run } from "@langchain/langgraph-sdk";
import type { ThreadsClient } from "@langchain/langgraph-sdk/client";
import {
  type QueryClient,
  type InfiniteData,
  type QueryFilters,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { gatewayFetch } from "@/core/api/gateway-request";

import { getAPIClient } from "../api";
import { PROJECTS_QUERY_KEY } from "../projects/api";
import { isSidecarThread, SIDECAR_METADATA_KEY } from "../sidecar/thread";

import {
  branchThreadFromTurn,
  fetchThreadTokenUsage,
  moveThreadToProject,
  patchThreadMetadata,
  searchThreadsByArchive,
  type ThreadMetadataPatch,
} from "./api";
import {
  buildVisibleHistoryMessages,
  reconcileThreadHistoryRows,
} from "./stream-message-history";
import {
  threadMessagesPageParams,
  flattenThreadHistoryPages,
  getThreadHistoryNextPageParam,
  parseThreadMessagesPageResponse,
  threadHistoryQueryKey,
  type ThreadMessagesPageResponse,
} from "./thread-history";
import {
  getHttpStatus,
  isThreadMissingError,
  readResponseErrorMessage,
} from "./thread-request-errors";
import {
  buildThreadsSearchQueryOptions,
  DEFAULT_THREAD_SEARCH_PARAMS,
  filterThreadSearchResults,
  type ThreadSearchParams,
} from "./thread-search-query";
import {
  retainThreadTokenUsagePlaceholder,
  threadTokenUsageQueryKey,
} from "./token-usage";
import type {
  AgentThread,
  AgentThreadState,
  RunMessage,
  ThreadTokenUsageResponse,
} from "./types";
import {
  THREAD_PINNED_METADATA_KEY,
  THREAD_PROJECT_METADATA_KEY,
} from "./utils";

type ThreadDeleteClient = {
  threads: {
    delete: (threadId: string) => Promise<unknown>;
    search: (query: Record<string, unknown>) => Promise<AgentThread[]>;
  };
};

type ThreadSidecarSearchClient = {
  threads: {
    search: (query: Record<string, unknown>) => Promise<AgentThread[]>;
  };
};
const EMPTY_RUN_MESSAGES: RunMessage[] = [];

export function upsertThreadInSearchCache(
  queryClient: QueryClient,
  thread: AgentThread,
) {
  queryClient.setQueriesData(
    {
      queryKey: ["threads", "search"],
      exact: false,
    },
    (oldData: Array<AgentThread> | undefined) => {
      if (!oldData) {
        return [thread];
      }

      const existingIndex = oldData.findIndex(
        (t) => t.thread_id === thread.thread_id,
      );
      if (existingIndex === -1) {
        return [thread, ...oldData];
      }

      return oldData.map((t, index) => {
        if (index !== existingIndex) {
          return t;
        }
        return {
          ...thread,
          ...t,
          metadata: {
            ...(thread.metadata ?? {}),
            ...(t.metadata ?? {}),
          },
          values: {
            ...thread.values,
            ...t.values,
          },
        };
      });
    },
  );
}

export function upsertThreadInInfiniteCache(
  queryClient: QueryClient,
  thread: AgentThread,
) {
  // 运行创建的快照不会携带存档元数据。 让服务器决
  // 定成员，而不是将运行中的聊天插入到两个视图中。
  const hasArchiveFilter = ({ queryKey }: { queryKey: readonly unknown[] }) =>
    typeof (queryKey[2] as InfiniteThreadsParams | undefined)?.archived ===
    "boolean";
  void queryClient.invalidateQueries({
    queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
    predicate: hasArchiveFilter,
  });
  queryClient.setQueriesData(
    {
      queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      exact: false,
      predicate: (query) => !hasArchiveFilter(query),
    },
    (oldData: InfiniteThreadsData | undefined) => {
      if (!oldData) {
        return oldData;
      }

      const merged = oldData.pages.map((page) => ({
        ...page,
        threads: page.threads.map((t) =>
          t.thread_id === thread.thread_id
            ? {
                ...thread,
                ...t,
                metadata: {
                  ...(thread.metadata ?? {}),
                  ...(t.metadata ?? {}),
                },
                values: {
                  ...thread.values,
                  ...t.values,
                },
              }
            : t,
        ),
      }));

      const exists = merged.some((page) =>
        page.threads.some((t) => t.thread_id === thread.thread_id),
      );
      if (exists) {
        return { ...oldData, pages: merged };
      }

      const firstPage = merged[0] ?? {
        threads: [],
        hiddenCount: 0,
        hasMore: false,
      };
      const restPages = merged.slice(1);
      return {
        ...oldData,
        pages: [
          { ...firstPage, threads: [thread, ...firstPage.threads] },
          ...restPages,
        ],
      };
    },
  );
}

export function invalidateStoppedThreadCaches(
  queryClient: QueryClient,
  threadId: string | null | undefined,
  isMock = false,
) {
  void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
  void queryClient.invalidateQueries({
    queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
  });
  // 完成运行更新了项目页面会话中显示的标题/频率(.
  // PROJECTS_QUERY_KEY、 " 会话 "、id、.)。
  void queryClient.invalidateQueries({
    queryKey: [...PROJECTS_QUERY_KEY, "threads"],
  });

  if (!threadId || isMock) {
    return;
  }

  void queryClient.invalidateQueries({ queryKey: ["thread", threadId] });
  void queryClient.invalidateQueries({
    queryKey: threadHistoryQueryKey(threadId),
  });
  void queryClient.invalidateQueries({
    queryKey: ["thread", "metadata", threadId, isMock],
  });
  void queryClient.invalidateQueries({
    queryKey: threadTokenUsageQueryKey(threadId),
  });
}

export const STOP_THREAD_FINALIZATION_REFETCH_DELAY_MS = 1500;

function scheduleStoppedThreadFinalizationRefetch(
  queryClient: QueryClient,
  threadId: string | null | undefined,
  isMock = false,
) {
  if (isMock) {
    return;
  }
  globalThis.setTimeout(() => {
    invalidateStoppedThreadCaches(queryClient, threadId, isMock);
  }, STOP_THREAD_FINALIZATION_REFETCH_DELAY_MS);
}

export async function stopThreadAndInvalidateCaches(
  queryClient: QueryClient,
  stop: () => Promise<void> | void,
  threadId: string | null | undefined,
  isMock = false,
) {
  try {
    await stop();
  } finally {
    invalidateStoppedThreadCaches(queryClient, threadId, isMock);
    scheduleStoppedThreadFinalizationRefetch(queryClient, threadId, isMock);
  }
}

type ThreadHistoryOptions = {
  enabled?: boolean;
  pendingSupersededRunIds?: ReadonlySet<string>;
};

export const THREAD_HISTORY_QUERY_POLICY = {
  refetchOnWindowFocus: false,
  staleTime: 5 * 60 * 1_000,
} as const;

export function useThreadHistory(
  threadId: string,
  { enabled = true, pendingSupersededRunIds }: ThreadHistoryOptions = {},
) {
  const historyQuery = useInfiniteQuery<
    ThreadMessagesPageResponse,
    Error,
    InfiniteData<ThreadMessagesPageResponse>,
    ReturnType<typeof threadHistoryQueryKey>,
    number | null
  >({
    ...THREAD_HISTORY_QUERY_POLICY,
    queryKey: threadHistoryQueryKey(threadId),
    enabled: enabled && Boolean(threadId),
    initialPageParam: null,
    queryFn: async ({ pageParam, signal }) => {
      const response = await gatewayFetch(
        "/api/threads/{thread_id}/messages/page",
        {
          method: "GET",
          headers: {
            "Content-Type": "application/json",
          },
          credentials: "include",
          signal,
        },
        { thread_id: threadId },
        threadMessagesPageParams(pageParam ?? undefined),
      );
      if (!response.ok) {
        throw new Error(
          await readResponseErrorMessage(
            response,
            "Failed to load thread history.",
          ),
        );
      }
      return parseThreadMessagesPageResponse(await response.json());
    },
    getNextPageParam: getThreadHistoryNextPageParam,
  });

  const currentMessageRows = useMemo(
    () => flattenThreadHistoryPages(historyQuery.data?.pages ?? []),
    [historyQuery.data?.pages],
  );
  const [retainedHistory, setRetainedHistory] = useState<{
    threadId: string;
    rows: RunMessage[];
  }>({ threadId, rows: EMPTY_RUN_MESSAGES });
  const previousRows =
    retainedHistory.threadId === threadId
      ? retainedHistory.rows
      : EMPTY_RUN_MESSAGES;
  const pages = historyQuery.data?.pages ?? [];
  const isAuthoritativeComplete =
    historyQuery.isSuccess &&
    !historyQuery.isFetching &&
    pages.length > 0 &&
    pages.at(-1)?.has_more === false;
  const messageRows = useMemo(
    () =>
      reconcileThreadHistoryRows(
        previousRows,
        currentMessageRows,
        isAuthoritativeComplete,
      ),
    [currentMessageRows, isAuthoritativeComplete, previousRows],
  );

  useEffect(() => {
    setRetainedHistory((current) => {
      if (current.threadId === threadId && current.rows === messageRows) {
        return current;
      }
      return { threadId, rows: messageRows };
    });
  }, [messageRows, threadId]);

  const messages = useMemo(() => {
    return buildVisibleHistoryMessages(
      messageRows,
      pendingSupersededRunIds ?? new Set<string>(),
    );
  }, [messageRows, pendingSupersededRunIds]);

  useEffect(() => {
    if (historyQuery.error) {
      console.error(historyQuery.error);
      toast.error("Failed to load thread history.");
    }
  }, [historyQuery.error]);

  return {
    messages,
    loading: historyQuery.isLoading || historyQuery.isFetchingNextPage,
    hasMore: Boolean(historyQuery.hasNextPage),
    loadMore: historyQuery.fetchNextPage,
  };
}

export function useThreads(
  params: ThreadSearchParams = DEFAULT_THREAD_SEARCH_PARAMS,
) {
  const apiClient = getAPIClient();
  return useQuery<AgentThread[]>({
    ...buildThreadsSearchQueryOptions(apiClient, params),
  });
}

export const INFINITE_THREADS_PAGE_SIZE = 50;

export const INFINITE_THREADS_QUERY_KEY_PREFIX = [
  "threads",
  "searchInfinite",
] as const;

type InfiniteThreadsParams = Omit<
  NonNullable<Parameters<ThreadsClient["search"]>[0]>,
  "limit" | "offset"
> & { archived?: boolean };

type InfiniteThreadsSearchClient = {
  threads: {
    search: ThreadsClient["search"];
  };
};

/**
 * 无限会话列表中一个已装入的页面。 `threads` 持有
 * 列表显示的行。 `hiddenCount` 计算服务器所消
 * 耗的页面行， 但客户端过滤出侧车服务会话。 两者都生活在页
 * 面数据本身中，所以缓存写和结构共享， 重建页面，保存它们。
 */
export type InfiniteThreadsPage = {
  threads: AgentThread[];
  hiddenCount: number;
  /** False,一旦服务器返回的行数少于请求。 */
  hasMore: boolean;
};

export type InfiniteThreadsData = InfiniteData<InfiniteThreadsPage, number>;

export async function fetchInfiniteThreadsPage(
  apiClient: InfiniteThreadsSearchClient,
  params: InfiniteThreadsParams,
  pageParam: number,
  pageSize: number = INFINITE_THREADS_PAGE_SIZE,
): Promise<InfiniteThreadsPage> {
  const threads: AgentThread[] = [];
  let offset = pageParam;
  let hasMore = true;

  while (threads.length < pageSize) {
    const currentLimit = pageSize - threads.length;
    const response =
      params.archived === undefined
        ? ((await apiClient.threads.search<AgentThreadState>({
            ...params,
            limit: currentLimit,
            offset,
          })) as AgentThread[])
        : await searchThreadsByArchive({
            ...params,
            archived: params.archived,
            metadata: params.metadata ?? undefined,
            limit: currentLimit,
            offset,
          });

    threads.push(...filterThreadSearchResults(response, params));
    offset += response.length;

    if (response.length < currentLimit) {
      hasMore = false;
      break;
    }
  }

  return {
    threads,
    hiddenCount: offset - pageParam - threads.length,
    hasMore,
  };
}

export function getInfiniteThreadsNextPageParam(
  lastPage: InfiniteThreadsPage,
  allPages: InfiniteThreadsPage[],
): number | undefined {
  if (!lastPage.hasMore) {
    return undefined;
  }
  // 从缓存中计出可见行，而不是冻结取取时间的
  // 偏移:本地删除或插入同样修改服务器列表。
  return allPages.reduce(
    (offset, page) => offset + page.threads.length + page.hiddenCount,
    0,
  );
}

/** 列出组件读取平原会话页。页形状态保留缓存。 */
function selectInfiniteThreads(
  data: InfiniteThreadsData,
): InfiniteData<AgentThread[], number> {
  return {
    pages: data.pages.map((page) => page.threads),
    pageParams: data.pageParams,
  };
}

function updateInfiniteThreadsPages(
  oldData: InfiniteThreadsData | undefined,
  update: (threads: AgentThread[]) => AgentThread[],
): InfiniteThreadsData | undefined {
  if (!oldData) {
    return oldData;
  }
  return {
    ...oldData,
    pages: oldData.pages.map((page) => ({
      ...page,
      threads: update(page.threads),
    })),
  };
}

export function mapInfiniteThreadsCache(
  oldData: InfiniteThreadsData | undefined,
  mapper: (thread: AgentThread) => AgentThread,
): InfiniteThreadsData | undefined {
  return updateInfiniteThreadsPages(oldData, (threads) => threads.map(mapper));
}

export function filterInfiniteThreadsCache(
  oldData: InfiniteThreadsData | undefined,
  predicate: (thread: AgentThread) => boolean,
): InfiniteThreadsData | undefined {
  return updateInfiniteThreadsPages(oldData, (threads) =>
    threads.filter(predicate),
  );
}

function mergeThreadMetadata(
  thread: AgentThread,
  metadata: ThreadMetadataPatch,
): AgentThread {
  return {
    ...thread,
    metadata: {
      ...(thread.metadata ?? {}),
      ...metadata,
    },
  };
}

function mergeThreadTitle(thread: AgentThread, title: string): AgentThread {
  return {
    ...thread,
    values: {
      ...thread.values,
      title,
    },
  };
}

function getThreadSnapshotCacheFilters(threadId: string) {
  return {
    search: {
      queryKey: ["threads", "search"],
      exact: false,
    },
    infiniteSearch: {
      queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      exact: false,
    },
    metadata: {
      queryKey: ["thread", "metadata", threadId],
      exact: false,
    },
  } as const;
}

function setThreadInCaches(
  queryClient: QueryClient,
  threadId: string,
  mapper: (thread: AgentThread) => AgentThread,
): void {
  const filters = getThreadSnapshotCacheFilters(threadId);

  queryClient.setQueriesData(
    filters.search,
    (oldData: Array<AgentThread> | undefined) => {
      if (!oldData) {
        return oldData;
      }
      return oldData.map((thread) =>
        thread.thread_id === threadId ? mapper(thread) : thread,
      );
    },
  );
  queryClient.setQueriesData(
    filters.infiniteSearch,
    (oldData: InfiniteThreadsData | undefined) =>
      mapInfiniteThreadsCache(oldData, (thread) =>
        thread.thread_id === threadId ? mapper(thread) : thread,
      ),
  );
  queryClient.setQueriesData(
    filters.metadata,
    (oldData: AgentThread | null | undefined) =>
      oldData ? mapper(oldData) : oldData,
  );
}

export function setThreadMetadataInCaches(
  queryClient: QueryClient,
  threadId: string,
  metadata: ThreadMetadataPatch,
) {
  setThreadInCaches(queryClient, threadId, (thread) =>
    mergeThreadMetadata(thread, metadata),
  );
}

export function setThreadTitleInCaches(
  queryClient: QueryClient,
  threadId: string,
  title: string,
): void {
  setThreadInCaches(queryClient, threadId, (thread) =>
    mergeThreadTitle(thread, title),
  );
}

export function useInfiniteThreads(
  params: InfiniteThreadsParams = {
    sortBy: "updated_at",
    sortOrder: "desc",
    select: ["thread_id", "updated_at", "values", "metadata"],
  },
  { enabled = true }: { enabled?: boolean } = {},
) {
  const apiClient = getAPIClient();
  return useInfiniteQuery<
    InfiniteThreadsPage,
    Error,
    InfiniteData<AgentThread[], number>,
    readonly unknown[],
    number
  >({
    queryKey: [...INFINITE_THREADS_QUERY_KEY_PREFIX, params],
    initialPageParam: 0,
    queryFn: async ({ pageParam }) =>
      fetchInfiniteThreadsPage(
        apiClient,
        params,
        pageParam,
        INFINITE_THREADS_PAGE_SIZE,
      ),
    getNextPageParam: (lastPage, allPages) =>
      getInfiniteThreadsNextPageParam(lastPage, allPages),
    select: selectInfiniteThreads,
    refetchOnWindowFocus: false,
    enabled,
  });
}

export function useThreadRuns(
  threadId?: string,
  { enabled = true }: { enabled?: boolean } = {},
) {
  const apiClient = getAPIClient();
  return useQuery<Run[]>({
    queryKey: ["thread", threadId],
    queryFn: async () => {
      if (!threadId) {
        return [];
      }
      const response = await apiClient.runs.list(threadId);
      return response;
    },
    enabled: enabled && Boolean(threadId),
    refetchOnWindowFocus: false,
    retry: false,
  });
}

export function useThreadMetadata(
  threadId?: string | null,
  {
    enabled = true,
    isMock = false,
  }: { enabled?: boolean; isMock?: boolean } = {},
) {
  const apiClient = getAPIClient(isMock);
  return useQuery<AgentThread | null>({
    queryKey: ["thread", "metadata", threadId, isMock],
    queryFn: async () => {
      if (!threadId) {
        return null;
      }
      try {
        const response = await apiClient.threads.get(threadId);
        return response as AgentThread;
      } catch (error) {
        if (isThreadMissingError(error)) {
          return null;
        }
        throw error;
      }
    },
    enabled: enabled && Boolean(threadId),
    retry: false,
    refetchOnWindowFocus: false,
  });
}

export function useThreadTokenUsage(
  threadId?: string | null,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery<ThreadTokenUsageResponse | null>({
    queryKey: threadTokenUsageQueryKey(threadId),
    queryFn: async () => {
      if (!threadId) {
        return null;
      }
      return fetchThreadTokenUsage(threadId);
    },
    enabled: enabled && Boolean(threadId),
    retry: false,
    refetchOnWindowFocus: false,
    // 在反射时保持同一线段数据可见，而不
    // 将上一条路由的用法带入新选择的会话。
    placeholderData: (previous) =>
      retainThreadTokenUsagePlaceholder(previous, threadId),
  });
}

export function useBranchThread() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      messageId,
      messageIds,
      title,
    }: {
      threadId: string;
      messageId: string;
      messageIds?: string[];
      title?: string;
    }) => branchThreadFromTurn(threadId, { messageId, messageIds, title }),
    onSuccess(response, { threadId }) {
      void queryClient.invalidateQueries({
        queryKey: ["thread", "metadata", response.thread_id],
      });
      void queryClient.invalidateQueries({
        queryKey: ["thread", "metadata", threadId],
      });
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
    },
  });
}

export function usePinThread() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      pinned,
    }: {
      threadId: string;
      pinned: boolean;
    }) =>
      patchThreadMetadata(threadId, {
        [THREAD_PINNED_METADATA_KEY]: pinned,
      }),
    onSuccess(_response, { threadId, pinned }) {
      setThreadMetadataInCaches(queryClient, threadId, {
        [THREAD_PINNED_METADATA_KEY]: pinned,
      });
    },
    onSettled() {
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
      // Pin 更改工程的顺序页会话列表显示([.
      // PROJECTS_QUERY_KEY, " 会
      // 话", id,.]);没有此选项，缓存的页会保
      // 留旧的顺序并页码可以复制或跳过再切边界的条目。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}

export function useMoveThreadToProject(options?: {
  onError?: (
    error: Error,
    variables: { threadId: string; projectId: string | null },
  ) => void;
}) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      projectId,
    }: {
      threadId: string;
      projectId: string | null;
    }) => moveThreadToProject(threadId, projectId),
    // 在 Hook 层统一处理请求失败，即使发起操作的下拉菜单已卸载也能给出错误反馈。
    onError: options?.onError,
    async onSuccess(_response, { threadId, projectId }) {
      // 年龄较大的 GET 不能覆盖确认的隶属关系。匹
      // 配所有元数据变体，包括初始读取时没有缓存快照。
      await queryClient.cancelQueries({
        queryKey: ["thread", "metadata", threadId],
      });
      setThreadMetadataInCaches(queryClient, threadId, {
        [THREAD_PROJECT_METADATA_KEY]: projectId,
      });
      await queryClient.invalidateQueries({
        queryKey: ["thread", "metadata", threadId],
      });
    },
    onSettled() {
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
      // 移动 a会话改变项目会话名单的成员(.
      // PROJECTS_QUERY_KEY, " 会话 ",id,.)。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}

export function useRunDetail(threadId: string, runId: string) {
  const apiClient = getAPIClient();
  return useQuery<Run>({
    queryKey: ["thread", threadId, "run", runId],
    queryFn: async () => {
      const response = await apiClient.runs.get(threadId, runId);
      return response;
    },
    refetchOnWindowFocus: false,
  });
}

async function deleteLocalThreadData(threadId: string) {
  const response = await gatewayFetch(
    "/api/threads/{thread_id}",
    {
      method: "DELETE",
    },
    { thread_id: threadId },
  );

  // 404表示已经去掉了会话-理想的结束状态。 前作
  // `apiClient.threads.delete` 的调用击中了相同的网关处理器(
  // nginx重写 /api/langgraph/threads/ *至
  // /api/threads/ *)并去掉 thread_meta 行，因
  // 此这第二处删除了所有权的守护器404s. 把它当作成功保留删除幂等。
  if (!response.ok && response.status !== 404) {
    const error = await response
      .json()
      .catch(() => ({ detail: "Failed to delete local thread data." }));
    throw new Error(error.detail ?? "Failed to delete local thread data.");
  }
}

async function deleteThreadEverywhere(
  apiClient: ThreadDeleteClient,
  threadId: string,
) {
  try {
    await apiClient.threads.delete(threadId);
  } catch (error) {
    // 本地清理失败前， 以前尝试可能删除了远程会
    // 话。 这里只有 404 成功。 授权失败。
    if (getHttpStatus(error) !== 404) throw error;
  }
  await deleteLocalThreadData(threadId);
}

export async function findSidecarThreadIdsForParent(
  apiClient: ThreadSidecarSearchClient,
  parentThreadId: string,
) {
  const threadIds: string[] = [];
  const limit = 100;
  let offset = 0;

  while (true) {
    const response = await apiClient.threads.search({
      metadata: {
        [SIDECAR_METADATA_KEY]: true,
        parent_thread_id: parentThreadId,
      },
      limit,
      offset,
      sortBy: "updated_at",
      sortOrder: "desc",
      select: ["thread_id", "metadata"],
    });

    for (const thread of response) {
      if (
        isSidecarThread(thread) &&
        thread.metadata?.parent_thread_id === parentThreadId
      ) {
        threadIds.push(thread.thread_id);
      }
    }

    if (response.length < limit) {
      break;
    }
    offset += response.length;
  }

  return threadIds;
}

async function deleteSidecarThreadsForParent(
  apiClient: ThreadDeleteClient,
  parentThreadId: string,
) {
  let sidecarThreadIds: string[];
  try {
    sidecarThreadIds = await findSidecarThreadIdsForParent(
      apiClient,
      parentThreadId,
    );
  } catch (err) {
    console.warn(
      `Failed to look up sidecar threads for parent ${parentThreadId}; skipping cascade cleanup. Orphaned sidecar threads may remain.`,
      err,
    );
    return [];
  }

  const results = await Promise.allSettled(
    sidecarThreadIds.map((threadId) =>
      deleteThreadEverywhere(apiClient, threadId),
    ),
  );

  const failedDeletions = results
    .map((result, index) =>
      result.status === "rejected"
        ? { threadId: sidecarThreadIds[index], reason: result.reason }
        : null,
    )
    .filter((entry): entry is { threadId: string; reason: unknown } =>
      Boolean(entry),
    );

  if (failedDeletions.length > 0) {
    console.warn(
      `Failed to delete ${failedDeletions.length} sidecar thread(s) for parent ${parentThreadId}; orphaned sidecar threads may remain.`,
      failedDeletions,
    );
  }

  return sidecarThreadIds.filter((_, index) => {
    return results[index]?.status === "fulfilled";
  });
}

export function useDeleteThread() {
  const queryClient = useQueryClient();
  const apiClient = getAPIClient() as ThreadDeleteClient;
  return useMutation({
    mutationFn: async ({
      threadId,
      onDeleted,
    }: {
      threadId: string;
      onDeleted?: () => void;
    }) => {
      const deletedSidecarThreadIds = await deleteSidecarThreadsForParent(
        apiClient,
        threadId,
      );
      await deleteThreadEverywhere(apiClient, threadId);
      onDeleted?.();
      return deletedSidecarThreadIds;
    },
    onSuccess(deletedSidecarThreadIds, { threadId }) {
      const deletedThreadIds = new Set([threadId, ...deletedSidecarThreadIds]);
      queryClient.setQueriesData(
        {
          queryKey: ["threads", "search"],
          exact: false,
        },
        (oldData: Array<AgentThread> | undefined) => {
          if (oldData == null) {
            return oldData;
          }
          return oldData.filter((t) => !deletedThreadIds.has(t.thread_id));
        },
      );
      queryClient.setQueriesData(
        {
          queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
          exact: false,
        },
        (oldData: InfiniteThreadsData | undefined) =>
          filterInfiniteThreadsCache(
            oldData,
            (t) => !deletedThreadIds.has(t.thread_id),
          ),
      );
    },

    onSettled() {
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
      // 删除 a会话更改项目名单会话的成员(.
      // PROJECTS_QUERY_KEY, " 会话 ", id,.])。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}

export function useRenameThread() {
  const queryClient = useQueryClient();
  const apiClient = getAPIClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      title,
    }: {
      threadId: string;
      title: string;
    }) => {
      await apiClient.threads.updateState(threadId, {
        values: { title },
      });
    },
    async onSuccess(_, { threadId, title }) {
      const filters: QueryFilters[] = Object.values(
        getThreadSnapshotCacheFilters(threadId),
      );

      // 防止重命名前的快照请求恢复已过时的标题。
      await Promise.all(
        filters.map((filter) => queryClient.cancelQueries(filter)),
      );
      setThreadTitleInCaches(queryClient, threadId, title);
      for (const filter of filters) {
        void queryClient.invalidateQueries(filter);
      }
      // 项目页会话列表为 REST -形状，不包含在
      // setThreadTitleInCaches;其被如此更名为标题的无效更新。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}
