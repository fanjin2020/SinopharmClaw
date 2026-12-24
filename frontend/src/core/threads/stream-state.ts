import type { AgentThreadState, ArtifactEntry, GoalState } from "./types";

type ThreadStatePatch = Partial<AgentThreadState>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * 主动目标作为后端判断一个 `status` "活"),
 * 因此在历史，工人帧或状态读取中出现畸形或不活动
 * `goal`,从未使出，而栏和编辑锁与服务器一致。 POST
 * /state and run input can store one without `created_at`/`updated_at`.
 * 此处 `goal_outcome` 不折叠:只
 * 有工人写得清楚，从未通过 `updates`.
 */
export function isGoalState(value: unknown): value is GoalState {
  return (
    isRecord(value) &&
    typeof value.objective === "string" &&
    value.status === "active"
  );
}

const RENDERED_THREAD_STATE_KEYS = [
  "title",
  "artifacts",
  "tool_artifacts",
  "todos",
  "goal",
];

export function hasRenderedThreadStateUpdate(data: unknown): boolean {
  if (!isRecord(data)) return false;
  return Object.values(data).some(
    (update) =>
      isRecord(update) &&
      RENDERED_THREAD_STATE_KEYS.some((key) => Object.hasOwn(update, key)),
  );
}

function mergeArtifacts(
  existing: AgentThreadState["artifacts"],
  incoming: unknown,
): string[] | undefined {
  if (incoming == null || !Array.isArray(incoming)) {
    return undefined;
  }
  if (!incoming.every((path) => typeof path === "string")) {
    return undefined;
  }

  return [...new Set([...(existing ?? []), ...incoming])];
}

function isArtifactEntry(value: unknown): value is ArtifactEntry {
  return (
    isRecord(value) &&
    [
      "handle",
      "tool_name",
      "tool_call_id",
      "artifact_type",
      "display_name",
      "real_ref",
    ].every((key) => typeof value[key] === "string") &&
    Number.isInteger(value.call_index)
  );
}

function mergeToolArtifacts(
  existing: ArtifactEntry[] | undefined,
  incoming: unknown,
): ArtifactEntry[] | undefined {
  if (!Array.isArray(incoming)) return undefined;
  // 同手更新替换元数据而无需移动一眼顺序。
  // 抓取可以附加一个保存指令在其条目后。
  const byHandle = new Map<string, ArtifactEntry>();
  for (const item of [...(existing ?? []), ...incoming]) {
    if (isArtifactEntry(item)) byHandle.set(item.handle, item);
  }
  let keep = 1000;
  for (let index = incoming.length - 1; index >= 0; index--) {
    const item: unknown = incoming[index];
    if (isRecord(item) && item.op === "trim_to") {
      if (
        typeof item.keep === "number" &&
        Number.isInteger(item.keep) &&
        item.keep > 0
      ) {
        keep = Math.min(item.keep, keep);
      }
      break;
    }
  }
  return [...byHandle.values()].slice(-keep);
}

/**
 * 将 a LangGraph `updates` 帧被倒入聊天
 * UI 所渲染的状态域。 更新按节点名称和载减输入来分组，不完全
 * 的状态快照，因此这些域必须反射 `sinopharm.agents.thread_state`
 * 中被简化的被分配到浅薄的状态域。
 *
 * 故意排除 `messages`. SDK 的
 * `messages-tuple` 管理器拥有块组装和同位相换。 应用节点
 * 的更新消息通过 `mutate` 也会重复信件并绕行块合并。
 */
export function reduceThreadStateUpdates(
  previous: AgentThreadState,
  data: unknown,
): ThreadStatePatch | undefined {
  if (!isRecord(data)) {
    return undefined;
  }

  const patch: ThreadStatePatch = {};
  let artifacts = previous.artifacts;
  let toolArtifacts = previous.tool_artifacts;
  let hasPatch = false;

  for (const update of Object.values(data)) {
    if (!isRecord(update)) {
      continue;
    }

    if (Object.hasOwn(update, "title") && typeof update.title === "string") {
      patch.title = update.title;
      hasPatch = true;
    }

    if (Object.hasOwn(update, "artifacts")) {
      const mergedArtifacts = mergeArtifacts(artifacts, update.artifacts);
      if (mergedArtifacts !== undefined) {
        artifacts = mergedArtifacts;
        patch.artifacts = mergedArtifacts;
        hasPatch = true;
      }
    }

    if (Object.hasOwn(update, "tool_artifacts")) {
      const merged = mergeToolArtifacts(toolArtifacts, update.tool_artifacts);
      if (merged !== undefined) {
        toolArtifacts = merged;
        patch.tool_artifacts = merged;
        hasPatch = true;
      }
    }

    // SinopharmClaw ' merge_todos 将"这个节点没有触摸到todo" null 视为""""""""""""""""""""""""""""""""""""""""""""""""
    // """""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""
    if (
      Object.hasOwn(update, "todos") &&
      update.todos !== null &&
      Array.isArray(update.todos)
    ) {
      patch.todos = update.todos;
      hasPatch = true;
    }

    // merge_goal 同样保留了先前的目标: null 写作。
    if (
      Object.hasOwn(update, "goal") &&
      update.goal !== null &&
      isGoalState(update.goal)
    ) {
      patch.goal = update.goal;
      hasPatch = true;
    }
  }

  return hasPatch ? patch : undefined;
}
