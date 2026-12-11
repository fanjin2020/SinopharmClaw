import type { Message } from "@langchain/langgraph-sdk";

import type { Translations } from "@/core/i18n/locales/types";
import {
  extractTextFromMessage,
  isHiddenFromUIMessage,
} from "@/core/messages/utils";
import {
  CHECK_FAILURE_CODES,
  goalReasonKeyOf,
  type GoalReasonKey,
} from "@/core/scheduled-tasks/goal-outcome";
import type { GoalState, ThreadGoalOutcome } from "@/core/threads/types";

/** 键 `goal_outcome`,按顺序 `contracts/thread_goal_contract.json` 列出。 */
export const GOAL_OUTCOME_KEYS = [
  "status",
  "objective",
  "goal_created_at",
  "achieved_at",
  "continuation_count",
  "max_continuations",
  "reason",
  "relied_on_assumption",
  "reply_message_id",
] as const satisfies readonly (keyof ThreadGoalOutcome)[];

/**
 * 英语 `last_evaluation.reason`
 * 值主机写作，而不是评价员写作(合同
 * `host_reason_texts` ),它们从未显示为评价员的笔记。
 */
export const GOAL_HOST_REASON_TEXTS: readonly string[] = [
  "No visible assistant evidence is available yet.",
  "The turn ended on a question to the user that has not been answered.",
  "No durable assistant end-of-turn receipt was available.",
  "The run reached its step limit before finishing.",
];

export function isThreadGoalOutcome(
  value: unknown,
): value is ThreadGoalOutcome {
  // 原始的或数组没有 `status`,所以这个也拒绝它们。
  const record = value as Record<string, unknown> | null;
  return (
    record?.status === "achieved" &&
    typeof record.objective === "string" &&
    typeof record.goal_created_at === "string"
  );
}

/** True 当 `outcome` 记录了这个目标，而不是一个有同文的更早的目标。 */
export function sameGoalInstance(
  goal: Pick<GoalState, "objective" | "created_at">,
  outcome: Pick<ThreadGoalOutcome, "objective" | "goal_created_at">,
): boolean {
  return (
    goal.objective === outcome.objective &&
    (goal.created_at ?? "") === outcome.goal_created_at
  );
}

/** 一份符合要求的记录的身份。同一目标文本的后一份记录有所不同。 */
export function goalOutcomeKey(outcome: ThreadGoalOutcome | null): string {
  if (!outcome) {
    return "none";
  }
  const { objective, goal_created_at, achieved_at } = outcome;
  return [objective, goal_created_at, achieved_at].join("|");
}

/**
 * 消息是否显示对话的动向: 可见的人类信息， 或
 * 带有文字的可见 AI 信息。 后端将满足的记录锁
 * 定在最新的可见 AI 信息上， 因此， 仅使用
 * 工具调用或空空的 AI 消息， 也并非后期转折。
 */
function isVisibleConversationMessage(message: Message): boolean {
  return (
    !isHiddenFromUIMessage(message) &&
    (message.type === "human" ||
      (message.type === "ai" &&
        extractTextFromMessage(message).trim().length > 0))
  );
}

/**
 * "目标已满足"在主播回复在对话中时保持时态，
 * 之后没有出现任何可见信息，从服务器状态并加
 * 消息中衍生出来，因此重新加载与活视图一致。
 */
export function isGoalOutcomeCurrent(
  outcome: Pick<ThreadGoalOutcome, "reply_message_id">,
  messages: readonly Message[],
): boolean {
  const anchorId = outcome.reply_message_id;
  const anchorIndex = anchorId
    ? messages.findIndex((message) => message.id === anchorId)
    : -1;
  return (
    anchorIndex >= 0 &&
    !messages.slice(anchorIndex + 1).some(isVisibleConversationMessage)
  );
}

/** 站立副本一行出 `inputBox.goalBar.next`. */
export type GoalNextKey = keyof Translations["inputBox"]["goalBar"]["next"];
export type GoalStopKey = Exclude<GoalNextKey, "paused">;
/** 下一个是谁:琥珀"停止", 初级"等待你", 哑了。 */
export type GoalBarChip = "stopped" | "waitingForYou" | "waiting" | "unchecked";

export type GoalBarView =
  | { kind: "none" }
  | { kind: "set"; goal: GoalState }
  | { kind: "inProgress"; goal: GoalState }
  | { kind: "continuing"; goal: GoalState; count: number; max: number }
  | {
      kind: "stopped";
      goal: GoalState;
      stop: GoalStopKey;
      chip: GoalBarChip;
      reasonKey: GoalReasonKey | null;
      count: number;
      max: number;
      /** 评价者自己的话。 null 当主持人写出原因时。 */
      note: string | null;
      /** 立体代码，只有在这个建筑没有复制件时才使用。 */
      rawCode: string | null;
    }
  | { kind: "paused"; goal: GoalState; count: number; max: number }
  | {
      kind: "met";
      outcome: ThreadGoalOutcome;
      count: number;
      max: number;
      reliedOnAssumption: boolean;
      note: string | null;
    };

function countOf(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0
    ? Math.floor(value)
    : 0;
}

function evaluatorNote(reason: unknown): string | null {
  const note = typeof reason === "string" ? reason.trim() : "";
  return note && !GOAL_HOST_REASON_TEXTS.includes(note) ? note : null;
}

type StopRow = { stop: GoalStopKey; chip: GoalBarChip };

// 以共享原因键对一对一进行映射的立体代码。
const STOP_BY_REASON: Partial<Record<GoalReasonKey, StopRow>> = {
  noProgress: { stop: "noProgress", chip: "stopped" },
  tokenCapped: { stop: "tokenCapped", chip: "stopped" },
  loopCapped: { stop: "loopCapped", chip: "stopped" },
  recursionCapped: { stop: "recursionCapped", chip: "stopped" },
  missingEvidence: { stop: "missingEvidence", chip: "stopped" },
  runFailed: { stop: "runFailed", chip: "stopped" },
  externalWait: { stop: "external", chip: "waiting" },
};

function stopRowOf(
  code: string,
  max: number,
  hasOpenHumanInputCard: boolean,
): StopRow {
  if (CHECK_FAILURE_CODES.includes(code)) {
    return { stop: "unchecked", chip: "unchecked" };
  }
  const reasonKey = goalReasonKeyOf(code);
  if (reasonKey === "maxContinuations") {
    return { stop: max > 0 ? "limit" : "autoOff", chip: "stopped" };
  }
  if (reasonKey === "needsUserInput") {
    // 要么在开出的问题卡上结束转弯，要么评价
    // 者看到智能体猜想。只有第一个问题有答案。
    const stop = hasOpenHumanInputCard ? "needsInputCard" : "needsInputReply";
    return { stop, chip: "waitingForYou" };
  }
  const row = reasonKey ? STOP_BY_REASON[reasonKey] : undefined;
  return row ?? { stop: "unknown", chip: "stopped" };
}

/**
 * 入球栏状态。 一个活跃的入球总是胜过一个已实现的记
 * 录。 而运行的流， 先前运行留下的站起原因则不显示。
 * 倒置:站起后再暂停自动接续，再平平分入球。
 * `outcome` 是已经判断为有流的纪录 `useActiveGoal`.
 */
export function describeGoalBar({
  goal,
  outcome,
  isRunning,
  hasOpenHumanInputCard = false,
}: {
  goal: GoalState | null;
  outcome: ThreadGoalOutcome | null;
  isRunning: boolean;
  hasOpenHumanInputCard?: boolean;
}): GoalBarView {
  if (goal) {
    const evaluation = goal.last_evaluation;
    const code = evaluation?.stand_down_reason?.trim() ?? "";
    const count = countOf(goal.continuation_count);
    const max = countOf(goal.max_continuations);
    if (isRunning) {
      return !code && evaluation?.satisfied !== true && count > 0
        ? { kind: "continuing", goal, count, max }
        : { kind: "inProgress", goal };
    }
    if (code) {
      const row = stopRowOf(code, max, hasOpenHumanInputCard);
      return {
        kind: "stopped",
        goal,
        ...row,
        reasonKey: goalReasonKeyOf(code),
        count,
        max,
        // 失败的检查没有判断力可以显示，
        // 即使存储的评分表示满意。
        note:
          row.stop === "unchecked" ? null : evaluatorNote(evaluation?.reason),
        rawCode: row.stop === "unknown" ? code : null,
      };
    }
    if (evaluation && count > 0) {
      // 无检查符注:当一个满意的判决的清晰度被
      // 跳过时，存储的评价是之前未实现的评价。
      return { kind: "paused", goal, count, max };
    }
    return { kind: "set", goal };
  }
  if (outcome) {
    return {
      kind: "met",
      outcome,
      count: countOf(outcome.continuation_count),
      max: countOf(outcome.max_continuations),
      reliedOnAssumption: outcome.relied_on_assumption === true,
      note: evaluatorNote(outcome.reason),
    };
  }
  return { kind: "none" };
}

function fill(template: string, values: Record<string, string | number>) {
  // 函数替换器，所以一个目标与 `$&` / `$1` 保持字面。
  return template.replace(/\{(\w+)\}/g, (match, key: string) =>
    key in values ? String(values[key]) : match,
  );
}

export type GoalBarCopy = {
  /** 界面标签为 “Goal” 或 “Goal met”。 */
  label: string;
  objective: string;
  /** 状态芯片。 null,用于平面设定的入球和已实现的入球。 */
  chip: string | null;
  /** 已实现入球自动连续计分。 null,当它从未自动连续。 */
  meta: string | null;
  /** 第二行:为什么停了，接下来该做什么。 */
  detail: string | null;
  /** 活区域文本。未宣布的国家为空。 */
  announcement: string;
};

/** 目标条状态本地化副本。 null 当没有显示条时。 */
export function describeGoalBarCopy(
  view: GoalBarView,
  t: Translations,
): GoalBarCopy | null {
  const bar = t.inputBox.goalBar;
  const announce = (status: string, detail: string) =>
    fill(bar.announce, { status, detail });
  if (view.kind === "none") {
    return null;
  }
  if (view.kind === "met") {
    const { count } = view;
    return {
      label: t.scheduledTasks.goal.met,
      objective: view.outcome.objective,
      chip: null,
      meta:
        count === 1
          ? bar.autoContinuedOnce
          : count > 1
            ? fill(bar.autoContinuedMany, { count })
            : null,
      detail: null,
      announcement: announce(t.scheduledTasks.goal.met, view.outcome.objective),
    };
  }
  const copy: GoalBarCopy = {
    label: t.inputBox.goalLabel,
    objective: view.goal.objective,
    chip: null,
    meta: null,
    detail: null,
    announcement: "",
  };
  // 停止并暂停行会宣布他们的芯片与下一步。
  const withDetail = (chip: string, detail: string) => ({
    ...copy,
    chip,
    detail,
    announcement: announce(chip, detail),
  });
  switch (view.kind) {
    case "set":
      return copy;
    case "inProgress":
      return { ...copy, chip: bar.inProgress };
    case "continuing": {
      const chip = fill(t.inputBox.goalContinuing, {
        count: view.count,
        max: view.max,
      });
      return { ...copy, chip, announcement: announce(copy.label, chip) };
    }
    case "paused":
      return withDetail(
        bar.paused,
        fill(bar.next.paused, { count: view.count, max: view.max }),
      );
    case "stopped": {
      const goalCopy = t.scheduledTasks.goal;
      // 只有"未检查"行命名其原因，在"Couldn't check
      // the goal"后被预定的页面词中，其芯片已经显示。
      const uncheckedReasons: Partial<Record<GoalReasonKey, string>> =
        bar.uncheckedReasons;
      const reason = view.reasonKey
        ? (uncheckedReasons[view.reasonKey] ?? goalCopy.reasons[view.reasonKey])
        : goalCopy.unchecked;
      return withDetail(
        view.chip === "unchecked" ? goalCopy.unchecked : bar[view.chip],
        fill(bar.next[view.stop], { count: view.count, max: view.max, reason }),
      );
    }
  }
}

/**
 * 区域与细节的关键在于:一个新的状态，或者另一个目标
 * (a 会话切换)的相同状态，改变它。 流回重力和上
 * 升的计数器没有，一个设定或进展中的目标没有被沉默。
 */
export function goalBarAnnounceKey(view: GoalBarView): string {
  if (
    view.kind === "none" ||
    view.kind === "set" ||
    view.kind === "inProgress"
  ) {
    return "";
  }
  if (view.kind === "met") {
    return `met:${goalOutcomeKey(view.outcome)}`;
  }
  const state = view.kind === "stopped" ? `stopped:${view.stop}` : view.kind;
  return [state, view.goal.objective, view.goal.created_at].join("|");
}

/**
 * *server*目标的稳定签名，用于决
 * 定乐观的客户端覆接何时会回向服务器状态。
 *
 * 它在每次设定出新目标 `created_at`,智能体自动续站
 * `continuation_count` / `updated_at`,或后端澄清/
 * 满意目标 `null` 时都会有所改变。 `useActiveGoal` 当
 * 这起关键变化时，它重新显示其乐观的复制品，因此流接续计数器从未被永久阴影。
 */
export function goalReconciliationKey(goal: GoalState | null): string {
  if (!goal) {
    return "none";
  }
  return [
    goal.objective,
    goal.status,
    goal.created_at ?? "",
    goal.updated_at ?? "",
    goal.continuation_count ?? 0,
  ].join("|");
}
