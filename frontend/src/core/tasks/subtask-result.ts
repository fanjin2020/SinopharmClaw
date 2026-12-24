import type { Message } from "@langchain/langgraph-sdk";

import { normalizeTokenUsage } from "../messages/usage";

import type { Subtask } from "./types";

export type SubtaskStatus = Subtask["status"];

export interface SubtaskResultUpdate {
  status: SubtaskStatus;
  result?: string;
  error?: string;
  modelName?: string;
  usage?: Subtask["usage"];
  /**
   * 为什么护卫帽提前结束跑道 ``token_capped`` / ``turn_capped``
   * / ``loop_capped`` / ``model_length_capped``), when the backend stamps ``subagent_stop_reason``. A
   * 限制运行保持正常的药丸状态—— ``completed`` 当它给出一
   * 个最后的答案的时候， ``failed`` 当它没有——所以这个字段
   * 是唯一区分"完成"和"被封"的信号("被封").#3875 第二阶段。
   */
  stopReason?: string;
}

/**
 * 结构化状态按后端邮票每张 ``task`` 张)工具结果张)键为
 * ``ToolMessage.additional_kwargs`` 张).
 *
 * 数值与 Python 合同的缩写相仿， 单位为:
 * ``backend/packages/harness/sinopharm/subagents/status_contract.py``
 * (``SUBAGENT_STATUS_KEY`` / ``SUBAGENT_ERROR_KEY`` /
 * ``SUBAGENT_RESULT_BRIEF_KEY`` / ``SUBAGENT_RESULT_SHA256_KEY`` /
 * ``SUBAGENT_MODEL_NAME_KEY`` /
 * ``SUBAGENT_TOKEN_USAGE_KEY``。结果元数据字段是可选的，并有边框:
 * ``subagent_result_brief`` 载有已完成任务的修饰摘要，
 * ``subagent_result_sha256`` 带全结果摘要。 测试夹具时间
 * ``contracts/subagent_status_contract.json``
 * 将两侧的数值标为相同的值。
 */
export const SUBAGENT_STATUS_KEY = "subagent_status";
export const SUBAGENT_STOP_REASON_KEY = "subagent_stop_reason";
export const SUBAGENT_ERROR_KEY = "subagent_error";
export const SUBAGENT_RESULT_BRIEF_KEY = "subagent_result_brief";
export const SUBAGENT_RESULT_SHA256_KEY = "subagent_result_sha256";
export const SUBAGENT_MODEL_NAME_KEY = "subagent_model_name";
export const SUBAGENT_TOKEN_USAGE_KEY = "subagent_token_usage";
/**
 * 为何护栏盖会提前跑出子智能体 #3875 第2阶段) 镜像 Python
 * ``SUBAGENT_STOP_REASON_VALUES`` 和共享测试夹具
 * 的 ``valid_stop_reason_values``. 球场是可选/
 * 附加的—— 旧前端只读 ``subagent_status`` 根本看不到。
 */
const SUBAGENT_STOP_REASON_VALUES = [
  "token_capped",
  "turn_capped",
  "loop_capped",
  "model_length_capped",
] as const;
const STRUCTURED_SUBAGENT_KEYS = [
  SUBAGENT_STATUS_KEY,
  SUBAGENT_STOP_REASON_KEY,
  SUBAGENT_ERROR_KEY,
  SUBAGENT_RESULT_BRIEF_KEY,
  SUBAGENT_RESULT_SHA256_KEY,
  SUBAGENT_MODEL_NAME_KEY,
  SUBAGENT_TOKEN_USAGE_KEY,
];

const SUCCESS_PREFIX = "Task Succeeded. Result:";
const FAILURE_PREFIX = "Task failed.";
const TIMEOUT_PREFIX = "Task timed out";
const CANCELLED_PREFIX = "Task cancelled by user.";
const POLLING_TIMEOUT_PREFIX = "Task polling timed out";
const ERROR_WRAPPER_PATTERN = /^Error\b/i;

/**
 * 后端地图 ``subagent_status`` 值为QQLink
 * SubtaskStatus }enum. 前端倒塌 ``cancelled``
 * / ``timed_out`` / ``polling_timed_out``
 * 入地 ``failed``,因为子任务卡只使3个
 * 丸分。 更丰富的后端词汇仍然活在需要工具的 ``error`` 上。
 * detail.
 *
 * ``max_turns_reached`` 被保存为被拆解的只读同名别名**:第
 * 1阶段#3949被写入 ``ToolMessage.additional_kwargs``,
 * 在会话历史中被检查，所以旧转弯仍然被携带。 第2阶段#3980停止生产
 * (现在的起帽骑行 ``subagent_stop_reason`` ),但是没有
 * 这个同名别名的话，这些历史卡会被打成一发转 ``in_progress`` 丸。
 * 永远``readStructuredStatus`` 将返回 null 还没
 * ``hasStructuredSubagentMetadata`` 留下来 true 从
 * 兄弟会的密钥。 ``failed`` 保持他们的终端，匹配第一阶段本身是如何实现的。
 * 没有代码路径产生这个值。它只是读侧容忍。
 */
const STRUCTURED_STATUS_TO_SUBTASK: Record<string, SubtaskStatus> = {
  completed: "completed",
  failed: "failed",
  cancelled: "failed",
  timed_out: "failed",
  polling_timed_out: "failed",
  max_turns_reached: "failed",
};

/**
 * 将 a `task` 工具结果) 地图为 QQlink SubtaskStatus }.
 *
 * 后端将任务生命周期事实写入
 * ``ToolMessage.additional_kwargs``. 文本
 * ``content`` 仍然只保留可模式显示内容。 它不解析为协议。
 *
 * 回放 `in_progress` 是无结构化
 * 印花内容的**deliberate **默认。
 * LangChain 只有在工具本身返回后(成功或
 * 被包裹的例外)才会发出一 `ToolMessage`,
 * 所以一个未知形状意味着"合同在我们下面改
 * 变了"——表面显示它作为仍然运行的提示促使操作员
 * 进行调查，在那里急切地标记它最终失败会掩盖漂移。
 */
export function parseSubtaskResult(
  text: string,
  additionalKwargs?: Record<string, unknown> | null,
): SubtaskResultUpdate {
  const structured = readStructuredStatus(additionalKwargs);
  if (!structured) {
    if (!hasStructuredSubagentMetadata(additionalKwargs)) {
      return parseLegacyTaskResult(text.trim());
    }
    return { status: "in_progress" };
  }

  const update: SubtaskResultUpdate = { status: structured.status };
  if (structured.error) {
    update.error = structured.error;
  }
  const structuredResult = readStructuredResultBrief(additionalKwargs);
  if (structured.status === "completed" && structuredResult) {
    update.result = structuredResult;
  }
  const stopReason = readStructuredStopReason(additionalKwargs);
  if (stopReason) {
    update.stopReason = stopReason;
  }
  const modelName = readStructuredModelName(additionalKwargs);
  if (modelName) {
    update.modelName = modelName;
  }
  const usage = readStructuredTokenUsage(additionalKwargs);
  if (usage) {
    update.usage = usage;
  }
  return update;
}

function parseLegacyTaskResult(trimmed: string): SubtaskResultUpdate {
  if (trimmed.startsWith(SUCCESS_PREFIX)) {
    return {
      status: "completed",
      result: trimmed.slice(SUCCESS_PREFIX.length).trim(),
    };
  }

  if (trimmed.startsWith(FAILURE_PREFIX)) {
    return {
      status: "failed",
      error: trimmed.slice(FAILURE_PREFIX.length).trim(),
    };
  }

  if (trimmed.startsWith(TIMEOUT_PREFIX)) {
    return { status: "failed", error: trimmed };
  }

  if (trimmed.startsWith(CANCELLED_PREFIX)) {
    return { status: "failed", error: trimmed };
  }

  if (trimmed.startsWith(POLLING_TIMEOUT_PREFIX)) {
    return { status: "failed", error: trimmed };
  }

  if (ERROR_WRAPPER_PATTERN.test(trimmed)) {
    return { status: "failed", error: trimmed };
  }

  return { status: "in_progress" };
}

export function hasSubtaskToolResult(
  toolCallId: string | undefined,
  messages: Message[],
) {
  if (!toolCallId) {
    return false;
  }
  return messages.some(
    (message) => message.type === "tool" && message.tool_call_id === toolCallId,
  );
}

export function derivePendingSubtaskStatus(
  toolCallId: string | undefined,
  messages: Message[],
  isCurrentTurnLoading: boolean,
): SubtaskStatus {
  if (isCurrentTurnLoading || hasSubtaskToolResult(toolCallId, messages)) {
    return "in_progress";
  }
  return "failed";
}

interface StructuredStatus {
  status: SubtaskStatus;
  error?: string;
}

function readStructuredStatus(
  additionalKwargs: Record<string, unknown> | null | undefined,
): StructuredStatus | null {
  if (!additionalKwargs) return null;
  const rawStatus = additionalKwargs[SUBAGENT_STATUS_KEY];
  if (typeof rawStatus !== "string") return null;
  const mapped = STRUCTURED_STATUS_TO_SUBTASK[rawStatus];
  if (
    mapped === undefined ||
    !Object.hasOwn(STRUCTURED_STATUS_TO_SUBTASK, rawStatus)
  ) {
    return null;
  }
  const rawError = additionalKwargs[SUBAGENT_ERROR_KEY];
  const result: StructuredStatus = { status: mapped };
  if (typeof rawError === "string" && rawError.trim()) {
    result.error = rawError;
  }
  return result;
}

function hasStructuredSubagentMetadata(
  additionalKwargs: Record<string, unknown> | null | undefined,
): boolean {
  if (!additionalKwargs) return false;
  return STRUCTURED_SUBAGENT_KEYS.some((key) =>
    Object.prototype.hasOwnProperty.call(additionalKwargs, key),
  );
}

function readStructuredResultBrief(
  additionalKwargs: Record<string, unknown> | null | undefined,
): string | undefined {
  const value = additionalKwargs?.[SUBAGENT_RESULT_BRIEF_KEY];
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function readStructuredStopReason(
  additionalKwargs: Record<string, unknown> | null | undefined,
): string | undefined {
  const value = additionalKwargs?.[SUBAGENT_STOP_REASON_KEY];
  if (typeof value !== "string") return undefined;
  return SUBAGENT_STOP_REASON_VALUES.includes(
    value as (typeof SUBAGENT_STOP_REASON_VALUES)[number],
  )
    ? value
    : undefined;
}

function readStructuredModelName(
  additionalKwargs: Record<string, unknown> | null | undefined,
): string | undefined {
  const value = additionalKwargs?.[SUBAGENT_MODEL_NAME_KEY];
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function readStructuredTokenUsage(
  additionalKwargs: Record<string, unknown> | null | undefined,
): Subtask["usage"] | undefined {
  return normalizeTokenUsage(additionalKwargs?.[SUBAGENT_TOKEN_USAGE_KEY]);
}
