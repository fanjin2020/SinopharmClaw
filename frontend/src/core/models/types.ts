export type ModelThinkingMode = "unsupported" | "optional" | "required";

export interface ModelReasoningEffortCapabilities {
  /** 接受提供方自身词汇中的工作值，以显示顺序排列。 */
  values: string[];
  /** 努力网关适用于打电话者不选择一个。 */
  default: string | null;
  /** SinopharmClaw 通用值(最小/低/中/高)-> 提供方。 */
  aliases: Record<string, string>;
}

/**
 * 由 `/api/models` #5073预测的正常推理能
 * 力合同。 遗留情况简介报告 `source: "legacy"`,
 * 带有通用努力词汇，这是 UI 从布尔人那里假设的。
 */
export interface ModelReasoningCapabilities {
  thinking: ModelThinkingMode;
  effort: ModelReasoningEffortCapabilities | null;
  history: "preserve" | "clear" | null;
  source: "legacy" | "contract";
}

export interface Model {
  id: string;
  name: string;
  model: string;
  display_name: string;
  description?: string | null;
  /** @deprecated 来源于 `reasoning`;为网关老年保留。 */
  supports_thinking?: boolean;
  /** @deprecated 来源于 `reasoning`;为网关老年保留。 */
  supports_reasoning_effort?: boolean;
  reasoning?: ModelReasoningCapabilities | null;
}

export interface TokenUsageSettings {
  enabled: boolean;
}

export interface ModelsResponse {
  models: Model[];
  token_usage: TokenUsageSettings;
}
