"use client";

import {
  QueryClient,
  QueryClientProvider as TanStackQueryClientProvider,
} from "@tanstack/react-query";
import { useContext, useEffect, useState } from "react";

import { AuthQueryScopeContext } from "@/core/auth/query-scope";

export function QueryClientProvider({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const owner = useContext(AuthQueryScopeContext);
  // 已确认的登录不得在登录 POST 尚未完成时用旧的
  // cookie 开始新读取。 公共/ 未知的自动路线仍然在渲染。
  if (owner === null) return null;

  // 重新挂载消费者以及客户端，因此任何观察者/本地状
  // 态都无法保留旧账户的数据来进行新账户的首次渲染。
  return (
    <ScopedQueryClientProvider key={owner}>
      {children}
    </ScopedQueryClientProvider>
  );
}

function ScopedQueryClientProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const [queryClient] = useState(() => new QueryClient());
  useEffect(() => () => queryClient.clear(), [queryClient]);

  return (
    <TanStackQueryClientProvider client={queryClient}>
      {children}
    </TanStackQueryClientProvider>
  );
}
