import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect } from "react";
import { toast } from "sonner";

import {
  controlSubagentBatch,
  fetchSubagentBatchItemDetail,
  fetchSubagentBatchItems,
  fetchSubagentBatches,
  retrySubagentBatchItem,
} from "./api";
import { isActiveSubagentBatch } from "./types";

export const subagentBatchesKey = (threadId: string) =>
  ["subagent-batches", threadId] as const;
export const subagentBatchItemsKey = (threadId: string, batchId: string) =>
  [...subagentBatchesKey(threadId), batchId, "items"] as const;
export const subagentBatchItemDetailKey = (
  threadId: string,
  batchId: string,
  position: number,
) => [...subagentBatchItemsKey(threadId, batchId), position, "detail"] as const;
const SUBAGENT_BATCH_ITEMS_PAGE_SIZE = 100;

export function useSubagentBatches(
  threadId: string,
  options: { enabled?: boolean; polling?: boolean } = {},
) {
  return useQuery({
    queryKey: subagentBatchesKey(threadId),
    queryFn: () => fetchSubagentBatches(threadId),
    enabled: options.enabled !== false && Boolean(threadId),
    refetchInterval: (query) => {
      if (options.polling === false) return false;
      return query.state.data?.some(isActiveSubagentBatch) ? 2000 : 15000;
    },
    refetchIntervalInBackground: false,
  });
}

export function useSubagentBatchItems(
  threadId: string,
  batchId: string,
  options: { enabled?: boolean; polling?: boolean } = {},
) {
  return useInfiniteQuery({
    queryKey: subagentBatchItemsKey(threadId, batchId),
    queryFn: ({ pageParam }) =>
      fetchSubagentBatchItems(threadId, batchId, {
        offset: pageParam,
        limit: SUBAGENT_BATCH_ITEMS_PAGE_SIZE,
      }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) =>
      lastPage.length === SUBAGENT_BATCH_ITEMS_PAGE_SIZE
        ? allPages.reduce((total, page) => total + page.length, 0)
        : undefined,
    enabled: options.enabled !== false && Boolean(threadId) && Boolean(batchId),
    // React 查询会重新绘制每个装入的无限页面。 保留
    // 已绑定的首页的现场投票， 然后在用户加载更多后停止自动
    // 扇出。 窗口焦点/ 手动无效化仍然会刷新装入的页面。
    refetchInterval: (query) => {
      if (options.polling === false) return false;
      return (query.state.data?.pages.length ?? 0) <= 1 ? 3000 : false;
    },
    refetchIntervalInBackground: false,
  });
}

export function useSubagentBatchItemDetail(
  threadId: string,
  batchId: string,
  position: number | null,
  options: { enabled?: boolean; polling?: boolean; revision?: string } = {},
) {
  const queryClient = useQueryClient();
  useEffect(() => {
    if (position === null || options.revision === undefined) return;
    // 终端细节会停止投票，但另一个客户可以重新测试项目。
    // 压缩列表修改无效此缓存细节。 禁
    // 用对话框在重新打开前不会重新显示。
    void queryClient.invalidateQueries({
      queryKey: subagentBatchItemDetailKey(threadId, batchId, position),
      exact: true,
    });
  }, [queryClient, threadId, batchId, position, options.revision]);
  return useQuery({
    queryKey:
      position === null
        ? [...subagentBatchItemsKey(threadId, batchId), "detail", "closed"]
        : subagentBatchItemDetailKey(threadId, batchId, position),
    queryFn: () => fetchSubagentBatchItemDetail(threadId, batchId, position!),
    enabled:
      options.enabled !== false &&
      Boolean(threadId) &&
      Boolean(batchId) &&
      position !== null,
    refetchInterval: (query) => {
      if (options.polling === false) return false;
      const status = query.state.data?.status;
      return status && ["succeeded", "failed", "cancelled"].includes(status)
        ? false
        : 2000;
    },
    refetchIntervalInBackground: false,
  });
}

export function useControlSubagentBatch(threadId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      batchId,
      action,
    }: {
      batchId: string;
      action: "pause" | "resume" | "cancel";
    }) => controlSubagentBatch(threadId, batchId, action),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: subagentBatchesKey(threadId) }),
    onError: (error: Error) => toast.error(error.message),
  });
}

export function useRetrySubagentBatchItem(threadId: string, batchId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (itemId: string) =>
      retrySubagentBatchItem(threadId, batchId, itemId),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: subagentBatchesKey(threadId),
      });
      void queryClient.invalidateQueries({
        queryKey: subagentBatchItemsKey(threadId, batchId),
      });
    },
    onError: (error: Error) => toast.error(error.message),
  });
}
