import type { AIMessage } from "@langchain/langgraph-sdk";

import type { TokenUsage } from "../messages/usage";

import type { SubtaskStep } from "./steps";

export interface Subtask {
  id: string;
  status: "in_progress" | "completed" | "failed";
  subagent_type: string;
  description: string;
  /** 有效 SinopharmClaw 模式选择此子智能体运行。 */
  modelName?: string;
  /** 最新累计快照报道，同时运行子智能体。 */
  usage?: TokenUsage;
  latestMessage?: AIMessage;
  /**
   * 完整有序的步进历史(助手转出+工具输出) 子智能体。
   * 由 `task_running` 事件累积而成的现场直播，并被回填为历史跑
   * 道#3779的扩展。 取代了"只" latestMessage "的旧行为。
   */
  steps?: SubtaskStep[];
  prompt: string;
  result?: string;
  error?: string;
  /**
   * 为什么护卫帽提前结束跑道 ``token_capped`` / ``turn_capped``
   * / ``loop_capped`` / ``model_length_capped``), or ``undefined`` for a clean run. The pill status stays
   * 普通 ``completed`` / ``failed`` ); 这一点带有盖
   * 子细节，所以未来的徽章可以显示"被盖"而无需解析结果文本#3875 第2阶段。
   */
  stopReason?: string;
}
