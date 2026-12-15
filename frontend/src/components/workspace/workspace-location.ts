"use client";

import { useEffect, useSyncExternalStore } from "react";

import { useAuth } from "@/core/auth/AuthProvider";
import {
  canManageWorkspace,
  isAdministrationPath,
} from "@/core/auth/workspace-administration";

const fallback = "/workspace/chats/new";
const key = (id: string) => `sc:workspace-return:${id}`;

function validPath(path: string | null): path is string {
  return (
    !!path &&
    path.startsWith("/workspace/") &&
    !isAdministrationPath(path) &&
    !/[?#\\]/.test(path) &&
    new URL(path, "https://workspace.invalid").pathname === path
  );
}

// 仅记住当前标签页中本账号的站内路径，不保存设置参数、输入内容或外部地址。
export function useWorkspaceLocation(pathname: string) {
  const { user } = useAuth();
  useEffect(() => {
    if (!user || !canManageWorkspace(user) || !validPath(pathname)) return;
    try {
      sessionStorage.setItem(key(user.id), pathname);
    } catch {
      // 隐私模式下仍可通过默认入口返回。
    }
  }, [user, pathname]);
}

// 写入只发生在工作台，后台挂载期间路径不变。服务端渲染时使用安全的默认入口。
const subscribe = () => () => undefined;
export function useWorkspaceReturn(id: string | undefined) {
  return useSyncExternalStore(
    subscribe,
    () => {
      if (!id) return fallback;
      try {
        const path = sessionStorage.getItem(key(id));
        return validPath(path) ? path : fallback;
      } catch {
        return fallback;
      }
    },
    () => fallback,
  );
}
