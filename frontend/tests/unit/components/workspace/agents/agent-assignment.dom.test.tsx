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
import { loadAdminUsers } from "@/core/auth/admin-users";
import { enUS } from "@/core/i18n/locales/en-US";

rs.mock("@/core/agents", () => ({
  loadAgentAssignments: rs.fn(),
  saveAgentAssignments: rs.fn(),
}));
rs.mock("@/core/auth/admin-users", () => ({ loadAdminUsers: rs.fn() }));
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
  rs.mocked(loadAdminUsers).mockResolvedValue([owner, member, other]);
  rs.mocked(loadAgentAssignments).mockResolvedValue([other.id]);
  rs.mocked(saveAgentAssignments).mockResolvedValue([member.id]);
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
  const previouslyAssigned = dialog.getByRole("checkbox", {
    name: other.email,
  });
  expect(previouslyAssigned).toHaveProperty("checked", true);
  fireEvent.click(previouslyAssigned);
  fireEvent.change(search, { target: { value: "member" } });
  expect(dialog.queryByRole("checkbox", { name: other.email })).toBeNull();
  fireEvent.click(dialog.getByRole("checkbox", { name: member.email }));
  fireEvent.click(dialog.getByRole("button", { name: enUS.common.save }));
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  expect(saveAgentAssignments).toHaveBeenCalledWith("hr", [member.id]);
});
