import type { DispatchPath } from "@/core/api/business-routes";

export interface Agent {
  id: string;
  name: string;
  description: string;
  app: string;
  skills: Record<string, string>;
}
export const intentLabels = {
  route: "业务查询",
  correction: "改查其他目标",
  cancel: "取消或禁止取数",
  clarify: "缺少前文，先澄清",
  general: "普通问答",
} as const;
export type Intent = keyof typeof intentLabels;
export interface Sample {
  intent?: Intent;
  event_id?: string;
  id: string;
  agent_id: string;
  skill: string;
  question: string;
  approved: boolean;
  validation: boolean;
  revision: number;
}
export interface Settings {
  enabled: boolean;
  auto_agents: boolean;
  auto_skills: boolean;
  threshold: number;
  margin: number;
  inherit: boolean;
  scheduled: boolean;
  router_v3: boolean;
  local_planner: boolean;
  learn_routes: boolean;
  shadow_min_samples?: number;
  shadow_app_minimums?: Record<string, number>;
  shadow_min_coverage?: number;
  history_limit?: number;
  history_hours?: number;
  collect_signals?: boolean;
  chat_choices?: boolean;
  train_gated?: boolean;
  auto_release?: boolean;
  auto_compose?: boolean;
  auto_evaluate?: boolean;
  auto_rollback?: boolean;
}
export interface Evaluation {
  total: number;
  correct: number;
  agent_hits: number;
  abstain: number;
  confusion: [string, string, string, string, number][];
}
export interface Plan {
  mode: string;
  steps: {
    step_id: string;
    target: string;
    source_kind: string;
    depends_on: string[];
  }[];
}
export interface Version {
  status: string;
  engine_type: string;
  parent_id: string;
  shadow_at?: string;
  window_complete?: boolean;
  comparison?: {
    count: number;
    changed: number;
    invalid: number;
    valid: number;
    rule_hits?: number;
    effective?: number;
    effective_change_rate?: number | null;
    kinds?: Record<string, { total: number; effective: number }>;
    applications?: Record<
      string,
      { effective: number; minimum: number | null }
    >;
    reasons?: string[];
    completed: number;
    skipped: number;
    timeout: number;
    pending: number;
    failed: number;
    coverage: number;
    ready: boolean;
  };
  id: string;
  created_at: string;
  summary: {
    size: number;
    validation: Evaluation;
    baseline: Evaluation;
    same_features?: number;
    algorithm?: string;
    classes?: number;
    epochs?: number;
    model_bytes?: number;
    centroid?: Evaluation;
    automatic?: boolean;
    increment?: number;
    pair_count?: number;
    projection?: {
      sizes: number[];
      sets: {
        total: number;
        hits: number;
        empty: number;
        multiple: number;
        singleton_wrong: number;
      };
    };
  };
}
export interface EventRow {
  id?: string;
  elapsed_ms?: number | null;
  inherited?: boolean;
  corrected?: boolean;
  signal?: string;
  feedback?: {
    chat: string;
    business: string[];
    actions: string[];
    reasons: string[];
    owners: string[];
    confirmed: boolean;
    reviewed?: boolean;
  } | null;
  routing_tier?: string;
  reward_score?: number | null;
  failure_type?: string;
  l0_retries?: number;
  created_at: string;
  agent_id: string;
  skill: string;
  score: number;
  state: string;
  version: string;
}
export interface State {
  agents: Agent[];
  samples: Sample[];
  settings: Settings;
  active: string;
  versions: Version[];
  events: EventRow[];
  behavior?: {
    cards?: {
      issued: number;
      selected: number;
      pending: number;
      expired: number;
    };
    events?: Record<string, number>;
    signals?: Record<string, number>;
  };
  revision: number;
}
export interface Props {
  state: State;
  busy: boolean;
  save: (
    ...args:
      | [path: "" | DispatchPath<"POST">, body?: unknown, method?: "POST"]
      | [path: DispatchPath<"PUT">, body: unknown, method: "PUT"]
  ) => Promise<boolean>;
}
export interface Trial {
  group?: string;
  depth?: number;
  compose?: boolean;
  operation?: string;
  routing_tier?: string;
  plan_json?: Plan;
  invalid_plan?: boolean;
  app?: string;
  elapsed_ms?: number;
  reasons?: string[];
  source_names?: string[];
  tasks?: { agent: string; skill: string; app: string }[];
  agent: string;
  skill: string;
  score: number;
  state: string;
  period: string;
  company: string;
  intent: string;
  version: string;
  sources: string[];
  candidates: { name: string; id: string; score: number }[];
}
export const statusNames: Record<string, string> = {
  agent: "仅选智能体",
  skill: "命中技能",
  unmatched: "未命中",
  general: "普通问答",
  multi_task: "多个任务",
  cancelled: "已取消取数",
  clarify: "需补充条件",
  ambiguous: "多个智能体接近",
  skill_ambiguous: "需澄清技能",
  off: "调度关闭",
};
export const label = (state: State, id: string, skill: string) => {
  const agent = state.agents.find((a) => a.id === id);
  return [agent?.name ?? (id ? "已不可用" : "通用入口"), skill]
    .filter(Boolean)
    .join(" / ");
};
export const versionName = (id: string) =>
  id ? "版本 " + id.slice(0, 8) : "内置模型";
export const percent = (n: number) => Math.round(n * 100) + "%";
export const selectStyle =
  "bg-background h-9 w-full min-w-0 rounded-md border px-2";
