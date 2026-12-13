"use client";

import { AuthProvider } from "@/core/auth/AuthProvider";

import { GatewayOfflineBanner } from "./gateway-offline-banner";

interface GatewayOfflineFallbackProps {
  /**
   * 当 true, 此组件会成为自己的旗帜。 工作空间布局将
   * 它设置为 false, 因为 WorkspaceContent
   * 已经将旗帜挂在了它的侧边栏布局中。 (auth)
   * 布局将它设置为 true, 因为其平地子组件没有自己的旗帜。
   */
  renderBanner?: boolean;
  children?: React.ReactNode;
}

/**
 * 共享回退，由工作空间和(自动)布局显示，服务器侧方的认证探测器无法
 * 到达网关。 将孩子们用 AuthProvider 包住，因此横幅的
 * 探测器/登出/刷新钩子工作——修复了 `(auth)/layout.tsx`
 * 锁，其中赤裸的静态 HTML 有 AuthProvider
 * / QueryClientProvider,用户无法恢复。
 * 无需手动重新装入。
 */
export function GatewayOfflineFallback({
  renderBanner = false,
  children,
}: GatewayOfflineFallbackProps) {
  return (
    <AuthProvider initialUser={null} initialAuthUnknown>
      {renderBanner && <GatewayOfflineBanner gatewayUnavailable />}
      {children}
    </AuthProvider>
  );
}
