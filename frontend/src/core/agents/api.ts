import { throwGatewayApiError } from "@/core/api/errors";
import {
  gatewayFetch,
  type GatewayRequestInit,
} from "@/core/api/gateway-request";
import type { audienceDelta } from "@/core/organization/audience";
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
    /** 仅保留网关返回的具体原因。网络异常或响应无法解析时，由页面提供本地化提示。 */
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
  const res = await gatewayFetch("/api/agents", { cache: "no-store" });
  if (!res.ok) await throwGatewayApiError(res, "智能体列表读取失败");
  const data = (await res.json()) as { agents: Agent[] };
  return data.agents;
}

export async function listAgentToolGroups(): Promise<string[]> {
  const res = await gatewayFetch("/api/agent-tool-groups", undefined);
  if (!res.ok) {
    throw new Error(`Failed to load agent tool groups: ${res.statusText}`);
  }
  const data = (await res.json()) as { tool_groups: string[] };
  return data.tool_groups;
}

export async function getAgent(name: string): Promise<Agent> {
  const res = await gatewayFetch(
    "/api/agents/{name}",
    { cache: "no-store" },
    { name },
  );
  if (!res.ok) throw new Error(`Agent '${name}' not found`);
  return res.json() as Promise<Agent>;
}

export async function createAgent(request: CreateAgentRequest): Promise<Agent> {
  const res = await gatewayFetch("/api/agents", {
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
  const res = await gatewayFetch("/api/agents/{name}/export", undefined, {
    name,
  });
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
  const res = await gatewayFetch(
    "/api/agents/import",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(agentPackage),
    },
    undefined,
    query,
  );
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
  const res = await gatewayFetch(
    "/api/agents/{name}",
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    },
    { name },
  );
  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(err.detail ?? `Failed to update agent: ${res.statusText}`);
  }
  return res.json() as Promise<Agent>;
}

export async function deleteAgent(name: string): Promise<void> {
  const res = await gatewayFetch(
    "/api/agents/{name}",
    {
      method: "DELETE",
    },
    { name },
  );
  if (!res.ok) throw new Error(`Failed to delete agent: ${res.statusText}`);
}

export type AgentAudience = {
  user_ids: string[];
  company_ids?: string[];
  all_members?: boolean;
};
async function requestAgentAssignments(
  name: string,
  init: GatewayRequestInit<"/api/agents/{name}/assignments">,
): Promise<AgentAudience> {
  const res = await gatewayFetch("/api/agents/{name}/assignments", init, {
    name,
  });
  if (!res.ok) await throwGatewayApiError(res, "智能体分配请求失败");
  return (await res.json()) as AgentAudience;
}

export function loadAgentAssignments(name: string, signal?: AbortSignal) {
  return requestAgentAssignments(name, { signal });
}

export function saveAgentAssignments(
  name: string,
  audience:
    | AgentAudience
    | { delta: ReturnType<typeof audienceDelta>; all_members?: boolean },
) {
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
    res = await gatewayFetch(
      "/api/agents/check",
      undefined,
      undefined,
      `?name=${encodeURIComponent(name)}`,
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
