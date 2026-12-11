import type { Message } from "@langchain/langgraph-sdk";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
import { useScheduledTasksFeature } from "@/core/features/hooks";
import type { Translations } from "@/core/i18n/locales/types";
import { getMessageRunId } from "@/core/messages/run-duration";
import { pathOfThread } from "@/core/threads/utils";

import { useThreadScheduledTasks } from "./hooks";
import type {
  ScheduledTask,
  ScheduledTaskRun,
  ThreadScheduledTask,
} from "./types";

/**
 * 聊天-创建时间表的生命周期事件，在创建任务的聊天中各显示为一行("Paused
 * by 智能体","Auto-Paused","Finnished").
 * 后端在事务中写下它们，它改变了任务状态
 * `GET /api/threads/{thread_id}/scheduled-task-events`;名字由 `lifecycle_events`
 * / `lifecycle_reasons` 来支撑
 * `contracts/scheduled_goal_notes_contract.json`. 排行活于任务:
 * 它们是聊天历史并带有标题快照。
 */

export const SCHEDULED_TASK_LIFECYCLE_EVENTS = [
  "task_stopped",
  "task_paused",
  "task_finished",
] as const;

export type ScheduledTaskLifecycleEvent =
  (typeof SCHEDULED_TASK_LIFECYCLE_EVENTS)[number];

export const SCHEDULED_TASK_LIFECYCLE_REASONS = {
  task_stopped: ["agent_stop"],
  task_paused: ["consecutive_unmet"],
  task_finished: ["max_runs", "end_at", "once_done", "once_failed"],
} as const satisfies Record<ScheduledTaskLifecycleEvent, readonly string[]>;

export type ScheduledTaskEvent = {
  /** 仅用于 `data-*` 属性。从未显示。 */
  id: string;
  /** 只用于“ 打开任务” 链接。 从未显示。 */
  task_id: string;
  event: string;
  reason_code: string;
  task_title: string | null;
  /** 用户自己的"当.停止时."(仅由智能体暂停). */
  stop_condition: string | null;
  /** 运行的聊天。 null 当事件从未开始(一个跳过). */
  run_thread_id: string | null;
  run_number: number | null;
  /** 导致事件发生的过程是如何结束的。 */
  run_status: ScheduledTaskRun["status"] | null;
  max_runs: number | null;
  end_at: string | null;
  schedule_type: ScheduledTask["schedule_type"] | null;
  /** 事件录制时最新聊天跑道(位置主播). */
  after_run_id: string | null;
  /** 电话智能体运行运行( 运行)`run_thread_id`),作为聊天路线。 */
  run_agent_name?: string | null;
  created_at: string;
};

export function scheduledTaskEventsQueryKey(
  threadId: string | null | undefined,
) {
  return ["scheduled-tasks", "thread-events", threadId] as const;
}

/**
 * 路由最大。 聊天会装入它的事件行一次， 因此默
 * 认的 50 会默默地放下聊天中最古老的行，
 * 包含许多日程( 每起最多有三起生命周期事件)。
 */
const SCHEDULED_TASK_EVENTS_LIMIT = 200;

export async function fetchThreadScheduledTaskEvents(
  threadId: string,
): Promise<ScheduledTaskEvent[]> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/threads/${encodeURIComponent(threadId)}/scheduled-task-events?limit=${SCHEDULED_TASK_EVENTS_LIMIT}`,
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to load scheduled task updates: ${response.statusText}`,
    );
  }
  const body = (await response.json()) as { events?: unknown };
  return Array.isArray(body.events)
    ? (body.events as ScheduledTaskEvent[])
    : [];
}

/** 聊天任务一旦改变状态或完成运行，即更改。 */
export function threadTasksFingerprint(
  tasks: readonly Pick<
    ThreadScheduledTask,
    "id" | "status" | "last_run_at" | "active_run_status"
  >[],
): string {
  return tasks
    .map(
      (task) =>
        `${task.id}:${task.status}:${task.last_run_at ?? ""}:${task.active_run_status ?? ""}`,
    )
    .sort()
    .join("|");
}

/**
 * 聊天的生命周期事件， 最早是。 当保存的聊天打开
 * `staleTime: Infinity` 时获取一次。 大多数聊天得到一个空列表，
 * 当聊天任务之一改变状态或结束运行时， 或者当活动投票无效
 * `["scheduled-tasks"]` 时再次获取一次。 故意 *
 * * not** 锁定在聊天任务列表上: 被删除的任务事件仍然渲染。
 *
 * 后端尚未创建用于聊天的 Pass `isNewThread`。
 */
export function useThreadScheduledTaskEvents(
  threadId: string | null | undefined,
  {
    isNewThread = false,
    enabled = true,
  }: { isNewThread?: boolean; enabled?: boolean } = {},
) {
  const feature = useScheduledTasksFeature();
  const active =
    enabled && !isNewThread && Boolean(threadId) && feature.available;
  const query = useQuery({
    queryKey: scheduledTaskEventsQueryKey(threadId),
    queryFn: () => fetchThreadScheduledTaskEvents(threadId ?? ""),
    enabled: active,
    staleTime: Infinity,
    retry: false,
  });

  // 和聊天头的任务列表相同的密钥， 因此此选项不添加请求。
  const tasks = useThreadScheduledTasks(threadId, { enabled: active });
  const fingerprint = tasks.data ? threadTasksFingerprint(tasks.data) : null;
  const seen = useRef<{
    threadId: typeof threadId;
    fingerprint: string | null;
  }>({ threadId, fingerprint: null });
  const { refetch } = query;
  useEffect(() => {
    if (seen.current.threadId !== threadId) {
      seen.current = { threadId, fingerprint };
      return;
    }
    const previous = seen.current.fingerprint;
    seen.current.fingerprint = fingerprint;
    // 第一项任务清单是基线，而不是变化。
    if (active && previous !== null && fingerprint !== previous) {
      void refetch();
    }
  }, [active, fingerprint, refetch, threadId]);

  return query;
}

// ---------------------------------------------------------------------------
// Copy
// ---------------------------------------------------------------------------

export type TaskEventKind =
  | "stopped"
  | "autoPaused"
  | "finished"
  | "onceDone"
  | "onceFailed";

/** 跑行的文字:平正，任务标题(粗体),或站站条件(被声明). */
export type TaskEventSegment = {
  kind: "text" | "title" | "condition";
  text: string;
};

export type TaskEventAction = {
  kind: "seeThatRun" | "openTask";
  label: string;
  href: string;
};

export type TaskEventDescription = {
  kind: TaskEventKind;
  /** 主句，分出后视图可以样式标题和条件。 */
  segments: TaskEventSegment[];
  /** 最后一场比赛的结果， 一个单独的句子。 null 当它没有增加。 */
  suffix: string | null;
  /** 主句并后缀为正文。 */
  text: string;
  /** 全站条件(在行夹时用于工具提示); 否则 null. */
  condition: string | null;
  action: TaskEventAction;
};

/** 深链接到任务页面上的任务(一个被删除的任务显示 PR1 被删除的状态). */
export function taskPagePath(taskId: string): string {
  return `/workspace/scheduled-tasks?task_id=${encodeURIComponent(taskId)}`;
}

function segmentsOf(
  template: string,
  values: { title: string; condition?: string; max?: number },
): TaskEventSegment[] {
  const segments: TaskEventSegment[] = [];
  const pattern = /\{(title|condition|max)\}/g;
  let last = 0;
  const pushText = (text: string) => {
    if (!text) {
      return;
    }
    const previous = segments.at(-1);
    if (previous?.kind === "text") {
      previous.text += text;
    } else {
      segments.push({ kind: "text", text });
    }
  };
  for (const match of template.matchAll(pattern)) {
    pushText(gapAfterTitle(template.slice(last, match.index)));
    const name = match[1];
    if (name === "title") {
      segments.push({ kind: "title", text: values.title });
    } else if (name === "condition") {
      segments.push({ kind: "condition", text: values.condition ?? "" });
    } else {
      pushText(String(values.max ?? ""));
    }
    last = (match.index ?? 0) + match[0].length;
  }
  pushText(gapAfterTitle(template.slice(last)));
  return segments;

  // CJK 模板在标题后不放出空格("Q");以拉丁字母或数字结
  // 尾的标题会保留通常的("Daily report 184").
  function gapAfterTitle(text: string): string {
    return segments.at(-1)?.kind === "title" &&
      /[A-Za-z0-9]$/.test(values.title) &&
      /^[\u3400-\u9fff]/.test(text)
      ? ` ${text}`
      : text;
  }
}

/**
 * 主句与后缀句之间有什么关系，主句可以以用户
 * 自己的站点条件结束，通常没有站点，因此后缀
 * 的脚本中会加上一个(.满足:报告出站了).
 * The last run failed." / "…已满足：清单已完成。最后一次运行出错了。").
 * 否则，一个英文空间， 和在全程停留后什么都没有。
 */
export function sentenceGap(main: string, suffix: string): string {
  const cjkSuffix = /^[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]/.test(suffix);
  const end = main.trimEnd();
  if (/[。！？][”’」』）)]*$/.test(end)) {
    return cjkSuffix ? "" : " ";
  }
  if (/[.!?…][”’"')]*$/.test(end)) {
    return " ";
  }
  return cjkSuffix ? "。" : ". ";
}

/** 后结为主后别句。 */
function joinSentences(main: string, suffix: string | null): string {
  if (!suffix) {
    return main;
  }
  return `${main}${sentenceGap(main, suffix)}${suffix}`;
}

function nonEmpty(value: string | null | undefined): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

/**
 * 可读的复制到一行事件， 或者 `null` 客户端不知
 * 道的事件( 一个更新后端)。 文本中从未包含 ID,
 * ISO 倍， enum names 或原始的理由代码。
 */
export function describeTaskEvent(
  event: ScheduledTaskEvent,
  t: Pick<Translations, "scheduledTasks">,
): TaskEventDescription | null {
  const st = t.scheduledTasks;
  const copy = st.events;
  const title = nonEmpty(event.task_title) ?? copy.untitledTask;
  const runThreadId = nonEmpty(event.run_thread_id);
  const seeThatRun: TaskEventAction | null = runThreadId
    ? {
        kind: "seeThatRun",
        label: st.notice.seeThatRun,
        href: pathOfThread(
          runThreadId,
          event.run_agent_name && event.run_agent_name !== "lead_agent"
            ? { agent_name: event.run_agent_name }
            : null,
        ),
      }
    : null;
  const openTask: TaskEventAction = {
    kind: "openTask",
    label: st.actions.openTask,
    href: taskPagePath(event.task_id),
  };

  let kind: TaskEventKind;
  let template: string;
  let condition: string | null = null;
  let action: TaskEventAction;
  let suffix: string | null = null;

  switch (event.event) {
    case "task_stopped": {
      kind = "stopped";
      condition = nonEmpty(event.stop_condition);
      template = condition ? copy.stoppedWithCondition : copy.stopped;
      action = seeThatRun ?? openTask;
      suffix =
        event.run_status === "failed"
          ? copy.suffixLastFailed
          : event.run_status === "unmet"
            ? copy.suffixLastUnmet
            : event.run_status === "interrupted"
              ? copy.suffixLastInterrupted
              : null;
      break;
    }
    case "task_paused": {
      kind = "autoPaused";
      template = copy.autoPaused;
      action = openTask;
      break;
    }
    case "task_finished": {
      if (event.reason_code === "once_done") {
        kind = "onceDone";
        template = copy.onceDone;
        action = seeThatRun ?? openTask;
        break;
      }
      if (event.reason_code === "once_failed") {
        kind = "onceFailed";
        template = copy.onceFailed;
        action = seeThatRun ?? openTask;
        break;
      }
      kind = "finished";
      const max = event.max_runs;
      template =
        event.reason_code === "max_runs" && typeof max === "number" && max > 0
          ? max === 1
            ? copy.finishedOneRun
            : copy.finishedRuns
          : event.reason_code === "end_at"
            ? copy.finishedEnd
            : copy.finished;
      action = openTask;
      suffix =
        event.run_status === "failed"
          ? copy.suffixLastFailed
          : event.run_status === "unmet"
            ? copy.suffixLastUnmet
            : null;
      break;
    }
    default:
      return null;
  }

  const segments = segmentsOf(template, {
    title,
    condition: condition ?? undefined,
    max: event.max_runs ?? undefined,
  });
  const main = segments.map((segment) => segment.text).join("");
  return {
    kind,
    segments,
    suffix,
    text: joinSentences(main, suffix),
    condition,
    action,
  };
}

// ---------------------------------------------------------------------------
// Placement
// ---------------------------------------------------------------------------

type PlaceableGroup = { type: string; messages: Message[] };

export type PlacedTaskEvents = {
  /** 以指数显示的紧接着组群发生的事情，最古老的 */
  afterGroup: Map<number, ScheduledTaskEvent[]>;
  /** 根本没有团体, */
  tail: ScheduledTaskEvent[];
};

function compareEvents(a: ScheduledTaskEvent, b: ScheduledTaskEvent): number {
  const byTime = Date.parse(a.created_at) - Date.parse(b.created_at);
  if (Number.isFinite(byTime) && byTime !== 0) {
    return byTime;
  }
  return a.created_at < b.created_at
    ? -1
    : a.created_at > b.created_at
      ? 1
      : a.id.localeCompare(b.id);
}

/**
 * 每条事件线在对话中走的地方。活动在结束于其
 * `after_run_id` 时(记录时聊天的最新跑道):
 * 返回到最后一个回合， 返回到下一个回合 `human` 之前。 当没
 * 有信件包含运行( 被断开或被压断的历史， 或没有锚) 时， 它会跟
 * 踪最后一个回合。 在一个位置的行由 `created_at` 命令。
 *
 * 虽然旧历史仍在卸下 `hasMoreHistory`,
 * 但缺失的锚可能只是坐在用户尚未滚动
 * 的一页上。这样的事件会被拖回，而不是被放入
 * 底部，它会读作刚刚发生的。一旦转出后，就出现
 * 了。没有锚头的事件仍然会发生在最后一组之后。
 */
export function placeTaskEvents(
  groups: readonly PlaceableGroup[],
  events: readonly ScheduledTaskEvent[],
  { hasMoreHistory = false }: { hasMoreHistory?: boolean } = {},
): PlacedTaskEvents {
  const afterGroup = new Map<number, ScheduledTaskEvent[]>();
  if (groups.length === 0) {
    const placeable = hasMoreHistory
      ? events.filter((event) => !event.after_run_id)
      : events;
    return { afterGroup, tail: [...placeable].sort(compareEvents) };
  }

  // 包含每个运行 ID 的上一组索引。
  const lastGroupOfRun = new Map<string, number>();
  groups.forEach((group, index) => {
    for (const message of group.messages) {
      const runId = getMessageRunId(message);
      if (runId) {
        lastGroupOfRun.set(runId, index);
      }
    }
  });
  const endOfTurn = (index: number) => {
    let end = index;
    while (end + 1 < groups.length && groups[end + 1]!.type !== "human") {
      end += 1;
    }
    return end;
  };

  const lastIndex = groups.length - 1;
  for (const event of events) {
    const anchor = event.after_run_id
      ? lastGroupOfRun.get(event.after_run_id)
      : undefined;
    if (anchor === undefined && event.after_run_id && hasMoreHistory) {
      continue;
    }
    const index = anchor === undefined ? lastIndex : endOfTurn(anchor);
    const bucket = afterGroup.get(index);
    if (bucket) {
      bucket.push(event);
    } else {
      afterGroup.set(index, [event]);
    }
  }
  for (const bucket of afterGroup.values()) {
    bucket.sort(compareEvents);
  }
  return { afterGroup, tail: [] };
}
