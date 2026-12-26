import { describe, expect, it, rs } from "@rstest/core";

import { fetch } from "@/core/api/fetcher";
import { gatewayPath } from "@/core/api/gateway-path";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";
import { gatewayFetch } from "@/core/api/gateway-request";
import { GATEWAY_OPENAPI_PATHS } from "@/core/api/openapi-contract";

// 由 tsc 验证，测试运行时无需发送这些无效请求。
export function compileTimeContractChecks() {
  // @ts-expect-error 路由拼写必须来自 OpenAPI。
  void gatewayFetch("/api/threadz", { method: "POST" });
  // @ts-expect-error 上传必须明确使用 POST。
  void gatewayFetch("/api/threads/{thread_id}/uploads", {}, { thread_id: "a" });
  // @ts-expect-error 端点不接受 DELETE。
  void gatewayFetch("/api/models", { method: "DELETE" });
  // @ts-expect-error 制品路径和会话 ID 都是必填。
  void gatewayPath("/api/threads/{thread_id}/artifacts/{path}", {
    thread_id: "a",
  });
}

rs.mock("@/core/config", () => ({
  getBackendBaseURL: () => "https://gateway.example",
}));
rs.mock("@/core/api/fetcher", () => ({
  fetch: rs.fn(),
}));

describe("网关请求契约", () => {
  it("单段编码动态标识，保留制品子目录和查询参数", () => {
    const query = new URLSearchParams({ search: "a /& b" });
    expect(
      gatewayPath(
        "/api/threads/{thread_id}/artifacts/{path}",
        { thread_id: "会话/a?b", path: "mnt/data/a%20 b?.csv" },
        query,
      ),
    ).toBe(
      "/api/threads/%E4%BC%9A%E8%AF%9D%2Fa%3Fb/artifacts/mnt/data/a%2520%20b%3F.csv?search=a+%2F%26+b",
    );
    expect(() => gatewayPath("/api/agents/{name}", { name: ".." })).toThrow(
      TypeError,
    );
  });

  it("将上传正文、取消信号和响应对象交给原有传输", async () => {
    const form = new FormData();
    form.set("name", "报告.csv");
    const signal = new AbortController().signal;
    const response = new Response("conflict", { status: 409 });
    rs.mocked(fetch).mockResolvedValueOnce(response);
    const init = { method: "POST", body: form, signal } as const;

    await expect(
      gatewayFetch("/api/threads/{thread_id}/uploads", init, {
        thread_id: "a/b",
      }),
    ).resolves.toBe(response);
    expect(fetch).toHaveBeenLastCalledWith(
      "https://gateway.example/api/threads/a%2Fb/uploads",
      init,
    );
    await expect(response.text()).resolves.toBe("conflict");
  });

  it("相对地址只转发契约允许的方法，并保持事件流正文", async () => {
    const response = new Response("data: ready\n\n", {
      headers: { "Content-Type": "text/event-stream" },
    });
    rs.mocked(fetch).mockClear();
    rs.mocked(fetch).mockResolvedValueOnce(response);
    await expect(
      gatewayFetchRelative("/api/threads/a/runs/stream", { method: "GET" }),
    ).rejects.toThrow("Unknown gateway operation");
    await expect(
      gatewayFetchRelative("/api/threads/a/runs/typo", { method: "POST" }),
    ).rejects.toThrow("Unknown gateway operation");
    expect(fetch).not.toHaveBeenCalled();

    const init = { method: "POST", body: "{}" };
    await expect(
      gatewayFetchRelative(
        "/api/threads/%E4%B8%AD%2fB/runs/stream?limit=3",
        init,
      ),
    ).resolves.toBe(response);
    expect(fetch).toHaveBeenLastCalledWith(
      "https://gateway.example/api/threads/%E4%B8%AD%2FB/runs/stream?limit=3",
      init,
    );
    await expect(response.text()).resolves.toBe("data: ready\n\n");
  });

  it("覆盖生成契约的静态路径、动态占位符及带后缀的占位符", async () => {
    rs.mocked(fetch).mockResolvedValue(new Response(null, { status: 204 }));
    for (const [template, route] of Object.entries(GATEWAY_OPENAPI_PATHS)) {
      const path = template.replace(/\{([^}]+)\}/g, "contract-test");
      for (const method of route.methods) {
        await expect(
          gatewayFetchRelative(path, { method }),
        ).resolves.toHaveProperty("status", 204);
      }
    }
  });
});
