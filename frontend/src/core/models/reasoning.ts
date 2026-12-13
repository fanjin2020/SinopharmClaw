import type { Model, ModelReasoningCapabilities } from "./types";

/** 词汇 SinopharmClaw 模式预设和遗留描述文件的使用。 */
export const GENERIC_REASONING_EFFORTS = [
  "minimal",
  "low",
  "medium",
  "high",
] as const;

export type GenericReasoningEffort = (typeof GENERIC_REASONING_EFFORTS)[number];

/**
 * 发送给网关.提供方合同的功值可能在通用套件(例如
 * `max` 或 `xhigh` )之外添加价值，
 * 因此，在为通用套件保持自动完成的同时，仍保持开放。
 */
export type ReasoningEffortValue = GenericReasoningEffort | (string & {});

export type InputMode = "flash" | "thinking" | "pro" | "ultra";

const MODE_EFFORT_PRESETS: Record<InputMode, GenericReasoningEffort> = {
  flash: "minimal",
  thinking: "low",
  pro: "medium",
  ultra: "high",
};

const UNSUPPORTED: ModelReasoningCapabilities = {
  thinking: "unsupported",
  effort: null,
  history: null,
  source: "legacy",
};

/**
 * 将模型的推理能力正常化。 偏好网关所
 * 预测的合同， 并回到旧后端的后置布
 * 林， 所以每个调用方都读取一个形状。
 */
export function getReasoningCapabilities(
  model: Model | null | undefined,
): ModelReasoningCapabilities {
  if (!model) {
    return UNSUPPORTED;
  }
  if (model.reasoning) {
    return model.reasoning;
  }
  return {
    thinking: model.supports_thinking ? "optional" : "unsupported",
    effort: model.supports_reasoning_effort
      ? { values: [...GENERIC_REASONING_EFFORTS], default: null, aliases: {} }
      : null,
    history: null,
    source: "legacy",
  };
}

export function supportsThinking(model: Model | null | undefined): boolean {
  return getReasoningCapabilities(model).thinking !== "unsupported";
}

export function isThinkingRequired(model: Model | null | undefined): boolean {
  return getReasoningCapabilities(model).thinking === "required";
}

/** 努力值 UI 可能为这个模型提供，按显示顺序排列。 */
export function getReasoningEffortOptions(
  model: Model | null | undefined,
): string[] {
  return getReasoningCapabilities(model).effort?.values ?? [];
}

/**
 * 将请求的尝试映射到模型接受的值上。
 *
 * - `undefined` 留 `undefined` (网关适用合同违约)。
 * - 遗留配置只保留其公布的通用值。用户切
 *   换模型时，只保留一个被记住的合同值。
 * - 已申报的合同保留了公认的价值，通过合同的
 *   别名绘制通用价值图，否则就回到合同违约。
 */
export function resolveReasoningEffort(
  model: Model | null | undefined,
  requested: ReasoningEffortValue | undefined,
): ReasoningEffortValue | undefined {
  if (requested === undefined) {
    return undefined;
  }
  const capabilities = getReasoningCapabilities(model);
  if (capabilities.source === "legacy") {
    return capabilities.effort?.values.includes(requested)
      ? requested
      : undefined;
  }
  const effort = capabilities.effort;
  if (!effort) {
    return undefined;
  }
  if (effort.values.includes(requested)) {
    return requested;
  }
  const alias = effort.aliases[requested];
  if (alias !== undefined) {
    return alias;
  }
  return effort.default ?? undefined;
}

/**
 * 将聊天模式刻入模型支持的内容:没有思维模式的模型上没有
 * 思维模式，从没有 `flash` 刻入需要思维的模型上。
 */
export function getResolvedMode(
  mode: InputMode | undefined,
  model: Model | null | undefined,
): InputMode {
  const { thinking } = getReasoningCapabilities(model);
  if (thinking === "unsupported") {
    return "flash";
  }
  if (thinking === "required") {
    if (mode === "flash") {
      return "thinking";
    }
    return mode ?? "pro";
  }
  return mode ?? "pro";
}

/** 模式预设的工程被标注在模型的合同上 */
export function reasoningEffortForMode(
  mode: InputMode,
  model: Model | null | undefined,
): ReasoningEffortValue | undefined {
  return resolveReasoningEffort(model, MODE_EFFORT_PRESETS[mode]);
}
