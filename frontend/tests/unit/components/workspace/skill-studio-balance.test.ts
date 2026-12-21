import { expect, test } from "@rstest/core";

import type { Asset, Step } from "@/components/workspace/skill-studio/api";
import { parseBaselineRows } from "@/components/workspace/skill-studio/balance-import";

const assets: Asset[] = [
  {
    id: "cash",
    name: "收款金额",
    unit: "元",
    version: 1,
    enabled: true,
    meaning: "独立月度总账",
    groups: ["公司"],
    minimum_people: 1,
    allow_export: false,
  },
];
const steps: Step[] = [
  { asset_id: "cash", version: 1, group: "公司", chart: "table" },
];
const context = {
  assets,
  steps,
  months: ["2026-01"],
  companies: [{ code: "1001", name: "第一公司" }],
  existing: [],
};
const line =
  "202601\t收款金额\t第一公司\t元\t12345678901234567890.1234567891\t\t台账一";

test("从 Excel 粘贴保留金额精度，并匹配已授权公司和指标", () => {
  expect(
    parseBaselineRows(
      "月份\t指标\t分组\t单位\t基准值\t允许差额\t独立报表编号\r\n" + line,
      context,
    ),
  ).toEqual([
    {
      month: "2026-01",
      asset_id: "cash",
      group: "1001",
      unit: "元",
      amount: "12345678901234567890.1234567891",
      tolerance: "0",
      basis: "台账一",
    },
  ]);
});

test("拒绝批次重复、既有重复、错月、单位和无效十进制值", () => {
  const cases = [
    [line + "\n" + line.replace("第一公司", "1001"), /第 2 行.*重复/],
    [line.replace("202601", "202602"), /第 1 行.*月份/],
    [line.replace("第一公司", ""), /第 1 行.*缺少分组/],
    [line.replace("第一公司", "第二公司"), /第 1 行.*公司未匹配/],
    [line.replace("元", "万元"), /第 1 行.*单位/],
    [
      line.replace("12345678901234567890.1234567891", "12e4"),
      /第 1 行.*十进制/,
    ],
  ] as const;
  for (const [input, error] of cases) {
    expect(() => parseBaselineRows(input, context)).toThrow(error);
  }
  const existing = parseBaselineRows(line, context);
  expect(() => parseBaselineRows(line, { ...context, existing })).toThrow(
    /已填或本批次/,
  );
});
