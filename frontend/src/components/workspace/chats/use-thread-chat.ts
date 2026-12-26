"use client";

import { useParams, usePathname, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { SHOWCASE_ROUTE_PREFIX } from "@/core/threads/static-demo";
import { uuid } from "@/core/utils/uuid";

export const THREAD_CHAT_RESET_EVENT = "sinopharm:thread-chat-reset";

type ThreadChatResetDetail = {
  deletedThreadId: string;
  nextPath: string;
  force?: boolean;
};

export function resetThreadChatAfterDelete(detail: ThreadChatResetDetail) {
  if (typeof window === "undefined") {
    return;
  }
  window.dispatchEvent(
    new CustomEvent<ThreadChatResetDetail>(THREAD_CHAT_RESET_EVENT, {
      detail,
    }),
  );
}

export function useThreadChat() {
  const { thread_id: threadIdFromPath } = useParams<{ thread_id: string }>();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const actualPathname =
    typeof window === "undefined" ? pathname : window.location.pathname;
  const isNewPath = actualPathname.endsWith("/new");
  const project = isNewPath ? searchParams.get("project") : null;
  const [route, setRoute] = useState({
    pathname,
    threadIdFromPath,
    isNewPath,
    project,
  });
  const [threadId, setThreadIdState] = useState(() =>
    isNewPath || threadIdFromPath === "new" ? uuid() : threadIdFromPath,
  );
  const [isNewThreadState, setIsNewThreadState] = useState(isNewPath);
  const resetToNewThread = useCallback(() => {
    setThreadIdState(uuid());
    setIsNewThreadState(true);
  }, []);

  // 项目变化与进入新会话在子组件读取之前同步。原生历史切换时参数可能暂时仍为 new。
  if (
    route.pathname !== pathname ||
    route.threadIdFromPath !== threadIdFromPath ||
    route.isNewPath !== isNewPath ||
    route.project !== project
  ) {
    setRoute({ pathname, threadIdFromPath, isNewPath, project });
    if (isNewPath) {
      if (route.project !== project || (!route.isNewPath && !isNewThreadState))
        resetToNewThread();
    } else if (threadIdFromPath !== "new") {
      setIsNewThreadState(false);
      setThreadIdState(threadIdFromPath);
    }
  }

  useEffect(() => {
    const handleReset = (event: Event) => {
      const detail = (event as CustomEvent<ThreadChatResetDetail>).detail;
      if (!detail?.nextPath) {
        return;
      }

      const currentPathname = window.location.pathname;
      const isDeletingCurrentThread =
        detail.force === true ||
        detail.deletedThreadId === threadId ||
        detail.deletedThreadId === threadIdFromPath ||
        currentPathname.endsWith(`/${detail.deletedThreadId}`);

      if (!isDeletingCurrentThread) {
        return;
      }

      // URL 替换由调用方的下一条路由器动作所拥有。这个钩子只重新设置了本地聊天状态，所以路由器状态和浏览器 URL 保持同步。
      resetToNewThread();
    };

    window.addEventListener(THREAD_CHAT_RESET_EVENT, handleReset);
    return () =>
      window.removeEventListener(THREAD_CHAT_RESET_EVENT, handleReset);
  }, [resetToNewThread, threadId, threadIdFromPath]);

  const setThreadId = useCallback((next: string) => setThreadIdState(next), []);
  const setIsNewThread = useCallback(
    (next: boolean) => setIsNewThreadState(next),
    [],
  );
  const isMock =
    actualPathname.startsWith(`${SHOWCASE_ROUTE_PREFIX}/`) ||
    searchParams.get("mock") === "true";
  return {
    threadId,
    setThreadId,
    isNewThread: isNewPath ? true : isNewThreadState,
    setIsNewThread,
    isMock,
  };
}
