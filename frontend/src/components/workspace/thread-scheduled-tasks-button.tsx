"use client";

import { CalendarClock } from "lucide-react";
import Link from "next/link";

import { Button } from "@/components/ui/button";
import { fill } from "@/components/workspace/scheduled-tasks/shared";
import { useScheduledTasksFeature } from "@/core/features";
import { useI18n } from "@/core/i18n/hooks";
import { useThreadScheduledTasks } from "@/core/scheduled-tasks/hooks";
import type { ThreadScheduledTask } from "@/core/scheduled-tasks/types";

const TASKS_PAGE = "/workspace/scheduled-tasks";

export type ThreadScheduledTasksTarget =
  | { kind: "run"; taskId: string }
  | { kind: "tasks"; count: number; href: string };

/**
 * 聊天头按钮引导何处。 运行的对话( 会话只持
 * 有任务运行) 链接到该任务。 创建或主机任务
 * 链接到它的一项任务， 或过滤到此聊天的列表。
 */
export function threadScheduledTasksTarget(
  threadId: string,
  tasks: readonly ThreadScheduledTask[],
): ThreadScheduledTasksTarget | null {
  if (tasks.length === 0) {
    return null;
  }
  const owned = tasks.filter((task) => task.thread_relation !== "run");
  if (owned.length === 0) {
    return { kind: "run", taskId: tasks[0]!.id };
  }
  const href =
    owned.length === 1
      ? `${TASKS_PAGE}?task_id=${encodeURIComponent(owned[0]!.id)}`
      : `${TASKS_PAGE}?thread_id=${encodeURIComponent(threadId)}`;
  return { kind: "tasks", count: owned.length, href };
}

/**
 * 聊天标题条目， 用于此聊天的预定任务。 当特性无
 * 法使用时， 隐藏在加载时、 错误时， 或聊天没有时
 * task.
 */
export function ThreadScheduledTasksButton({ threadId }: { threadId: string }) {
  const { t } = useI18n();
  const feature = useScheduledTasksFeature();
  const query = useThreadScheduledTasks(threadId, {
    enabled: feature.available,
  });
  if (!feature.available || query.isError || !query.data) {
    return null;
  }
  const target = threadScheduledTasksTarget(threadId, query.data);
  if (!target) {
    return null;
  }
  if (target.kind === "run") {
    const label = t.scheduledTasks.header.runTask;
    return (
      <Button variant="outline" size="sm" asChild>
        <Link
          aria-label={label}
          href={`${TASKS_PAGE}?task_id=${encodeURIComponent(target.taskId)}`}
          data-testid="thread-scheduled-tasks-button"
        >
          <CalendarClock aria-hidden />
          <span className="hidden sm:inline">{label}</span>
        </Link>
      </Button>
    );
  }
  const countLabel =
    target.count === 1
      ? t.scheduledTasks.header.countLabelOne
      : fill(t.scheduledTasks.header.countLabel, { count: target.count });
  return (
    <Button variant="outline" size="sm" asChild>
      <Link
        aria-label={countLabel}
        title={countLabel}
        href={target.href}
        data-testid="thread-scheduled-tasks-button"
      >
        <CalendarClock aria-hidden />
        <span className="hidden sm:inline">{t.sidebar.scheduledTasks}</span>
        <span
          className="bg-primary text-primary-foreground grid size-4 place-items-center rounded-full text-[10px] font-semibold"
          aria-hidden
        >
          {target.count > 9 ? "9+" : target.count}
        </span>
      </Link>
    </Button>
  );
}
