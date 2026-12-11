import { isTaskBusy, type ScheduledTask } from "./types";

export type TaskAction =
  | "pause"
  | "resume"
  | "runNow"
  | "edit"
  | "duplicate"
  | "delete";

/**
 * 为何一个动作被禁用 UI 复制:运行 – `actions.busyRunning`,队列
 * - `actions.busyQueued` (说暂停取消), queuedNoPause
 * - `actions.busyQueuedPaused` (暂停或完成的任务不会暂停),
 * alreadyQueued → `actions.alreadyQueued`, createBlocked → `page.createBlocked`.
 */
export type TaskActionBlockReason =
  | "running"
  | "queued"
  | "queuedNoPause"
  | "alreadyQueued"
  | "createBlocked";

export type TaskActionState = {
  visible: boolean;
  disabled: boolean;
  reason?: TaskActionBlockReason;
};

const TERMINAL: ReadonlySet<ScheduledTask["status"]> = new Set([
  "completed",
  "failed",
  "cancelled",
]);

function state(
  visible: boolean,
  reason?: TaskActionBlockReason,
): TaskActionState {
  return reason
    ? { visible, disabled: true, reason }
    : { visible, disabled: false };
}

/**
 * 任务提供哪些动作， 以及是否现在可以使用这些动作。 仅读 `status`,
 * `schedule_type` 财务报告和已审计财务报表
 * `active_run_status`,所以列表，细节和聊天卡在不加载的情况下达成一致。
 *
 * - 暂停是当任务仍然可以单独运行(主动或一次
 *   性任务中跑),在暂停时恢复，或完成重复任
 *   务(完成的一次性任务则被编辑)时提供的。
 * - 启动/运行的块每次变化 `running`。 排队的块编
 *   辑、删除和恢复 `queued`, 但不能暂停， 取消它;
 *   跑一次只能回跑等待 `alreadyQueued`.
 * - 复制是一个创造，所以在调度器关闭
 *   `createBlocked` 时，它像新任务一样被屏蔽。
 */
export function availableActions(
  task: Pick<ScheduledTask, "status" | "schedule_type" | "active_run_status">,
  { createBlocked }: { createBlocked: boolean },
): Record<TaskAction, TaskActionState> {
  const busy = isTaskBusy(task);
  const queued = !busy && task.active_run_status === "queued";
  const terminal = TERMINAL.has(task.status);
  const pauseVisible = task.status === "enabled" || task.status === "running";
  // 暂停时只停留点( 暂停任务
  // 上排队的试验等待轮到它)。
  const blocked: TaskActionBlockReason | undefined = busy
    ? "running"
    : queued
      ? pauseVisible
        ? "queued"
        : "queuedNoPause"
      : undefined;

  const resumeVisible =
    task.status === "paused" || (terminal && task.schedule_type !== "once");

  return {
    pause: state(pauseVisible, busy ? "running" : undefined),
    resume: state(resumeVisible, blocked),
    runNow: state(
      true,
      busy ? "running" : queued ? "alreadyQueued" : undefined,
    ),
    edit: state(true, blocked),
    duplicate: state(true, createBlocked ? "createBlocked" : undefined),
    delete: state(true, blocked),
  };
}
