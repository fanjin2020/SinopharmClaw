"use client";

import { useParams, usePathname, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { SHOWCASE_ROUTE_PREFIX } from "@/core/threads/static-demo";
import { uuid } from "@/core/utils/uuid";

export const THREAD_CHAT_RESET_EVENT = "deer-flow:thread-chat-reset";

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

// 将“尚未铸造出任何身份”与“无项目新聊天”
// 的虚构身份区分开来(项目QQ null )。
const NEW_CHAT_SCOPE_UNSET = Symbol("deerflow.newChatScopeUnset");

export function useThreadChat() {
  const { thread_id: threadIdFromPath } = useParams<{ thread_id: string }>();
  const pathname = usePathname();
  // 使用已承诺的浏览器的渲染时间值 URL。下面的同步效果会
  // 有意监视被动路径名，所以客户端导航仍然会安排重置时间
  // window.location 是在制作过程中被扭曲的。
  const actualPathname =
    typeof window === "undefined" ? pathname : window.location.pathname;
  const isNewPath = actualPathname.endsWith("/new");
  const newThreadIdRef = useRef<string | null>(
    threadIdFromPath === "new" ? uuid() : null,
  );

  if (isNewPath && !newThreadIdRef.current) {
    newThreadIdRef.current = uuid();
  }

  const searchParams = useSearchParams();
  const [threadId, setThreadIdState] = useState(() => {
    return threadIdFromPath === "new"
      ? (newThreadIdRef.current ?? uuid())
      : threadIdFromPath;
  });

  const [isNewThreadState, setIsNewThreadState] = useState(
    () => threadIdFromPath === "new",
  );

  const resetToNewThread = useCallback(() => {
    const nextThreadId = uuid();
    newThreadIdRef.current = nextThreadId;
    setIsNewThreadState(true);
    setThreadIdState(nextThreadId);
  }, []);

  useEffect(() => {
    if (pathname.endsWith("/new")) {
      const nextThreadId = newThreadIdRef.current ?? uuid();
      newThreadIdRef.current = nextThreadId;
      setIsNewThreadState(true);
      setThreadIdState(nextThreadId);
      return;
    }
    newThreadIdRef.current = null;
    // 土著历史更新了犬科路径名，但保留了路线树，所以
    // useParams 仍然可能还原所刻的"新"值。 避免传入下
    // 游钩子 e.g. useStream,这会导致422.
    if (threadIdFromPath === "new") {
      return;
    }
    setIsNewThreadState(false);
    setThreadIdState(threadIdFromPath);
  }, [pathname, threadIdFromPath]);

  // 新建聊天器身份为入场范围(新聊天器的 `project`
  // 查询)而刻出。 侧栏"新聊天"链接可以不改
  // 变路径名而离开 `/new?project=…`
  // 平原 `/new`,因此上方的路径名同步保留了旧
  // 身份——在上个项目下可能已经预先创建，其飞行中提交
  // 。当项目范围发生变化，同时仍
  // 在新聊天路径上时，重新点火。
  const newChatScopeRef = useRef<string | null | symbol>(NEW_CHAT_SCOPE_UNSET);
  useEffect(() => {
    const project = isNewPath ? searchParams.get("project") : null;
    if (!isNewPath) {
      newChatScopeRef.current = NEW_CHAT_SCOPE_UNSET;
      return;
    }
    if (newChatScopeRef.current === project) {
      return;
    }
    const previousScope = newChatScopeRef.current;
    newChatScopeRef.current = project;
    if (previousScope === NEW_CHAT_SCOPE_UNSET) {
      return;
    }
    // 范围已改变( 项目已添加、 删除或互换): 旧身份属于先前的范围，
    // 因此分配一个新范围。 threadId 翻转还运行了按键在
    // `threadId` (composer goal 中止，
    // talk-profile setation epoc) 上的每个栅栏。
    const nextThreadId = uuid();
    newThreadIdRef.current = nextThreadId;
    setIsNewThreadState(true);
    setThreadIdState(nextThreadId);
  }, [isNewPath, pathname, searchParams]);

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

      // URL 替换由呼叫者的下一条路由器动作所
      // 拥有。这个钩子只重新设置了本地聊天状态，所
      // 以路由器状态和浏览器 URL 保持同步。
      resetToNewThread();
    };

    window.addEventListener(THREAD_CHAT_RESET_EVENT, handleReset);
    return () =>
      window.removeEventListener(THREAD_CHAT_RESET_EVENT, handleReset);
  }, [resetToNewThread, threadId, threadIdFromPath]);

  const setThreadId = useCallback((nextThreadId: string) => {
    newThreadIdRef.current = null;
    setThreadIdState(nextThreadId);
  }, []);

  const setIsNewThread = useCallback((nextIsNewThread: boolean) => {
    if (!nextIsNewThread) {
      newThreadIdRef.current = null;
    }
    setIsNewThreadState(nextIsNewThread);
  }, []);

  const isMock =
    actualPathname.startsWith(`${SHOWCASE_ROUTE_PREFIX}/`) ||
    searchParams.get("mock") === "true";
  return {
    threadId: isNewPath ? (newThreadIdRef.current ?? threadId) : threadId,
    setThreadId,
    isNewThread: isNewPath ? true : isNewThreadState,
    setIsNewThread,
    isMock,
  };
}
