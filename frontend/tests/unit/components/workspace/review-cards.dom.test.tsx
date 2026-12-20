import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { Lab } from "@/components/workspace/administration/routing/lab";
import { api } from "@/components/workspace/skill-studio/api";
import { useStudioFollowUp } from "@/components/workspace/skill-studio/follow-up";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});
const sent = rs.fn();
function DialogCase({ question }: { question: string }) {
  const { check, dialog } = useStudioFollowUp("scope-test", "a");
  return (
    <>
      <button onClick={() => void check(question).then(sent)}>提问</button>
      {dialog}
    </>
  );
}

test("保留未识别的人员条件，澄清前不能确认执行", async () => {
  rs.mocked(api).mockResolvedValueOnce({
    title: "月报",
    command: "/studio-a",
    state: "clarify",
    month: "",
    previous: "",
    companies: [],
    proof: "",
    reason: "仍有未确认的人群",
  });
  render(<DialogCase question="/studio-a 2026-08 研发骨干" />);
  fireEvent.click(screen.getByText("提问"));
  await screen.findByText("仍有未确认的人群");
  expect(screen.getByDisplayValue("2026-08 研发骨干")).toBeTruthy();
  expect(screen.queryByText("确认执行")).toBeNull();
  fireEvent.click(screen.getByText("取消"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(null));
});

test("追问编辑统计月份后先核对范围，再消费新的确认号", async () => {
  const p = {
    title: "月报",
    month: "2026-05",
    previous: "2026-06",
    companies: ["M1"],
    proof: "old",
  };
  rs.mocked(api)
    .mockResolvedValueOnce(p)
    .mockResolvedValueOnce({ ...p, month: "2026-04", proof: "new" });
  render(<DialogCase question="上个月" />);
  fireEvent.click(screen.getByText("提问"));
  fireEvent.change(await screen.findByDisplayValue("2026-05"), {
    target: { value: "2026-04" },
  });
  fireEvent.click(await screen.findByText("重新核对范围"));
  fireEvent.click(await screen.findByText("确认执行"));
  await waitFor(() =>
    expect(sent).toHaveBeenCalledWith("/studio-confirm new 2026-04 公司=M1"),
  );
});

test("同名公司选项替换组织名后，保留原有人员限定", async () => {
  rs.mocked(api).mockResolvedValueOnce({
    title: "月报",
    command: "/studio-a",
    state: "clarify",
    month: "",
    previous: "",
    companies: [],
    proof: "",
    reason: "请确认同名公司",
    term: "青岚公司",
    choices: ["Q1", "Q2"],
  });
  render(<DialogCase question="/studio-a 2026-08 青岚公司 研发骨干" />);
  fireEvent.click(screen.getByText("提问"));
  fireEvent.click(await screen.findByText("青岚公司 · Q2"));
  expect(screen.getByDisplayValue(/公司=Q2.*研发骨干/)).toBeTruthy();
  expect(screen.queryByText("确认执行")).toBeNull();
});

test("试问集合只在授权目录内分页和搜索，修改问题后失效", async () => {
  rs.mocked(directoryApi).mockResolvedValueOnce({
    preview: {
      members: Array.from({ length: 7 }, (_, i) => "a/s" + i),
      unknown: false,
    },
  });
  render(<Lab />);
  const input = screen.getByPlaceholderText("输入试问，仅比较授权目录");
  fireEvent.change(input, { target: { value: "一月支出" } });
  fireEvent.click(screen.getByText("离线评估并预览试问集合"));
  await screen.findByText("a/s0");
  expect(screen.queryByText("a/s6")).toBeNull();
  fireEvent.click(screen.getByText("下一页"));
  expect(screen.getByText("a/s6")).toBeTruthy();
  fireEvent.change(screen.getByPlaceholderText("在候选集合内搜索"), {
    target: { value: "s3" },
  });
  expect(screen.getByText("a/s3")).toBeTruthy();
  fireEvent.change(input, { target: { value: "二月支出" } });
  expect(screen.queryByText("a/s3")).toBeNull();
  expect(directoryApi).toHaveBeenCalledTimes(1);
});
