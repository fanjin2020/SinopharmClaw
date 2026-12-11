import type { Message } from "@langchain/langgraph-sdk";

import type { Translations } from "@/core/i18n/locales/types";
import { modelControlDisplayText } from "@/core/messages/model-control";

import type { AgentThread, AgentThreadContext } from "./types";

// 命名空间可以匹配其他内部元数据密钥 ``deerflow_sidecar``,
// ``deerflow_branch`` ),
// 因此无法与未来的特性或客户端提供的密钥相碰撞。 保持与后端
// thread_meta 常数和 E2E 模拟-api常数同步。
export const THREAD_PINNED_METADATA_KEY = "deerflow_pinned";
export const THREAD_ARCHIVED_METADATA_KEY = "deerflow_archived";

export function isThreadArchived(thread: Pick<AgentThread, "metadata">) {
  return thread.metadata?.[THREAD_ARCHIVED_METADATA_KEY] === true;
}

// 保留元数据密钥记录 a会话的项目成员
// ``metadata.deerflow_project_id``. 保持与后端
// thread_meta 常数和 E2E 模拟-api常数同步。
export const THREAD_PROJECT_METADATA_KEY = "deerflow_project_id";

export type ChannelThreadSource = {
  type: "im_channel";
  provider: string;
  label: string;
};

type ThreadRouteTarget =
  | string
  | {
      thread_id: string;
      context?: Pick<AgentThreadContext, "agent_name"> | null;
      metadata?: Record<string, unknown> | null;
    };

/**
 * 习惯智能体拥有 a 会话，从它的运行上下文先到
 * 存储后到被保存后到元数据。未定义默认代理对话。
 */
export function agentNameOfThread(thread: {
  context?: Pick<AgentThreadContext, "agent_name"> | null;
  metadata?: Record<string, unknown> | null;
}): string | undefined {
  const contextAgent = thread.context?.agent_name;
  if (contextAgent) {
    return contextAgent;
  }
  const metaAgent = thread.metadata?.agent_name;
  return typeof metaAgent === "string" && metaAgent ? metaAgent : undefined;
}

export function pathOfThread(
  thread: ThreadRouteTarget,
  context?: Pick<AgentThreadContext, "agent_name"> | null,
) {
  const threadId = typeof thread === "string" ? thread : thread.thread_id;
  const encodedThreadId = encodeURIComponent(threadId);
  const agentName =
    typeof thread === "string"
      ? context?.agent_name
      : agentNameOfThread(thread);

  return agentName
    ? `/workspace/agents/${encodeURIComponent(agentName)}/chats/${encodedThreadId}`
    : `/workspace/chats/${encodedThreadId}`;
}

export function textOfMessage(message: Message) {
  const selectedModelText = modelControlDisplayText(message);
  if (selectedModelText !== null) return selectedModelText;
  if (typeof message.content === "string") {
    return message.content;
  } else if (Array.isArray(message.content)) {
    // 平分加入 ("") 用于单行消费者(输入框，标题); 渲染体使用
    // extractContentFromMessage,将多部分内容与"\n"相接。
    const text = message.content
      .map((part) =>
        typeof part === "string" ? part : part.type === "text" ? part.text : "",
      )
      .join("");
    return text.length > 0 ? text : null;
  }
  return null;
}

/**
 * 电话会话其标题，或 `untitledLabel` 当它没有。 UI 呼叫者通
 * 过本地化 `t.pages.untitled`;导出文件名时保留了英文默认值。
 */
export function titleOfThread(thread: AgentThread, untitledLabel = "Untitled") {
  return thread.values?.title ?? untitledLabel;
}

export function isThreadPinned(thread: Pick<AgentThread, "metadata">) {
  return thread.metadata?.[THREAD_PINNED_METADATA_KEY] === true;
}

export function projectIdOfThread(
  thread: Pick<AgentThread, "metadata">,
): string | null {
  const projectId = thread.metadata?.[THREAD_PROJECT_METADATA_KEY];
  return typeof projectId === "string" && projectId.length > 0
    ? projectId
    : null;
}

export function sortPinnedThreads<T extends Pick<AgentThread, "metadata">>(
  threads: readonly T[],
) {
  return threads
    .map((thread, index) => ({ thread, index }))
    .sort((left, right) => {
      const pinnedDiff =
        Number(isThreadPinned(right.thread)) -
        Number(isThreadPinned(left.thread));
      return pinnedDiff || left.index - right.index;
    })
    .map(({ thread }) => thread);
}

/**
 * 英文回退名称为:提供方，没有本地化
 * `threads.origin.providers.*` 条目(和没有翻译的来电者).
 */
const CHANNEL_PROVIDER_LABELS: Record<string, string> = {
  buzz: "Buzz",
  dingtalk: "DingTalk",
  discord: "Discord",
  feishu: "Feishu",
  github: "GitHub",
  qq: "QQ",
  slack: "Slack",
  telegram: "Telegram",
  wechat: "WeChat",
  wecom: "WeCom",
};

/**
 * A 提供方的显示名: 本地化
 * `threads.origin.providers.*` 输入时 `t` 被给予
 * 并知道，否则是英文名，否则是生代号(一个未知的提供方).
 */
export function labelOfChannelProvider(
  provider: string,
  t?: Pick<Translations, "threads">,
): string {
  const localized: Record<string, string> | undefined =
    t?.threads.origin.providers;
  if (localized && Object.hasOwn(localized, provider)) {
    return localized[provider]!;
  }
  return Object.hasOwn(CHANNEL_PROVIDER_LABELS, provider)
    ? CHANNEL_PROVIDER_LABELS[provider]!
    : provider;
}

export function channelSourceOfThread(
  thread: Pick<AgentThread, "metadata">,
  t?: Pick<Translations, "threads">,
): ChannelThreadSource | null {
  const source = thread.metadata?.channel_source;
  if (!source || typeof source !== "object" || Array.isArray(source)) {
    return null;
  }

  if (Reflect.get(source, "type") !== "im_channel") {
    return null;
  }

  const provider = Reflect.get(source, "provider");
  if (typeof provider !== "string" || provider.trim().length === 0) {
    return null;
  }

  const normalizedProvider = provider.trim().toLowerCase();
  return {
    type: "im_channel",
    provider: normalizedProvider,
    label: labelOfChannelProvider(normalizedProvider, t),
  };
}
