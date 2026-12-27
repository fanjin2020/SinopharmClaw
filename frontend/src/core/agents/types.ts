import type { KnowledgeScopeSnapshot } from "@/core/knowledge";
import type { Skill } from "@/core/skills/type";

export interface AgentModelSettings {
  temperature?: number | null;
  max_tokens?: number | null;
}

export type ReasoningEffort = "low" | "medium" | "high";

export interface Agent {
  name: string;
  application_name?: string | null;
  display_name?: string | null;
  description: string;
  model: string | null;
  tool_groups: string[] | null;
  skills: string[] | null;
  mcp_plugins?: string[] | null;
  knowledge_scope?: KnowledgeScopeSnapshot | null;
  allowed_subagents?: string[] | null;
  model_settings?: AgentModelSettings | null;
  thinking_enabled?: boolean | null;
  reasoning_effort?: ReasoningEffort | null;
  soul?: string | null;
  is_assigned?: boolean;
  assigned_skills?: Skill[];
  can_assign?: boolean;
  database_source_ids?: string[];
  database_follow_up_context?: boolean;
  database_capabilities?: DatabaseCapabilities;
}

export interface CreateAgentRequest {
  name: string;
  display_name?: string | null;
  description?: string;
  model?: string | null;
  tool_groups?: string[] | null;
  skills?: string[] | null;
  mcp_plugins?: string[] | null;
  knowledge_scope?: KnowledgeScopeSnapshot | null;
  allowed_subagents?: string[] | null;
  model_settings?: AgentModelSettings | null;
  thinking_enabled?: boolean | null;
  reasoning_effort?: ReasoningEffort | null;
  soul?: string;
}

export interface PortableAgentDefinition extends CreateAgentRequest {
  name: string;
  memory_enabled?: boolean;
}

export interface AgentPackage {
  format: "deerflow.custom-agent";
  version: 1;
  agent: PortableAgentDefinition;
}

export interface UpdateAgentRequest {
  database_source_ids?: string[];
  database_follow_up_context?: boolean;
  database_capabilities?: DatabaseCapabilities;
  display_name?: string | null;
  description?: string | null;
  model?: string | null;
  tool_groups?: string[] | null;
  skills?: string[] | null;
  mcp_plugins?: string[] | null;
  knowledge_scope?: KnowledgeScopeSnapshot | null;
  allowed_subagents?: string[] | null;
  model_settings?: AgentModelSettings | null;
  thinking_enabled?: boolean | null;
  reasoning_effort?: ReasoningEffort | null;
  soul?: string | null;
}

export const reportFormats = ["pdf", "docx", "xlsx"] as const;
export type ReportFormat = (typeof reportFormats)[number];
export interface DatabaseCapabilities {
  auto_route: boolean;
  general_chat: boolean;
  data_query: boolean;
  skill_guidance: boolean;
  report_history: boolean;
  export_formats: ReportFormat[];
}
export const defaultDatabaseCapabilities: DatabaseCapabilities = {
  auto_route: true,
  general_chat: true,
  data_query: true,
  skill_guidance: true,
  report_history: true,
  export_formats: [...reportFormats],
};
