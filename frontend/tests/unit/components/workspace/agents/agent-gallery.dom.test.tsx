import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";

import { AgentGallery } from "@/components/workspace/agents/agent-gallery";
import { useAgentsApiEnabled } from "@/core/agents";
import { writeCachedAgentsApiEnabled } from "@/core/agents/feature-cache";
import { fetch as gateway } from "@/core/api/fetcher";
import { zhCN } from "@/core/i18n/locales/zh-CN";

rs.mock("next/navigation", () => ({ useRouter: () => ({ push: rs.fn() }) }));
rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));
rs.mock("@/components/workspace/agents/agent-card", () => ({
  AgentCard: ({ agent }: { agent: { display_name: string } }) => (
    <article>{agent.display_name}</article>
  ),
}));

const text = zhCN.agents;
const load = rs.mocked(gateway);
afterEach(() => {
  cleanup();
  load.mockReset();
});

function openGallery() {
  // 缩短等待时间，以请求次数确认权限错误不会自动重试。
  const client = new QueryClient({
    defaultOptions: { queries: { retryDelay: 0, gcTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <AgentGallery />
    </QueryClientProvider>,
  );
}

test("权限拒绝只请求一次，修复权限后可重试，分配后刷新即可看到智能体", async () => {
  load
    .mockResolvedValueOnce(
      Response.json(
        { detail: "Permission denied: agents:read" },
        { status: 403 },
      ),
    )
    .mockResolvedValueOnce(Response.json({ agents: [] }))
    .mockResolvedValueOnce(
      Response.json({
        agents: [
          {
            name: "assigned-agent-1",
            display_name: "人力助手",
            is_assigned: true,
          },
        ],
      }),
    );
  openGallery();
  expect((await screen.findByRole("alert")).textContent).toContain(
    text.listForbidden,
  );
  expect(load).toHaveBeenCalledTimes(1);
  expect(screen.queryByText(text.emptyTitle)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: zhCN.extensions.retry }));
  expect(await screen.findByText(text.emptyTitle)).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: text.refreshList }));
  expect(await screen.findByText("人力助手")).toBeTruthy();
  expect(screen.queryByText(text.emptyTitle)).toBeNull();
  expect(load).toHaveBeenCalledTimes(3);
});

test("网关暂时不可用时只自动重试一次，并与未分配状态区分", async () => {
  load.mockImplementation(async () =>
    Response.json({ detail: "not for display" }, { status: 503 }),
  );
  openGallery();
  const alert = await screen.findByRole("alert");
  expect(load).toHaveBeenCalledTimes(2);
  expect(alert.textContent).toContain(text.listUnavailable);
  expect(alert.textContent).not.toContain("not for display");
  expect(screen.queryByText(text.emptyTitle)).toBeNull();
});

test("读取开关失败时保留停用状态，其他标签页更新后重新读取缓存", async () => {
  const client = new QueryClient();
  function FeatureStatus() {
    const { enabled, isLoading } = useAgentsApiEnabled();
    if (isLoading) return null;
    return <output>{enabled ? "已开启" : "已关闭"}</output>;
  }
  try {
    writeCachedAgentsApiEnabled(false);
    load.mockResolvedValueOnce(Response.json({}, { status: 503 }));
    render(
      <QueryClientProvider client={client}>
        <FeatureStatus />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("已关闭")).toBeTruthy();
    act(() => {
      writeCachedAgentsApiEnabled(true);
      window.dispatchEvent(new StorageEvent("storage"));
    });
    expect(await screen.findByText("已开启")).toBeTruthy();
    expect(load).toHaveBeenCalledTimes(1);
  } finally {
    cleanup();
    client.clear();
    window.localStorage.removeItem("deerflow.features.agents_api");
  }
});
