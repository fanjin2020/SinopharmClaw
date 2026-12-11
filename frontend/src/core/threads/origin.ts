import type { Translations } from "@/core/i18n/locales/types";

import type { AgentThread } from "./types";
import { channelSourceOfThread, labelOfChannelProvider } from "./utils";

/**
 * 服务器自有运行/线程源密钥( T)`metadata.deerflow_origin`)
 * ,由该章所盖。 网关运行服务器侧发射器启动并运行会话以它为他们的定制。
 * `contracts/thread_origin_contract.json`。不要与
 * 信件级别相混淆 `deerflow_scheduled_origin` 键( 键)
 * (`core/messages/utils.ts`),这标志着运行中预定的提示。
 */
export const DEERFLOW_ORIGIN_KEY = "deerflow_origin";

export const THREAD_ORIGIN_KINDS = [
  "extension",
  "github",
  "im_channel",
  "mcp_notification",
  "schedule",
] as const;

export type ThreadOriginKind = (typeof THREAD_ORIGIN_KINDS)[number];

export type ThreadOrigin =
  | { kind: "schedule" }
  | { kind: "im_channel"; provider: string }
  | { kind: "github"; provider: "github" }
  | { kind: "extension"; namespace: string | null }
  | { kind: "mcp_notification" };

export function isThreadOriginKind(value: unknown): value is ThreadOriginKind {
  return (
    typeof value === "string" &&
    (THREAD_ORIGIN_KINDS as readonly string[]).includes(value)
  );
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0
    ? value.trim()
    : null;
}

function originFromMetadata(value: unknown): ThreadOrigin | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  const kind: unknown = Reflect.get(value, "kind");
  if (!isThreadOriginKind(kind)) {
    return null;
  }
  switch (kind) {
    case "schedule":
    case "mcp_notification":
      return { kind };
    case "github":
      return { kind, provider: "github" };
    case "extension":
      return {
        kind,
        namespace: nonEmptyString(Reflect.get(value, "namespace")),
      };
    case "im_channel": {
      const provider = nonEmptyString(Reflect.get(value, "provider"));
      return provider ? { kind, provider: provider.toLowerCase() } : null;
    }
  }
}

/**
 * 是谁为侧边栏标记创建了 a 会话。 顺序:
 * 1. 服务器拥有 `metadata.deerflow_origin`;
 * 2. 其它的，请 IM `channel_source` 标记( 也覆盖) IM 会话来
 *    源密钥存在前的。 a `github` 提供方是一个 GitHub 智能体会话);
 * 3. 其余的遗产计划会话项) `metadata.scheduled_task_id` 项);
 * 4. 其它 `null`:用户自己聊天。
 */
export function threadOriginOf(
  thread: Pick<AgentThread, "metadata">,
): ThreadOrigin | null {
  const metadata = thread.metadata;
  const stamped = originFromMetadata(metadata?.[DEERFLOW_ORIGIN_KEY]);
  if (stamped) {
    // 一种 IM 来源而无提供方的活体，倒入 `channel_source`.
    return stamped;
  }
  const channel = channelSourceOfThread(thread);
  if (channel) {
    return channel.provider === "github"
      ? { kind: "github", provider: "github" }
      : { kind: "im_channel", provider: channel.provider };
  }
  if (typeof metadata?.scheduled_task_id === "string") {
    return { kind: "schedule" };
  }
  return null;
}

/**
 * 来源的标记标签("被排定跑","从飞虎","从"从")
 * GitHub","从延伸"; `null` 当来源没有标记时( Q)
 * `mcp_notification` 运行从不创建会话).
 */
export function labelOfThreadOrigin(
  origin: ThreadOrigin | null,
  t: Pick<Translations, "threads">,
): string | null {
  if (!origin) {
    return null;
  }
  const labels = t.threads.origin;
  switch (origin.kind) {
    case "schedule":
      return labels.schedule;
    case "github":
      return labels.github;
    case "extension":
      return labels.extension;
    case "im_channel":
      return labels.fromProvider(labelOfChannelProvider(origin.provider, t));
    case "mcp_notification":
      return null;
  }
}
