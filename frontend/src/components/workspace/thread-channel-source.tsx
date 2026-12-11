"use client";

import { Clock3, Puzzle } from "lucide-react";
import type { ReactNode } from "react";

import { ChannelProviderIcon } from "@/components/workspace/channels/channel-provider-icon";
import { useI18n } from "@/core/i18n/hooks";
import type { Translations } from "@/core/i18n/locales/types";
import { labelOfThreadOrigin, type ThreadOrigin } from "@/core/threads/origin";
import type { ChannelThreadSource } from "@/core/threads/utils";
import { cn } from "@/lib/utils";

type ThreadOriginIconProps = {
  origin: ThreadOrigin | null;
  className?: string;
};

/**
 * 是谁创造了一个会话，作为标题前的小图标: 用于预定运行的
 * 时钟， 提供方'标记' IM 或减减 GitHub 会话，
 * 用于扩展的拼图。本地化标签(“ 已排定运行 ”,“ From
 * Feishu”,...) 是图标的可访问名称和工具提
 * 示。没有标记， 任何内容都无法为用户自己的聊天和源码提供
 * `mcp_notification` 运行从不创建会话。
 */
export function ThreadOriginIcon({ origin, className }: ThreadOriginIconProps) {
  const { t } = useI18n();
  const label = labelOfThreadOrigin(origin, t);
  if (!origin || !label) {
    return null;
  }

  let icon: ReactNode;
  switch (origin.kind) {
    case "schedule":
      icon = <Clock3 aria-hidden="true" className="size-4" />;
      break;
    case "extension":
      icon = <Puzzle aria-hidden="true" className="size-4" />;
      break;
    case "im_channel":
    case "github":
      icon = (
        <ChannelProviderIcon provider={origin.provider} className="size-4" />
      );
      break;
    default:
      return null;
  }

  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      data-origin-kind={origin.kind}
      data-testid="thread-origin-icon"
      className={cn("inline-flex shrink-0 items-center", className)}
    >
      {icon}
    </span>
  );
}

type ThreadChannelIconProps = {
  source: ChannelThreadSource | null;
  className?: string;
};

/** 频道 IM 的提供方图标会话:a `ThreadOriginIcon`,用于其提供方。 */
export function ThreadChannelIcon({
  source,
  className,
}: ThreadChannelIconProps) {
  if (!source) {
    return null;
  }
  return (
    <ThreadOriginIcon
      origin={
        source.provider === "github"
          ? { kind: "github", provider: "github" }
          : { kind: "im_channel", provider: source.provider }
      }
      className={className}
    />
  );
}

type ThreadChannelBadgeProps = {
  source: ChannelThreadSource | null;
  className?: string;
};

export function ThreadChannelBadge({
  source,
  className,
}: ThreadChannelBadgeProps) {
  const { t } = useI18n();
  if (!source) {
    return null;
  }

  return (
    <span
      className={cn(
        "bg-muted text-muted-foreground inline-flex h-6 max-w-32 items-center gap-1 rounded-md px-2 text-xs font-medium",
        className,
      )}
      title={t.threads.origin.fromProvider(source.label)}
    >
      <ChannelProviderIcon provider={source.provider} className="size-3.5" />
      <span className="truncate">{source.label}</span>
    </span>
  );
}

/**
 * 未读行 `aria-label` 会话:"{标题},未读"/"{标题},"{标题}".
 * 有了原产地标记，它的标签就先到(“已排定的运行,{
 * 标题},未读的>/"{标题},{标题},}"),
 * 所以替换行内容的标签不会掉入创建该条目的作者会话。
 */
export function unreadLabelOfThread(
  title: string,
  t: Pick<Translations, "threads">,
  origin: ThreadOrigin | null = null,
): string {
  const originLabel = labelOfThreadOrigin(origin, t);
  if (originLabel) {
    return t.threads.unreadLabelWithOrigin
      .replace("{origin}", () => originLabel)
      .replace("{title}", () => title);
  }
  return t.threads.unreadLabel.replace("{title}", () => title);
}

/**
 * a 会话后未读取的点:一个装饰性点加上sr-
 * 只"Unread",所以即使行没有自己标签
 * 的州也宣布了，呼叫者从未为已打开的会话制作。
 */
export function ThreadUnreadDot({ className }: { className?: string }) {
  const { t } = useI18n();
  return (
    <span
      data-testid="thread-unread-dot"
      title={t.threads.unread}
      className={cn("inline-flex shrink-0 items-center", className)}
    >
      <span aria-hidden="true" className="bg-primary size-1.5 rounded-full" />
      <span className="sr-only">{t.threads.unread}</span>
    </span>
  );
}
