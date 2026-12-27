import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { MyRequests } from "@/components/workspace/account/my-requests";
import { Timeline } from "@/components/workspace/administration/access-timeline";
import { GrantOffer } from "@/components/workspace/administration/request-review";
import { gatewayFetch } from "@/core/api/gateway-request";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/api/gateway-request", () => ({ gatewayFetch: rs.fn() }));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("个人目录仅用申请编号提交，预检成功后仍需自行重试", async () => {
  const request = { id: "r1", label: "销售助手" };
  rs.mocked(gatewayFetch)
    .mockResolvedValueOnce(Response.json([{ ...request, status: "offered" }]))
    .mockResolvedValueOnce(Response.json({ ...request, status: "pending" }))
    .mockResolvedValueOnce(Response.json([{ ...request, status: "approved" }]));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MyRequests viewer="user" />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByText("提交申请"));
  expect(await screen.findByText(/请自行返回原会话/)).toBeTruthy();
  expect(gatewayFetch).toHaveBeenNthCalledWith(
    2,
    "/api/v1/access-requests/{key}",
    { method: "POST" },
    { key: "r1" },
  );
  expect(gatewayFetch).toHaveBeenCalledTimes(3);
});

test("部门申请默认不含下级，不附带应用角色", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      roles: [{ id: "hr", app_id: "hr", application: "人力", name: "人事" }],
      departments: [{ id: "unit", company: "集团", name: "采购部", code: "A" }],
    })
    .mockResolvedValueOnce({ id: "ticket" });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <GrantOffer viewer="admin" uid="user" />
    </QueryClientProvider>,
  );
  await screen.findByText("申请类型");
  fireEvent.change(screen.getByLabelText("申请类型"), {
    target: { value: "department" },
  });
  fireEvent.change(screen.getByLabelText("申请部门"), {
    target: { value: "unit" },
  });
  fireEvent.change(screen.getByLabelText("单项申请名称"), {
    target: { value: "采购" },
  });
  fireEvent.click(screen.getByText("开放单项申请"));
  await screen.findByText(/ticket/);
  expect(directoryApi).toHaveBeenCalledWith("access-requests", "POST", {
    kind: "department",
    user_id: "user",
    label: "采购",
    department_id: "unit",
    include_descendants: false,
    valid_until: null,
  });
});

test("按审批编号过滤时间线并显示变更前后值", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce([])
    .mockResolvedValueOnce([
      {
        id: "t1",
        actor: "admin",
        action: "审批通过",
        account: "employee",
        field: "销售助手",
        before: "未授权",
        after: "可使用",
        created_at: "2026-12-28T00:00:00Z",
      },
    ]);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Timeline viewer="viewer" />
    </QueryClientProvider>,
  );
  await screen.findByText("没有匹配的授权变更");
  fireEvent.change(screen.getByLabelText("审批编号"), {
    target: { value: "r1" },
  });
  fireEvent.click(screen.getByText("筛选时间线"));
  expect(await screen.findByText(/未授权.*可使用/)).toBeTruthy();
  expect(rs.mocked(directoryApi).mock.calls.at(-1)?.[0]).toContain(
    "approval=r1",
  );
});
