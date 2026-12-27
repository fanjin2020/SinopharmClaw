import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { api } from "@/components/workspace/skill-studio/api";
import { useRouteSelection } from "@/components/workspace/skill-studio/route-selection";

rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));
const sent = rs.fn();
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

function Chat() {
  const { choose, dialog } = useRouteSelection("t", "agent");
  return (
    <>
      <button onClick={() => void choose("本月成本").then(sent)}>发送</button>
      {dialog}
    </>
  );
}

const scopes = [{ token: "scope", app: "hr", name: "人力服务" }];
const item = {
  agent: "业务助手",
  skill: "cost",
  title: "分析成本",
  token: "review",
  period: "按月",
  actions: "只读查询",
};

test("空集可搜索本应用，选中后再次确认才提交", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({ items: [], expires_in: 120, scopes })
    .mockResolvedValueOnce({ items: [item], expires_in: 120, stage: "catalog" })
    .mockResolvedValueOnce({
      items: [{ ...item, token: "once" }],
      expires_in: 120,
      stage: "confirm",
    });
  render(<Chat />);
  fireEvent.click(screen.getByText("发送"));
  fireEvent.click(await screen.findByText(/搜索我能使用的技能/));
  fireEvent.change(await screen.findByLabelText("搜索候选"), {
    target: { value: "cost" },
  });
  expect(screen.getByText(/只读查询/)).toBeTruthy();
  fireEvent.click(screen.getByText("分析成本"));
  const confirm = await screen.findByText("确认使用此技能");
  expect(sent).not.toHaveBeenCalled();
  expect(api).toHaveBeenLastCalledWith(
    "/route-options",
    { text: "本月成本", thread: "t", reference: "agent", refine: "review" },
    expect.anything(),
  );
  fireEvent.click(confirm);
  await waitFor(() => expect(sent).toHaveBeenCalledWith("once"));
});

test("原候选都不合适，补选遇到撤权时不回退自动执行", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({ items: [item], expires_in: 120, scopes })
    .mockRejectedValueOnce(new Error("权限变化"));
  render(<Chat />);
  fireEvent.click(screen.getByText("发送"));
  fireEvent.click(await screen.findByText("以上都不合适"));
  fireEvent.click(screen.getByText(/搜索我能使用的技能/));
  await screen.findByRole("alert");
  expect(screen.queryByText("分析成本")).toBeNull();
  fireEvent.click(screen.getByText("返回修改"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(null));
});
