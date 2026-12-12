import type { Message } from "@langchain/langgraph-sdk";
import { afterEach, beforeEach, describe, expect, it, rs } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import type { ButtonHTMLAttributes, PropsWithChildren } from "react";

import NewAgentPage from "@/app/workspace/agents/new/page";
import type { Agent } from "@/core/agents";
import { readAgentDraftMessage } from "@/core/agents/draft";
import { I18nContext } from "@/core/i18n/context";
import { zhCN } from "@/core/i18n/locales/zh-CN";

const mocks = rs.hoisted(() => ({
  createAgent: rs.fn(),
  getAgent: rs.fn(),
  sendMessage: rs.fn(),
  toastError: rs.fn(),
  push: rs.fn(),
  context: undefined as unknown,
  thread: { isLoading: false, messages: [] as Message[], values: {} },
}));

rs.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "author" } }),
}));
rs.mock("sonner", () => ({ toast: { error: mocks.toastError } }));
rs.mock("@/core/agents/api", () => ({
  ...rs.requireActual("@/core/agents/api"),
  getAgent: mocks.getAgent,
}));
rs.mock("@/core/agents/hooks", () => ({
  useCreateAgent: () => ({ mutateAsync: mocks.createAgent }),
}));
rs.mock("@/core/threads/hooks", () => ({
  useThreadStream: (options: { context: unknown }) => {
    mocks.context = options.context;
    return { thread: mocks.thread, sendMessage: mocks.sendMessage };
  },
}));
rs.mock("@/components/workspace/artifacts", () => ({
  ArtifactsProvider: ({ children }: PropsWithChildren) => <>{children}</>,
}));
rs.mock("@/components/workspace/agents/agent-assignment-dialog", () => ({
  AgentAssignmentDialog: ({ agent }: { agent: Agent }) => (
    <div role="dialog" aria-label={`分配 ${agent.display_name}`} />
  ),
}));
rs.mock("@/components/workspace/messages", () => ({
  MessageList: ({ messages }: { messages: Message[] }) => (
    <div>
      {messages.map(({ content }, index) => (
        <p key={index}>{typeof content === "string" ? content : null}</p>
      ))}
    </div>
  ),
}));
rs.mock("@/components/ai-elements/prompt-input", () => ({
  PromptInput: ({
    children,
    onSubmit,
  }: PropsWithChildren<{ onSubmit: (input: { text: string }) => void }>) => (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit({ text: "我想做一个人力报告助手" });
      }}
    >
      {children}
    </form>
  ),
  PromptInputTextarea: () => <textarea aria-label="设计对话" />,
  PromptInputFooter: ({ children }: PropsWithChildren) => <>{children}</>,
  PromptInputSubmit: ({
    disabled,
  }: ButtonHTMLAttributes<HTMLButtonElement>) => (
    <button disabled={disabled} type="submit">
      发送
    </button>
  ),
}));

const t = zhCN.agents;
const draft = {
  display_name: "人员分析助手",
  description: "分析人员流动",
  soul: "# 工作指令\n只分析获准查看的人员数据。",
};
const revised = {
  ...draft,
  display_name: "人员月报助手",
  soul: `${draft.soul}\n按月提供明细表。`,
};
const agent: Agent = {
  ...revised,
  name: "agent-saved",
  model: null,
  tool_groups: null,
  skills: null,
};
const human: Message = { type: "human", content: "设计人力助手" };

function reply(
  content: object,
  language = "agent-draft",
): Message & { content: string } {
  return {
    type: "ai",
    content: `已更新。\n\n\`\`\`${language}\n${JSON.stringify(content)}\n\`\`\``,
  };
}

function page() {
  return (
    <I18nContext.Provider
      value={{ locale: "zh-CN", setLocale: () => undefined, t: zhCN }}
    >
      <NewAgentPage />
    </I18nContext.Provider>
  );
}

async function preview() {
  fireEvent.click(screen.getByRole("button", { name: t.draftPreview }));
  return within(await screen.findByRole("dialog", { name: t.draftPreview }));
}

beforeEach(() => {
  mocks.createAgent.mockReset().mockResolvedValue(agent);
  mocks.getAgent.mockReset().mockRejectedValue(new Error("找不到智能体"));
  mocks.sendMessage.mockReset().mockResolvedValue(undefined);
  mocks.toastError.mockClear();
  mocks.push.mockClear();
  mocks.thread = { isLoading: false, messages: [], values: {} };
});

afterEach(cleanup);

describe("网页智能体对话创建", () => {
  it("退出创建页后不再读取旧智能体或显示过期提示", async () => {
    mocks.thread.messages = [human, reply(draft)];
    let rejectSave!: (reason: Error) => void;
    mocks.createAgent.mockReturnValueOnce(
      new Promise<Agent>((_, reject) => {
        rejectSave = reject;
      }),
    );
    const view = render(page());
    const review = await preview();
    fireEvent.click(review.getByRole("button", { name: t.draftConfirm }));
    view.unmount();
    await act(async () => rejectSave(new Error("旧请求已结束")));
    expect(mocks.getAgent).not.toHaveBeenCalled();
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it("直接询问用途并把用户的回答发给现有会话", async () => {
    render(page());
    expect(screen.getByText(t.draftOpening)).toBeTruthy();
    expect(mocks.sendMessage).not.toHaveBeenCalled();
    expect(mocks.context).toEqual({
      mode: "flash",
      is_bootstrap: true,
      bootstrap_draft: true,
    });
    await act(async () =>
      fireEvent.click(screen.getByRole("button", { name: "发送" })),
    );
    expect(mocks.sendMessage).toHaveBeenCalledWith(expect.any(String), {
      text: "我想做一个人力报告助手",
      files: [],
    });
    expect(screen.getByRole("button", { name: t.draftPreview })).toHaveProperty(
      "disabled",
      true,
    );
    expect(mocks.createAgent).not.toHaveBeenCalled();
  });

  it("对话回复缺少可预览配置时，可以请求整理当前草稿", async () => {
    mocks.thread.messages = [
      human,
      { type: "ai", content: "月报会包含统计口径。" },
    ];
    render(page());
    expect(screen.getByRole("button", { name: t.draftPreview })).toHaveProperty(
      "disabled",
      true,
    );
    await act(async () =>
      fireEvent.click(screen.getByRole("button", { name: t.draftGenerate })),
    );
    expect(mocks.sendMessage).toHaveBeenCalledWith(expect.any(String), {
      text: t.draftGenerateMessage,
      files: [],
    });
    expect(mocks.createAgent).not.toHaveBeenCalled();
  });

  it("只在用户确认时创建最新草稿，并阻止双击产生重复请求", async () => {
    mocks.thread.messages = [human, reply(draft)];
    const view = render(page());
    const first = await preview();
    expect(first.getByText(draft.display_name)).toBeTruthy();
    expect(screen.queryByText(/"display_name"/)).toBeNull();
    expect(mocks.createAgent).not.toHaveBeenCalled();
    fireEvent.click(first.getByRole("button", { name: t.draftKeepEditing }));

    const revision: Message = { type: "human", content: "请改为每月提供明细" };
    mocks.thread.messages = [human, reply(draft), revision];
    view.rerender(page());
    expect(screen.getByRole("button", { name: t.draftPreview })).toHaveProperty(
      "disabled",
      true,
    );

    mocks.thread.messages = [human, reply(draft), revision, reply(revised)];
    mocks.thread.isLoading = true;
    view.rerender(page());
    expect(screen.getByRole("button", { name: t.draftPreview })).toHaveProperty(
      "disabled",
      true,
    );
    mocks.thread.isLoading = false;
    view.rerender(page());
    const review = await preview();
    expect(review.getByText(revised.display_name)).toBeTruthy();
    expect(review.getByText(/按月提供明细表/)).toBeTruthy();

    let finishSave!: (value: Agent) => void;
    mocks.createAgent.mockReturnValueOnce(
      new Promise<Agent>((resolve) => {
        finishSave = resolve;
      }),
    );
    const confirm = review.getByRole("button", { name: t.draftConfirm });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(mocks.createAgent).toHaveBeenCalledExactlyOnceWith({
      name: expect.stringMatching(/^agent-/),
      ...revised,
    });
    expect(
      screen.queryByText(
        t.agentCreatedForName.replace("{name}", agent.display_name!),
      ),
    ).toBeNull();
    await act(async () => finishSave({ ...agent, can_assign: true }));
    expect(
      screen.getByText(
        t.agentCreatedForName.replace("{name}", agent.display_name!),
      ),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: t.startChatting }));
    expect(mocks.push).toHaveBeenCalledWith(
      `/workspace/agents/${agent.name}/chats/new`,
    );
    fireEvent.click(screen.getByRole("button", { name: t.assignment.action }));
    expect(
      screen.getByRole("dialog", { name: `分配 ${agent.display_name}` }),
    ).toBeTruthy();
  });

  it("提交响应丢失时核对已保存的配置，并且失败时可原样重试", async () => {
    mocks.thread.messages = [human, reply(revised, "json")];
    mocks.createAgent.mockRejectedValue(new Error("连接中断"));
    mocks.getAgent.mockResolvedValueOnce({ ...agent, soul: "不同的指令" });
    render(page());
    const review = await preview();
    await act(async () =>
      fireEvent.click(review.getByRole("button", { name: t.draftConfirm })),
    );
    expect(mocks.toastError).toHaveBeenCalledWith(t.agentSaveFailed);
    const request = mocks.createAgent.mock.calls[0]?.[0];
    mocks.getAgent.mockResolvedValueOnce({ ...agent, name: request.name });
    await act(async () =>
      fireEvent.click(review.getByRole("button", { name: t.draftConfirm })),
    );
    expect(mocks.createAgent).toHaveBeenNthCalledWith(2, request);
    expect(mocks.getAgent).toHaveBeenLastCalledWith(request.name);
    expect(screen.getByRole("status").textContent).toContain(
      revised.display_name,
    );
    expect(
      screen.queryByRole("button", { name: t.assignment.action }),
    ).toBeNull();
  });
});

describe("智能体草稿解析", () => {
  it("保留正常对话，拒绝不完整、有越权字段或不可见名称的草稿", () => {
    for (const content of [
      "正在起草\n```agent-draft\n{",
      reply({ ...draft, tool_groups: [] }).content,
      reply({ ...draft, display_name: "\u200b" }).content,
    ]) {
      expect(readAgentDraftMessage(content)).toMatchObject({
        draft: null,
        hasDraftBlock: true,
      });
    }
    const normal = '示例\n```json\n{"month":12}\n```';
    expect(readAgentDraftMessage(normal)).toEqual({
      text: normal,
      draft: null,
      hasDraftBlock: false,
    });
    expect(readAgentDraftMessage(reply(revised).content)).toEqual({
      text: "已更新。",
      draft: revised,
      hasDraftBlock: true,
    });
    expect(readAgentDraftMessage(JSON.stringify(revised))).toEqual({
      text: "",
      draft: revised,
      hasDraftBlock: true,
    });
    const multiline = JSON.stringify(revised)
      .replaceAll("\\n", "\n")
      .replace(/}$/, ",\n}");
    expect(readAgentDraftMessage(multiline).draft).toEqual(revised);
  });
});
