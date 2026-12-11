import { afterEach, describe, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";

import { PromptInputProvider } from "@/components/ai-elements/prompt-input";
import { InputBox } from "@/components/workspace/input-box";
import { ThreadContext } from "@/components/workspace/messages/context";
import { AuthProvider } from "@/core/auth/AuthProvider";
import { DEFAULT_LOCALE } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";

rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
}));

// 作曲家的模型选择器与技能-建议对齐无关;
// 使反应-平滑+网络机械完全远离道。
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

// 服务器侧资源级过滤器 GET /api/skills 被
// filter_resources (主语"skill",.)过滤，是生成
// 一个被否定角色的空目录的。 Pin 作曲家的接线线与这个形状相对:
// useSkills 返回 [] 必须被降解为内
// 置的仅被降级， 永远不能被破损或完全废弃的目录。
rs.mock("@/core/skills/hooks", () => ({
  useSkills: () => ({
    skills: [],
    isLoading: false,
    error: null,
  }),
}));

function renderComposer() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const tree: ReactNode = (
    <I18nProvider initialLocale={DEFAULT_LOCALE}>
      <QueryClientProvider client={queryClient}>
        <AuthProvider
          initialUser={{
            id: "user-1",
            email: "user@example.test",
            system_role: "user",
            needs_setup: false,
            oauth_provider: null,
          }}
        >
          <ThreadContext.Provider
            value={{ thread: { messages: [] } as never, isMock: true }}
          >
            <PromptInputProvider>
              <InputBox
                threadId="thread-1"
                status="ready"
                context={{ mode: "flash" } as never}
              />
            </PromptInputProvider>
          </ThreadContext.Provider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nProvider>
  );
  return render(tree);
}

function getComposerTextarea(container: HTMLElement): HTMLTextAreaElement {
  const textarea = container.querySelector("textarea");
  if (!(textarea instanceof HTMLTextAreaElement)) {
    throw new Error("composer textarea not rendered");
  }
  return textarea;
}

function typeSlashQuery(
  container: HTMLElement,
  value: string,
): HTMLTextAreaElement {
  const textarea = getComposerTextarea(container);
  fireEvent.focus(textarea);
  fireEvent.change(textarea, { target: { value } });
  return textarea;
}

afterEach(() => {
  rs.restoreAllMocks();
  cleanup();
});

describe("InputBox command suggestions with an empty (denied) catalog", () => {
  it("offers the builtin commands when '/' is typed with zero visible skills", () => {
    const { container } = renderComposer();

    typeSlashQuery(container, "/");

    // 下放能活过空地目录，并给出了确切的内建命令 /goal,
    // /compact ——没有幽灵技能行，没有崩溃。
    const listbox = screen.getByRole("listbox", {
      name: "Command suggestions",
    });
    const options = Array.from(listbox.querySelectorAll('[role="option"]'));
    const names = options.map((option) => option.textContent ?? "");
    expect(names.some((name) => name.includes("/goal"))).toBe(true);
    expect(names.some((name) => name.includes("/compact"))).toBe(true);
    expect(names.every((name) => !name.includes("/data-analysis"))).toBe(true);
  });

  it("hides the dropdown when an empty catalog matches nothing more specifically", () => {
    const { container } = renderComposer();

    // 没有内建匹配"nosuch",目录为空，所以下放
    // 必须缺席——与今天的无相匹配的查询一样无声行为。
    typeSlashQuery(container, "/nosuch");

    expect(
      screen.queryByRole("listbox", { name: "Command suggestions" }),
    ).toBeNull();
  });
});
