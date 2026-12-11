"use client";

import { notifyManager, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useSyncExternalStore } from "react";

import { cachedThreadUnread, useMarkThreadRead } from "@/core/threads/activity";

/**
 * 保持公开对话。标记 `threadId` 读取(通过
 * `useMarkThreadRead`,所以每个触发器是已防抖，并且是一
 * 个不公开的，而缓存 `unread` 是 `false` ):
 * - (一) 装入会话后 `enabled`;
 * - 当它缓存 `unread` 在打开时翻到 `true` 时(
 *   民意测验看到它中预定运行的改变，或者另一个设备的状态到达);
 * - 当标签再次可见时。
 *
 * 返回 `markRead` 聊天本身的触发器
 * (此会话中的一流完成，或一个合并运行结束).
 */
export function useMarkOpenThreadRead(
  threadId: string | null | undefined,
  { enabled }: { enabled: boolean },
): () => void {
  const queryClient = useQueryClient();
  const activeThreadId = enabled && threadId ? threadId : null;
  const markRead = useMarkThreadRead(activeThreadId);

  // 类似 TanStack 自己的
  // `useIsFetching`:在另一部件生成(观察楼
  // 的查询)时，每批一次，在完成后发送缓存事件。
  const subscribe = useCallback(
    (onChange: () => void) =>
      queryClient.getQueryCache().subscribe(notifyManager.batchCalls(onChange)),
    [queryClient],
  );
  const cachedUnread = useSyncExternalStore(
    subscribe,
    () =>
      activeThreadId === null
        ? undefined
        : cachedThreadUnread(queryClient, activeThreadId),
    () => undefined,
  );

  useEffect(() => {
    if (activeThreadId === null || cachedUnread === false) {
      return;
    }
    markRead();
  }, [activeThreadId, cachedUnread, markRead]);

  useEffect(() => {
    if (activeThreadId === null) {
      return;
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        markRead();
      }
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () =>
      document.removeEventListener("visibilitychange", onVisibilityChange);
  }, [activeThreadId, markRead]);

  return markRead;
}
