import type { Message } from "@langchain/langgraph-sdk";
import { useCallback, useEffect, useRef, useState } from "react";

import { isGoalState } from "@/core/threads/stream-state";
import type { GoalState, ThreadGoalOutcome } from "@/core/threads/types";
import { useCommittedRef } from "@/core/use-committed-value";

import {
  goalOutcomeKey,
  goalReconciliationKey,
  isGoalOutcomeCurrent,
  isThreadGoalOutcome,
  sameGoalInstance,
} from "./goal-status-helpers";

/** 命令 `/goal` 到底做了什么:设定并清晰地写出目标，状态只读它。 */
export type GoalChangeKind = "set" | "clear" | "status";

export type UseActiveGoalResult = {
  /** 渲染的目标——设定时的乐观覆盖，其他服务器状态。 */
  activeGoal: GoalState | null;
  hasGoal: boolean;
  /** 目前的"目标已实现"纪录。 null,而一入球是活的。 */
  goalOutcome: ThreadGoalOutcome | null;
  /** 应用一个 `/goal` 命令的结果 `null` 隐藏了入球。 */
  setLocalGoal: (goal: GoalState | null, kind: GoalChangeKind) => void;
};

export function resolveActiveGoal(
  localGoal: GoalState | null | undefined,
  serverGoal: GoalState | null | undefined,
): GoalState | null {
  return localGoal !== undefined ? localGoal : (serverGoal ?? null);
}

/**
 * 目标并符合记录来渲染。 一个活动目标胜过任何记录。 一个记录只在它
 * 为当前 `isGoalOutcomeCurrent` 时显示， 而这
 * 个标签的自有 `/goal` 设置或清晰度还没有在服务器上删除它。
 */
export function resolveGoalView({
  localGoal,
  serverGoal,
  serverOutcome,
  hiddenOutcomeKey,
  messages,
}: {
  localGoal: GoalState | null | undefined;
  serverGoal: GoalState | null | undefined;
  serverOutcome: unknown;
  hiddenOutcomeKey: string | null;
  messages: readonly Message[];
}): { activeGoal: GoalState | null; goalOutcome: ThreadGoalOutcome | null } {
  const activeGoal = resolveActiveGoal(localGoal, serverGoal);
  const goalOutcome =
    !activeGoal &&
    isThreadGoalOutcome(serverOutcome) &&
    goalOutcomeKey(serverOutcome) !== hiddenOutcomeKey &&
    isGoalOutcomeCurrent(serverOutcome, messages)
      ? serverOutcome
      : null;
  return { activeGoal, goalOutcome };
}

export function shouldResetLocalGoalOverride({
  serverGoalProvided,
  threadChanged,
}: {
  serverGoalProvided: boolean;
  threadChanged: boolean;
}): boolean {
  if (threadChanged) {
    return true;
  }
  return serverGoalProvided;
}

/** 现值 `goal` 不是积极目标，则算作没有目标。 */
export function normalizeServerGoal(
  value: unknown,
): GoalState | null | undefined {
  return value === undefined ? undefined : isGoalState(value) ? value : null;
}

/**
 * A `/goal` 状态读取，根据与会话数值相同的规则判断。 存储在 `created_at`
 * 之外的一目标会保留。其符合记录的 `goal_created_at` ".
 */
export function normalizeGoalStatusRead(value: unknown): GoalState | null {
  return isGoalState(value) ? value : null;
}

/**
 * 重新调和乐观 `/goal` -command
 * 的结果，以服务器的目标状态及其满足记录。
 *
 * A `/goal` 命令立即通过 `setLocalGoal` 更新了
 * UI. 服务器报告目标状态时的超标收分: a会话开关， 现值 `goal`
 * (新值 `continuation_count`, 站立), 或同一目
 * 标的一个满足记录。 Chat 溪流携带了"No `values` 快照",
 * 因此在第一次运行时实现的目标只作为没有 `goal` 键的框架到达。
 * + `goal_outcome`。 仅缺一键并不
 * 明确， 因为部分值可以省略它。 记录是。 匹配记
 * 录与覆盖目标本身的目标保持一个目标在同一勾选中。
 */
export function useActiveGoal(
  threadId: string,
  serverGoalValue: unknown,
  serverOutcome: unknown,
  messages: readonly Message[],
): UseActiveGoalResult {
  const [localGoal, setLocalGoalState] = useState<GoalState | null | undefined>(
    undefined,
  );
  const [hiddenOutcomeKey, setHiddenOutcomeKey] = useState<string | null>(null);
  const previousThreadIdRef = useRef(threadId);
  const serverGoal = normalizeServerGoal(serverGoalValue);
  const serverGoalProvided = serverGoal !== undefined;
  const serverGoalKey = serverGoalProvided
    ? goalReconciliationKey(serverGoal)
    : "missing";
  const outcome = isThreadGoalOutcome(serverOutcome) ? serverOutcome : null;
  const outcomeKey = goalOutcomeKey(outcome);
  const outcomeRef = useCommittedRef(outcome);

  useEffect(() => {
    const threadChanged = previousThreadIdRef.current !== threadId;
    previousThreadIdRef.current = threadId;
    if (threadChanged) {
      setHiddenOutcomeKey(null);
    }
    if (shouldResetLocalGoalOverride({ serverGoalProvided, threadChanged })) {
      setLocalGoalState(undefined);
    }
  }, [serverGoalKey, serverGoalProvided, threadId]);

  useEffect(() => {
    const met = outcomeRef.current;
    if (!met) {
      return;
    }
    setLocalGoalState((previous) =>
      previous && sameGoalInstance(previous, met) ? undefined : previous,
    );
  }, [outcomeKey, outcomeRef]);

  const setLocalGoal = useCallback(
    (goal: GoalState | null, kind: GoalChangeKind) => {
      setLocalGoalState(goal);
      if (kind !== "status") {
        // 写入删除了服务器上的记录， 但此
        // 标签的值将它保存到下一次运行时。
        setHiddenOutcomeKey(goalOutcomeKey(outcomeRef.current));
      }
    },
    [outcomeRef],
  );

  const { activeGoal, goalOutcome } = resolveGoalView({
    localGoal,
    serverGoal,
    serverOutcome: outcome,
    hiddenOutcomeKey,
    messages,
  });
  return {
    activeGoal,
    hasGoal: Boolean(activeGoal),
    goalOutcome,
    setLocalGoal,
  };
}
