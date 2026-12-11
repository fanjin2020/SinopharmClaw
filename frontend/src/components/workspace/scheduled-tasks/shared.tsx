"use client";

import type { ReactElement } from "react";

import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import type { Translations } from "@/core/i18n/locales/types";
import type { TaskActionBlockReason } from "@/core/scheduled-tasks/actions";
import type { ScheduledTask } from "@/core/scheduled-tasks/types";
import { pathOfThread } from "@/core/threads/utils";

/** 内置智能体。显示为"倒闭智能体",从未被这个ID所显示。 */
export const DEFAULT_ASSISTANT_ID = "lead_agent";

export function isDefaultAgent(assistantId: string | null | undefined) {
  return !assistantId || assistantId === DEFAULT_ASSISTANT_ID;
}

/** 属于 `task` 的聊天方式(客户代理聊天在智能体下直播). */
export function taskChatPath(
  threadId: string,
  task: Pick<ScheduledTask, "assistant_id">,
): string {
  return pathOfThread(
    threadId,
    isDefaultAgent(task.assistant_id)
      ? null
      : { agent_name: task.assistant_id ?? undefined },
  );
}

/** 填充 `{name}` 占位符。 */
export function fill(
  template: string,
  params: Record<string, string | number>,
): string {
  return template.replace(/\{([a-z_]+)\}/gi, (match, name: string) =>
    name in params ? String(params[name]) : match,
  );
}

/**
 * 运行频率超过小时:间隔不到一小时，或者一个小于一分一分的球场不是一
 * 分一分的克龙(后端为 `is_frequent_schedule`.
 * 这样的日程上聊天生成的任务必须保持安全上限。
 */
export function isFrequentSchedule(
  scheduleType: ScheduledTask["schedule_type"],
  spec: Record<string, unknown>,
): boolean {
  if (scheduleType === "interval") {
    const seconds = spec.every_seconds;
    return typeof seconds === "number" && seconds < 3600;
  }
  if (scheduleType === "cron") {
    const minute =
      typeof spec.cron === "string" ? spec.cron.trim().split(/\s+/)[0] : "";
    return !/^[0-9]+$/.test(minute ?? "");
  }
  return false;
}

export type StatusTab = "all" | "active" | "paused" | "finished";

/** 状态标签一个任务属于( 除了“ 所有 ” )。 */
export function statusTabOf(
  task: Pick<ScheduledTask, "status">,
): Exclude<StatusTab, "all"> {
  switch (task.status) {
    case "paused":
      return "paused";
    case "completed":
    case "failed":
    case "cancelled":
      return "finished";
    default:
      return "active";
  }
}

/** 本地化的原因残疾动作在工具提示中显示。 */
export function blockReasonText(
  reason: TaskActionBlockReason | undefined,
  t: Translations,
): string | null {
  const st = t.scheduledTasks;
  switch (reason) {
    case "running":
      return st.actions.busyRunning;
    case "queued":
      return st.actions.busyQueued;
    case "queuedNoPause":
      return st.actions.busyQueuedPaused;
    case "alreadyQueued":
      return st.actions.alreadyQueued;
    case "createBlocked":
      return st.page.createBlocked;
    default:
      return null;
  }
}

/**
 * 包入可能禁用的控制。 禁用按钮不会收到
 * 指针事件， 因此工具提示会挂在可聚焦
 * 的包上。 没有原因控制会变成现在这样。
 */
export function WithReason({
  reason,
  children,
}: {
  reason: string | null;
  children: ReactElement;
}) {
  if (!reason) {
    return children;
  }
  return (
    <Tooltip delayDuration={200}>
      <TooltipTrigger asChild>
        <span
          tabIndex={0}
          className="inline-flex rounded-md"
          data-disabled-reason={reason}
        >
          {children}
        </span>
      </TooltipTrigger>
      <TooltipContent>{reason}</TooltipContent>
    </Tooltip>
  );
}
