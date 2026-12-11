"use client";

import { BellIcon, BellOffIcon } from "lucide-react";

import type { ChannelProvider } from "@/core/channels/types";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

/**
 * 广告主动通知能力，而不是用户的交付偏好。
 * 设置 = 通知中管理首选项。 省略此
 * 能力的旧后端不会对支持提出任何要求。
 */
export function ChannelScheduledUpdates({
  provider,
  connected = true,
  className,
}: {
  provider: Pick<ChannelProvider, "proactive_notifications">;
  /** False 对于一个尚未连接的应用程序:任何信息直到它被发送。 */
  connected?: boolean;
  className?: string;
}) {
  const { t } = useI18n();
  if (typeof provider.proactive_notifications !== "boolean") {
    return null;
  }
  const supported = provider.proactive_notifications;
  const Icon = supported ? BellIcon : BellOffIcon;
  return (
    <p
      data-testid="channel-scheduled-updates"
      data-supported={supported ? "true" : "false"}
      className={cn(
        "text-muted-foreground flex items-start gap-1.5 text-xs",
        className,
      )}
    >
      <Icon className="mt-px size-3.5 shrink-0" aria-hidden />
      <span>
        {!supported
          ? t.channels.scheduledUpdates.unsupported
          : connected
            ? t.channels.scheduledUpdates.supported
            : t.channels.scheduledUpdates.supportedAfterConnect}
      </span>
    </p>
  );
}
