import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";

import { SidebarProvider } from "@/components/ui/sidebar";
import { ThreadSidebarItem } from "@/components/workspace/recent-chat-list";
import { ThreadDeleteDialogProvider } from "@/components/workspace/thread-delete-dialog";
import { AuthProvider } from "@/core/auth/AuthProvider";
import type { User } from "@/core/auth/types";
import { DEFAULT_LOCALE } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";

rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));

function makeUser(permissions: string[] | undefined): User {
  return {
    id: "user-1",
    email: "user@example.test",
    system_role: "user",
    ...(permissions === undefined ? {} : { permissions }),
  } as User;
}

function makeThread() {
  return {
    thread_id: "thread-1",
    title: "A thread",
    updated_at: "2026-01-01T00:00:00Z",
  } as never;
}

function renderItem(user: User): ReturnType<typeof render> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const tree: ReactNode = (
    <I18nProvider initialLocale={DEFAULT_LOCALE}>
      <QueryClientProvider client={queryClient}>
        <AuthProvider initialUser={user}>
          <SidebarProvider>
            <ThreadDeleteDialogProvider>
              <ThreadSidebarItem thread={makeThread()} isActive={false} />
            </ThreadDeleteDialogProvider>
          </SidebarProvider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nProvider>
  );
  return render(tree);
}

/** 打开行"更"的倒放——"删除"项目活在其中。
 * Radix触发器在指向下打开，而不是点击(在Happy-dom中验证). */
async function openRowMenu(): Promise<void> {
  const trigger = await screen.findByRole("button", { name: /more/i });
  fireEvent.pointerDown(trigger, { button: 0, pointerType: "mouse" });
  fireEvent.click(trigger);
}

afterEach(() => {
  rs.restoreAllMocks();
  cleanup();
});

describe("ThreadSidebarItem delete-menu gating (threads:delete)", () => {
  it("offers Delete for a role holding threads:delete", async () => {
    renderItem(makeUser(["threads:read", "threads:delete"]));
    await openRowMenu();
    expect(await screen.findByText("Delete")).not.toBeNull();
  });

  it("omits Delete for a role denied threads:delete, keeping the other menu actions", async () => {
    renderItem(makeUser(["threads:read"]));
    await openRowMenu();
    // 其他动作在捕食中幸存下来...
    expect(await screen.findByText("Rename")).not.toBeNull();
    // 重新命名时先锁定 waitFor, 以
    // 便菜单在声称缺席之前可以证明是打开的。
    await waitFor(() => {
      expect(screen.queryByText("Delete")).toBeNull();
    });
  });

  it("offers Delete for an unresolved permission list (pre-Phase-4 backend)", async () => {
    renderItem(makeUser(undefined));
    await openRowMenu();
    expect(await screen.findByText("Delete")).not.toBeNull();
  });
});
