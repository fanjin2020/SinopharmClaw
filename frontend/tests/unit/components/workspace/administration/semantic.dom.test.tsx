import { afterEach, expect, test, rs } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { KnowledgeEditor } from "@/components/workspace/administration/applications/knowledge-editor";
import { enUS } from "@/core/i18n/locales/en-US";
import type {
  Application,
  Knowledge,
  Source,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.restoreAllMocks();
  rs.clearAllMocks();
});

function setup(override?: Partial<Knowledge>) {
  const field = {
    label: "金额",
    aliases: "",
    type: "INT",
    unique: false,
    numeric: true,
    enabled: true,
  };
  const initial: Knowledge = {
    revision: 4,
    scanned_at: "2026-01-01",
    tables: {
      orders: {
        label: "订单",
        enabled: true,
        mode: "code",
        company_key: "cid",
        fields: { amt: field },
      },
    },
    relations: [],
    metrics: [],
    insights: {
      tables: {
        orders: {
          label: "订单",
          fields: {
            amt: {
              label: "订单金额",
              evidence: "名称分词",
              category: "度量",
              sensitive: false,
            },
          },
        },
      },
      relations: [],
    },
  };
  render(
    <KnowledgeEditor
      app={{ id: "a" } as Application}
      source={{ id: "s", name: "运营库", published: true } as Source}
      initial={{ ...initial, ...override }}
      refresh={async () => undefined}
      close={rs.fn()}
    />,
  );
}

test("学习建议只能手动采纳，保存草稿不发布", async () => {
  rs.mocked(directoryApi).mockResolvedValue({ revision: 5 });
  setup();
  expect(screen.queryByRole("button", { name: "智能学习" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "采纳 amt" }));
  expect(directoryApi).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "applications/a/sources/s/draft",
      "PUT",
      expect.objectContaining({
        revision: 4,
        tables: expect.objectContaining({
          orders: expect.objectContaining({
            fields: expect.objectContaining({
              amt: expect.objectContaining({
                label: "订单金额",
                enabled: true,
              }),
            }),
          }),
        }),
      }),
    ),
  );
});

test("数据定义工作区直达关联，角色授权入口独立", () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "表关联关系" }));
  expect(
    screen
      .getByRole("button", { name: "表关联关系" })
      .getAttribute("aria-pressed"),
  ).toBe("true");
  expect(screen.getByText(/orders\.cid/)).toBeTruthy();
  expect(
    screen
      .getByRole("link", { name: "前往角色管理复核授权" })
      .getAttribute("href"),
  ).toBe("/workspace/admin/roles?app=a&source=s");
  expect(directoryApi).not.toHaveBeenCalled();
});

test("路径图与虚拟值试算不会调用在线试问", async () => {
  rs.mocked(directoryApi).mockResolvedValue({
    checks: [
      {
        name: "订单总额",
        depends: [],
        path: ["orders", "cid"],
        value: "60",
        status: "变更",
      },
    ],
    removed: [],
  });
  setup();
  fireEvent.click(screen.getByRole("button", { name: /表关联关系/ }));
  expect(screen.getByText(/orders\.cid/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "试算与版本" }));
  fireEvent.click(screen.getByRole("button", { name: "校验并试算草稿" }));
  expect(await screen.findByText("60")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/a/sources/s/inspect",
    "POST",
    expect.objectContaining({ revision: 4, samples: {} }),
  );
  expect(directoryApi).toHaveBeenCalledTimes(1);
});

test("通过指标中心新建指标并提交审核", async () => {
  rs.spyOn(window, "confirm").mockReturnValueOnce(true);
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      stamp: "d".repeat(64),
      roles: 1,
      grants: 2,
      assets: 1,
      bindings: 1,
      joint: 0,
      names: ["月报"],
    })
    .mockResolvedValue({ revision: 5 });
  setup();
  fireEvent.click(screen.getByRole("button", { name: /指标中心/ }));
  fireEvent.change(screen.getByLabelText("指标名称"), {
    target: { value: "订单总额" },
  });
  fireEvent.click(screen.getByRole("button", { name: "加入草稿" }));
  expect(directoryApi).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "确认并发布" }));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "applications/a/sources/s/knowledge",
      "PUT",
      expect.objectContaining({
        impact_stamp: "d".repeat(64),
        metrics: [
          expect.objectContaining({
            name: "订单总额",
            table: "orders",
            field: "amt",
          }),
        ],
      }),
    ),
  );
});

const column = {
  label: "amt",
  type: "NUMERIC",
  numeric: true,
  unique: false,
  enabled: false,
  aliases: "",
};
function costDraft(): Knowledge {
  return {
    revision: 5,
    scanned_at: "2026-12-18",
    relations: [],
    metrics: [],
    tables: {
      other: {
        label: "部门",
        enabled: false,
        mode: "code",
        company_key: "",
        fields: {
          dept_code: { ...column, unique: true, numeric: false, type: "TEXT" },
          id: { ...column, unique: true },
        },
      },
      cost: {
        label: "人工成本",
        enabled: false,
        mode: "code",
        company_key: "co",
        fields: {
          co: { ...column, numeric: false, type: "TEXT" },
          amt: column,
          sys: column,
        },
      },
    },
    workspace: { table: "cost", decisions: {} },
    insights: {
      tables: {
        cost: {
          label: "人工成本",
          fields: {
            amt: { label: "金额", evidence: "名称分词" },
            sys: { label: "sys", evidence: "仅有类型，需补充含义" },
          },
          metrics: [
            {
              name: "金额合计",
              table: "cost",
              field: "amt",
              operation: "合计",
            },
          ],
        },
      },
      relations: [],
    },
  };
}
const click = (name: string | RegExp) =>
  fireEvent.click(screen.getByRole("button", { name }));
const fill = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

test("字典勾选自动启用表，学习只分析本页选中列，在同一张表采纳和手工修改", async () => {
  const suggest = {
    label: "人工成本表",
    fields: {
      amt: {
        label: "工资成本",
        definition: "应发工资合计",
        evidence: "模型推断",
        sensitive: true,
      },
    },
    metrics: [],
  };
  rs.mocked(directoryApi)
    .mockResolvedValueOnce(suggest)
    .mockResolvedValueOnce({ revision: 6 });
  setup(costDraft());
  expect(screen.getByLabelText<HTMLSelectElement>("业务表").value).toBe("cost");
  fireEvent.click(screen.getByLabelText("启用 amt"));
  expect(screen.getByLabelText<HTMLInputElement>("启用此表").checked).toBe(
    true,
  );
  expect(screen.getByLabelText("sys 含义")).toBeTruthy();
  click("生成本页字段建议");
  await screen.findByText("工资成本");
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/a/sources/s/advice",
    "POST",
    expect.objectContaining({ table: "cost", revision: 5, columns: ["amt"] }),
    expect.any(AbortSignal),
  );
  click("采纳 amt");
  expect(screen.getByText("已采纳模型建议")).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("amt 含义").value).toBe(
    "工资成本",
  );
  fill("amt 业务定义", "含本月奖金");
  expect(screen.getByLabelText<HTMLInputElement>("amt 业务定义").value).toBe(
    "含本月奖金",
  );
  click("保存草稿");
  await waitFor(() => expect(directoryApi).toHaveBeenCalledTimes(2));
  const data = rs.mocked(directoryApi).mock.calls[1]?.[2] as Knowledge;
  expect(data.tables.cost?.fields.amt).toMatchObject({
    label: "工资成本",
    definition: "含本月奖金",
    enabled: true,
    sensitive: true,
  });
  expect(data.workspace).toMatchObject({
    table: "cost",
    decisions: { cost: { amt: "manual" } },
  });
  await screen.findByText(/草稿已保存/);
});

test("忽略和恢复字段不删除真实列，未勾选时发布能定位原因", async () => {
  setup(costDraft());
  click("忽略 sys");
  expect(screen.queryByLabelText("启用 sys")).toBeNull();
  click(/已忽略（1）/);
  click("恢复 sys");
  click(/全部字段/);
  expect(screen.getByLabelText("启用 sys")).toBeTruthy();
  click("确认并发布");
  expect(screen.getByRole("alert").textContent).toContain("字段字典");
  expect(directoryApi).not.toHaveBeenCalled();
  click("采纳 amt");
  expect(screen.getByLabelText<HTMLInputElement>("启用 amt").checked).toBe(
    false,
  );
  fill("sys 含义", "核算状态");
  expect(screen.getByLabelText<HTMLInputElement>("sys 含义").value).toBe(
    "核算状态",
  );
});

test("字段审核可以移除已加入的指标，保存空清单后不会复活", async () => {
  rs.mocked(directoryApi).mockResolvedValue({ revision: 6 });
  setup(costDraft());
  fireEvent.click(screen.getByLabelText("启用 amt"));
  click("加入指标 金额合计");
  expect(screen.getByText("指标中心（1）")).toBeTruthy();
  click("移除指标 金额合计");
  click("保存草稿");
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      expect.stringContaining("/draft"),
      "PUT",
      expect.objectContaining({ metrics: [] }),
    ),
  );
});

test("关联起点使用当前表，只显示类型匹配的单列唯一键，修改来源后预填唯一兼容键", () => {
  setup(costDraft());
  click(/表关联关系/);
  expect(screen.getByLabelText<HTMLSelectElement>("来源表").value).toBe("cost");
  fill("关联字段", "co");
  fill("关联表", "other");
  const target = screen.getByLabelText<HTMLSelectElement>("唯一键");
  expect(Array.from(target.options).map((x) => x.value)).toEqual([
    "",
    "dept_code",
  ]);
  fill("唯一键", "dept_code");
  fill("关联字段", "amt");
  expect(target.value).toBe("id");
  expect(Array.from(target.options).map((x) => x.value)).toEqual(["", "id"]);
});

test("指标表单尚未加入草稿时阻止误保存", () => {
  setup(costDraft());
  click(/指标中心/);
  fill("指标名称", "未提交");
  const save = screen.getByRole<HTMLButtonElement>("button", {
    name: "保存草稿",
  });
  expect(save.disabled).toBe(true);
  expect(screen.getByText(/尚未加入|尚未提交/)).toBeTruthy();
  click("放弃本次编辑");
  expect(save.disabled).toBe(false);
});

test("超过一页的已选字段切换页面后仍在原批次，只传本页字段", async () => {
  const wide = costDraft();
  if (!wide.tables.cost) throw new Error("测试缺少人工成本表");
  wide.tables.cost = {
    ...wide.tables.cost,
    enabled: true,
    company_key: "c1",
    fields: Object.fromEntries(
      Array.from({ length: 25 }, (_, i) => [
        "c" + (i + 1),
        { ...column, enabled: true },
      ]),
    ),
  };
  rs.mocked(directoryApi).mockResolvedValueOnce({
    label: "人工成本",
    fields: { c25: { label: "上月金额" } },
  });
  setup(wide);
  click("下一页");
  expect(screen.queryByLabelText("启用 c1")).toBeNull();
  click("生成本页字段建议");
  await screen.findByText("上月金额");
  expect(directoryApi).toHaveBeenCalledWith(
    expect.stringContaining("/advice"),
    "POST",
    expect.objectContaining({ columns: ["c25"] }),
    expect.any(AbortSignal),
  );
  click("采纳 c25");
  expect(screen.getByLabelText<HTMLInputElement>("c25 含义").value).toBe(
    "上月金额",
  );
});

test("只有物理类型时不能把空建议标成采纳，显示可填写的位置", () => {
  setup(costDraft());
  expect(screen.queryByRole("button", { name: "采纳 sys" })).toBeNull();
  expect(screen.getByText(/请在下方填写/)).toBeTruthy();
  fill("sys 含义", "核算状态");
  expect(screen.getByText("已手动编辑")).toBeTruthy();
});

test("移除基础指标后提示引用它的复合指标，允许保存修订中的草稿", async () => {
  const draft = costDraft();
  draft.metrics = [
    { name: "人工成本合计", table: "cost", field: "amt", operation: "合计" },
    { name: "万元成本", formula: "[人工成本合计]/10000" },
  ];
  rs.mocked(directoryApi).mockResolvedValueOnce({ revision: 6 });
  setup(draft);
  fireEvent.click(screen.getByLabelText("启用 amt"));
  click(/指标中心/);
  click("移除指标 人工成本合计");
  click("确认并发布");
  expect(screen.getByRole("alert").textContent).toContain("万元成本");
  expect(directoryApi).not.toHaveBeenCalled();
  click("保存草稿");
  await screen.findByText(/草稿已保存/);
});

test("存在多个启用字段时新指标须明确选列，避免默认把核算月份相加", () => {
  setup(costDraft());
  fireEvent.click(screen.getByLabelText("启用 sys"));
  fireEvent.click(screen.getByLabelText("启用 amt"));
  click(/指标中心/);
  const field = screen.getByLabelText<HTMLSelectElement>("统计字段");
  expect(field.value).toBe("");
  fill("指标名称", "人工成本合计");
  click("加入草稿");
  expect(screen.getByText("请补全字段和条件")).toBeTruthy();
  fill("统计字段", "amt");
  click("加入草稿");
  expect(screen.getByText("指标中心（1）")).toBeTruthy();
});

test("200 列跨批分析跳过手填项，第二批中断后只重试未完成列", async () => {
  const wide = costDraft();
  if (!wide.tables.cost) throw new Error("测试缺少成本表");
  wide.tables.cost = {
    ...wide.tables.cost,
    enabled: true,
    company_key: "c1",
    fields: Object.fromEntries(
      Array.from({ length: 200 }, (_, i) => [
        "c" + (i + 1),
        { ...column, label: i === 0 ? "手填名称" : "待处理", enabled: i < 26 },
      ]),
    ),
  };
  wide.workspace = { table: "cost", decisions: { cost: { c1: "manual" } } };
  rs.spyOn(window, "confirm").mockReturnValue(true);
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      label: "人工成本",
      fields: { c2: { label: "首批金额" } },
    })
    .mockRejectedValueOnce(new Error("模型超时"))
    .mockResolvedValueOnce({
      label: "人工成本",
      fields: { c26: { label: "末列金额" } },
    });
  setup(wide);
  fireEvent.click(screen.getByText(/分析待确认字段/));
  await screen.findByText(/模型超时/);
  expect(screen.getByText("首批金额")).toBeTruthy();
  fireEvent.click(screen.getByText(/分析待确认字段/));
  await waitFor(() => expect(directoryApi).toHaveBeenCalledTimes(3));
  const calls = rs
    .mocked(directoryApi)
    .mock.calls.map((row) => (row[2] as { columns: string[] }).columns);
  // 第一批只返回 c2，补学时还需重新请求其余 23 列与中断的 c26。
  expect(calls.map((c) => c.length)).toEqual([24, 1, 24]);
  expect(calls[1]).toEqual(["c26"]);
  expect(calls[2]).toEqual(Array.from({ length: 24 }, (_, i) => "c" + (i + 3)));
  expect(calls.flat()).not.toContain("c1");
  expect(screen.getByLabelText<HTMLInputElement>("c1 含义").value).toBe(
    "手填名称",
  );
  fireEvent.click(screen.getByText("下一页"));
  expect(await screen.findByText("末列金额")).toBeTruthy();
}, 20000);

test("200 列全部勾选，恢复九批后只补第一批漏掉的 23 列", async () => {
  const wide = costDraft();
  if (!wide.tables.cost) throw new Error("测试缺少成本表");
  const keys = Array.from({ length: 200 }, (_, i) => "c" + i);
  wide.tables.cost = {
    ...wide.tables.cost,
    enabled: true,
    company_key: "c0",
    fields: Object.fromEntries(
      keys.map((k) => [k, { ...column, label: k, enabled: true }]),
    ),
  };
  const suggestions = (names: string[]) => ({
    label: "业务",
    fields: Object.fromEntries(names.map((k) => [k, { label: "建议" + k }])),
  });
  const batches = Array.from({ length: 9 }, (_, position) => {
    const columns = keys.slice(position * 24, position * 24 + 24);
    return {
      position,
      columns,
      status: "done",
      result: suggestions(position ? columns : ["c0"]),
      fill_token: "token",
    };
  });
  const confirm = rs
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValueOnce(true);
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      job: "test",
      plan: { groups: batches.map(() => "其他") },
      batches,
    })
    .mockResolvedValueOnce(suggestions(keys.slice(0, 24)));
  setup(wide);
  fireEvent.click(screen.getByText("高级学习操作"));
  click("按业务分批学习 / 恢复");
  await screen.findByText(/9 批结束，177\/200 有建议/);
  expect(screen.getByText(/建议待人工确认 177 列/)).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledTimes(1);
  click("只补漏列（23）");
  expect(confirm.mock.calls[0]?.[0]).toContain("预计调用模型 1 次");
  expect(directoryApi).toHaveBeenCalledTimes(1);
  click("只补漏列（23）");
  await screen.findByText(/9 批结束，200\/200 有建议/);
  expect(screen.getByText(/建议待人工确认 200 列/)).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledTimes(2);
  expect(rs.mocked(directoryApi).mock.calls[1]?.[2]).toMatchObject({
    job: "test",
    position: 0,
    fill_columns: keys.slice(1, 24),
    fill_token: "token",
    consent: true,
    cores: ["c0"],
  });
  expect(screen.getByLabelText<HTMLInputElement>("c1 含义").value).toBe("c1");
}, 20000);

test("重进字段审核显示本人的批次覆盖，不触发新的模型请求", () => {
  const draft = costDraft();
  draft.learning_progress = {
    cost: {
      table: "cost",
      job: "saved",
      columns: ["amt", "sys"],
      cores: ["co"],
      semantic: true,
      include_profile_hints: true,
      has_instruction: true,
      completed: 1,
      total: 1,
      suggested: 1,
      missing: 1,
      failed: 0,
    },
  };
  setup(draft);
  expect(screen.getByText(/1 批结束，1\/2 有建议/)).toBeTruthy();
  expect(screen.getByText(/请重新填写原学习说明/)).toBeTruthy();
  expect(directoryApi).not.toHaveBeenCalled();
});

test("只读性能测试先确认，按本页勾选的列请求三轮并说明未完成结果", async () => {
  const confirm = rs
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValueOnce(true);
  rs.mocked(directoryApi).mockResolvedValueOnce({
    executed: 2,
    skipped: 1,
    success: 1,
    failed: 1,
    p95_ms: 25,
    runs: [{ ms: 25, observed_rows: 123 }, {}],
  });
  setup(costDraft());
  fireEvent.click(screen.getByLabelText("启用 amt"));
  fireEvent.click(screen.getByText("高级学习操作"));
  click("只读性能测试");
  expect(directoryApi).not.toHaveBeenCalled();
  click("只读性能测试");
  expect(confirm).toHaveBeenCalledTimes(2);
  await screen.findByText(/成功轮次 P95 25 ms/);
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/a/sources/s/profile-benchmark",
    "POST",
    { table: "cost", revision: 5, columns: ["amt"], repeats: 3, consent: true },
    expect.any(AbortSignal),
  );
});

test("格式预览使用合成示例且不展示受限字段的统计", async () => {
  const confirm = rs.spyOn(window, "confirm").mockReturnValue(true);
  rs.mocked(directoryApi).mockResolvedValueOnce({
    fields: {
      amt: { restricted: false, date_rate: 1, null_rate: 0.25 },
      sys: { restricted: true, note: "敏感列受限", null_rate: 0.91 },
    },
  });
  try {
    setup(costDraft());
    fireEvent.click(screen.getByLabelText("启用 amt"));
    fireEvent.click(screen.getByText("高级学习操作"));
    click("本页格式预览与画像");
    await screen.findByRole("region", { name: "本页字段格式预览" });
    expect(screen.getByText(/合成示例：2026-01-01/)).toBeTruthy();
    expect(screen.getByText(/空值率 25%/)).toBeTruthy();
    expect(screen.getByText(/敏感列受限/)).toBeTruthy();
    expect(screen.queryByText(/91%/)).toBeNull();
  } finally {
    confirm.mockRestore();
  }
});
