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
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});
const sent = rs.fn();
function Chat({
  thread = "t",
  text = "成本分析",
}: {
  thread?: string;
  text?: string;
}) {
  const { choose, dialog } = useRouteSelection(thread, "");
  return (
    <>
      <button onClick={() => void choose(text).then(sent)}>发送</button>
      {dialog}
    </>
  );
}
const items = Array.from({ length: 7 }, (_, i) => ({
  agent: "应用" + i,
  skill: "report" + i,
  title: "报表" + i,
  token: "card." + i,
}));
test("普通聊天可翻页和搜索，确认后只提交所选编号", async () => {
  rs.mocked(api).mockResolvedValueOnce({ items, expires_in: 120 });
  render(<Chat />);
  fireEvent.click(screen.getByText("发送"));
  fireEvent.click(await screen.findByText("下一页"));
  expect(screen.getByText("报表6")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("搜索候选"), {
    target: { value: "report3" },
  });
  expect(screen.queryByText("报表6")).toBeNull();
  fireEvent.click(screen.getByText("报表3"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith("card.3"));
  expect(api).toHaveBeenCalledWith(
    "/route-options",
    {
      text: "成本分析",
      thread: "t",
      reference: "",
    },
    expect.anything(),
  );
});
test("切换会话或关闭弹窗时不发送问题", async () => {
  rs.mocked(api).mockResolvedValue({ items, expires_in: 120 });
  const { rerender } = render(<Chat />);
  fireEvent.click(screen.getByText("发送"));
  fireEvent.click(await screen.findByText("返回修改"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(null));
  fireEvent.click(screen.getByText("发送"));
  await screen.findByText("报表0");
  rerender(<Chat thread="next" />);
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  expect(sent).toHaveBeenLastCalledWith(null);
  expect(screen.queryByText("报表0")).toBeNull();
});
test("明确技能命令跳过候选，预览为空时交回原调度", async () => {
  const { rerender } = render(<Chat text="/studio-report 2026-05" />);
  fireEvent.click(screen.getByText("发送"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(undefined));
  expect(api).not.toHaveBeenCalled();
  rerender(<Chat />);
  rs.mocked(api).mockResolvedValueOnce(null);
  fireEvent.click(screen.getByText("发送"));
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  expect(sent).toHaveBeenLastCalledWith(undefined);
});
test("过期后不能提交单项候选", async () => {
  rs.mocked(api).mockResolvedValueOnce({
    items: items.slice(0, 1),
    expires_in: 0.01,
  });
  render(<Chat />);
  fireEvent.click(screen.getByText("发送"));
  await screen.findByText(/候选已过期/);
  expect(screen.queryByText("报表0")).toBeNull();
  expect(sent).not.toHaveBeenCalled();
});
