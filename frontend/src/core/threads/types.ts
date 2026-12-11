import type { Message, Thread } from "@langchain/langgraph-sdk";

import type { ReasoningEffortValue } from "@/core/models/reasoning";

import type { Todo } from "../todos";

export interface GoalState {
  objective: string;
  status: "active";
  created_at: string;
  updated_at: string;
  continuation_count: number;
  max_continuations: number;
  no_progress_count: number;
  max_no_progress_continuations: number;
  last_evaluation?: {
    satisfied: boolean;
    blocker:
      | "none"
      | "missing_evidence"
      | "needs_user_input"
      | "run_failed"
      | "external_wait"
      | "goal_not_met_yet";
    reason: string;
    evidence_summary?: string;
    run_id?: string;
    evaluated_at?: string;
    progress_key?: string;
    stand_down_reason?: string;
  };
}

/**
 * 最新实现目标的记录(即 `goal_outcome` 频道). 只有检
 * 查点写出一个满意的目标，其他目标写出就删除了它。
 * `contracts/thread_goal_contract.json` 将键钉入了。
 * 除去 `core/scheduled-tasks` 中预定运行的 `GoalOutcome`.
 */
export interface ThreadGoalOutcome {
  status: "achieved";
  objective: string;
  /** 已实现的入球为 `created_at`;空去一个没有入球的入球。 */
  goal_created_at: string;
  achieved_at: string;
  continuation_count: number;
  max_continuations: number;
  reason: string;
  relied_on_assumption: boolean;
  /** 判决书的答案是:最新可见 AI 的信息, */
  reply_message_id: string | null;
}

export interface ArtifactEntry {
  handle: string;
  tool_name: string;
  tool_call_id: string;
  call_index: number;
  artifact_type: string;
  display_name: string;
  real_ref: string;
  mime_type?: string | null;
  created_at?: string;
  consumed_by?: string[];
}

export interface AgentThreadState extends Record<string, unknown> {
  title: string;
  messages: Message[];
  artifacts?: string[];
  todos?: Todo[];
  goal?: GoalState | null;
  goal_outcome?: ThreadGoalOutcome | null;
  tool_artifacts?: ArtifactEntry[];
}

export interface AgentClientContext {
  name?: string;
  capabilities?: Record<string, boolean>;
  preferences?: Record<string, string | number | boolean>;
}

export interface AgentThreadContext extends Record<string, unknown> {
  thread_id: string;
  model_name: string | undefined;
  thinking_enabled: boolean;
  is_plan_mode: boolean;
  subagent_enabled: boolean;
  reasoning_effort?: ReasoningEffortValue;
  agent_name?: string;
  client?: AgentClientContext;
}

export interface AgentThread extends Thread<AgentThreadState> {
  context?: AgentThreadContext;
  /**
   * 会话只搜索:自取景者最后一次打开会话后，一个服务器出产的取景
   * 器跑道(时间表， IM, GitHub,扩展)也发生了变化。
   * `null` /absent 当未知(另一个终点，或不是 SQL 读作状态).
   */
  unread?: boolean | null;
}

export interface RunMessage {
  run_id: string;
  seq: number;
  content: Message;
  metadata: {
    caller: string;
    [key: string]: unknown;
  };
  created_at: string;
}

export interface ThreadContextUsage {
  token_count: number;
  max_context_tokens: number | null;
  percentage: number | null;
}

export interface ThreadTokenUsageResponse {
  thread_id: string;
  total_tokens: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_runs: number;
  by_model: Record<string, { tokens: number; runs: number }>;
  by_caller: {
    lead_agent: number;
    subagent: number;
    middleware: number;
  };
  context_usage?: ThreadContextUsage | null;
}
