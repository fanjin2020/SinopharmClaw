import { expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useState } from "react";

import {
  AudienceEditor,
  type Audience,
} from "@/components/workspace/administration/audience-editor";
import { BatchRoles } from "@/components/workspace/administration/batch-roles";
import { audienceDelta } from "@/core/organization/audience";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "admin" } }),
}));
rs.mock("@/core/organization/directory", () => ({
  directoryApi: rs.fn(),
  refreshDirectory: rs.fn(),
}));

function Picker() {
  const [value, change] = useState<Audience>({ user_ids: [] });
  return <AudienceEditor value={value} onChange={change} />;
}

test("十万账号只请求首屏，翻页和清除搜索都保留所选账号", async () => {
  const search = rs.mocked(directoryApi);
  search.mockImplementation(async (...args) => {
    const { offset, q } = args[2] as { offset: number; q: string };
    const id = q || String(offset);
    return {
      items: [{ id, email: id + "@example.com", system_role: "user" }],
      has_more: !q && offset + 50 < 100000,
      units: [],
      roles: [],
      applications: [],
    };
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Picker />
    </QueryClientProvider>,
  );
  const row = (id: string) =>
    screen.findByRole("checkbox", { name: id + "@example.com" });
  fireEvent.click(await row("0"));
  expect(search).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  fireEvent.click(await row("50"));
  const box = screen.getByRole("searchbox", { name: /按邮箱/ });
  fireEvent.change(box, { target: { value: "unbound" } });
  fireEvent.click(await row("unbound"));
  fireEvent.change(box, { target: { value: "" } });
  await waitFor(() => expect(screen.getByText(/单独账号 3/)).toBeTruthy());
  expect(await row("0")).toHaveProperty("checked", true);
  cleanup();
});

test("业务角色预览显示辖区外数量，确认时只提交批次号", async () => {
  const api = rs.mocked(directoryApi);
  api
    .mockResolvedValueOnce({
      batch_id: "grant-1",
      counts: { ready: 70, already: 20, outside: 10, missing: 0, conflict: 0 },
      details: [],
    })
    .mockResolvedValueOnce({
      batch_id: "grant-1",
      changed: 70,
      skipped: 0,
      replayed: false,
    });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BatchRoles
        ids={Array.from({ length: 100 }, (_, i) => String(i))}
        options={{
          units: [],
          applications: [{ id: "hr", name: "人事", enabled: true }],
          roles: [{ id: "training", name: "培训", app_id: "hr" }],
        }}
      />
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("目标应用"), {
    target: { value: "hr" },
  });
  fireEvent.change(screen.getByLabelText("目标业务角色"), {
    target: { value: "training" },
  });
  fireEvent.click(screen.getByRole("button", { name: "预览变更" }));
  const confirm = await screen.findByRole("button", { name: "确认新增 70 项" });
  expect(screen.getByRole("status").textContent).toContain(
    "超出管辖或不可见 10 项",
  );
  fireEvent.click(confirm);
  expect(await screen.findByText(/批次 grant-1/)).toBeTruthy();
  expect(api).toHaveBeenLastCalledWith("directory/role-batches/apply", "POST", {
    batch_id: "grant-1",
  });
  cleanup();
});

test("提交增减差异，保留跨页已选人员和独立的部门授权", () => {
  expect(
    audienceDelta(
      { user_ids: ["a", "b"], company_ids: ["x"] },
      { user_ids: ["a", "c"], company_ids: ["x", "y"] },
    ),
  ).toEqual({
    add_users: ["c"],
    remove_users: ["b"],
    add_departments: ["y"],
    remove_departments: [],
  });
});
