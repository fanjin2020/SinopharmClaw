"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { buildLoginUrl, currentReturnPath } from "@/core/auth/types";

/**
 * 将一个签名的访客发送到登录页面，该页面为 `next`.
 *
 * 工作空间布局学习到服务器上缺少会话，但一个布局无法读取请求
 * URL,所以服务器在那里重定向会从通知中将用户所打开的页面
 * e.g. a `?task_id=` )接通的链接从通知中去掉。
 * 浏览器仍然有它。 `replace` 将这
 * 个空页保留在历史之外，就像服务器重定向那样。
 */
export function WorkspaceLoginRedirect() {
  const router = useRouter();

  useEffect(() => {
    router.replace(buildLoginUrl(currentReturnPath()));
  }, [router]);

  return null;
}
