import { useMutation, useQueryClient } from "@tanstack/react-query";

import { PROJECTS_QUERY_KEY } from "../projects/api";

import { patchThreadMetadata, type ThreadMetadataPatchResponse } from "./api";
import {
  INFINITE_THREADS_QUERY_KEY_PREFIX,
  setThreadMetadataInCaches,
} from "./hooks";
import { THREAD_ARCHIVED_METADATA_KEY } from "./utils";

export type ArchiveThreadVariables = {
  threadId: string;
  archived: boolean;
};

export type ArchiveThreadOptions = {
  onSuccess?: (
    data: ThreadMetadataPatchResponse,
    variables: ArchiveThreadVariables,
  ) => void;
  onError?: (error: Error, variables: ArchiveThreadVariables) => void;
};

export function useArchiveThread(options: ArchiveThreadOptions = {}) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ threadId, archived }: ArchiveThreadVariables) =>
      patchThreadMetadata(threadId, {
        [THREAD_ARCHIVED_METADATA_KEY]: archived,
      }),
    // 复召注册为变异级，不按 `mutate` 调用:
    // 由每架呼叫处理器在原行卸载后被丢弃
    // (存档聊天会留下副栏列表中空),而副
    // 栏列表在此前默默地失去了成功道克。
    async onSuccess(_response, { threadId, archived }) {
      // 写作之前的回复绝不能让旧状态复出
      await Promise.all([
        queryClient.cancelQueries({
          queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
        }),
        queryClient.cancelQueries({ queryKey: ["threads", "search"] }),
        queryClient.cancelQueries({
          queryKey: ["thread", "metadata", threadId],
        }),
      ]);
      setThreadMetadataInCaches(queryClient, threadId, {
        [THREAD_ARCHIVED_METADATA_KEY]: archived,
      });
      // 成员身份已更改， 因此在两种视图中丢弃旧的相抵。
      // 当前的对话快照会挂起， 并且其文件仍然可以访问。
      await Promise.all([
        queryClient.resetQueries({
          queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
        }),
        queryClient.invalidateQueries({ queryKey: ["threads", "search"] }),
        queryClient.invalidateQueries({
          queryKey: ["thread", "metadata", threadId],
        }),
        // 项目页自己的会话列表([. PROJECTS_QUERY_KEY,
        // "会话", id,.])随档
        // 案旗而改变会员。其他会话的变异(平，更名，删除，
        // 移动，停止)使这个前缀失效，所以档案也必须如此。
        queryClient.invalidateQueries({
          queryKey: [...PROJECTS_QUERY_KEY, "threads"],
        }),
      ]);
      options.onSuccess?.(_response, { threadId, archived });
    },
    onError: (error, variables) => {
      options.onError?.(error, variables);
    },
  });
}
