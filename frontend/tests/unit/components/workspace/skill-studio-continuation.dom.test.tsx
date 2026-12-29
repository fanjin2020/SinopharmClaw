import { afterEach, expect, rs, test } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";

import { api } from "@/components/workspace/skill-studio/api";
import { useStudioFollowUp } from "@/components/workspace/skill-studio/follow-up";
import { Studio } from "@/components/workspace/skill-studio/studio";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "test-user" } }),
}));
rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));
rs.mock("@/components/workspace/skill-studio/trial-availability", () => ({
  TrialAvailability: () => null,
}));
afterEach(() => {
  cleanup();
  rs.useRealTimers();
  rs.resetAllMocks();
  window.history.replaceState({}, "", "/");
});

const sent = rs.fn();

function FollowUp() {
  const { check, dialog } = useStudioFollowUp("thread", "agent");
  return (
    <>
      <button onClick={() => void check("只看2026年1月").then(sent)}>
        发起追问
      </button>
      {dialog}
    </>
  );
}

test("第 121 秒保留编辑值并改用新确认号", async () => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  const proposal = {
    title: "月报",
    month: "2026-01",
    previous: "2026-01",
    companies: ["A"],
    proof: "old",
    state: "confirm",
    expires_seconds: 120,
  };
  rs.mocked(api)
    .mockResolvedValueOnce(proposal)
    .mockResolvedValueOnce({ ...proposal, companies: ["B"], proof: "new" });
  render(<FollowUp />);
  await act(async () => {
    fireEvent.click(screen.getByText("发起追问"));
  });
  fireEvent.change(screen.getByDisplayValue("A"), { target: { value: "B" } });
  act(() => {
    void rs.advanceTimersByTime(121_000);
  });
  expect(screen.getByText(/确认号已过期/)).toBeTruthy();
  expect(screen.getByDisplayValue("B")).toBeTruthy();
  expect(screen.queryByText("确认执行")).toBeNull();
  expect(sent).not.toHaveBeenCalled();
  await act(async () => {
    fireEvent.click(screen.getByText("重新核对范围"));
  });
  await act(async () => {
    fireEvent.click(screen.getByText("确认执行"));
  });
  expect(sent).toHaveBeenCalledWith("/studio-confirm new 2026-01 公司=B");
});

const token = "a".repeat(32);
const apps = { apps: [{ id: "ops", name: "经营" }], admin: false };
const preview = {
  app: "ops",
  agent: "agent",
  skill: "demo",
  revision: 3,
  current_revision: 3,
  changed: false,
  companies: ["A", "B", "C"],
  trial: {
    mode: "live",
    perspective: "self",
    month: "2026-01",
    end_month: "2026-12",
    comparison: "同比",
    companies: ["A", "B", "C"],
  },
};
const workspace = {
  actions: [],
  assets: [],
  companies: preview.companies.map((code) => ({ name: "公司" + code, code })),
  published: [
    {
      id: "demo",
      agent_id: "agent",
      title: "经营报告",
      revision: 3,
      charts: [],
    },
  ],
};

test("预览原查询后仅提交一次性交接号，展示已核验结果", async () => {
  window.history.replaceState({}, "", "?handoff=" + token);
  rs.mocked(api)
    .mockResolvedValueOnce(apps)
    .mockResolvedValueOnce(preview)
    .mockResolvedValueOnce(workspace)
    .mockResolvedValueOnce({
      mode: "live",
      proof: "proof",
      companies: preview.companies,
      cells: [],
      citations: [],
      export_allowed: false,
    });
  render(<Studio />);
  const button = await screen.findByText("确认原条件并执行");
  expect(api).toHaveBeenCalledWith("/handoff", { token });
  expect(api).toHaveBeenCalledTimes(3);
  expect(screen.getByText(/2026-01 至 2026-12/)).toBeTruthy();
  expect(screen.getByText(/A、B、C/)).toBeTruthy();
  expect(screen.getByText(/同比/)).toBeTruthy();
  fireEvent.click(button);
  expect(await screen.findByText(/实际查询 3 家公司/)).toBeTruthy();
  expect(api).toHaveBeenLastCalledWith("/handoff/execute", { token });
  // 跨应用并列对比也有独立的当前月，按控件标签核对本次交接恢复的字段。
  expect(screen.getByLabelText<HTMLInputElement>("统计月份").value).toBe(
    "2026-01",
  );
  expect(screen.getByLabelText<HTMLInputElement>(/^结束月/).value).toBe(
    "2026-12",
  );
  expect(screen.getByLabelText<HTMLSelectElement>("比较方式").value).toBe(
    "同比",
  );
});

test("交接失效时不回退到默认应用和默认条件", async () => {
  window.history.replaceState({}, "", "?handoff=" + token);
  rs.mocked(api)
    .mockResolvedValueOnce(apps)
    .mockRejectedValueOnce(new Error("交接已失效"));
  render(<Studio />);
  expect(await screen.findByText(/交接已失效/)).toBeTruthy();
  expect(screen.queryByText("立即执行")).toBeNull();
  expect(api).toHaveBeenCalledTimes(2);
});

test("原发布版本已变更时只展示差异，不执行查询", async () => {
  window.history.replaceState({}, "", "?handoff=" + token);
  rs.mocked(api)
    .mockResolvedValueOnce(apps)
    .mockResolvedValueOnce({ ...preview, changed: true, current_revision: 4 })
    .mockResolvedValueOnce({
      ...workspace,
      published: workspace.published.map((p) => ({ ...p, revision: 4 })),
    });
  render(<Studio />);
  expect(await screen.findByText(/原技能版本 V3 · 当前版本 V4/)).toBeTruthy();
  expect(screen.queryByText("确认原条件并执行")).toBeNull();
  expect(screen.queryByText("立即执行")).toBeNull();
  expect(api).toHaveBeenCalledTimes(3);
});
