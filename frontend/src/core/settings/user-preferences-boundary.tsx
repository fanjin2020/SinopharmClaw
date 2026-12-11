"use client";

import { useEffect, useLayoutEffect, useState, type ReactNode } from "react";

import { useAuth } from "@/core/auth/AuthProvider";
import { isStaticWebsiteOnly } from "@/core/static-mode";

import { startUserPreferences } from "./user-preferences";

const useClientLayoutEffect =
  typeof window === "undefined" ? useEffect : useLayoutEffect;

export function UserPreferencesBoundary({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const owner =
    !isStaticWebsiteOnly() && user?.id !== "default" ? user?.id : undefined;
  // SSR 和初始水合会与设置商店的安全服务器快照
  // 产生相同的工作空间。 画出前初始化浏览器缓存。
  const [activeOwner, setActiveOwner] = useState(owner);
  useClientLayoutEffect(() => {
    const stop = owner ? startUserPreferences(owner) : undefined;
    setActiveOwner(owner);
    return stop;
  }, [owner]);
  // 只有门后的一个账户开关，将旧所有者的设置
  // 从新所有者的消费者中保留到新缓存被激活。
  if (owner !== activeOwner) return null;
  return children;
}
