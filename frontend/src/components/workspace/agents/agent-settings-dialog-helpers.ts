import type { AgentModelSettings } from "@/core/agents";
import type { Model } from "@/core/models/types";

export const MAX_AGENT_OUTPUT_TOKENS = 200_000;

// 哨兵选择值。 空字符串无法使用， 因为 Radix
// Select 保留给占位符， 所以两个"继承" 逃生舱都使
// 用一个独特的符号， 永远无法与真正的模型/ 努力值相撞。
export const DEFAULT_MODEL_VALUE = "__default__";
export const INHERIT_VALUE = "__inherit__";

export type ThinkingSelection = "__inherit__" | "on" | "off";
export type SubagentAccessSelection = "all" | "none" | "selected";

export function allowedSubagentsToSelection(
  value: string[] | null | undefined,
): SubagentAccessSelection {
  if (value == null) return "all";
  return value.length === 0 ? "none" : "selected";
}

export function selectionToAllowedSubagents(
  selection: SubagentAccessSelection,
  selectedNames: string[],
): string[] | null {
  if (selection === "all") return null;
  if (selection === "none") return [];
  return selectedNames;
}

/**
 * 将一个持续 ``thinking_enabled`` ``true`` / ``false``
 * / ``null`` 的图画到三态选择值。 ``null`` /undefined 表示"
 * 继承运行时默认"——这是在思考*在今天*(见 ``_resolve_runtime_option``
 * 于 ``lead_agent/agent.py`` ),因此将平地上下切换到
 * ``false`` 会默默地使对未受破坏的保存的思维失去功能。 明晰"内生"状态(Ingerit).
 * 保留一个不变的保存一个无操作，让用户返回继承。
 */
export function thinkingEnabledToSelection(
  value: boolean | null | undefined,
): ThinkingSelection {
  if (value == null) return INHERIT_VALUE;
  return value ? "on" : "off";
}

/** 逆行-QQlink thinkingEnabledToSelection }为更新请求数据。 */
export function selectionToThinkingEnabled(
  selection: ThinkingSelection,
): boolean | null {
  if (selection === "on") return true;
  if (selection === "off") return false;
  return null;
}

/**
 * 解决其能力能控制思维/推理的模型。
 * 当智能体继承了全球默认 ``__default__``,倒
 * 回了有效默认模式 ``models[0]``,与后端相匹配
 * ``_resolve_model_name``,所以这些
 * 控制不会默默地隐藏在一个没有支撑出一个明确模式的智能体上。
 */
export function resolveEffectiveModel(
  models: Model[],
  modelValue: string,
): Model | undefined {
  if (modelValue === DEFAULT_MODEL_VALUE) return models[0];
  return models.find((m) => m.name === modelValue);
}

export type AgentSettingsValidationError = "temperature" | "max_tokens";

export type ParsedAgentModelSettings =
  | {
      ok: true;
      modelSettings: AgentModelSettings | null;
    }
  | {
      ok: false;
      error: AgentSettingsValidationError;
    };

export function parseAgentModelSettingsDraft({
  temperature,
  maxTokens,
}: {
  temperature: string;
  maxTokens: string;
}): ParsedAgentModelSettings {
  const trimmedTemp = temperature.trim();
  const trimmedMax = maxTokens.trim();

  let temperatureValue: number | null = null;
  if (trimmedTemp !== "") {
    temperatureValue = Number(trimmedTemp);
    if (
      Number.isNaN(temperatureValue) ||
      temperatureValue < 0 ||
      temperatureValue > 2
    ) {
      return { ok: false, error: "temperature" };
    }
  }

  let maxTokensValue: number | null = null;
  if (trimmedMax !== "") {
    maxTokensValue = Number(trimmedMax);
    if (
      !Number.isInteger(maxTokensValue) ||
      maxTokensValue < 1 ||
      maxTokensValue > MAX_AGENT_OUTPUT_TOKENS
    ) {
      return { ok: false, error: "max_tokens" };
    }
  }

  const hasSettings = temperatureValue != null || maxTokensValue != null;
  return {
    ok: true,
    modelSettings: hasSettings
      ? { temperature: temperatureValue, max_tokens: maxTokensValue }
      : null,
  };
}
