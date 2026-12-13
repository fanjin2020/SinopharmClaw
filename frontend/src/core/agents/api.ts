import { throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
export { fetchAgentsApiEnabled } from "@/core/features/api";

import type {
  Agent,
  AgentPackage,
  CreateAgentRequest,
  UpdateAgentRequest,
} from "./types";

const BACKEND_UNAVAILABLE_STATUSES = new Set([502, 503, 504]);

export class AgentNameCheckError extends Error {
  constructor(
    message: string,
    public readonly reason: "backend_unreachable" | "request_failed",
    /**
     * 原始后端 `detail` 字符串，当失败来自背端
     * 响应，携带一。 `null`,而未提供细节 e.g.
     * 网络层故障，空响应机体，不可解析机体)——在这
     * 种情况下 `message` 是生成的回退，
     * 如"未检查智能体名:坏网关"和 UI 应该更喜
     * 欢自己的本地化回退而不要表面显示生成的字符串。
     */
    public readonly detail: string | null = null,
  ) {
    super(message);
    this.name = "AgentNameCheckError";
  }
}

export class AgentsApiDisabledError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "AgentsApiDisabledError";
  }
}

function isAgentsApiDisabledDetail(detail: string | undefined): boolean {
  return typeof detail === "string" && detail.includes("agents_api.enabled");
}

export async function listAgents(): Promise<Agent[]> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents`);
  if (!res.ok) throw new Error(`Failed to load agents: ${res.statusText}`);
  const data = (await res.json()) as { agents: Agent[] };
  return data.agents;
}

export async function listAgentToolGroups(): Promise<string[]> {
  const res = await fetch(`${getBackendBaseURL()}/api/agent-tool-groups`);
  if (!res.ok) {
    throw new Error(`Failed to load agent tool groups: ${res.statusText}`);
  }
  const data = (await res.json()) as { tool_groups: string[] };
  return data.tool_groups;
}

export async function getAgent(name: string): Promise<Agent> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents/${name}`);
  if (!res.ok) throw new Error(`Agent '${name}' not found`);
  return res.json() as Promise<Agent>;
}

export async function createAgent(request: CreateAgentRequest): Promise<Agent> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string };
    if (isAgentsApiDisabledDetail(err.detail)) {
      throw new AgentsApiDisabledError(err.detail!);
    }
    throw new Error(err.detail ?? `Failed to create agent: ${res.statusText}`);
  }
  return res.json() as Promise<Agent>;
}

export async function exportAgentPackage(name: string): Promise<AgentPackage> {
  const res = await fetch(
    `${getBackendBaseURL()}/api/agents/${encodeURIComponent(name)}/export`,
  );
  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(err.detail ?? `Failed to export agent: ${res.statusText}`);
  }
  return res.json() as Promise<AgentPackage>;
}

export async function importAgentPackage(
  agentPackage: unknown,
  name?: string,
): Promise<Agent> {
  const query = name ? `?name=${encodeURIComponent(name)}` : "";
  const res = await fetch(`${getBackendBaseURL()}/api/agents/import${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(agentPackage),
  });
  if (!res.ok) {
    const err = (await res.json().catch(() => null)) as {
      detail?: unknown;
    } | null;
    const detail = err?.detail;
    const message = Array.isArray(detail)
      ? detail
          .filter(
            (issue): issue is { msg: string } =>
              typeof issue === "object" &&
              issue !== null &&
              "msg" in issue &&
              typeof issue.msg === "string" &&
              issue.msg.trim().length > 0,
          )
          .map((issue) => issue.msg)
          .join("; ")
      : typeof detail === "string"
        ? detail
        : null;
    throw new Error(
      message?.trim() ? message : `Failed to import agent: ${res.statusText}`,
    );
  }
  return res.json() as Promise<Agent>;
}

export async function updateAgent(
  name: string,
  request: UpdateAgentRequest,
): Promise<Agent> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents/${name}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(err.detail ?? `Failed to update agent: ${res.statusText}`);
  }
  return res.json() as Promise<Agent>;
}

export async function deleteAgent(name: string): Promise<void> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents/${name}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Failed to delete agent: ${res.statusText}`);
}

export type AgentAudience = {
  user_ids: string[];
  company_ids?: string[];
  all_members?: boolean;
};
async function requestAgentAssignments(
  name: string,
  init: RequestInit,
): Promise<AgentAudience> {
  const res = await fetch(
    `${getBackendBaseURL()}/api/agents/${encodeURIComponent(name)}/assignments`,
    init,
  );
  if (!res.ok) await throwGatewayApiError(res, "智能体分配请求失败");
  return (await res.json()) as AgentAudience;
}

export function loadAgentAssignments(name: string, signal?: AbortSignal) {
  return requestAgentAssignments(name, { signal });
}

export function saveAgentAssignments(name: string, audience: AgentAudience) {
  return requestAgentAssignments(name, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(audience),
  });
}

export async function checkAgentName(
  name: string,
): Promise<{ available: boolean; name: string }> {
  let res: Response;
  try {
    res = await fetch(
      `${getBackendBaseURL()}/api/agents/check?name=${encodeURIComponent(name)}`,
    );
  } catch {
    throw new AgentNameCheckError(
      "Could not reach the SinopharmClaw backend.",
      "backend_unreachable",
    );
  }

  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string };
    if (isAgentsApiDisabledDetail(err.detail)) {
      throw new AgentsApiDisabledError(err.detail!);
    }
    if (BACKEND_UNAVAILABLE_STATUSES.has(res.status)) {
      throw new AgentNameCheckError(
        "Could not reach the SinopharmClaw backend.",
        "backend_unreachable",
      );
    }
    const backendDetail = typeof err.detail === "string" ? err.detail : null;
    throw new AgentNameCheckError(
      backendDetail ?? `Failed to check agent name: ${res.statusText}`,
      "request_failed",
      backendDetail,
    );
  }
  return res.json() as Promise<{ available: boolean; name: string }>;
}
