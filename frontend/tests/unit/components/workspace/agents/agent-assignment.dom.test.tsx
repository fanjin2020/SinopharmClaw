import { expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { AgentAssignmentDialog } from "@/components/workspace/agents/agent-assignment-dialog";
import { loadAgentAssignments, saveAgentAssignments } from "@/core/agents";
import { enUS } from "@/core/i18n/locales/en-US";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/agents", () => ({
  loadAgentAssignments: rs.fn(),
  saveAgentAssignments: rs.fn(),
}));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
function mockSearch(
  users: { id: string; email: string; system_role: string }[],
) {
  rs.mocked(directoryApi).mockImplementation(async (...args) => {
    const search = args[2] as { department_id?: string; q: string };
    return {
      items: users.filter(
        (item) =>
          item.email.includes(search.q) &&
          (!search.department_id ||
            (search.department_id === "b" && item.id === "lead")),
      ),
      applications: [],
      roles: [],
      units: [
        {
          id: "a",
          kind: "department",
          name: "集团本部",
          parent_id: null,
          company_id: "legal-a",
          code: "10",
          active: true,
        },
        {
          id: "b",
          parent_id: "a",
          kind: "department",
          name: "华东事业部",
          company_id: "legal-b",
          code: "11",
          active: true,
        },
      ],
    };
  });
}
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "owner" } }),
}));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));

test("按邮箱查找账号后可以替换智能体分配名单", async () => {
  const text = enUS.agents.assignment;
  const owner = {
    id: "owner",
    email: "owner@example.com",
    system_role: "admin",
    needs_setup: false,
  };
  const member = {
    ...owner,
    id: "member",
    email: "member@example.com",
    system_role: "user",
  };
  const other = { ...member, id: "other", email: "other@example.com" };
  mockSearch([owner, member, other]);
  rs.mocked(loadAgentAssignments).mockResolvedValue({ user_ids: [other.id] });
  rs.mocked(saveAgentAssignments).mockResolvedValue({ user_ids: [member.id] });
  const onClose = rs.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <AgentAssignmentDialog
        agent={{
          name: "hr",
          description: "",
          model: null,
          tool_groups: [],
          skills: [],
        }}
        onClose={onClose}
      />
    </QueryClientProvider>,
  );
  const dialog = within(await screen.findByRole("dialog"));
  const search = await dialog.findByRole("searchbox", { name: text.search });
  expect(dialog.queryByRole("checkbox", { name: owner.email })).toBeNull();
  const previouslyAssigned = await dialog.findByRole("checkbox", {
    name: other.email,
  });
  expect(previouslyAssigned).toHaveProperty("checked", true);
  fireEvent.click(previouslyAssigned);
  fireEvent.change(search, { target: { value: "member" } });
  expect(dialog.queryByRole("checkbox", { name: other.email })).toBeNull();
  fireEvent.click(await dialog.findByRole("checkbox", { name: member.email }));
  fireEvent.click(dialog.getByRole("button", { name: enUS.common.save }));
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  expect(saveAgentAssignments).toHaveBeenCalledWith("hr", {
    delta: {
      add_users: [member.id],
      remove_users: [other.id],
      add_departments: [],
      remove_departments: [],
    },
  });
});

test("按部门树批量选中本部门的分级管理员，同时保留独立账号和动态部门授权", async () => {
  mockSearch(
    ["lead", "sibling", "member"].map((id) => ({
      id,
      email: id + "@example.com",
      system_role: id === "member" ? "user" : "regional_admin",
      needs_setup: false,
    })),
  );
  rs.mocked(loadAgentAssignments).mockResolvedValue({
    user_ids: ["member"],
    all_members: false,
  });
  rs.mocked(saveAgentAssignments).mockResolvedValue({
    user_ids: ["member", "lead"],
    company_ids: ["b"],
    all_members: false,
  });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const close = rs.fn();
  render(
    <QueryClientProvider client={client}>
      <AgentAssignmentDialog
        agent={{
          name: "hr",
          description: "",
          model: null,
          tool_groups: [],
          skills: [],
        }}
        onClose={close}
      />
    </QueryClientProvider>,
  );
  const panel = within(await screen.findByRole("dialog"));
  fireEvent.click(await panel.findByRole("button", { name: "华东事业部" }));
  fireEvent.click(
    await panel.findByRole("button", { name: "批量选管理员（1）" }),
  );
  fireEvent.click(
    panel.getByRole("checkbox", { name: /动态授权给有 华东事业部/ }),
  );
  fireEvent.click(panel.getByRole("button", { name: enUS.common.save }));
  await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
  expect(saveAgentAssignments).toHaveBeenLastCalledWith("hr", {
    delta: {
      add_users: ["lead"],
      remove_users: [],
      add_departments: ["b"],
      remove_departments: [],
    },
  });
});
