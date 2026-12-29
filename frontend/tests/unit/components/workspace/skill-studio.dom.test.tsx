import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  render,
  screen,
  fireEvent,
  waitFor,
} from "@testing-library/react";

import { api } from "@/components/workspace/skill-studio/api";
import { Studio } from "@/components/workspace/skill-studio/studio";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "test-user", email: "user@example.test" } }),
}));

rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));
// 期间核验由独立组件用例覆盖，避免防抖请求占用这里的顺序回包。
rs.mock("@/components/workspace/skill-studio/trial-availability", () => ({
  TrialAvailability: () => null,
}));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const info = {
  actions: [],
  assets: [],
  companies: [],
  agents: [],
  reviews: [],
  drafts: [],
  published: [],
  documents: [],
  events: [],
};
test("没有创作角色的成员只看到应用发布的技能", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      apps: [{ id: "hr", name: "人力资源" }],
      admin: false,
    })
    .mockResolvedValueOnce(info);
  render(<Studio />);
  expect(await screen.findByText("当前没有可执行的已发布技能")).toBeTruthy();
  expect(screen.queryByText("新建技能")).toBeNull();
  expect(screen.queryByText("资产管理")).toBeNull();
});
test("作者从可见资产建稿，缺少名称和任务时不能试跑", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      apps: [{ id: "hr", name: "人力资源" }],
      admin: false,
    })
    .mockResolvedValueOnce({
      ...info,
      actions: ["author"],
      assets: [
        {
          id: "a",
          version: 1,
          name: "月末人数",
          unit: "人",
          groups: ["公司"],
          meaning: "月末有效主职",
        },
      ],
    });
  render(<Studio />);
  fireEvent.click(await screen.findByText("新建技能"));
  fireEvent.click(await screen.findByRole("button", { name: "添加月末人数" }));
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "本人试跑" }).hasAttribute("disabled"),
    ).toBe(true),
  );
  expect(screen.getByText("月末有效主职")).toBeTruthy();
});

test("已发布技能使用指定智能体，切换月份后清空上次结果", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      apps: [{ id: "ops", name: "运营" }],
      admin: false,
    })
    .mockResolvedValueOnce({
      ...info,
      published: [
        {
          id: "v",
          agent_id: "a",
          skill: "studio-v",
          title: "单均分析",
          purpose: "测试流程",
          agent_name: "经营分析",
          revision: 1,
          charts: [],
        },
      ],
    })
    .mockResolvedValueOnce({
      mode: "live",
      companies: ["61003"],
      cells: [
        {
          id: "s1.1",
          label: "单均销售",
          value: "80",
          unit: "元",
          state: "value",
          version: 1,
        },
      ],
      citations: [],
      proof: "proof",
      export_allowed: false,
    });
  render(<Studio />);
  fireEvent.click(await screen.findByRole("button", { name: /单均分析/ }));
  const field = await screen.findByLabelText("统计月份");
  fireEvent.change(field, { target: { value: "2026-01" } });
  fireEvent.click(screen.getByRole("button", { name: "立即执行" }));
  expect(await screen.findByText("80 元")).toBeTruthy();
  expect(rs.mocked(api).mock.calls[2]?.slice(0, 2)).toEqual([
    "/ops/published/a/v/execute",
    { mode: "live", companies: [], perspective: "self", month: "2026-01" },
  ]);
  fireEvent.change(field, { target: { value: "2026-02" } });
  expect(screen.queryByText("80 元")).toBeNull();
  expect(screen.queryByText("导出 PDF")).toBeNull();
});

test("聊天结果链接只从获准列表定位技能", async () => {
  const originalUrl = window.location.href;
  window.history.replaceState({}, "", "?app=ops&agent=a&skill=archived");
  try {
    rs.mocked(api)
      .mockResolvedValueOnce({
        apps: [{ id: "ops", name: "运营" }],
        admin: false,
      })
      .mockResolvedValueOnce({
        ...info,
        published: [
          {
            id: "v",
            agent_id: "a",
            title: "单均分析",
            purpose: "测试流程",
            agent_name: "经营分析",
            revision: 1,
          },
        ],
      });
    render(<Studio />);
    expect(
      await screen.findByText("链接指定的技能不可用，请选择当前可执行的技能。"),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "立即执行" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /单均分析/ }));
    expect(
      await screen.findByRole("button", { name: "立即执行" }),
    ).toBeTruthy();
  } finally {
    window.history.replaceState({}, "", originalUrl);
  }
});

test("从应用直达工坊，首跑复用首次修订，确认后才保存待结账预期", async () => {
  window.history.replaceState({}, "", "?app=ops");
  const candidate = {
    month: "2026-01",
    expected: "pending",
    states: [{ asset_id: "x", group_key: "a".repeat(64), state: "pending" }],
  };
  const workspace = {
    ...info,
    actions: ["author"],
    assets: [
      {
        id: "x",
        name: "营业额",
        unit: "元",
        groups: [],
        version: 1,
        meaning: "确认营业额",
        enabled: true,
      },
    ],
  };
  rs.mocked(api)
    .mockResolvedValueOnce({
      apps: [
        { id: "hr", name: "人力" },
        { id: "ops", name: "运营" },
      ],
      admin: false,
    })
    .mockResolvedValueOnce(workspace)
    .mockImplementationOnce(async (...[_url, data]) => ({
      id: "abc",
      revision: 1,
      body: (data as { body: unknown }).body,
    }))
    .mockResolvedValueOnce(workspace)
    .mockResolvedValueOnce({
      mode: "live",
      cells: [
        {
          id: "s1.1",
          label: "营业额",
          asset_id: "x",
          version: 1,
          unit: "元",
          period: candidate.month,
          group: "",
          dimension: "",
          value: null,
          state: "pending",
        },
      ],
      companies: ["A"],
      citations: [],
      checks: [],
      case_candidate: candidate,
    })
    .mockImplementationOnce(async (...[_url, data]) => ({
      id: "abc",
      revision: 2,
      body: (data as { body: unknown }).body,
    }))
    .mockResolvedValueOnce(workspace);
  try {
    render(<Studio />);
    fireEvent.click(await screen.findByText("新建技能"));
    fireEvent.click(screen.getByRole("button", { name: "添加营业额" }));
    fireEvent.change(screen.getByLabelText("技能名称"), {
      target: { value: "经营月报" },
    });
    fireEvent.change(screen.getByLabelText("业务任务"), {
      target: { value: "统计营业额" },
    });
    fireEvent.change(screen.getByLabelText("统计月份"), {
      target: { value: candidate.month },
    });
    fireEvent.click(screen.getByText("保存并试跑"));
    const confirm = await screen.findByText("将 2026-01 存为回归用例");
    expect(rs.mocked(api).mock.calls.map((x) => x[0])).toEqual([
      "",
      "/ops",
      "/ops/drafts",
      "/ops",
      "/ops/drafts/abc/1/test",
    ]);
    expect(api).toHaveBeenCalledWith(
      "/ops/drafts",
      expect.objectContaining({
        revision: 0,
        body: expect.objectContaining({ cases: [] }),
      }),
    );
    expect(screen.queryByLabelText("回归月份")).toBeNull();
    fireEvent.click(confirm);
    expect(screen.getByLabelText<HTMLSelectElement>("预期状态").value).toBe(
      "pending",
    );
    fireEvent.click(screen.getByRole("button", { name: "保存修订" }));
    expect(await screen.findByText("已保存修订 2")).toBeTruthy();
    expect(api).toHaveBeenCalledWith(
      "/ops/drafts",
      expect.objectContaining({
        draft_id: "abc",
        revision: 1,
        body: expect.objectContaining({ cases: [candidate] }),
      }),
    );
  } finally {
    window.history.replaceState({}, "", "/");
  }
});

test("跨应用对比只在手动选择两侧后提交，缺数与零分开显示", async () => {
  const left = {
    app: "hr",
    agent: "a1",
    key: "key1",
    title: "人力平台 · 成本",
  };
  const right = {
    app: "market",
    agent: "a2",
    key: "key2",
    title: "营销平台 · 收入",
  };
  rs.mocked(api)
    .mockResolvedValueOnce({ apps: [{ id: "hr", name: "人力" }], admin: false })
    .mockResolvedValueOnce(info)
    .mockResolvedValueOnce([left, right])
    .mockResolvedValueOnce({
      month: "2026-01",
      heads: [
        { name: "成本", unit: "元", proof: "a" },
        { name: "收入", unit: "元", proof: "b" },
      ],
      rows: [
        {
          company: "A1",
          values: [
            { state: "value", value: "0" },
            { state: "unavailable", value: null },
          ],
        },
      ],
    });
  render(<Studio />);
  fireEvent.click(await screen.findByText("跨应用并列对比"));
  fireEvent.click(screen.getByText("加载可用技能"));
  await waitFor(() => expect(screen.getAllByText(left.title)).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("左侧技能"), {
    target: { value: "0" },
  });
  fireEvent.change(screen.getByLabelText("右侧技能"), {
    target: { value: "1" },
  });
  expect(api).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByText("并列查看"));
  expect(await screen.findByText("无可披露数据")).toBeTruthy();
  expect(screen.getByText("0")).toBeTruthy();
  expect(rs.mocked(api).mock.calls[3]?.[0]).toBe("/compare");
});
