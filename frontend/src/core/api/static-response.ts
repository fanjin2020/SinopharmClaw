import {
  staticCapabilityCatalog,
  staticCapabilityInstallations,
} from "@/core/capabilities/static";
import { getBackendBaseURL } from "@/core/config";
import type { FeaturesResponse } from "@/core/features/api";
import type { UserMemory } from "@/core/memory/types";

/**
 * 解网关 REST 呼吁在未与后端联系的情况下进行只读演示。
 * 返回 null 资产， 模拟设置重用已存在的
 * 同源源测试夹具。 未知数 API 路由和写入
 * 本地失败， 而不是静悄悄地泄露到配置的网关。
 */
export async function staticApiResponse(
  input: string,
  init?: RequestInit,
): Promise<Response | null> {
  const origin =
    typeof window === "undefined"
      ? `http://${process.env.HOSTNAME ?? "127.0.0.1"}:${process.env.PORT ?? "3000"}`
      : window.location.origin;
  const url = new URL(input, origin);
  const roots = [
    new URL(`${getBackendBaseURL()}/api/`, origin),
    new URL("/api/", origin),
  ];
  const root = roots.find(
    (candidate) =>
      url.origin === candidate.origin &&
      url.pathname.startsWith(candidate.pathname),
  );
  if (!root) return null;

  init?.signal?.throwIfAborted();
  const method = (init?.method ?? "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    return Response.json(
      { detail: "Unavailable in static demo mode" },
      { status: 405 },
    );
  }

  const path = url.pathname.slice(root.pathname.length).replace(/\/$/, "");
  if (path === "capabilities/catalog") {
    return method === "HEAD"
      ? new Response(null)
      : Response.json(staticCapabilityCatalog);
  }
  if (path.startsWith("capabilities/installations/")) {
    const response = await staticCapabilityInstallations(
      path.slice("capabilities/installations/".length),
      origin,
      init,
    );
    return method === "HEAD"
      ? new Response(null, { status: response.status })
      : response;
  }
  // 这些路由已经拥有演示设置数据。 不维护第二个副本。
  if (["skills", "mcp/config", "integrations/lark/status"].includes(path)) {
    return globalThis.fetch(new URL(`/mock/api/${path}`, origin).href, init);
  }

  let data: unknown;
  switch (path) {
    case "features":
      data = {
        agents_api: { enabled: false },
        browser_control: { enabled: false },
        mcp_tasks: { enabled: false },
        subagent_batches: {
          enabled: false,
          repository_available: false,
          worker_running: false,
          max_running: 0,
        },
        conversation_references: { enabled: false, max_references: 0 },
      } satisfies FeaturesResponse;
      break;
    case "channels/providers":
      data = { enabled: false, providers: [] };
      break;
    case "channels/connections":
      data = { connections: [] };
      break;
    case "agents":
      data = { agents: [] };
      break;
    case "subagents":
      data = { subagents: [] };
      break;
    case "suggestions/config":
      data = { enabled: false, max_suggestions: 0 };
      break;
    case "memory":
    case "memory/export": {
      const empty = { summary: "", updatedAt: "" };
      data = {
        version: "1.0",
        lastUpdated: "",
        user: {
          workContext: empty,
          personalContext: empty,
          topOfMind: empty,
          cognitiveStyle: empty,
        },
        history: {
          recentMonths: empty,
          earlierContext: empty,
          longTermBackground: empty,
        },
        facts: [],
      } satisfies UserMemory;
      break;
    }
    default:
      // LangGraph 的静态客户端已经提供了演示文稿。
      // 没有其他的可持久历史或活的象征来获取。
      if (/^threads\/[^/]+\/messages\/page$/.test(path)) {
        data = { data: [], has_more: false, next_before_seq: null };
      } else if (/^threads\/[^/]+\/token-usage$/.test(path)) {
        data = null;
      } else if (
        path === "scheduled-tasks" ||
        /^scheduled-tasks\/[^/]+\/runs$/.test(path) ||
        /^threads\/[^/]+\/scheduled-tasks$/.test(path) ||
        /^threads\/[^/]+\/runs\/[^/]+\/events$/.test(path)
      ) {
        data = [];
      } else {
        return Response.json(
          { detail: "Unavailable in static demo mode" },
          { status: 404 },
        );
      }
  }
  return method === "HEAD" ? new Response(null) : Response.json(data);
}
