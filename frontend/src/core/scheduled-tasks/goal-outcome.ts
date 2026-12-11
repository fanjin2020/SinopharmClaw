import type { ScheduledTask, ScheduledTaskRun } from "./types";

export type GoalReasonKey =
  | "missingEvidence"
  | "needsUserInput"
  | "externalWait"
  | "runFailed"
  | "goalNotMetYet"
  | "maxContinuations"
  | "noProgress"
  | "tokenCapped"
  | "loopCapped"
  | "recursionCapped"
  | "evaluatorFailed"
  | "noDurableEndOfTurn"
  | "threadChanged"
  | "noVerdict";

// 主机定义代码 : `unmet` 发生存储于 `error`键入时，没有 `blocked:`
// 前缀类似 IM 通知地图( E)`_GOAL_REASON_TEXT`).
// counts/ scheduled_goal_notes_contract.json
// 将后端写的代码标出。 未知代码保持可视的逐字记录。
const REASON_KEYS: Record<string, GoalReasonKey> = {
  missing_evidence: "missingEvidence",
  needs_user_input: "needsUserInput",
  external_wait: "externalWait",
  run_failed: "runFailed",
  goal_not_met_yet: "goalNotMetYet",
  max_continuations_reached: "maxContinuations",
  no_progress_detected: "noProgress",
  token_capped: "tokenCapped",
  loop_capped: "loopCapped",
  recursion_capped: "recursionCapped",
  evaluator_failed: "evaluatorFailed",
  no_durable_end_of_turn: "noDurableEndOfTurn",
  thread_changed_after_evaluation: "threadChanged",
  thread_changed_before_continuation: "threadChanged",
  no_verdict: "noVerdict",
};

// 主机写作任务 `last_error` 值，由同一份合同所支撑。
const AGENT_STOP_LAST_ERROR_PREFIX = "stopped by the agent in run ";
const AUTO_PAUSE_LAST_ERROR = "paused after 3 unmet scheduled goal runs";

/**
 * 无法运行的入球检查代码(合同 `check_failure_codes` ).
 * 主持人既不算作失手，也不重写失手的花序，所以 UI
 * 显示"可以不检查入球",而显示"目标未实现".
 */
export const CHECK_FAILURE_CODES: readonly string[] = [
  "evaluator_failed",
  "no_durable_end_of_turn",
  "thread_changed_after_evaluation",
  "thread_changed_before_continuation",
];

/**
 * 机主的名词代码的标签密钥，无论是否包含 `blocked:`
 * 前缀。 null,对于这个构件的代码，该代码并不知情。
 */
export function goalReasonKeyOf(code: string): GoalReasonKey | null {
  return REASON_KEYS[code.replace(/^blocked:/, "")] ?? null;
}

export type GoalOutcome =
  | { kind: "met"; reliedOnAssumption: boolean }
  | { kind: "unmet"; code: string | null; reasonKey: GoalReasonKey | null }
  | { kind: "unchecked"; code: string; reasonKey: GoalReasonKey | null };

/** 完成的发生 null 的成绩，因为运行没有目标结果。 */
export function describeGoalOutcome(
  run: Pick<ScheduledTaskRun, "status" | "error" | "goal_verdict">,
): GoalOutcome | null {
  if (run.status === "unmet") {
    const code = run.error ?? null;
    if (code && CHECK_FAILURE_CODES.includes(code)) {
      return { kind: "unchecked", code, reasonKey: goalReasonKeyOf(code) };
    }
    return {
      kind: "unmet",
      code,
      reasonKey: code ? goalReasonKeyOf(code) : null,
    };
  }
  if (run.status === "success" && run.goal_verdict?.satisfied === true) {
    return {
      kind: "met",
      reliedOnAssumption: run.goal_verdict.relied_on_assumption === true,
    };
  }
  return null;
}

/** True,因发生时智能体要求停止自己的日程。 */
export function requestedScheduleStop(
  run: Pick<ScheduledTaskRun, "run_id" | "stop_requested_run_id">,
): boolean {
  return Boolean(run.run_id) && run.stop_requested_run_id === run.run_id;
}

export type TaskLastNote =
  | { kind: "agentStop" }
  | { kind: "autoPause" }
  | { kind: "goalUnmet"; reasonKey: GoalReasonKey };

/**
 * 识别目标中的主机写入值 `last_error` 并停止最终确定(
 * 后端 `scheduled_task_runs/finalization.py`
 * )。 其他信息都是真实错误消息和返回 null。
 */
export function describeTaskLastError(
  lastError: string | null,
): TaskLastNote | null {
  if (!lastError) {
    return null;
  }
  if (
    lastError.startsWith(AGENT_STOP_LAST_ERROR_PREFIX) &&
    /^\S+$/.test(lastError.slice(AGENT_STOP_LAST_ERROR_PREFIX.length))
  ) {
    return { kind: "agentStop" };
  }
  if (lastError === AUTO_PAUSE_LAST_ERROR) {
    return { kind: "autoPause" };
  }
  const reasonKey = goalReasonKeyOf(lastError);
  return reasonKey ? { kind: "goalUnmet", reasonKey } : null;
}

/** 运行代号为"代理站" `last_error` ("被运行中智能体所停""),"再" null. */
export function parseStopRunId(lastError: string | null): string | null {
  if (!lastError?.startsWith(AGENT_STOP_LAST_ERROR_PREFIX)) {
    return null;
  }
  const runId = lastError.slice(AGENT_STOP_LAST_ERROR_PREFIX.length);
  return /^\S+$/.test(runId) ? runId : null;
}

/**
 * 当暂停任务的运行开始时:当它手头是运行的起跑(或插槽),否则
 * 任务的最后发射时间，但只有当该发射是停止运行(后来的试运行
 * `last_run_at` )时才会开始。 Null 当未知
 * 时，所以没有视图显示另一个运行的时间作为智能体的瞬间被暂停。
 * 每个视图都使用这个单一的源(列表行，卡，通知,"放出").
 */
export function agentStopTime(
  task: Pick<ScheduledTask, "last_error" | "last_run_at" | "last_run_id">,
  run?: Pick<ScheduledTaskRun, "started_at" | "scheduled_for"> | null,
): string | null {
  if (run) {
    return run.started_at ?? run.scheduled_for ?? null;
  }
  const stopRunId = parseStopRunId(task.last_error);
  return stopRunId !== null && stopRunId === task.last_run_id
    ? task.last_run_at
    : null;
}

/**
 * 为何任务停止运行， 由任务和运行状
 * 态所读取( 主机没有另写通知) :
 * - pausedByAgent:要求停止自己的排行榜的跑。
 *   `runThreadId` 是当 `last_error` 中命名的跑在 `runs`
 *   中时跑的聊天。 要求停止(更早的暂停)的跑的又一跑从不支持它。
 * - autoPaused:连续三次排行计划没有达到
 *   目标。最近未达到的排行给出了原因并进行了聊天。
 * - limitReached / endReached:一项完成的任务，安全帽已耗尽。
 * - onceFinished / onceFailed:一次运行或失败的任务。
 * `runs` 是最新运行，最新第一(最新历史页，以
 * 显示的页为准): `last_error` 自动暂停
 * 名称无跑，因此更老的一页会提供更早的错失作为原因。
 */
export type TaskOutcome =
  | { kind: "pausedByAgent"; runThreadId: string | null; at: string | null }
  | {
      kind: "autoPaused";
      latestReasonKey: GoalReasonKey | null;
      latestThreadId: string | null;
      /** 智能体自己的该运行的总结，用用户的语言。 */
      latestSummary: string | null;
    }
  | { kind: "limitReached"; used: number; max: number }
  | { kind: "endReached"; endAt: string }
  | { kind: "onceFinished" }
  | { kind: "onceFailed" };

export function describeTaskOutcome(
  task: Pick<
    ScheduledTask,
    | "status"
    | "schedule_type"
    | "last_error"
    | "last_run_at"
    | "last_run_id"
    | "max_runs"
    | "end_at"
    | "automatic_runs_used"
  >,
  runs: readonly ScheduledTaskRun[],
  now: Date = new Date(),
): TaskOutcome | null {
  if (task.status === "paused") {
    const note = describeTaskLastError(task.last_error);
    if (note?.kind === "agentStop") {
      const stopRunId = parseStopRunId(task.last_error);
      const run =
        stopRunId === null
          ? null
          : (runs.find((item) => item.run_id === stopRunId) ?? null);
      return {
        kind: "pausedByAgent",
        runThreadId: run?.thread_id ?? null,
        at: agentStopTime(task, run),
      };
    }
    if (note?.kind === "autoPause") {
      const latest = runs.find(
        (run) => run.trigger === "scheduled" && run.status === "unmet",
      );
      return {
        kind: "autoPaused",
        latestReasonKey: latest?.error ? goalReasonKeyOf(latest.error) : null,
        latestThreadId: latest?.thread_id ?? null,
        latestSummary: latest?.summary ?? null,
      };
    }
    return null;
  }
  if (task.schedule_type === "once") {
    if (task.status === "completed") return { kind: "onceFinished" };
    if (task.status === "failed") return { kind: "onceFailed" };
    return null;
  }
  if (task.status !== "completed") {
    return null;
  }
  const used = task.automatic_runs_used ?? 0;
  if (typeof task.max_runs === "number" && used >= task.max_runs) {
    return { kind: "limitReached", used, max: task.max_runs };
  }
  if (task.end_at) {
    const endAt = new Date(task.end_at);
    if (!Number.isNaN(endAt.getTime()) && endAt.getTime() <= now.getTime()) {
      return { kind: "endReached", endAt: task.end_at };
    }
  }
  return null;
}
