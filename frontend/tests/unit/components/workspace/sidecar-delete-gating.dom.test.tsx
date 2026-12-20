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
import type * as Uploads from "@/core/uploads";

// 使用内存中的工作台路径，避免组件触发真实页面跳转。
rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
}));

// 本组只验证权限变化时删除按钮的显示状态，不依赖模型服务或会话服务。
rs.mock("@/core/threads/hooks", () => ({
  useDeleteThread: () => ({ mutateAsync: rs.fn(), isPending: false }),
  useThreadStream: () => ({
    thread: { messages: [], values: { artifacts: [] }, isLoading: false },
    sendMessage: rs.fn(),
    isUploading: false,
    isHistoryLoading: false,
    hasMoreHistory: false,
    loadMoreHistory: rs.fn(),
  }),
}));

rs.mock("@/core/uploads", () => ({
  ...rs.requireActual<typeof Uploads>("@/core/uploads"),
  useUploadLimits: () => ({ data: undefined }),
}));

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

/** 选中一个已有侧边会话，确保权限是判断删除按钮可见性的唯一条件。 */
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
    // 保留同一个查询缓存，确认权限变化能让已显示的按钮立即消失。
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
