/**
 * 聊天卡读取的 `schedule_task` 工具结果，后端能力返回
 * `{action, display, task,...}` (见)
 * `backend/app/gateway/scheduled_task_access.py` `_task_view`); LangChain
 * 将命令序列化到 JSON 工具信息中。只有改变或显示一个任务
 * 的结果才成为卡片。 `list`, `note` 和出错不会。
 */

import { zonedLocalToUtcIso } from "./cron";
import type {
  ScheduledTask,
  ScheduledTaskActiveRunStatus,
  ScheduledTaskStatus,
} from "./types";

export const SCHEDULE_TASK_TOOL_NAME = "schedule_task";

export type ScheduleCardAction =
  | "create"
  | "update"
  | "pause"
  | "resume"
  | "trial"
  | "delete";

const CARD_ACTIONS: ReadonlySet<string> = new Set<ScheduleCardAction>([
  "create",
  "update",
  "pause",
  "resume",
  "trial",
  "delete",
]);

/** 任务预测工具返回 `_task_view`; `delete` 仅返回 id和标题。 */
export type ScheduleToolTask = {
  id: string;
  title?: string | null;
  status?: ScheduledTaskStatus;
  schedule_type?: ScheduledTask["schedule_type"];
  schedule_spec?: Record<string, unknown>;
  timezone?: string;
  /** "2026-10-07 09:00 (亚洲/上海)"; 模范化，从未被渲染过。 */
  next_run_local?: string | null;
  active_run_status?: ScheduledTaskActiveRunStatus | null;
  prompt?: string | null;
  stop_condition?: string | null;
  goal_objective?: string | null;
  max_runs?: number | null;
  /** 格式与 `next_run_local` 相同。 */
  end_at_local?: string | null;
  automatic_runs_used?: number;
  context_mode?: ScheduledTask["context_mode"];
  standing_notes?: string[];
};

export type ScheduleToolResult = {
  action: ScheduleCardAction;
  display: "card" | "text";
  task: ScheduleToolTask;
  trial?: {
    outcome?: "launched" | "queued";
    existing?: boolean;
    thread_id?: string | null;
  };
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function contentText(content: unknown): string | null {
  if (typeof content === "string") {
    return content;
  }
  if (Array.isArray(content)) {
    return content
      .map((part) =>
        typeof part === "string"
          ? part
          : isRecord(part) &&
              part.type === "text" &&
              typeof part.text === "string"
            ? part.text
            : "",
      )
      .join("");
  }
  return null;
}

/**
 * 将 a `schedule_task` 工具消息的内容分析为卡结果，
 * 或 null 对于任何未成功创建/更新/暂停/再使用/重置/trial/
 * 删除一个任务(列表，注释，编码错误，遗留或无法解析的文本)的事务。
 */
export function parseScheduleToolResult(
  content: unknown,
): ScheduleToolResult | null {
  const text = contentText(content);
  let value: unknown = isRecord(content) ? content : null;
  if (text !== null) {
    try {
      value = JSON.parse(text);
    } catch {
      return null;
    }
  }
  if (!isRecord(value) || "error" in value) {
    return null;
  }
  const { action, display, task, trial } = value;
  if (typeof action !== "string" || !CARD_ACTIONS.has(action)) {
    return null;
  }
  if (!isRecord(task) || typeof task.id !== "string" || !task.id) {
    return null;
  }
  return {
    action: action as ScheduleCardAction,
    display: display === "text" ? "text" : "card",
    task: task as ScheduleToolTask,
    ...(isRecord(trial) ? { trial: trial as ScheduleToolResult["trial"] } : {}),
  };
}

const LOCAL_TIME = /^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) \(([^)]+)\)$/;

/** "(2026-10-07-9:00 (亚洲/上海))" → UTC ISO,或 null. */
export function localTimeToIso(
  value: string | null | undefined,
): string | null {
  const match = typeof value === "string" ? LOCAL_TIME.exec(value) : null;
  if (!match) {
    return null;
  }
  try {
    return zonedLocalToUtcIso(`${match[1]}T${match[2]}`, match[3]!);
  } catch {
    return null;
  }
}

/**
 * 工具的任务快照被形状为 a `ScheduledTask`,
 * 用作卡片的第一幅画直到活任务负载。 Fields
 * shapt不携带(上行，上行错误， 智能体) 空。活取补全。
 */
export function snapshotToTask(snapshot: ScheduleToolTask): ScheduledTask {
  return {
    id: snapshot.id,
    thread_id: null,
    context_mode: snapshot.context_mode ?? "fresh_thread_per_run",
    assistant_id: null,
    title: snapshot.title ?? "",
    prompt: snapshot.prompt ?? "",
    schedule_type: snapshot.schedule_type ?? "once",
    schedule_spec: snapshot.schedule_spec ?? {},
    timezone: snapshot.timezone ?? "UTC",
    status: snapshot.status ?? "enabled",
    next_run_at: localTimeToIso(snapshot.next_run_local),
    last_run_at: null,
    last_run_id: null,
    last_thread_id: null,
    last_error: null,
    // 不在快照中。 启动的预定运行是最接近的计数。
    run_count: snapshot.automatic_runs_used ?? 0,
    goal_objective: snapshot.goal_objective ?? null,
    max_runs: snapshot.max_runs ?? null,
    end_at: localTimeToIso(snapshot.end_at_local),
    standing_notes: snapshot.standing_notes ?? [],
    stop_condition: snapshot.stop_condition ?? null,
    automatic_runs_used: snapshot.automatic_runs_used ?? 0,
    active_run_status: snapshot.active_run_status ?? null,
    created_at: "",
    updated_at: "",
  };
}
