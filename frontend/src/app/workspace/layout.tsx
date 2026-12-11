import "katex/dist/katex.min.css";
import "streamdown/styles.css";

import { redirect } from "next/navigation";

import { GatewayOfflineFallback } from "@/components/workspace/gateway-offline-fallback";
import { WorkspaceLoginRedirect } from "@/components/workspace/workspace-login-redirect";
import { AuthProvider } from "@/core/auth/AuthProvider";
import { getServerSideUser } from "@/core/auth/server";
import { ACCOUNT_DISABLED_LOGIN_URL, assertNever } from "@/core/auth/types";
import { I18nProvider } from "@/core/i18n/context";
import { detectLocaleServer } from "@/core/i18n/server";

import { WorkspaceContent } from "./workspace-content";

export const dynamic = "force-dynamic";

export default async function WorkspaceLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  const locale = await detectLocaleServer();
  const result = await getServerSideUser();

  let content: React.ReactNode;

  switch (result.tag) {
    case "authenticated":
      content = (
        <AuthProvider initialUser={result.user}>
          <WorkspaceContent>{children}</WorkspaceContent>
        </AuthProvider>
      );
      break;
    case "needs_setup":
      redirect("/setup");
    case "system_setup_required":
      redirect("/setup");
    case "unauthenticated":
      // 不重定向( ): 排版不能读取请求 URL,
      // 因此浏览器将它所打开的页面带入 `next`。
      content = <WorkspaceLoginRedirect />;
      break;
    case "account_disabled":
      // 登录页面使得用户无法完成来自错误参数的
      // 禁用账户理由，而不是一个普通的登录形式。
      redirect(ACCOUNT_DISABLED_LOGIN_URL);
    case "gateway_unavailable":
      // GatewayOfflineFallback 供应了 AuthProvider;
      // WorkspaceContent 已经将旗子挂在了它的侧边栏布局
      // 内，所以 renderBanner 在这里停留 false 以避免双挂。
      content = (
        <GatewayOfflineFallback>
          <WorkspaceContent gatewayUnavailable>{children}</WorkspaceContent>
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
