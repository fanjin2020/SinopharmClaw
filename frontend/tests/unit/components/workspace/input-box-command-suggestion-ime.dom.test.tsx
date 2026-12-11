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
import { COMPOSITION_CONFIRM_ENTER_MS } from "@/lib/ime";

rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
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

rs.mock("@/core/skills/hooks", () => ({
  useSkills: () => ({
    skills: [
      {
        name: "research",
        description: "Research a topic",
        category: "general",
        license: "MIT",
        enabled: true,
        editable: false,
      },
    ],
    isLoading: false,
    error: null,
  }),
}));

// 每次测试都得到自己的会话id:作曲者坚持用已防抖一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(
// 一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一(一)一)
// 一(一)一(一)一(一)一(一)一(一)一(一)一)一(一)一(一)一(一)一)一(一)一(一)一)一(一)一(一
function renderComposer(threadId: string) {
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
                threadId={threadId}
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

/** 聚焦作曲家并输入一个打开目录的领先斜线查询。 */
function openCommandCatalog(container: HTMLElement): HTMLTextAreaElement {
  const textarea = container.querySelector("textarea");
  if (!(textarea instanceof HTMLTextAreaElement)) {
    throw new Error("composer textarea not rendered");
  }
  fireEvent.focus(textarea);
  fireEvent.change(textarea, { target: { value: "/go" } });
  screen.getByRole("listbox", { name: "Command suggestions" });
  return textarea;
}

afterEach(() => {
  rs.restoreAllMocks();
  window.sessionStorage.clear();
  cleanup();
});

describe("InputBox command suggestion IME handling", () => {
  it("leaves Enter to the IME candidate window while the catalog is open", () => {
    const { container } = renderComposer("thread-ime-composing");
    const textarea = openCommandCatalog(container);

    // 229是 keyCode 浏览器报告一个活性
    // IME 成分所消耗的按键下。目录中不得声称。
    fireEvent.keyDown(textarea, { key: "Enter", keyCode: 229 });

    expect(screen.queryByRole("button", { name: "Remove skill" })).toBeNull();
    expect(textarea.value).toBe("/go");
  });

  it("does not apply a suggestion for the Enter that follows compositionend", () => {
    const { container } = renderComposer("thread-ime-composition-end");
    const textarea = openCommandCatalog(container);

    // Safari 报告在组成后确认 Enter, 既不是
    // isComposing 也无 keyCode 229套已经准备好了
    fireEvent.compositionEnd(textarea);
    fireEvent.keyDown(textarea, { key: "Enter", keyCode: 13 });

    expect(screen.queryByRole("button", { name: "Remove skill" })).toBeNull();
    expect(textarea.value).toBe("/go");
  });

  it("still selects the highlighted command once the confirm window has passed", () => {
    const { container } = renderComposer("thread-ime-after-window");
    const textarea = openCommandCatalog(container);
    const endedAt = Date.now();
    const now = rs.spyOn(Date, "now");
    now.mockReturnValue(endedAt);
    fireEvent.compositionEnd(textarea);
    now.mockReturnValue(endedAt + COMPOSITION_CONFIRM_ENTER_MS);

    fireEvent.keyDown(textarea, { key: "Enter", keyCode: 13 });

    expect(textarea.value).toBe("/goal ");
  });

  it("still selects the highlighted command on a plain Enter", () => {
    const { container } = renderComposer("thread-plain-enter");
    const textarea = openCommandCatalog(container);

    fireEvent.keyDown(textarea, { key: "Enter" });

    expect(textarea.value).toBe("/goal ");
  });
});
