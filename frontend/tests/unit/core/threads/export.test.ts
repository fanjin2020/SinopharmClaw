import type { Message } from "@langchain/langgraph-sdk";
import { describe, expect, it } from "@rstest/core";

import {
  formatThreadAsJSON,
  formatThreadAsMarkdown,
} from "@/core/threads/export";
import type { AgentThread } from "@/core/threads/types";

// bytedance/deer-flow issue #3107 BUG
// -006:聊天导出路径绕过 UI -层隐藏消息过滤和出自推理内容，
// 工具调用，以及任何其他"内部"请求数据，仿佛是用户记录的一部分。

function makeThread(): AgentThread {
  return {
    thread_id: "thread-1",
    created_at: "2026-05-21T00:00:00Z",
    updated_at: "2026-05-21T00:00:00Z",
    metadata: { title: "Demo thread" },
    status: "idle",
    values: { messages: [] },
  } as unknown as AgentThread;
}

function human(content: string, extra: Partial<Message> = {}): Message {
  return {
    id: `h-${content}`,
    type: "human",
    content,
    ...extra,
  } as Message;
}

function ai(
  content: string,
  extra: Partial<Message> & { tool_calls?: unknown } = {},
): Message {
  return {
    id: `a-${content}`,
    type: "ai",
    content,
    ...extra,
  } as Message;
}

function toolMsg(content: string): Message {
  return {
    id: `t-${content}`,
    type: "tool",
    content,
    name: "task",
    tool_call_id: "call-1",
  } as unknown as Message;
}

describe("formatThreadAsMarkdown", () => {
  it("includes plain user and assistant text", () => {
    const md = formatThreadAsMarkdown(makeThread(), [
      human("hello"),
      ai("hi there"),
    ]);
    expect(md).toContain("hello");
    expect(md).toContain("hi there");
  });

  it("drops messages marked hide_from_ui", () => {
    const hidden = human("internal system reminder", {
      additional_kwargs: { hide_from_ui: true },
    } as Partial<Message>);
    const md = formatThreadAsMarkdown(makeThread(), [
      hidden,
      ai("public answer"),
    ]);
    expect(md).not.toContain("internal system reminder");
    expect(md).toContain("public answer");
  });

  it("does not emit reasoning_content by default", () => {
    const message = ai("final answer", {
      additional_kwargs: {
        reasoning_content: "secret chain of thought",
      },
    } as Partial<Message>);
    const md = formatThreadAsMarkdown(makeThread(), [message]);
    expect(md).not.toContain("secret chain of thought");
    expect(md).not.toContain("Thinking");
  });

  it("does not emit tool calls by default", () => {
    const message = ai("ok", {
      tool_calls: [{ id: "1", name: "task", args: { description: "do work" } }],
    } as Partial<Message>);
    const md = formatThreadAsMarkdown(makeThread(), [message]);
    expect(md).not.toContain("**Tool:**");
    expect(md).not.toContain("`task`");
  });

  it("drops tool result messages", () => {
    const md = formatThreadAsMarkdown(makeThread(), [
      ai("delegating"),
      toolMsg("Task Succeeded. Result: confidential"),
    ]);
    expect(md).not.toContain("confidential");
  });
});

describe("formatThreadAsMarkdown opt-in flags", () => {
  it("emits reasoning when includeReasoning is true", () => {
    const message = ai("final answer", {
      additional_kwargs: {
        reasoning_content: "step-by-step chain of thought",
      },
    } as Partial<Message>);
    const md = formatThreadAsMarkdown(makeThread(), [message], {
      includeReasoning: true,
    });
    expect(md).toContain("step-by-step chain of thought");
    expect(md).toContain("Thinking");
  });

  it("emits tool call rows when includeToolCalls is true", () => {
    const message = ai("ok", {
      tool_calls: [{ id: "1", name: "task", args: { description: "do work" } }],
    } as Partial<Message>);
    const md = formatThreadAsMarkdown(makeThread(), [message], {
      includeToolCalls: true,
    });
    expect(md).toContain("**Tool:**");
    expect(md).toContain("`task`");
  });

  it("keeps hidden messages when includeHidden is true", () => {
    const hidden = human("internal reminder", {
      additional_kwargs: { hide_from_ui: true },
    } as Partial<Message>);
    const md = formatThreadAsMarkdown(makeThread(), [hidden], {
      includeHidden: true,
    });
    expect(md).toContain("internal reminder");
  });
});

describe("formatThreadAsJSON opt-in flags", () => {
  it("emits tool_calls field when includeToolCalls is true", () => {
    const message = ai("ok", {
      tool_calls: [{ id: "1", name: "task", args: { description: "x" } }],
    } as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [message], {
      includeToolCalls: true,
    });
    expect(raw).toContain("tool_calls");
    expect(raw).toContain('"task"');
  });

  it("keeps tool messages when includeToolMessages is true", () => {
    const raw = formatThreadAsJSON(
      makeThread(),
      [toolMsg("Task Succeeded. Result: keep me")],
      { includeToolMessages: true },
    );
    const parsed = JSON.parse(raw) as { messages: { type: string }[] };
    expect(parsed.messages.some((m) => m.type === "tool")).toBe(true);
    expect(raw).toContain("keep me");
  });
});

describe("formatThreadAsJSON", () => {
  it("strips hidden messages, tool messages, reasoning, and tool calls", () => {
    const messages = [
      human("hello"),
      human("secret reminder", {
        additional_kwargs: { hide_from_ui: true },
      } as Partial<Message>),
      ai("answer", {
        additional_kwargs: {
          reasoning_content: "secret reasoning",
        },
        tool_calls: [{ id: "1", name: "task", args: {} }],
      } as Partial<Message>),
      toolMsg("internal trace"),
    ];
    const raw = formatThreadAsJSON(makeThread(), messages);
    const parsed = JSON.parse(raw) as {
      messages: { type: string; tool_calls?: unknown[] }[];
    };

    expect(parsed.messages).toHaveLength(2);
    expect(parsed.messages.every((m) => m.type !== "tool")).toBe(true);
    expect(raw).not.toContain("secret reminder");
    expect(raw).not.toContain("secret reasoning");
    expect(raw).not.toContain("internal trace");
    expect(raw).not.toContain("tool_calls");
  });

  it("strips inline <think>...</think> wrappers from content", () => {
    // bytedance/deer-flow #3131 评论: JSON 出
    // 口必须运行Markdown路径使用的同一种疗养机，所以即使
    // `includeReasoning` 默认时 false,内在推理也永远不会泄露。
    const message = ai("<think>internal monologue</think>visible answer", {
      id: "ai-1",
    } as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [message]);
    expect(raw).not.toContain("internal monologue");
    expect(raw).not.toContain("<think>");
    expect(raw).toContain("visible answer");
  });

  it("strips content-array thinking blocks from content", () => {
    const message = ai("placeholder", {
      id: "ai-2",
      content: [
        { type: "thinking", thinking: "hidden reasoning step" },
        { type: "text", text: "final visible text" },
      ],
    } as unknown as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [message]);
    expect(raw).not.toContain("hidden reasoning step");
    expect(raw).toContain("final visible text");
  });

  it("strips <current_uploads> markers from content", () => {
    const message = human(
      "real prompt\n<current_uploads>\n/mnt/user-data/uploads/secret.pdf\n</current_uploads>",
      { id: "h-clean" } as Partial<Message>,
    );
    const raw = formatThreadAsJSON(makeThread(), [message]);
    expect(raw).not.toContain("<current_uploads>");
    expect(raw).not.toContain("secret.pdf");
    expect(raw).toContain("real prompt");
  });

  it("strips legacy <uploaded_files> markers from content", () => {
    // 仅显示后相#4212:前-#4174历史仍带有 <
    // uploaded_files > 块。出输出必须不
    // 断剥去遗留的拼写，这样服务器侧上传路径就不会漏出。
    const message = human(
      "real prompt\n<uploaded_files>\n/mnt/user-data/uploads/secret.pdf\n</uploaded_files>",
      { id: "h-legacy-clean" } as Partial<Message>,
    );
    const raw = formatThreadAsJSON(makeThread(), [message]);
    expect(raw).not.toContain("<uploaded_files>");
    expect(raw).not.toContain("secret.pdf");
    expect(raw).toContain("real prompt");
  });

  it("drops AI messages that sanitise to empty content", () => {
    // 纯正推理 AI 的碎片(没有可见文本，号工具调用)不应
    // 像出口中的 `{content: ""}` 行活下来。
    const message = ai("<think>only thinking, no answer</think>", {
      id: "ai-3",
    } as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [message]);
    const parsed = JSON.parse(raw) as { messages: unknown[] };
    expect(parsed.messages).toHaveLength(0);
  });

  it("strips <system-reminder>/<memory>/<current_date> as defence in depth", () => {
    // 初级防护是 `isHiddenFromUIMessage`
    // 过滤整个隐藏 HumanMessage. 如果回归剥去
    // `hide_from_ui` 旗帜(或标记漏入了可被其
    // 他可见的信息),则在导出前，疗养者必须仍然要擦除请求数据。
    const leaky = human("real user text", {
      id: "leak-1",
      content:
        "<system-reminder>\n<memory>secret fact A</memory>\n<current_date>2026-01-01, Tuesday</current_date>\n</system-reminder>\nreal user text",
      // 故意* 不* 设置 hide_from_ui
      // 模拟回归案辩护方的深入防守。
    } as unknown as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [leaky]);
    expect(raw).not.toContain("<system-reminder>");
    expect(raw).not.toContain("<memory>");
    expect(raw).not.toContain("<current_date>");
    expect(raw).not.toContain("secret fact A");
    expect(raw).toContain("real user text");
  });

  it("strips <slash_skill_activation> as defence in depth", () => {
    // 斜线活化通常会以隐藏 HumanMessage 为载体。
    // 如果重放或状态合并会丢失旗子，则导出内容仍不能被泄露为
    // 完整 SKILL.md 内容而输入用户可看见的文字记录。
    const leaky = human("real user task", {
      id: "leak-slash-skill",
      content:
        "<slash_skill_activation>\n<skill_content># Secret SKILL.md\nUse internal source.</skill_content>\n</slash_skill_activation>\nreal user task",
    } as unknown as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [leaky]);
    expect(raw).not.toContain("<slash_skill_activation>");
    expect(raw).not.toContain("Secret SKILL.md");
    expect(raw).not.toContain("internal source");
    expect(raw).toContain("real user task");
  });

  it("sanitises tool message content when includeToolMessages is true", () => {
    const message = {
      id: "t-leak",
      type: "tool",
      content:
        "Task Succeeded. Result: payload\n<uploaded_files>\n/mnt/user-data/uploads/secret.pdf\n</uploaded_files>",
      name: "task",
      tool_call_id: "call-leak",
    } as unknown as Message;

    const raw = formatThreadAsJSON(makeThread(), [message], {
      includeToolMessages: true,
    });
    expect(raw).toContain("Task Succeeded");
    expect(raw).not.toContain("<uploaded_files>");
    expect(raw).not.toContain("secret.pdf");
  });

  it("preserves text and image_url parts in mixed content arrays", () => {
    // `extractContentFromMessage` 保留 `text` 财务报告和已审计财务报
    // 表 `image_url` 部件和滴入 `thinking` 部分。 JSON 出口必须同意这一点。
    // contract.
    const message = ai("placeholder", {
      id: "ai-mixed",
      content: [
        { type: "thinking", thinking: "internal reasoning" },
        { type: "text", text: "user-visible answer" },
        {
          type: "image_url",
          image_url: { url: "https://example.invalid/cat.png" },
        },
      ],
    } as unknown as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [message]);
    expect(raw).toContain("user-visible answer");
    expect(raw).toContain("https://example.invalid/cat.png");
    expect(raw).not.toContain("internal reasoning");
  });

  it("drops opted-in empty reasoning rather than emit reasoning: ''", () => {
    // `extractReasoningContentFromMessage`
    // 可以合法地将"" AI 没有推理内容的讯息递回。 出
    // 口必须反映马克登路径 `!reasoning` `continue`,
    // 并倒行而去而不是漏出 `{reasoning: ""}`.
    const message = ai("", {
      id: "ai-empty-reasoning",
      additional_kwargs: { reasoning_content: "" },
    } as Partial<Message>);
    const raw = formatThreadAsJSON(makeThread(), [message], {
      includeReasoning: true,
    });
    const parsed = JSON.parse(raw) as { messages: unknown[] };
    expect(parsed.messages).toHaveLength(0);
  });
});
