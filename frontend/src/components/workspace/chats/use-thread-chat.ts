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
  // Next 导航提交时，浏览器地址栏可能仍显示上一个会话。
  // 用路由快照判断是否进入新会话，避免跳转只更新地址却保留旧消息。
  const isNewPath = pathname.endsWith("/new");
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
      // 不同助手的新会话路由均以 new 结尾，也须更换会话编号。
      if (route.project !== project || route.pathname !== pathname) {
        resetToNewThread();
      }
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

      // 调用方负责替换 URL，这里只复位被删除会话的本地状态。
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
    pathname.startsWith(`${SHOWCASE_ROUTE_PREFIX}/`) ||
    searchParams.get("mock") === "true";
  return {
    threadId,
    setThreadId,
    isNewThread: isNewPath ? true : isNewThreadState,
    setIsNewThread,
    isMock,
  };
}
