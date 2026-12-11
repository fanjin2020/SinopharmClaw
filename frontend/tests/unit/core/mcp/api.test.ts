/**
 * 对 MCP 配置客户端 API 错误处理行为的测试。
 *
 * 问题#3527:当非管理员用户打开Sets → Tools时，网关返回403(
 * `{detail: "Admin privileges required to manage MCP configuration."}`
 * 为 `GET /api/mcp/config`.
 * 前客户默默地将403机身视为有效 `MCPConfig`,所以 UI 在尝试时与
 * `Cannot convert undefined or null to object` 相撞。
 * `Object.entries(config.mcp_servers)`.
 *
 * 这些测试将非-2xx反应的出现定型为 `MCPConfigRequestError`
 * 携带 HTTP 状态和后端 `detail`,所以，
 * 我们 React 查询钩子 `error` 分支可以使友好的空状态(
 * 403年需要的admin-required for 403)而不会崩溃。
 */
import { beforeEach, describe, expect, test, rs } from "@rstest/core";

rs.mock("@/core/api/fetcher", () => ({
  fetch: rs.fn(),
}));

rs.mock("@/core/config", () => ({
  getBackendBaseURL: () => "",
}));

import { fetch as fetcher } from "@/core/api/fetcher";
import {
  MCPConfigRequestError,
  loadMCPConfig,
  updateMCPConfig,
  updateMCPServerState,
} from "@/core/mcp/api";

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

describe("loadMCPConfig", () => {
  test("returns parsed config on 200", async () => {
    const config = { mcp_servers: { foo: { enabled: true } } };
    mockedFetch.mockResolvedValueOnce(jsonResponse(200, config));
    await expect(loadMCPConfig()).resolves.toEqual(config);
  });

  test("throws MCPConfigRequestError with isAdminRequired on 403 (issue #3527)", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(403, {
        detail: "Admin privileges required to manage MCP configuration.",
      }),
    );
    await expect(loadMCPConfig()).rejects.toMatchObject({
      name: "MCPConfigRequestError",
      status: 403,
      isAdminRequired: true,
      message: "Admin privileges required to manage MCP configuration.",
    });
  });

  test("throws MCPConfigRequestError with isAdminRequired=false on non-403 errors", async () => {
    mockedFetch.mockResolvedValueOnce(
      new Response("", { status: 500, statusText: "Internal Server Error" }),
    );
    await expect(loadMCPConfig()).rejects.toMatchObject({
      name: "MCPConfigRequestError",
      status: 500,
      isAdminRequired: false,
      message: "Failed to load MCP configuration",
    });
  });

  test("the rejected value is an instance of MCPConfigRequestError", async () => {
    mockedFetch.mockResolvedValueOnce(jsonResponse(403, { detail: "nope" }));
    await expect(loadMCPConfig()).rejects.toBeInstanceOf(MCPConfigRequestError);
  });
});

describe("updateMCPConfig", () => {
  test("returns parsed body on 200", async () => {
    mockedFetch.mockResolvedValueOnce(jsonResponse(200, { ok: true }));
    await expect(updateMCPConfig({ mcp_servers: {} })).resolves.toEqual({
      ok: true,
    });
  });

  test("throws MCPConfigRequestError with isAdminRequired on 403", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(403, {
        detail: "Admin privileges required to manage MCP configuration.",
      }),
    );
    await expect(updateMCPConfig({ mcp_servers: {} })).rejects.toMatchObject({
      name: "MCPConfigRequestError",
      status: 403,
      isAdminRequired: true,
      message: "Admin privileges required to manage MCP configuration.",
    });
  });

  test("falls back to generic message on non-403 errors", async () => {
    mockedFetch.mockResolvedValueOnce(
      new Response("", { status: 500, statusText: "Internal Server Error" }),
    );
    await expect(updateMCPConfig({ mcp_servers: {} })).rejects.toMatchObject({
      name: "MCPConfigRequestError",
      status: 500,
      isAdminRequired: false,
      message: "Failed to update MCP configuration",
    });
  });
});

describe("updateMCPServerState", () => {
  test("patches only the requested server state", async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse(200, {
        mcp_servers: { github: { enabled: false } },
      }),
    );

    await expect(updateMCPServerState("github", false)).resolves.toEqual({
      mcp_servers: { github: { enabled: false } },
    });
    expect(mockedFetch).toHaveBeenCalledWith("/api/mcp/config", {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        server_name: "github",
        enabled: false,
      }),
    });
  });

  test("surfaces backend validation detail", async () => {
    const detail =
      "MCP server 'semantic-scholar' uses disallowed stdio command 's2-mcp-server'.";
    mockedFetch.mockResolvedValueOnce(jsonResponse(400, { detail }));

    await expect(
      updateMCPServerState("semantic-scholar", true),
    ).rejects.toMatchObject({
      name: "MCPConfigRequestError",
      status: 400,
      message: detail,
    });
  });
});
