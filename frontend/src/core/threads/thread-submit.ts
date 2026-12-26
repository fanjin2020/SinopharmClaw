// 构建发送消息与运行上下文。

import type { Message } from "@langchain/langgraph-sdk";

import type { Locale } from "../i18n/locale";
import { isErrorToolMessage } from "../messages/tool-error";
import type { FileInMessage } from "../messages/utils";
import type { LocalSettings } from "../settings";

export type ToolResultStatus = "pending" | "success" | "error";

export function getToolResultStatus(
  messages: Message[],
  toolName: string,
): ToolResultStatus {
  let latestToolCallId: string | undefined;
  for (const message of messages) {
    if (message.type !== "ai") {
      continue;
    }
    for (const toolCall of message.tool_calls ?? []) {
      if (toolCall.name === toolName && toolCall.id) {
        latestToolCallId = toolCall.id;
      }
    }
  }

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.type !== "tool") {
      continue;
    }
    const matches = latestToolCallId
      ? message.tool_call_id === latestToolCallId
      : message.name === toolName;
    if (matches) {
      return isErrorToolMessage(message) ? "error" : "success";
    }
  }

  return "pending";
}

export function hasToolResult(messages: Message[], toolName: string): boolean {
  return getToolResultStatus(messages, toolName) !== "pending";
}

/**
 * `additional_kwargs`
 * 显示副本(上传前后)和提交的信息都在
 * 这里建立，所以调用者元数据引用和谈话参考
 * 等内容通过上传在泡沫上保留。文件会排出
 * 带外(e.g所附项目文件会话并随身携带
 * ``additionalKwargs.files``
 * 骑行相伴 ``files`` 而不是被他们覆盖。
 */
export function buildHumanMessageAdditionalKwargs(
  additionalKwargs: Record<string, unknown> | undefined,
  files: FileInMessage[],
): Record<string, unknown> {
  const stagedFiles = Array.isArray(additionalKwargs?.files)
    ? (additionalKwargs.files as FileInMessage[])
    : [];
  const allFiles = [...stagedFiles, ...files];
  return {
    ...additionalKwargs,
    ...(allFiles.length > 0 ? { files: allFiles } : {}),
  };
}

export function buildThreadSubmitMessages({
  text,
  additionalKwargs,
  additionalInputMessages = [],
  filesForSubmit = [],
  humanMessageId,
}: {
  text: string;
  additionalKwargs?: Record<string, unknown>;
  additionalInputMessages?: Message[];
  filesForSubmit?: FileInMessage[];
  /**
   * 客户端为可见的人类消息生成了ID. 乐观显示副
   * 本和实际提交信息共享，因此服务器回声
   * `<id>__user` 确认了用户已经看到的确切消息。
   */
  humanMessageId?: string;
}): Message[] {
  return [
    ...additionalInputMessages,
    {
      type: "human",
      ...(humanMessageId ? { id: humanMessageId } : {}),
      content: [
        {
          type: "text",
          text,
        },
      ],
      additional_kwargs: buildHumanMessageAdditionalKwargs(
        additionalKwargs,
        filesForSubmit,
      ),
    } as Message,
  ];
}

/**
 * 运行以 `thread.submit` 发送的上下文。 两种提交路径(
 * 发送后， 以及再生成/ 编辑重放) 都在此构建它， 因此客户端将网关合
 * 同的一半留在一个地方: 对话引用只作为
 * `context.conversation_references` 下的平面 `string[]`,
 * 只有呼叫者附下它们时， 并且从不从本地设置。 设置中一个偏差的密钥是。
 * 放弃而不是转发，因此一个陈旧的值永远不能允许访问。
 * `client_timezone` 携带浏览器的区域(仅计划任务默认).
 * `locale` 携带活字 UI 语言并覆盖所保存的任何值。
 */
export function buildRunContext({
  settings,
  threadId,
  locale,
  extraContext,
  conversationReferences,
}: {
  settings: LocalSettings["context"];
  threadId: string;
  locale?: Locale;
  extraContext?: Record<string, unknown>;
  conversationReferences?: string[];
}): Record<string, unknown> {
  const ownedSettings = Object.fromEntries(
    Object.entries(settings).filter(
      ([key]) => key !== "conversation_references",
    ),
  );
  return {
    ...extraContext,
    ...ownedSettings,
    ...(typeof extraContext?.model_name === "string"
      ? { model_name: extraContext.model_name }
      : {}),
    ...(conversationReferences?.length
      ? { conversation_references: [...conversationReferences] }
      : {}),
    thinking_enabled: settings.mode !== "flash",
    is_plan_mode: settings.mode === "pro" || settings.mode === "ultra",
    subagent_enabled: settings.mode === "ultra",
    reasoning_effort:
      settings.reasoning_effort ??
      (settings.mode === "ultra"
        ? "high"
        : settings.mode === "pro"
          ? "medium"
          : settings.mode === "thinking"
            ? "low"
            : undefined),
    thread_id: threadId,
    ...(locale ? { locale } : {}),
    ...clientTimezoneContext(),
  };
}

/**
 * 浏览器的 IANA 区为 `context.client_timezone`.
 * 网关读取它时，只有在聊天时创建了预定任务时才会提供默认区。它从
 * 未到达模型的上下文。 Oincent when the 浏览器无法分辨。
 */
function clientTimezoneContext(): { client_timezone?: string } {
  try {
    const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return typeof timeZone === "string" && timeZone.length > 0
      ? { client_timezone: timeZone }
      : {};
  } catch {
    return {};
  }
}
