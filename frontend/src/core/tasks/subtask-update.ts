import { mergeSteps } from "./steps";
import type { Subtask } from "./types";

export function isTerminalSubtaskStatus(status: Subtask["status"] | undefined) {
  return status === "completed" || status === "failed";
}

/**
 * 纯状态过渡，用于单个子任务更新#3779.
 *
 * 与 React 钩相分离，以便它能够进行单位测试，关键是，从交给功能更新器
 * `setTasks` 的*latst * `previous` 中，可以计算出
 * `next` 钩子，而不是在关闭时捕获到的一记Stale `tasks` 快照。 衍
 * 生 `next` 从任何 `previous` 中，呼叫者通过，就是让飞行中
 * `fetchSubtaskSteps().then(...)` 合并到当前状态的。
 * 而不是打乱 SSE 步骤/ 兄弟姐妹的子任务同时到达。
 *
 * `steps` 被作为三角洲:它们被合并为 `previous.steps`
 * (由 message_index 被更新/订购)
 * 而不是被替换，所以活地 SSE 步并被取去被扩展回填建立一时的。
 */
export function computeNextSubtask(
  previous: Subtask | undefined,
  task: Partial<Subtask> & { id: string },
): { next: Subtask; becameTerminal: boolean; changed: boolean } {
  const previousStatus = previous?.status;

  // MessageList 在同一参数中解析匹配
  // ToolMessage 之前写出待定的任务调用状态。 将终端
  // 结果稳定在下一个参数中， 这样更新的通知就不会循环。
  const next = {
    ...previous,
    ...task,
    ...(task.status === "in_progress" && isTerminalSubtaskStatus(previousStatus)
      ? { status: previousStatus }
      : {}),
  } as Subtask;

  if (task.steps) {
    next.steps = mergeSteps(previous?.steps ?? [], task.steps);
  }

  // 用法事件是累积快照。一个被延迟的旧框绝不能
  // 使折叠的卡片看起来比它已经花费的代币更少。
  if (
    task.usage &&
    previous?.usage &&
    task.usage.totalTokens < previous.usage.totalTokens
  ) {
    next.usage = previous.usage;
  }

  const becameTerminal =
    isTerminalSubtaskStatus(next.status) && previousStatus !== next.status;

  return { next, becameTerminal, changed: subtaskChanged(previous, next) };
}

/**
 * 已经 `next` 与 `previous`?
 *
 * 终点站 ToolMessage 重新在 * every * 上显示
 * MessageList 使、 `parseSubtaskResult` 重
 * 建 `modelName`/`usage` 每次将新对象切入。按值(而非
 * 参考值)进行比较，就是让钩子跳过冗余对象 `setTasks` 代表一
 * 个幂等重新分割——没有它，新对象身份将驱动无限渲染回环一次子智能体结束。
 */
function subtaskChanged(prev: Subtask | undefined, next: Subtask): boolean {
  if (!prev) {
    return true;
  }
  return (
    prev.status !== next.status ||
    prev.modelName !== next.modelName ||
    prev.result !== next.result ||
    prev.error !== next.error ||
    prev.stopReason !== next.stopReason ||
    prev.subagent_type !== next.subagent_type ||
    prev.description !== next.description ||
    prev.prompt !== next.prompt ||
    prev.latestMessage !== next.latestMessage ||
    prev.steps !== next.steps ||
    !usageEquals(prev.usage, next.usage)
  );
}

function usageEquals(a: Subtask["usage"], b: Subtask["usage"]): boolean {
  if (a === b) {
    return true;
  }
  if (!a || !b) {
    return false;
  }
  return (
    a.inputTokens === b.inputTokens &&
    a.outputTokens === b.outputTokens &&
    a.totalTokens === b.totalTokens
  );
}

export type SubtaskNotification = "eager" | "deferred" | "none";

/**
 * 决定 `useUpdateSubtask` 应如何公布计算出的过渡。
 *
 * - `deferred`: 终端过渡。这些在到达时 MessageList 制作(它
 *   描述 ToolMessage ),所以我们决不能 `setTasks` 中途放弃;
 *   钩子翻转一个回放，然后以后退效果发布。
 * - `eager`:一个实际改变状态的活版 SSE 更新(steps /
 *   latestMessage /model / use)——立即从Aync回调中发布。
 * - `none`:没什么变化。 关键是， 重新分解的终端结果仍然携
 *   带 `modelName` / `usage`, 因此， 停止
 *   渲染循环的就是在 `changed` 上取笑(不仅仅是存在)。
 */
export function subtaskNotification(
  task: Partial<Subtask> & { id: string },
  transition: { becameTerminal: boolean; changed: boolean },
): SubtaskNotification {
  if (transition.becameTerminal) {
    return "deferred";
  }
  if (
    transition.changed &&
    (task.latestMessage || task.steps || task.modelName || task.usage)
  ) {
    return "eager";
  }
  return "none";
}
