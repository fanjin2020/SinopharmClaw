import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import {
  api,
  type Context,
  type Draft,
  type Step,
} from "@/components/workspace/skill-studio/api";
import { Studio } from "@/components/workspace/skill-studio/studio";
import { TrialPanel } from "@/components/workspace/skill-studio/trial";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "test-user", email: "user@example.test" } }),
}));

rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));
// 本组只核验写入路径，元数据预检在独立用例中模拟延迟。
rs.mock("@/components/workspace/skill-studio/trial-availability", () => ({
  TrialAvailability: () => null,
}));

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
  window.history.replaceState({}, "", "/");
});

const step: Step = { asset_id: "a", version: 1, group: "", chart: "table" };
const draft: Draft = {
  id: "draft",
  revision: 1,
  body: {
    title: "待复跑经营报表",
    purpose: "每月核对",
    steps: [step],
    cases: [{ month: "2026-01", expected: "available" }],
    questions: [],
    rules: [],
    references: [],
  },
};
const info: Context["data"] = {
  actions: ["author", "review"],
  assets: [],
  companies: [],
  agents: [],
  reviews: [],
  drafts: [draft],
  published: [],
  documents: [],
  events: [],
};
const asset = {
  id: "a",
  version: 1,
  name: "营业额",
  meaning: "财年确认收入",
  unit: "元",
  groups: [],
  enabled: true,
  allow_export: false,
  minimum_people: 1,
};

test("已发布指标链接精确预填，并提示引用陈旧版本的草稿", async () => {
  const selected = {
    source_id: "source1",
    source: "总账",
    metric: "营业额",
    name: "营业额",
    meaning: "财年确认收入",
    unit: "元",
  };
  const other = {
    ...selected,
    metric: "成本",
    name: "成本",
    meaning: "财年确认成本",
  };
  const params = new URLSearchParams({
    app: "ops",
    source: "source1",
    metric: "营业额",
  });
  window.history.replaceState({}, "", "?" + params.toString());
  rs.mocked(api)
    .mockResolvedValueOnce({ apps: [{ id: "ops", name: "运营" }], admin: true })
    .mockResolvedValueOnce(info)
    .mockResolvedValueOnce({
      choices: [other, selected],
      roles: [],
      history: [{ ...asset, stale: true }],
    });
  render(<Studio />);
  expect(await screen.findByDisplayValue("财年确认收入")).toBeTruthy();
  expect(await screen.findByText("待复核的技能")).toBeTruthy();
  expect(screen.getByText(/待复跑经营报表.*草稿 V1/)).toBeTruthy();
  expect(api).not.toHaveBeenCalledWith("/ops/assets", expect.anything());
});

test("Excel 基准只随本人试跑提交并显示服务端对账统计", async () => {
  const context: Context = {
    root: "/ops",
    data: { ...info, assets: [asset] },
    busy: false,
    run: (work) => work(),
    reload: async () => undefined,
  };
  rs.mocked(api).mockResolvedValueOnce({
    cells: [],
    checks: [
      {
        month: "2026-01",
        actual: "available",
        passed: false,
        compared: 1,
        matched: 0,
        missing: 1,
      },
    ],
    companies: [],
    citations: [],
    mode: "live",
    export_allowed: false,
  });
  render(
    <TrialPanel
      context={context}
      record={draft}
      steps={[step]}
      cases={draft.body.cases}
    />,
  );
  fireEvent.change(screen.getByLabelText("统计月份"), {
    target: { value: "2026-01" },
  });
  fireEvent.change(screen.getByLabelText("Excel 对账数据"), {
    target: { value: "2026-01\t营业额\t\t元\t123.45\t0.05\t一月账簿" },
  });
  fireEvent.click(screen.getByText("核对并加入基准"));
  expect(await screen.findByText("已加入 1 项待试跑基准。")).toBeTruthy();
  expect(api).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("本人试跑"));
  expect(await screen.findByText(/未匹配或超差 1，缺基准 1/)).toBeTruthy();
  expect(api).toHaveBeenCalledWith(
    "/ops/drafts/draft/1/test",
    expect.objectContaining({
      baselines: [
        {
          month: "2026-01",
          asset_id: "a",
          group: "",
          unit: "元",
          amount: "123.45",
          tolerance: "0.05",
          basis: "一月账簿",
        },
      ],
    }),
    expect.any(AbortSignal),
  );
});
