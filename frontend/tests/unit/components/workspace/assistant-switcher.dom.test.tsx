import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { AssistantSwitcher } from "@/components/workspace/assistant-switcher";
import { getAgent, listAgents } from "@/core/agents/api";

rs.mock("@/core/agents/api", () => ({
  getAgent: rs.fn(),
  listAgents: rs.fn(),
}));
const navigate = rs.fn();
const agent = {
  name: "staff",
  display_name: "业务助手",
  application_name: "运营系统",
  model: null,
  skills: null,
  tool_groups: null,
  description: "",
};

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

test("自动调度进入专属新会话，地址不继承消息或原会话", async () => {
  rs.mocked(listAgents).mockResolvedValue([agent]);
  rs.mocked(getAgent).mockResolvedValue(agent);
  render(<AssistantSwitcher navigate={navigate} />);
  fireEvent.click(screen.getByText("自动调度"));
  fireEvent.click(await screen.findByText("运营系统 / 业务助手"));
  await waitFor(() =>
    expect(navigate).toHaveBeenCalledWith("/workspace/agents/staff/chats/new"),
  );
});

test("专属助手入口支持返回自动调度，临时撤权时禁止切换", async () => {
  rs.mocked(listAgents).mockResolvedValue([agent]);
  rs.mocked(getAgent).mockRejectedValueOnce(new Error("拒绝"));
  render(
    <AssistantSwitcher
      current={{ ...agent, name: "sales", display_name: "销售" }}
      navigate={navigate}
    />,
  );
  fireEvent.click(screen.getByText("运营系统 / 销售"));
  fireEvent.click(await screen.findByText("运营系统 / 业务助手"));
  await screen.findByRole("alert");
  expect(screen.queryByText("运营系统 / 业务助手")).toBeNull();
  expect(navigate).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("自动调度"));
  expect(navigate).toHaveBeenCalledWith("/workspace/chats/new");
});
