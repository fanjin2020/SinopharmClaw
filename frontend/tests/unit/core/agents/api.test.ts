/**
 * 错误分类行为测试 `checkAgentName`.
 *
 * 问题#3041:当后端返回非200回應 e.g. 有数据库出错的500回應，
 * 出自行走不当的路由而出道的422回應，或有其他4xx/5xx不是
 * 502/503/504套中出道后， UI 曾将后端细节吞入通称"Could not
 * recognition name comble"回退中，因为只处理的页面级接
 * 取块 `reason === "backend_unreachable"`.
 *
 * 固定带原始后端细节为 `AgentNameCheckError.detail`
 * (从 `message`,它总是具有非空值，因
 * 为 `checkAgentName` 替换生成的回退后端没有发出
 * 任何详细消息的时候， UI 使用情况 `detail` 以决定
 * 是显示一个真正的后端字符串，还是返回到本地化的“无法验证”复制。
 *
 * 这些测试将合同的两半钉住，这样未来的重构者就
 * 不会默默地将细节掉入或将生成的回退漏入 UI.
 */
import { beforeEach, describe, expect, test, rs } from "@rstest/core";

rs.mock("@/core/api/fetcher", () => ({
  fetch: rs.fn(),
}));

rs.mock("@/core/config", () => ({
  getBackendBaseURL: () => "",
}));

import {
  AgentsApiDisabledError,
  checkAgentName,
  exportAgentPackage,
  importAgentPackage,
  updateAgent,
} from "@/core/agents/api";
import { fetch as fetcher } from "@/core/api/fetcher";

const mockedFetch = rs.mocked(fetcher);

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  mockedFetch.mockReset();
});

describe("checkAgentName", () => {
  test("returns availability payload on 200", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(200, { available: true, name: "dealagent" }),
    );
    const result = await checkAgentName("dealagent");
    expect(result).toEqual({ available: true, name: "dealagent" });
  });

  test("treats network-layer fetch rejection as backend_unreachable", async () => {
    mockedFetch.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(checkAgentName("dealagent")).rejects.toMatchObject({
      name: "AgentNameCheckError",
      reason: "backend_unreachable",
    });
  });

  test.each([502, 503, 504])(
    "treats HTTP %i as backend_unreachable",
    async (status) => {
      mockedFetch.mockResolvedValueOnce(
        jsonResponse(status, { detail: "Bad Gateway" }),
      );
      await expect(checkAgentName("dealagent")).rejects.toMatchObject({
        name: "AgentNameCheckError",
        reason: "backend_unreachable",
      });
    },
  );

  test("recognises agents_api disabled detail and throws AgentsApiDisabledError", async () => {
    const detail =
      "Custom-agent management API is disabled. Set agents_api.enabled=true to expose agent and user-profile routes over HTTP.";
    mockedFetch.mockResolvedValueOnce(jsonResponse(403, { detail }));
    await expect(checkAgentName("dealagent")).rejects.toBeInstanceOf(
      AgentsApiDisabledError,
    );
  });

  test("carries backend 422 detail through AgentNameCheckError.detail (issue #3041)", async () => {
    // 这是 `_validate_agent_name`
    // 用户提交一个带有被禁字符的名称—— e.g,
    // 一个后缀空间，一个点，一个中国字符，或者从另一
    // 个窗口粘贴的看不见的白空间时产生的准确响应形状。
    const detail =
      "Invalid agent name 'deal agent'. Must match ^[A-Za-z0-9-]+$ (letters, digits, and hyphens only).";
    mockedFetch.mockResolvedValueOnce(jsonResponse(422, { detail }));

    await expect(checkAgentName("deal agent")).rejects.toMatchObject({
      name: "AgentNameCheckError",
      reason: "request_failed",
      // 完整的细节保存在 `detail` (用于
      // UI ) 上，以识别"真实后端细节与生成的回退
      // " `message` (为堆栈痕迹/日志).
      detail,
      message: detail,
    });
  });

  test("falls back to statusText in message but leaves detail null when backend returns no detail", async () => {
    // 消息回退必须 NOT 掩盖缺乏真实后端细节—
    // —页面级别捕获量依赖 `detail === null`
    // 选择本地化的通用回退，而不是使裸
    // 出"未检查智能体名:内部服务器出错"字符串。
    mockedFetch.mockResolvedValueOnce(
      new Response("", { status: 500, statusText: "Internal Server Error" }),
    );
    await expect(checkAgentName("dealagent")).rejects.toMatchObject({
      name: "AgentNameCheckError",
      reason: "request_failed",
      detail: null,
      message: expect.stringContaining("Internal Server Error"),
    });
  });

  test("treats non-string detail as null (defence against future schema drift)", async () => {
    // 如果后端曾经返回 `{detail: {code, message}}`
    // (今天的认证错误所用的形状)在这个端点上，我们决
    // 不能浮出一 `[object Object]` 字符串。
    // `detail` 应该倒回 null,所以页面使用其本地化回退。
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(500, { detail: { code: "x", message: "y" } }),
    );
    await expect(checkAgentName("dealagent")).rejects.toMatchObject({
      name: "AgentNameCheckError",
      reason: "request_failed",
      detail: null,
    });
  });

  test("does not misclassify a 422 with unrelated detail as agents_api disabled", async () => {
    // 防御深度: 被禁用探测器在下弦上相匹配" agents_api.
    // uniled)",因此，一个422的细微不
    // 慎包含同分弦的细微误入密室。 `_validate_agent_name`
    // 产生的验证细节从未包含。 这项测
    // 试只是断言"无效智能体 name..." 留在了其中。
    // request_failed 分行，即是现在页面所浮出水面的地方。
    const detail =
      "Invalid agent name 'deal.agent'. Must match ^[A-Za-z0-9-]+$ (letters, digits, and hyphens only).";
    mockedFetch.mockResolvedValueOnce(jsonResponse(422, { detail }));
    await expect(checkAgentName("deal.agent")).rejects.not.toBeInstanceOf(
      AgentsApiDisabledError,
    );
  });
});

describe("updateAgent", () => {
  test("serializes per-agent model settings into the request body (issue #4336)", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(200, {
        name: "researcher",
        description: "",
        model: "agent-model",
        tool_groups: null,
        skills: null,
        model_settings: { temperature: 0.2, max_tokens: 12000 },
        thinking_enabled: true,
        reasoning_effort: "high",
      }),
    );

    await updateAgent("researcher", {
      model: "agent-model",
      model_settings: { temperature: 0.2, max_tokens: 12000 },
      thinking_enabled: true,
      reasoning_effort: "high",
    });

    const [, init] = mockedFetch.mock.calls[0]!;
    expect(init?.method).toBe("PUT");
    const body = JSON.parse(init?.body as string);
    expect(body).toMatchObject({
      model: "agent-model",
      model_settings: { temperature: 0.2, max_tokens: 12000 },
      thinking_enabled: true,
      reasoning_effort: "high",
    });
  });

  test("serializes an explicit null subagent allowlist as unrestricted", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(200, {
        name: "delegator",
        description: "",
        model: null,
        tool_groups: null,
        skills: null,
        allowed_subagents: null,
      }),
    );

    await updateAgent("delegator", { allowed_subagents: null });

    const [, init] = mockedFetch.mock.calls[0]!;
    expect(JSON.parse(init?.body as string)).toEqual({
      allowed_subagents: null,
    });
  });
});

describe("agent portability", () => {
  const agentPackage = {
    format: "deerflow.custom-agent" as const,
    version: 1 as const,
    agent: {
      name: "research-lead",
      description: "Coordinates research",
      model: "agent-model",
      tool_groups: ["web"],
      skills: ["literature-review"],
      allowed_subagents: ["researcher"],
      soul: "Delegate and synthesize.",
    },
  };

  test("exports the versioned package", async () => {
    mockedFetch.mockResolvedValueOnce(jsonResponse(200, agentPackage));

    await expect(exportAgentPackage("research lead/unsafe")).resolves.toEqual(
      agentPackage,
    );
    expect(mockedFetch).toHaveBeenCalledWith(
      "/api/agents/research%20lead%2Funsafe/export",
    );
  });

  test("imports the exact package with an optional target name", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(201, { ...agentPackage.agent, name: "research-copy" }),
    );

    await importAgentPackage(agentPackage, "research-copy");

    const [url, init] = mockedFetch.mock.calls[0]!;
    expect(url).toBe("/api/agents/import?name=research-copy");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual(agentPackage);
  });

  test("surfaces explicit import conflicts from the backend", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(409, { detail: "Agent 'research-lead' already exists" }),
    );

    await expect(importAgentPackage(agentPackage)).rejects.toThrow(
      "Agent 'research-lead' already exists",
    );
  });

  test.each([
    {
      detail: [
        {
          type: "string_pattern_mismatch",
          loc: ["body", "agent", "name"],
          msg: "String should match pattern '^[A-Za-z0-9-]+$'",
          input: "research lead",
        },
      ],
      message: "String should match pattern '^[A-Za-z0-9-]+$'",
    },
    {
      detail: [
        {
          type: "literal_error",
          loc: ["body", "format"],
          msg: "Input should be 'deerflow.custom-agent'",
          input: "old-format",
        },
        {
          type: "extra_forbidden",
          loc: ["body", "agent", "github"],
          msg: "Extra inputs are not permitted",
          input: {},
        },
      ],
      message:
        "Input should be 'deerflow.custom-agent'; Extra inputs are not permitted",
    },
  ])(
    "surfaces package validation messages: $message",
    async ({ detail, message }) => {
      mockedFetch.mockResolvedValueOnce(jsonResponse(422, { detail }));

      await expect(importAgentPackage(agentPackage)).rejects.toMatchObject({
        message,
      });
    },
  );

  test("keeps readable validation messages when some entries are malformed", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(422, {
        detail: [null, { msg: 42 }, { msg: " " }, { msg: "Field required" }],
      }),
    );

    await expect(importAgentPackage(agentPackage)).rejects.toMatchObject({
      message: "Field required",
    });
  });

  test.each([
    null,
    { detail: { unexpected: "value" } },
    { detail: [] },
    { detail: [null, { msg: 42 }] },
    { detail: " " },
  ])(
    "falls back when an import error has no usable detail: %j",
    async (body) => {
      mockedFetch.mockResolvedValueOnce(
        new Response(JSON.stringify(body), {
          status: 503,
          statusText: "Service Unavailable",
        }),
      );

      await expect(importAgentPackage(agentPackage)).rejects.toMatchObject({
        message: "Failed to import agent: Service Unavailable",
      });
    },
  );

  test("falls back when an import error body is not JSON", async () => {
    mockedFetch.mockResolvedValueOnce(
      new Response("<html>Bad Gateway</html>", {
        status: 502,
        statusText: "Bad Gateway",
      }),
    );

    await expect(importAgentPackage(agentPackage)).rejects.toMatchObject({
      message: "Failed to import agent: Bad Gateway",
    });
  });
});
