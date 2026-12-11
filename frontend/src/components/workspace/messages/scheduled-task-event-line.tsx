"use client";

import {
  ChevronRight,
  CircleCheck,
  CircleX,
  PauseCircle,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { Fragment, useId } from "react";

import { useI18n } from "@/core/i18n/hooks";
import {
  describeTaskEvent,
  sentenceGap,
  type ScheduledTaskEvent,
  type TaskEventKind,
} from "@/core/scheduled-tasks/events";
import { browserTimeZone, formatTaskTime } from "@/core/scheduled-tasks/format";
import { cn } from "@/lib/utils";

const ICONS: Record<TaskEventKind, LucideIcon> = {
  stopped: PauseCircle,
  autoPaused: PauseCircle,
  finished: CircleCheck,
  onceDone: CircleCheck,
  onceFailed: CircleX,
};

/**
 * 聊天创建时间表的一个生命周期事件，在创建该时间表的聊天中显
 * 示(mockup m2, mark 4):"发布清单被智能体
 * 暂停。 今天09:01 请看运行的QQ",该行是历史:当任
 * 务后来被删除时它会停留("打开任务"然后显示被删除的状态).
 * "见跑"打开了运行的智能体路线上的跑聊天，与
 * 事件一起录入。一个任务智能体在创建后可以改变。
 */
export function ScheduledTaskEventLine({
  event,
  className,
}: {
  event: ScheduledTaskEvent;
  className?: string;
}) {
  const { t, locale } = useI18n();
  const textId = useId();
  const description = describeTaskEvent(event, t);
  if (!description) {
    return null;
  }

  const Icon = ICONS[description.kind];
  const href = description.action.href;
  const time = formatTaskTime(event.created_at, {
    timeZone: browserTimeZone(),
    locale,
    labels: t.scheduledTasks.time,
  });
  const main = description.segments.map((segment) => segment.text).join("");
  // 单独句子，赤出站后再加一站。
  const suffixGap = description.suffix
    ? sentenceGap(main, description.suffix)
    : "";

  return (
    <div
      role="note"
      aria-label={t.scheduledTasks.events.label}
      data-testid="scheduled-task-event-line"
      data-task-id={event.task_id}
      data-event-id={event.id}
      data-event-kind={description.kind}
      className={cn(
        "bg-muted/40 text-muted-foreground flex w-full items-start gap-2.5 rounded-lg border border-dashed px-3 py-2 text-sm",
        className,
      )}
    >
      <Icon
        className={cn(
          "mt-0.5 size-4 shrink-0",
          description.kind === "onceFailed" && "text-destructive",
        )}
        aria-hidden
      />
      <p
        id={textId}
        className="text-foreground/80 min-w-0 flex-1 break-words"
        data-testid="scheduled-task-event-text"
      >
        {description.segments.map((segment, index) =>
          segment.kind === "title" ? (
            <strong key={index} className="text-foreground font-medium">
              {segment.text}
            </strong>
          ) : segment.kind === "condition" ? (
            // 被粘合到一行。全文在工具提示中。
            <span
              key={index}
              title={segment.text}
              data-testid="scheduled-task-event-condition"
              className="inline-block max-w-full truncate align-bottom"
            >
              {segment.text}
            </span>
          ) : (
            <Fragment key={index}>{segment.text}</Fragment>
          ),
        )}
        {description.suffix && (
          <>
            {suffixGap}
            {description.suffix}
          </>
        )}
        {/* 一个真实的空间，所以可访问文本(
            链接的描述)保持句子和时间的分出。 */}
        {time && " "}
        {time && (
          <time
            dateTime={event.created_at}
            className="text-muted-foreground ml-1 text-xs whitespace-nowrap"
          >
            {time}
          </time>
        )}
      </p>
      <Link
        href={href}
        data-testid="scheduled-task-event-action"
        data-action={description.action.kind}
        // 几行可以各说"见跑":分出来。
        aria-describedby={textId}
        className="text-foreground/80 hover:text-foreground inline-flex shrink-0 items-center gap-0.5 self-center text-xs font-medium whitespace-nowrap hover:underline"
      >
        {description.action.label}
        <ChevronRight className="size-3.5" aria-hidden />
      </Link>
    </div>
  );
}
