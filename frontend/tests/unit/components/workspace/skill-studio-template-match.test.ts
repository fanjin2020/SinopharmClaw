import { expect, test } from "@rstest/core";

import type { Asset } from "@/components/workspace/skill-studio/api";
import { templates } from "@/components/workspace/skill-studio/template-catalog";
import {
  emptySelection,
  matchTemplate,
  templateOptions,
} from "@/components/workspace/skill-studio/template-match";

function metric(name: string, unit: string, groups = ["公司"]): Asset {
  return {
    id: name,
    version: 1,
    name,
    meaning: "已审核的" + name,
    unit,
    groups,
    enabled: true,
    minimum_people: 1,
    allow_export: false,
  };
}

function suggest(id: string, assets: Asset[]) {
  const template = templates.find((item) => item.id === id);
  if (!template) throw new Error("缺少模板");
  const options = templateOptions(template, assets);
  return matchTemplate(template, options, template.roles.map(emptySelection));
}

test("从完整目录中检索，不以同单位或通用人数描述代替人员规模", () => {
  const other = Array.from({ length: 136 }, (_, i) =>
    metric("患者人数" + i, "人"),
  );
  const headcount = metric("期末在岗人数", "人");
  const payroll = metric("工资总额", "万元", []);
  expect(suggest("people", [metric("患者人数", "人"), payroll])[0]?.key).toBe(
    "",
  );
  expect(suggest("people", [...other, headcount, payroll])).toEqual([
    { key: "期末在岗人数/1", group: "公司", locked: false },
    { key: "工资总额/1", group: "", locked: false },
  ]);
});

test("区分销售额与销量，排除单位冲突和跨公司分组不一致的候选", () => {
  const revenue = metric("营业收入", "元");
  const sales = [revenue, metric("销量", "元"), metric("销售数量", "盒")];
  expect(suggest("sales", sales).map((item) => item.key)).toEqual([
    "营业收入/1",
    "销售数量/1",
  ]);
  expect(
    suggest("efficiency", [revenue, metric("在岗人数", "人", [])])[1]?.key,
  ).toBe("");
});

test("费用与预算不得串位，期末余额要同时有业务概念和时点证据", () => {
  const budget = metric("费用批准预算", "元");
  expect(suggest("expenses", [budget]).map((item) => item.key)).toEqual([
    "",
    "费用批准预算/1",
  ]);
  const balances = [
    metric("期末余额", "天"),
    metric("平均库存", "元"),
    metric("库存期末余额", "元"),
  ];
  expect(suggest("risk", balances)[0]?.key).toBe("库存期末余额/1");
});
