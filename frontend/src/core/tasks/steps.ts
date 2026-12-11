/**
 * 由活 SSE 共享的子任务步法模型并重载(相接)路径。
 *
 * 问题#3779:只保留最新消息子智能体的子任务卡，所以
 * 较早的步骤被闪出而无一幸存的重载。 A `SubtaskStep`
 * 是子智能体进度的常态可变单位——一个助手转
 * 弯 `kind: "ai"`,携带其工具调用请求)或一个
 * 工具结果 `kind: "tool"`,携带工具输出。
 * 形状为 `subagent.step` 运行活动内容。 `messageToStep`
 * 镜像为现场塑造 `task_running` 事件，它仍然带有原始信息。
 */

export interface SubtaskStepToolCall {
  name?: string;
  args?: unknown;
}

export interface SubtaskStep {
  message_index: number;
  kind: "ai" | "tool";
  text: string;
  truncated?: boolean;
  tool_calls?: SubtaskStepToolCall[];
  tool_name?: string;
}

type RawMessage = {
  type?: string;
  content?: unknown;
  name?: string;
  tool_calls?: { name?: string; args?: unknown; [key: string]: unknown }[];
  [key: string]: unknown;
};

function contentToText(content: unknown): string {
  if (typeof content === "string") {
    return content;
  }
  if (Array.isArray(content)) {
    return content
      .map((block) => {
        if (typeof block === "string") {
          return block;
        }
        if (block && typeof block === "object" && "text" in block) {
          const text = (block as { text?: unknown }).text;
          return typeof text === "string" ? text : "";
        }
        return "";
      })
      .filter(Boolean)
      .join("\n");
  }
  return "";
}

/** 将一原始子智能体消息(活 `task_running` 请求数据)正常化为一步。 */
export function messageToStep(
  message: RawMessage,
  messageIndex: number,
): SubtaskStep {
  const kind = message.type === "tool" ? "tool" : "ai";
  const step: SubtaskStep = {
    message_index: messageIndex,
    kind,
    text: contentToText(message.content),
  };

  if (kind === "tool") {
    step.tool_name = message.name;
  } else {
    step.tool_calls = (message.tool_calls ?? []).map((call) => ({
      name: call.name,
      args: call.args,
    }));
  }

  return step;
}

/**
 * 将动作在子任务卡的时间线#3779中渲染出。 Interleave the
 * 子智能体助手转动和工具步骤， 由 `message_index` 命令:
 *
 * - 工具步骤总是保留(每个行有"子智能体跑出"一行);
 * - AI 步骤只有在带有可见推理文本时才保留
 *   ——这一转弯只要求工具(空白文本)在后面的
 *   工具行之外不添加任何信息，所以它被丢掉;
 * - 当任务是 `completed` 时，一个后继 AI 步骤的编号为
 *   tool_calls 是子智能体最后的答案，卡片已经作为
 *   `task.result` 给出，所以在此放入来，以避免两次显示答案。
 */
export function stepsForDisplay(
  steps: SubtaskStep[] | undefined,
  status: "in_progress" | "completed" | "failed",
): SubtaskStep[] {
  const visible = (steps ?? [])
    .filter((step) => step.kind === "tool" || step.text.trim() !== "")
    .sort((a, b) => a.message_index - b.message_index);

  if (status === "completed") {
    const last = visible[visible.length - 1];
    if (last?.kind === "ai" && !last?.tool_calls?.length) {
      return visible.slice(0, -1);
    }
  }
  return visible;
}

type RunEvent = {
  event_type?: string;
  content?: unknown;
  metadata?: { task_id?: string } & Record<string, unknown>;
};

/**
 * 地图一直运行事件(从 `GET /{rid}/events` )进入子任务的步子，只保留
 * `subagent.step` 事件 `taskId`,订购者为 message_index.
 * 持续 `content` 已经与阶地形状相匹配(这是后端 `build_subagent_step`
 * 所生产的东西),因此这种滤波器，项目和种类#3779都已经相匹配了。
 */
export function eventsToSteps(
  events: RunEvent[],
  taskId: string,
): SubtaskStep[] {
  const steps: SubtaskStep[] = [];
  for (const event of events) {
    if (event.event_type !== "subagent.step") {
      continue;
    }
    const content = event.content as
      | (SubtaskStep & { task_id?: string })
      | undefined;
    const eventTaskId = content?.task_id ?? event.metadata?.task_id;
    if (!content || eventTaskId !== taskId) {
      continue;
    }
    steps.push({
      message_index: content.message_index,
      kind: content.kind,
      text: content.text ?? "",
      truncated: content.truncated,
      tool_calls: content.tool_calls,
      tool_name: content.tool_name,
    });
  }
  return steps.sort((a, b) => a.message_index - b.message_index);
}

/**
 * 合并 `incoming` 步骤为 `existing`, 拆分
 * `message_index`, 并保持结果命令。 用于调和活
 * 化 SSE 步骤和扩展取入的步骤， 而不重复交替交替的共享指数。
 */
export function mergeSteps(
  existing: SubtaskStep[],
  incoming: SubtaskStep[],
): SubtaskStep[] {
  const byIndex = new Map<number, SubtaskStep>();
  for (const step of existing) {
    byIndex.set(step.message_index, step);
  }
  for (const step of incoming) {
    byIndex.set(step.message_index, step);
  }
  return [...byIndex.values()].sort(
    (a, b) => a.message_index - b.message_index,
  );
}
