import { afterEach, beforeEach, describe, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";

import { SidebarProvider } from "@/components/ui/sidebar";
import { ProjectsSection } from "@/components/workspace/projects-section";
import { ThreadDeleteDialogProvider } from "@/components/workspace/thread-delete-dialog";
import { AuthProvider } from "@/core/auth/AuthProvider";
import type { User } from "@/core/auth/types";
import { DEFAULT_LOCALE } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";
import { PROJECTS_QUERY_KEY, type Project } from "@/core/projects";
import { updateLocalSettings } from "@/core/settings/store";
import { INFINITE_THREADS_QUERY_KEY_PREFIX } from "@/core/threads/hooks";
import type { AgentThread } from "@/core/threads/types";
import { THREAD_PROJECT_METADATA_KEY } from "@/core/threads/utils";

rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));

const ACTIVE_PROJECT_ID = "project-active";
const ARCHIVED_PROJECT_ID = "project-archived";

function makeProject(
  id: string,
  name: string,
  status: Project["status"],
): Project {
  return {
    id,
    name,
    instructions: "",
    presentation: {},
    status,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-02T00:00:00Z",
  };
}

function makeThread(id: string, projectId: string): AgentThread {
  return {
    thread_id: id,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-02T00:00:00Z",
    status: "idle",
    metadata: { [THREAD_PROJECT_METADATA_KEY]: projectId },
    values: { title: `Chat in ${projectId}` },
  } as unknown as AgentThread;
}

const user = {
  id: "user-1",
  email: "user@example.test",
  system_role: "user",
} as User;

/**
 * 种子每个查询 `ProjectsSection`
 * 都以分组模式读取，因此该部分在不触摸网络的情况下从
 * 缓存中生成:项目列表和无存档的无穷会话搜索组分区。
 */
function renderGroupedSection(): ReturnType<typeof render> {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity },
      mutations: { retry: false },
    },
  });
  queryClient.setQueryData(
    [...PROJECTS_QUERY_KEY, { status: "active" }],
    [makeProject(ACTIVE_PROJECT_ID, "Active project", "active")],
  );
  queryClient.setQueryData(
    [...PROJECTS_QUERY_KEY, { status: "archived" }],
    [makeProject(ARCHIVED_PROJECT_ID, "Archived project", "archived")],
  );
  queryClient.setQueryData(
    [...INFINITE_THREADS_QUERY_KEY_PREFIX, { archived: false }],
    {
      pages: [
        {
          threads: [
            makeThread("thread-active", ACTIVE_PROJECT_ID),
            makeThread("thread-archived", ARCHIVED_PROJECT_ID),
          ],
          hiddenCount: 0,
          hasMore: false,
        },
      ],
      pageParams: [0],
    },
  );
  const tree: ReactNode = (
    <I18nProvider initialLocale={DEFAULT_LOCALE}>
      <QueryClientProvider client={queryClient}>
        <AuthProvider initialUser={user}>
          <SidebarProvider>
            <ThreadDeleteDialogProvider>
              <ProjectsSection />
            </ThreadDeleteDialogProvider>
          </SidebarProvider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nProvider>
  );
  return render(tree);
}

function menuOf(element: Element): HTMLElement | null {
  return element.closest<HTMLElement>('[data-sidebar="menu"]');
}

beforeEach(() => {
  updateLocalSettings("projectsDisplayMode", "grouped");
});

afterEach(() => {
  updateLocalSettings("projectsDisplayMode", "flat");
  rs.restoreAllMocks();
  cleanup();
});

describe("ProjectsSection grouped-mode nested menus", () => {
  // 幸福度没有布局引擎，因此回归被固定在类位: `SidebarMenu`
  // 默认为 `w-full`,而缩进 `ml-4`
  // 的菜单保持其比容器宽16px的尺寸——绝对位置的行kebab
  // `right-1`,然后降落到侧边栏外并被剪接。 每个
  // 缩进的菜单必须被 `w-full` 换为 `w-auto`.
  it("indents thread rows without overflowing the sidebar width", async () => {
    const { container } = renderGroupedSection();

    // 存档组开始倒闭。 扩展它， 使其双嵌入式
    // 菜单( 组 + 项目 +行) 挂载并检查。
    fireEvent.click(screen.getByRole("button", { name: "Archived" }));
    const kebabs = await screen.findAllByRole("button", { name: "More" });
    expect(kebabs).toHaveLength(2);

    for (const kebab of kebabs) {
      const menu = menuOf(kebab);
      expect(menu).not.toBeNull();
      expect(menu?.classList.contains("ml-4")).toBe(true);
      expect(menu?.classList.contains("w-auto")).toBe(true);
      expect(menu?.classList.contains("w-full")).toBe(false);
    }

    const menus = [
      ...container.querySelectorAll<HTMLElement>('[data-sidebar="menu"]'),
    ];
    const nestedMenus = menus.filter((menu) =>
      Boolean(menu.parentElement && menuOf(menu.parentElement)),
    );
    // 活动项目行，存档组，存档项目行。
    expect(nestedMenus).toHaveLength(3);
    for (const menu of nestedMenus) {
      expect(menu.classList.contains("w-auto")).toBe(true);
      expect(menu.classList.contains("w-full")).toBe(false);
    }

    // 最外侧菜单不缩入缩出并保持原始的全宽。
    const rootMenus = menus.filter((menu) => !nestedMenus.includes(menu));
    expect(rootMenus).toHaveLength(1);
    expect(rootMenus[0]?.classList.contains("w-full")).toBe(true);
  });
});
