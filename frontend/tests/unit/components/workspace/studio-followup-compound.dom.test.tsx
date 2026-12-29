import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { api } from "@/components/workspace/skill-studio/api";
import { useStudioFollowUp } from "@/components/workspace/skill-studio/follow-up";

rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const sent = rs.fn();
function Composer({ text }: { text: string }) {
  const { check, dialog } = useStudioFollowUp("thread", "agent");
  return (
    <>
      <button onClick={() => void check(text).then(sent)}>追问</button>
      {dialog}
    </>
  );
}

const previous = {
  title: "月报",
  previous: "2026-01",
  previous_end_month: "2026-03",
  month: "2026-01",
  companies: [],
  proof: "",
};
const clarify = {
  ...previous,
  state: "clarify",
  kind: "year_reference",
  reason: "请选择统计期间或对比方式。",
  term: "改到去年同期",
  alternatives: [
    {
      label: "改统计期间为 2025-01 至 2025-03",
      replacement: "2025-01至2025-03",
    },
    { label: "保留统计期间，增加同比", replacement: "同比" },
  ],
};

test("去年同期两种含义分开核对，换期间时完整保留公司与未识别条件", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce(clarify)
    .mockResolvedValueOnce({
      ...previous,
      state: "clarify",
      kind: "conditions",
      reason: "仍有未确认的筛选条件。",
      unresolved: "限研发人员",
    });
  render(<Composer text="只看甲公司，改到去年同期，限研发人员" />);
  fireEvent.click(screen.getByText("追问"));
  fireEvent.click(await screen.findByText("改统计期间为 2025-01 至 2025-03"));
  const revised = "只看甲公司，2025-01至2025-03，限研发人员";
  expect(screen.getByDisplayValue(revised)).toBeTruthy();
  fireEvent.click(screen.getByText("重新核对条件"));
  await screen.findByText("仍有未确认的筛选条件。");
  expect(api).toHaveBeenLastCalledWith("/follow-up", {
    text: revised,
    thread: "thread",
    reference: "agent",
  });
  expect(screen.getByDisplayValue(revised)).toBeTruthy();
  expect(screen.queryByText("确认执行")).toBeNull();
  expect(sent).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("取消"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(null));
});

test("选择同比后使用新确认号，保留原区间且只看甲公司", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce(clarify)
    .mockResolvedValueOnce({
      ...previous,
      state: "confirm",
      end_month: "2026-03",
      comparison: "同比",
      companies: ["A"],
      proof: "new",
    });
  render(<Composer text="只看甲公司，改到去年同期" />);
  fireEvent.click(screen.getByText("追问"));
  fireEvent.click(await screen.findByText("保留统计期间，增加同比"));
  expect(screen.getByDisplayValue("只看甲公司，同比")).toBeTruthy();
  fireEvent.click(screen.getByText("重新核对条件"));
  fireEvent.click(await screen.findByText("确认执行"));
  await waitFor(() =>
    expect(sent).toHaveBeenCalledWith(
      "/studio-confirm new 2026-01至2026-03同比 公司=A",
    ),
  );
});

test("多条件追问核验期间、公司和比较，普通聊天不请求工坊", async () => {
  const question = "2026年第二季度，只看甲公司，同比";
  rs.mocked(api).mockResolvedValueOnce(null);
  const { rerender } = render(<Composer text={question} />);
  fireEvent.click(screen.getByText("追问"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(question));
  expect(api).toHaveBeenCalledTimes(1);
  rerender(<Composer text="解释一下同比的含义" />);
  fireEvent.click(screen.getByText("追问"));
  await waitFor(() =>
    expect(sent).toHaveBeenLastCalledWith("解释一下同比的含义"),
  );
  expect(api).toHaveBeenCalledTimes(1);
});

test("未分隔的限定语仍需核对，缺少有效确认号不能发送", async () => {
  rs.mocked(api).mockResolvedValueOnce({ ...previous, state: "confirm" });
  render(<Composer text="上个月按部门分组" />);
  fireEvent.click(screen.getByText("追问"));
  const button = await screen.findByRole("button", { name: "确认执行" });
  expect(button.hasAttribute("disabled")).toBe(true);
  expect(sent).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("取消"));
  await waitFor(() => expect(sent).toHaveBeenCalledWith(null));
});

test("选择已关账期间后，先隐藏上次预检并按新条件复核", async () => {
  const proposal = {
    ...previous,
    state: "confirm",
    proof: "old",
    companies: ["A"],
    availability: {
      state: "pending",
      latest_closed: "2025-12",
      periods: [
        {
          month: "2026-01",
          baseline: false,
          state: "pending",
          metrics: [{ name: "销售", state: "pending" }],
        },
      ],
    },
  };
  rs.mocked(api)
    .mockResolvedValueOnce(proposal)
    .mockResolvedValueOnce({
      ...proposal,
      month: "2025-12",
      proof: "new",
      availability: undefined,
    });
  render(<Composer text="只看甲公司，2026年1月" />);
  fireEvent.click(screen.getByText("追问"));
  fireEvent.click(await screen.findByText(/使用最新已关账期间/));
  expect(screen.queryByText(/使用最新已关账期间/)).toBeNull();
  expect(sent).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("重新核对范围"));
  fireEvent.click(await screen.findByText("确认执行"));
  await waitFor(() =>
    expect(sent).toHaveBeenCalledWith("/studio-confirm new 2025-12 公司=A"),
  );
});
