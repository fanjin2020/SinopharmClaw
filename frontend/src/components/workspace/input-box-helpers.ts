import type { Skill } from "@/core/skills";
export {
  SUGGESTION_TEMPLATE_PLACEHOLDER_PATTERN,
  findSuggestionTemplatePlaceholder,
} from "@/core/suggestions/placeholders";

// 后端生请求极限镜 `ThreadGoalRequest.objective` max_length
// 和后端 `MAX_GOAL_OBJECTIVE_CHARS`. ) 将后端生请
// 求极限镜 goal.py 固定在这里，使作曲者在发出后端生请求 PUT 之前可以拒绝超长
// `/goal <objective>`,并显示友好错误而不是表面生请求 HTTP 422.
export const MAX_GOAL_OBJECTIVE_CHARS = 4000;

export function isGoalObjectiveTooLong(objective: string): boolean {
  return objective.length > MAX_GOAL_OBJECTIVE_CHARS;
}

// 活作曲计数器在客观接近极限之前会一直隐藏，
// 因此它只有在用户面临被拒绝的风险时才会
// 浮出水面，而不是给脚步器添加永久的噪音。
export const GOAL_OBJECTIVE_COUNTER_VISIBLE_AT = Math.floor(
  MAX_GOAL_OBJECTIVE_CHARS * 0.9,
);

export type GoalObjectiveCounter = {
  length: number;
  max: number;
  overLimit: boolean;
};

// 从发送到 API 的同解析目标字符串中为作曲
// 家脚脚取出活计数器。 Returns null
// 除非输入是 `/goal <objective>`
// 已活取长度已达能见度阈值的集指令，
// 所以计数器只出现在实际适用于该个案件的上。
export function getGoalObjectiveCounter(
  value: string,
): GoalObjectiveCounter | null {
  const command = parseGoalCommand(value);
  if (command?.kind !== "set") {
    return null;
  }
  const length = command.objective.length;
  if (length < GOAL_OBJECTIVE_COUNTER_VISIBLE_AT) {
    return null;
  }
  return {
    length,
    max: MAX_GOAL_OBJECTIVE_CHARS,
    overLimit: length > MAX_GOAL_OBJECTIVE_CHARS,
  };
}

export type SlashCommandSuggestion = {
  name: string;
  description: string;
};

export type GoalCommand =
  | { kind: "status" }
  | { kind: "clear" }
  | { kind: "set"; objective: string };

export type InputSubmitAction =
  | { kind: "goal"; command: GoalCommand }
  | { kind: "compact" }
  | { kind: "stop" }
  | { kind: "empty" }
  | { kind: "message" };

export type GoalRequestState = {
  controller: AbortController | null;
  sequence: number;
  threadId: string | null;
};

export type ActiveGoalRequest = {
  controller: AbortController;
  sequence: number;
  threadId: string;
};

export function createGoalRequestState(): GoalRequestState {
  return {
    controller: null,
    sequence: 0,
    threadId: null,
  };
}

export function beginGoalRequest(
  state: GoalRequestState,
  threadId: string,
): ActiveGoalRequest {
  state.controller?.abort();
  const controller = new AbortController();
  const request = {
    controller,
    sequence: state.sequence + 1,
    threadId,
  };
  state.controller = controller;
  state.sequence = request.sequence;
  state.threadId = threadId;
  return request;
}

export function abortGoalRequest(state: GoalRequestState): void {
  state.controller?.abort();
  state.controller = null;
  state.sequence += 1;
  state.threadId = null;
}

export function finishGoalRequest(
  state: GoalRequestState,
  request: ActiveGoalRequest,
): void {
  if (
    state.controller === request.controller &&
    state.sequence === request.sequence
  ) {
    state.controller = null;
  }
}

export function isCurrentGoalRequest(
  state: GoalRequestState,
  request: ActiveGoalRequest,
  threadId: string,
): boolean {
  return (
    state.controller === request.controller &&
    state.sequence === request.sequence &&
    state.threadId === threadId &&
    !request.controller.signal.aborted
  );
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (typeof error === "object" &&
      error !== null &&
      Reflect.get(error, "name") === "AbortError")
  );
}

export function getLeadingSlashCommandQuery(value: string): string | null {
  if (!value.startsWith("/")) {
    return null;
  }

  const query = value.slice(1);
  if (query.includes("/") || /\s/.test(query)) {
    return null;
  }

  return query;
}

export function filterSkillsForAgent(
  skills: Skill[],
  agentSkillNames?: string[] | null,
  assignedSkills?: Skill[],
): Skill[] {
  // 未指定时沿用个人目录，空数组表示这次授权没有可用技能。
  const catalog = assignedSkills ?? skills;
  if (!agentSkillNames) {
    return catalog;
  }

  const allowedNames = new Set(agentSkillNames);
  return catalog.filter((skill) => allowedNames.has(skill.name));
}

export function getMatchingSlashCommands(
  query: string,
  commands: SlashCommandSuggestion[],
): SlashCommandSuggestion[] {
  const normalizedQuery = query.toLowerCase();
  return commands.filter(
    ({ name, description }) =>
      name.toLowerCase().includes(normalizedQuery) ||
      description.toLowerCase().includes(normalizedQuery),
  );
}

export function parseGoalCommand(value: string): GoalCommand | null {
  const trimmed = value.trim();
  const match = /^\/goal(?:\s+|$)/i.exec(trimmed);
  if (!match) {
    return null;
  }

  const args = trimmed.slice(match[0].length).trim();
  if (!args) {
    return { kind: "status" };
  }
  if (["clear", "reset", "off"].includes(args.toLowerCase())) {
    return { kind: "clear" };
  }
  return { kind: "set", objective: args };
}

export function parseCompactCommand(value: string): boolean {
  return /^\/(?:compact|context\s+compact)\s*$/i.test(value.trim());
}

export function canPolishInput(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed) {
    return false;
  }
  // 保留了内置命令行被路由到自己的处理器，而不是
  // LLM,所以它们不能被重写。重新使用作曲家使用的同
  // 样的解析器来发送它们，而不是维持第三个平行列表。
  return parseGoalCommand(trimmed) === null && !parseCompactCommand(trimmed);
}

export function getInputSubmitAction({
  text,
  fileCount,
  status,
}: {
  text: string;
  fileCount: number;
  status: string;
}): InputSubmitAction {
  const goalCommand = parseGoalCommand(text);
  if (goalCommand && fileCount === 0) {
    return { kind: "goal", command: goalCommand };
  }
  if (parseCompactCommand(text) && fileCount === 0) {
    return { kind: "compact" };
  }
  if (status === "streaming") {
    return { kind: "stop" };
  }
  if (!text.trim() && fileCount === 0) {
    return { kind: "empty" };
  }
  return { kind: "message" };
}

export async function readGoalResponseError(
  response: Response,
): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") {
      return body.detail;
    }
  } catch {
    // 转接通用信息
  }
  return `HTTP ${response.status}`;
}
