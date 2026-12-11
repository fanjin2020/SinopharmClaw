import { type ReactNode } from "react";

import { GatewayOfflineFallback } from "@/components/workspace/gateway-offline-fallback";
import { AuthDisabledContext, AuthProvider } from "@/core/auth/AuthProvider";
import { getServerSideUser } from "@/core/auth/server";
import { assertNever } from "@/core/auth/types";
import { I18nProvider } from "@/core/i18n/context";
import { detectLocaleServer } from "@/core/i18n/server";

export const dynamic = "force-dynamic";

export default async function AuthLayout({
  children,
}: {
  children: ReactNode;
}) {
  const locale = await detectLocaleServer();
  const result = await getServerSideUser();

  let content: ReactNode;

  switch (result.tag) {
    case "authenticated":
    // 已签名的会话使页面不在此重定向。 布局无法读取
    // searchParams, 因此从此布局重定向总是会下降
    // `next`, 后 SSO /auth/callback?
    // next=... 到达时会话新饼干。 每页都会发送一个已
    // 签名的用户到已验证的 `next` 上， 设置到工作区。
    case "needs_setup":
      content = (
        <AuthProvider initialUser={result.user}>{children}</AuthProvider>
      );
      break;
    case "system_setup_required":
    case "unauthenticated":
      content = <AuthProvider initialUser={null}>{children}</AuthProvider>;
      break;
    case "account_disabled":
      // 直接访问 /login,但暂停会议: SSR
      // 判决是唯一知道原因的地方(密码登录故意一
      // 般回答),所以通过上下文将其转到页面上，而
      // 不是丢弃。布局不能读取 searchParams,
      // 因此这里也没有一个参数保护的重定向。
      // 无条件重定向到同一个登录 URL 会循环。
      content = (
        <AuthProvider initialUser={null}>
          <AuthDisabledContext.Provider value={true}>
            {children}
          </AuthDisabledContext.Provider>
        </AuthProvider>
      );
      break;
    case "gateway_unavailable":
      // 认证页没有自己的旗帜，所以请在这里制作一个。 回退'
      // s AuthProvider 替换赤色的 -HTML
      // 分支，以前将用户锁出，而没有任何登录/重试能力。
      content = (
        <GatewayOfflineFallback renderBanner>
          <div className="flex h-screen flex-col items-center justify-center gap-4">
            <p className="text-muted-foreground">
              Service temporarily unavailable.
            </p>
          </div>
        </GatewayOfflineFallback>
      );
      break;
    case "config_error":
      throw new Error(result.message);
    default:
      assertNever(result);
  }

  return <I18nProvider initialLocale={locale}>{content}</I18nProvider>;
}
