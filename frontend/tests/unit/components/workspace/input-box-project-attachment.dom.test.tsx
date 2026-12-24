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

import { PromptInputProvider } from "@/components/ai-elements/prompt-input";
import type { PromptInputMessage } from "@/components/ai-elements/prompt-input";
import {
  InputBox,
  type InputBoxSubmitOptions,
} from "@/components/workspace/input-box";
import { ThreadContext } from "@/components/workspace/messages/context";
import { AuthProvider } from "@/core/auth/AuthProvider";
import { DEFAULT_LOCALE } from "@/core/i18n";
import { I18nProvider } from "@/core/i18n/context";
import {
  readProjectAttachments,
  stageProjectAttachment,
} from "@/core/projects/composer-attach";
import type { AttachProjectDocumentResult } from "@/core/projects/types";
import {
  buildComposerDraftKey,
  getSessionComposerDraftStorage,
  readComposerDraft,
  writeComposerDraft,
} from "@/core/threads/composer-draft";

// Exercise the ordinary send path offline, without a follow-up or routing card.
rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: async () => null,
}));

rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
  useSearchParams: () => new URLSearchParams(),
}));

// 作曲家的模型选择器与提交"地标"无
// 关。使反应-克热+网络机械完全远离。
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

const ATTACHMENT: AttachProjectDocumentResult = {
  filename: "roadmap.md",
  size_bytes: 2048,
  virtual_path: "/mnt/user-data/uploads/roadmap.md",
  artifact_url:
    "/api/threads/thread-1/artifacts/mnt/user-data/uploads/roadmap.md",
};

const STAGED_FILE = {
  filename: "roadmap.md",
  size: 2048,
  path: "/mnt/user-data/uploads/roadmap.md",
  status: "uploaded",
};

const OTHER_ATTACHMENT: AttachProjectDocumentResult = {
  filename: "notes.txt",
  size_bytes: 128,
  virtual_path: "/mnt/user-data/uploads/notes.txt",
  artifact_url:
    "/api/threads/thread-1/artifacts/mnt/user-data/uploads/notes.txt",
};

const OTHER_STAGED_FILE = {
  filename: "notes.txt",
  size: 128,
  path: "/mnt/user-data/uploads/notes.txt",
  status: "uploaded",
};

type SubmitSpy = ReturnType<typeof rs.fn>;

function renderComposer({ onSubmit }: { onSubmit: SubmitSpy }) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const tree = (onSubmitProp: SubmitSpy, threadId = "thread-1"): ReactNode => (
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
                onSubmit={onSubmitProp}
              />
            </PromptInputProvider>
          </ThreadContext.Provider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nProvider>
  );
  const rendered = render(tree(onSubmit));
  return {
    ...rendered,
    switchThread: (threadId: string) =>
      rendered.rerender(tree(onSubmit, threadId)),
  };
}

function getSubmitButton(container: HTMLElement): HTMLButtonElement {
  const button = container.querySelector('button[type="submit"]');
  if (!(button instanceof HTMLButtonElement)) {
    throw new Error("submit button not rendered");
  }
  return button;
}

function lastSubmit(onSubmit: SubmitSpy): {
  message: PromptInputMessage;
  options: InputBoxSubmitOptions | undefined;
} {
  const [message, options] = onSubmit.mock.calls.at(-1) as [
    PromptInputMessage,
    InputBoxSubmitOptions?,
  ];
  return { message, options };
}

afterEach(() => {
  rs.restoreAllMocks();
  cleanup();
  window.sessionStorage.clear();
});

describe("InputBox staged project attachments", () => {
  it("submits an attachment-only message instead of reading it as empty", async () => {
    stageProjectAttachment("thread-1", ATTACHMENT);
    const onSubmit = rs.fn();
    const { container } = renderComposer({ onSubmit });

    // 舞台芯片从挂载的会话存储处应用。
    await screen.findByTestId("project-attachment-chip");
    fireEvent.click(getSubmitButton(container));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const { message, options } = lastSubmit(onSubmit);
    expect(message.text).toBe("");
    expect(options?.additionalKwargs?.files).toEqual([STAGED_FILE]);
  });

  it("does not intercept /goal while an attach chip is present", async () => {
    stageProjectAttachment("thread-1", ATTACHMENT);
    const onSubmit = rs.fn();
    const { container } = renderComposer({ onSubmit });

    await screen.findByTestId("project-attachment-chip");
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "/goal check this" },
    });
    fireEvent.click(getSubmitButton(container));

    // 这条线作为普通信息 WITH 出出，
    // 附件——目标截取会剥去 " /goal
    // " 前缀并丢弃了所上演的文件。
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const { message, options } = lastSubmit(onSubmit);
    expect(message.text).toBe("/goal check this");
    expect(options?.additionalKwargs?.files).toEqual([STAGED_FILE]);
  });

  it("keeps plain text-only and truly-empty submit behavior unchanged", async () => {
    const onSubmit = rs.fn();
    const { container } = renderComposer({ onSubmit });

    // 没有已分阶段的附件， 空文本: 没有提交。
    fireEvent.click(getSubmitButton(container));
    await waitFor(() =>
      expect(screen.queryByTestId("project-attachment-chip")).toBeNull(),
    );
    expect(onSubmit).not.toHaveBeenCalled();

    // 完整文本提交时未附加已处理的文件。
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "hello" },
    });
    fireEvent.click(getSubmitButton(container));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const { message, options } = lastSubmit(onSubmit);
    expect(message.text).toBe("hello");
    expect(options?.additionalKwargs).toBeUndefined();
  });

  it("submits every pending shelf attachment when several were staged across a navigation", async () => {
    // 附加第一个文档并导航离开可以解载作曲
    // 者。工程页面将第二个文档附加在同一待处
    // 理列表上。两者都必须到达下一个消息。
    stageProjectAttachment("thread-1", ATTACHMENT);
    stageProjectAttachment("thread-1", OTHER_ATTACHMENT);
    const onSubmit = rs.fn();
    const { container } = renderComposer({ onSubmit });

    await waitFor(() =>
      expect(screen.getAllByTestId("project-attachment-chip")).toHaveLength(2),
    );
    fireEvent.click(getSubmitButton(container));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const { options } = lastSubmit(onSubmit);
    expect(options?.additionalKwargs?.files).toEqual([
      STAGED_FILE,
      OTHER_STAGED_FILE,
    ]);
  });

  it("keeps a removed chip removed across a remount", async () => {
    stageProjectAttachment("thread-1", ATTACHMENT);
    stageProjectAttachment("thread-1", OTHER_ATTACHMENT);
    const onSubmit = rs.fn();
    const first = renderComposer({ onSubmit });

    await waitFor(() =>
      expect(screen.getAllByTestId("project-attachment-chip")).toHaveLength(2),
    );
    const [firstRemoveButton] = screen.getAllByLabelText(
      "Remove attached document",
    );
    if (!firstRemoveButton) {
      throw new Error("remove button not rendered");
    }
    fireEvent.click(firstRemoveButton);
    await waitFor(() =>
      expect(screen.getAllByTestId("project-attachment-chip")).toHaveLength(1),
    );

    first.unmount();
    const second = renderComposer({ onSubmit });
    await waitFor(() =>
      expect(screen.getAllByTestId("project-attachment-chip")).toHaveLength(1),
    );
    expect(screen.getByText(OTHER_ATTACHMENT.filename)).toBeTruthy();
    second.unmount();
  });

  it("resets the staged count after a sent message clears the chip", async () => {
    stageProjectAttachment("thread-1", ATTACHMENT);
    const onSubmit: SubmitSpy = rs.fn(
      (_message: unknown, options?: InputBoxSubmitOptions) => {
        options?.onSent?.();
      },
    );
    const { container } = renderComposer({ onSubmit });

    await screen.findByTestId("project-attachment-chip");
    fireEvent.click(getSubmitButton(container));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));

    // onSent 清除了已上演的附
    // 加。第二次空提交是再次无操作。
    await waitFor(() =>
      expect(screen.queryByTestId("project-attachment-chip")).toBeNull(),
    );
    fireEvent.click(getSubmitButton(container));
    await waitFor(() =>
      expect(screen.queryByTestId("project-attachment-chip")).toBeNull(),
    );
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("retires only the sending thread's state when its upload finishes after a thread switch", async () => {
    stageProjectAttachment("thread-1", ATTACHMENT);
    stageProjectAttachment("thread-2", OTHER_ATTACHMENT);
    let dispatched!: () => void;
    const onSubmit: SubmitSpy = rs.fn(
      (_message: unknown, options?: InputBoxSubmitOptions) => {
        // 保持发送的开放， 如附件上传，
        // 并报告它只是稍后发送的。
        dispatched = () => options?.onSent?.();
        return new Promise<void>(() => undefined);
      },
    );
    const { container, switchThread } = renderComposer({ onSubmit });
    await screen.findByTestId("project-attachment-chip");
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "summarize it" },
    });
    await new Promise((resolve) => setTimeout(resolve, 400));
    const sendingDraftKey = buildComposerDraftKey({
      userId: "user-1",
      threadId: "thread-1",
    });
    const storage = window.sessionStorage;
    expect(readComposerDraft(storage, sendingDraftKey)?.text).toBe(
      "summarize it",
    );
    fireEvent.click(getSubmitButton(container));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));

    switchThread("thread-2");
    await screen.findByText(OTHER_ATTACHMENT.filename);
    dispatched();

    // 作曲家现在显示线条-2:其所出演的芯片活了下来，而
    // 所发会话所出被坚持的草稿和所出演的附着则已经退役。
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.getAllByTestId("project-attachment-chip")).toHaveLength(1);
    expect(screen.getByText(OTHER_ATTACHMENT.filename)).toBeTruthy();
    expect(readProjectAttachments("thread-2")).toEqual([OTHER_ATTACHMENT]);
    expect(readProjectAttachments("thread-1")).toEqual([]);
    expect(readComposerDraft(storage, sendingDraftKey)).toBeNull();
  });

  it("keeps a replacement draft saved under the same key after an unmounted composer's send is dispatched", async () => {
    let dispatched!: () => void;
    const onSubmit: SubmitSpy = rs.fn(
      (_message: unknown, options?: InputBoxSubmitOptions) => {
        dispatched = () => options?.onSent?.();
        return new Promise<void>(() => undefined);
      },
    );
    const { container, unmount } = renderComposer({ onSubmit });
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "first question" },
    });
    fireEvent.click(getSubmitButton(container));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));

    // 中途退出保留了待决的草稿，所以失败的发
    // 件可以重新试。后期为同键作曲者再自省。
    unmount();
    const draftKey = buildComposerDraftKey({
      userId: "user-1",
      threadId: "thread-1",
    });
    const storage = getSessionComposerDraftStorage();
    expect(readComposerDraft(storage, draftKey)?.text).toBe("first question");
    writeComposerDraft(storage, draftKey, {
      text: "a different question",
      skillName: null,
    });
    dispatched();

    expect(readComposerDraft(storage, draftKey)?.text).toBe(
      "a different question",
    );
  });

  it("retires an unmounted composer's sent draft once its send is dispatched", async () => {
    let dispatched!: () => void;
    const onSubmit: SubmitSpy = rs.fn(
      (_message: unknown, options?: InputBoxSubmitOptions) => {
        dispatched = () => options?.onSent?.();
        return new Promise<void>(() => undefined);
      },
    );
    const { container, unmount } = renderComposer({ onSubmit });
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "first question" },
    });
    fireEvent.click(getSubmitButton(container));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));

    unmount();
    const draftKey = buildComposerDraftKey({
      userId: "user-1",
      threadId: "thread-1",
    });
    const storage = getSessionComposerDraftStorage();
    expect(readComposerDraft(storage, draftKey)?.text).toBe("first question");
    dispatched();

    expect(readComposerDraft(storage, draftKey)).toBeNull();
  });

  it.each(["switches threads", "unmounts"] as const)(
    "keeps a document staged during the upload after the composer %s",
    async (leave) => {
      stageProjectAttachment("thread-1", ATTACHMENT);
      let dispatched!: () => void;
      const onSubmit: SubmitSpy = rs.fn(
        (_message: unknown, options?: InputBoxSubmitOptions) => {
          dispatched = () => options?.onSent?.();
          return new Promise<void>(() => undefined);
        },
      );
      const { container, switchThread, unmount } = renderComposer({
        onSubmit,
      });
      await screen.findByTestId("project-attachment-chip");
      fireEvent.click(getSubmitButton(container));
      await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));

      if (leave === "unmounts") {
        unmount();
      } else {
        switchThread("thread-2");
      }
      // 在项目页面上附上，而第一个发送仍然上传;
      // 发送无法携带，所以下一个信息必须。
      stageProjectAttachment("thread-1", OTHER_ATTACHMENT);
      dispatched();

      expect(readProjectAttachments("thread-1")).toEqual([OTHER_ATTACHMENT]);
    },
  );
});
