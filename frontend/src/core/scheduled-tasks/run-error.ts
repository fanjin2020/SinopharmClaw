import type { ScheduledTaskRun } from "./types";

/** 键为 `t.scheduledTasks.runErrors`. */
export type RunErrorKey =
  | "restarted"
  | "leaseLost"
  | "queueTimeout"
  | "pausedWhileQueued"
  | "deletedWhileQueued"
  | "endReached"
  | "interrupted"
  | "launchFailed"
  | "failed";

/**
 * 由主机书面运行出错(后端 `sinopharm/scheduler/host_notes.py` ),由合同/
 * scheduled_goal_notes_contract.json 中 `host_run_errors` 所标注。
 */
export const HOST_RUN_ERRORS: Readonly<Record<string, RunErrorKey>> = {
  "interrupted: gateway restarted before the run reached a terminal state":
    "restarted",
  "interrupted: the owning gateway stopped renewing its run lease": "leaseLost",
  "scheduled task queue wait timeout exceeded": "queueTimeout",
  "scheduled task was paused while queued": "pausedWhileQueued",
  "scheduled task was deleted while queued": "deletedWhileQueued",
  "schedule end condition reached": "endReached",
  "run was interrupted before completion": "interrupted",
};

export type RunErrorDescription = {
  key: RunErrorKey;
  /** 所存储的错误文本，用于"细节"的披露。 null 用于主机笔记。 */
  raw: string | null;
};

/**
 * 运行失败、 中断或跳过可读的运行原因。 使用主机撰写的
 * 笔记映射到自己的密钥。 运行从未获得过智能体运行( R)
 * `run_id == null`)未启动。其他任何
 * 都是未启动，其原始文本仍被"细节"所忽略。 目标结果(
 * "A").`unmet`,并运行仍在返回中 null.
 */
export function describeRunError(
  run: Pick<ScheduledTaskRun, "status" | "error" | "run_id">,
): RunErrorDescription | null {
  const error = run.error?.trim() ? run.error : null;
  if (error) {
    const key = HOST_RUN_ERRORS[error];
    if (key) {
      return { key, raw: null };
    }
  }
  if (
    run.status !== "failed" &&
    run.status !== "interrupted" &&
    run.status !== "skipped"
  ) {
    return null;
  }
  if (run.status === "failed" && run.run_id == null) {
    return { key: "launchFailed", raw: error };
  }
  if (run.status === "interrupted") {
    return { key: "interrupted", raw: error };
  }
  if (run.status === "skipped" && !error) {
    return null;
  }
  return { key: "failed", raw: error };
}
