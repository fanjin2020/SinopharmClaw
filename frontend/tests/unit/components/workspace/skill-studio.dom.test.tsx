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

rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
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
test("作者从可见资产建稿，未保存前不能试跑", async () => {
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
  const field = await screen.findByLabelText("统计月份");
  fireEvent.change(field, { target: { value: "2026-01" } });
  fireEvent.click(screen.getByRole("button", { name: "立即执行" }));
  expect(await screen.findByText("80 元")).toBeTruthy();
  expect(rs.mocked(api).mock.calls[2]).toEqual([
    "/ops/published/a/v/execute",
    { mode: "live", companies: [], perspective: "self", month: "2026-01" },
  ]);
  fireEvent.change(field, { target: { value: "2026-02" } });
  expect(screen.queryByText("80 元")).toBeNull();
  expect(screen.queryByText("导出 PDF")).toBeNull();
});
