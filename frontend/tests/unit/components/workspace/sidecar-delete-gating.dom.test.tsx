import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { useEffect, type ReactNode } from "react";

import { ThreadContext } from "@/components/workspace/messages/context";
import {
  SidecarProvider,
  useSidecar,
} from "@/components/workspace/sidecar/context";
import { SidecarPanel } from "@/components/workspace/sidecar/sidecar-panel";
import { AuthProvider, useAuth } from "@/core/auth/AuthProvider";
import type { User } from "@/core/auth/types";
import { DEFAULT_LOCALE } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";

// AuthProvider 和面板都伸入下一个/导航。保持它惰
// 性，处于幸福状态(banner-test system)下。
rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
}));

// 面板的模型列表与删除-按钮取出格
// 无关。使反应-克热机械完全远离。
rs.mock("@/core/models/hooks", () => ({
  useModels: () => ({
    models: [],
    tokenUsageEnabled: false,
    isLoading: false,
    isFetching: false,
    error: null,
    refetch: rs.fn(),
  }),
}));

function makeUser(permissions: string[] | null | undefined): User {
  return {
    id: "user-1",
    email: "user@example.test",
    system_role: "user",
    needs_setup: false,
    oauth_provider: null,
    ...(permissions === undefined ? {} : { permissions }),
  } as User;
}

/** 设置提供方's sidecarThreadId,所以面
 * 板开关脱离了它的空状态——删除按钮只为活取侧车服务会话。 */
function SidecarThreadProbe() {
  const sidecar = useSidecar();
  useEffect(() => {
    sidecar.setSidecarThreadId("sidecar-thread-1");
  }, [sidecar]);
  return null;
}

/** 通过认证上下文替换已认证的用户。 */
function FlipUserProbe({ to }: { to: User }) {
  const { applyUser } = useAuth();
  useEffect(() => {
    applyUser(to);
  }, [applyUser, to]);
  return null;
}

function buildTree(
  initialUser: User,
  {
    withFlip = false,
    flipTo = makeUser(["threads:read"]),
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    }),
  } = {},
): ReactNode {
  return (
    <I18nProvider initialLocale={DEFAULT_LOCALE}>
      <QueryClientProvider client={queryClient}>
        <AuthProvider initialUser={initialUser}>
          {withFlip && <FlipUserProbe to={flipTo} />}
          <ThreadContext.Provider
            value={{ thread: { messages: [] } as never, isMock: true }}
          >
            <SidecarProvider
              parentThreadId="parent-1"
              isMock
              context={{ thread_id: "parent-1" } as never}
            >
              <SidecarThreadProbe />
              <SidecarPanel />
            </SidecarProvider>
          </ThreadContext.Provider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nProvider>
  );
}

afterEach(() => {
  rs.restoreAllMocks();
  cleanup();
});

describe("SidecarPanel delete-button permission gating", () => {
  it("renders the delete button for a role holding threads:delete", async () => {
    render(buildTree(makeUser(["threads:read", "threads:delete"])));
    expect(await screen.findByTestId("sidecar-delete-button")).not.toBeNull();
  });

  it("keeps the delete button for an unresolved permission list (pre-Phase-4 backend)", async () => {
    render(buildTree(makeUser(undefined)));
    expect(await screen.findByTestId("sidecar-delete-button")).not.toBeNull();
  });

  it("hides the delete button once the resolved list denies threads:delete", async () => {
    // 先在出现时锁定，再翻转仅保存的许可列表——然后
    // 失踪被证明是由地标导致的，而不是由侧车服务会话
    // 永不上升。 共享 queryClient 保留
    // 了重置后更新a true 而不是提供方再上架。
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    const { rerender } = render(
      buildTree(makeUser(["threads:delete"]), { queryClient }),
    );
    expect(await screen.findByTestId("sidecar-delete-button")).not.toBeNull();

    rerender(
      buildTree(makeUser(["threads:delete"]), {
        withFlip: true,
        flipTo: makeUser(["threads:read"]),
        queryClient,
      }),
    );

    await waitFor(() => {
      expect(screen.queryByTestId("sidecar-delete-button")).toBeNull();
    });
  });
});
