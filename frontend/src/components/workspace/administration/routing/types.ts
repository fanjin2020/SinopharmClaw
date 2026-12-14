export interface Agent {
  id: string;
  name: string;
  description: string;
  app: string;
  skills: Record<string, string>;
}
export interface Sample {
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
}
export interface Evaluation {
  total: number;
  correct: number;
  agent_hits: number;
  abstain: number;
  confusion: [string, string, string, string, number][];
}
export interface Version {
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
  };
}
export interface EventRow {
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
  revision: number;
}
export interface Props {
  state: State;
  busy: boolean;
  save: (
    path: string,
    body?: unknown,
    method?: "POST" | "PUT",
  ) => Promise<boolean>;
}
export interface Trial {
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
  multi_task: "多个任务，需确认顺序",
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
