import {
  Ban,
  Bot,
  CalendarClock,
  CircleCheck,
  CirclePause,
  CircleX,
  LoaderCircle,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";

import { describeTaskLastError } from "./goal-outcome";
import { isTaskBusy, type ScheduledTask } from "./types";

/** 用于任务徽章的钥匙 `t.scheduledTasks.status`. */
export type TaskStatusKey =
  | "active"
  | "paused"
  | "pausedByAgent"
  | "autoPaused"
  | "running"
  | "finished"
  | "failed"
  | "cancelled";

export type TaskStatusTone = "neutral" | "info" | "warn" | "ok" | "danger";

export type TaskStatusPresentation = {
  key: TaskStatusKey;
  tone: TaskStatusTone;
  icon: LucideIcon;
};

/**
 * 任务标记。 “ 现在就跑” 会在每次运行时获胜， 包括一个重复的任
 * 务， 其 `status` 持续运行时会保留 `enabled`。
 * 暂停智能体或三个被错过的入球会保留 `status: "paused"`,
 * 并且被主机写作 `last_error` 分开显示。
 */
export function presentTaskStatus(
  task: Pick<ScheduledTask, "status" | "active_run_status" | "last_error">,
): TaskStatusPresentation {
  if (isTaskBusy(task)) {
    return { key: "running", tone: "info", icon: LoaderCircle };
  }
  switch (task.status) {
    case "enabled":
      return { key: "active", tone: "ok", icon: CalendarClock };
    case "paused": {
      const note = describeTaskLastError(task.last_error);
      if (note?.kind === "agentStop") {
        return { key: "pausedByAgent", tone: "info", icon: Bot };
      }
      if (note?.kind === "autoPause") {
        return { key: "autoPaused", tone: "warn", icon: TriangleAlert };
      }
      return { key: "paused", tone: "neutral", icon: CirclePause };
    }
    case "completed":
      return { key: "finished", tone: "neutral", icon: CircleCheck };
    case "failed":
      return { key: "failed", tone: "danger", icon: CircleX };
    case "cancelled":
      return { key: "cancelled", tone: "neutral", icon: Ban };
    case "running":
      return { key: "running", tone: "info", icon: LoaderCircle };
  }
}

/** 徽章钥匙的本地化标签 `active` 为 `status.enabled`, `finished` 为 `status.completed`. */
export function taskStatusLabel(
  key: TaskStatusKey,
  labels: {
    enabled: string;
    paused: string;
    running: string;
    completed: string;
    failed: string;
    cancelled: string;
    pausedByAgent: string;
    autoPaused: string;
  },
): string {
  switch (key) {
    case "active":
      return labels.enabled;
    case "finished":
      return labels.completed;
    default:
      return labels[key];
  }
}
