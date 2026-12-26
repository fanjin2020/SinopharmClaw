import { useState } from "react";

import { Button } from "@/components/ui/button";

import { api, type Asset, type Context, type Draft, type Step } from "./api";
import { field, panel } from "./fields";

const templates = [
  {
    id: "people",
    title: "人员与薪酬结构月报",
    purpose:
      "按当前授权范围呈现人员规模和薪酬结构，分开说明人员去重口径、薪酬口径与结账状态。",
    roles: ["人员规模指标", "薪酬结构指标"],
    hints: [
      ["人数", "在岗", "人员", "员工", "人"],
      ["薪酬", "工资", "人工成本", "奖金", "元", "万元"],
    ],
    rule: "列出两个指标各自的期间、单位和统计口径。",
  },
  {
    id: "sales",
    title: "商业营收与销量分析",
    purpose:
      "核对营业收入和销量的本期变化。量价归因须匹配同一来源、分组和对比期间，并经试跑核验。",
    roles: ["营业收入指标", "销量指标"],
    hints: [
      ["收入", "营收", "销售", "金额", "元", "万元"],
      ["销量", "数量", "笔", "单", "件"],
    ],
    rule: "展示金额与销量各自的口径。引用量价归因时标注对比期间和分解方法。",
  },
  {
    id: "expenses",
    title: "期间费用与预算复核",
    purpose: "汇报已发生费用和批准预算，核对适用期间、费用口径与相关制度。",
    roles: ["实际费用指标", "批准预算指标"],
    hints: [
      ["费用", "成本", "支出", "发生"],
      ["预算", "计划", "指标", "目标"],
    ],
    rule: "报告预算执行率时使用已审核的执行率指标，列明相关制度及有效期间。",
  },
  {
    id: "ranking",
    title: "子公司经营红黑榜对比",
    purpose:
      "按公司分组横向对比核心经营指标，突出前五与后五变动情况，并注明结账状态与统计口径。",
    roles: ["核心经营指标"],
    hints: [["收入", "营收", "利润", "成本", "费用", "人数"]],
    rule: "按公司由高到低展示排名，重点说明首尾差距及缺数公司。",
  },
  {
    id: "efficiency",
    title: "人均效能跨公司对标",
    purpose:
      "对比各公司主营业务产出与人员规模或人均指标，辅助评估组织人效水平。",
    roles: ["经营产出指标", "人员规模指标"],
    hints: [
      ["人均", "收入", "营收", "利润", "产出"],
      ["人数", "在岗", "人员", "员工", "人"],
    ],
    rule: "明确人效分子与分母对应期间是否一致，禁止跨口径直接相除。",
  },
  {
    id: "risk",
    title: "期末库存与应收监控",
    purpose:
      "跟踪期末型资产余额及周转风险，强调时点期末口径，禁止跨月简单相加。",
    roles: ["期末余额指标"],
    hints: [["库存", "存货", "应收", "余额", "账款", "期末"]],
    rule: "强调期末时点口径，标注各公司最新已结账月份。",
  },
] as const;

type Template = (typeof templates)[number];

function scoreAssetForHints(asset: Asset, hints: readonly string[]): number {
  const hay = `${asset.name} ${asset.meaning} ${asset.unit}`;
  let score = 0;
  for (const h of hints) {
    if (asset.name.includes(h)) score += 4;
    else if (hay.includes(h)) score += 2;
  }
  return score;
}

function assetKey(asset: Asset) {
  return asset.id + "/" + asset.version;
}

function TemplateForm({
  template,
  context,
  onSaved,
}: {
  template: Template;
  context: Context;
  onSaved: (draft: Draft) => void;
}) {
  const { root, data, busy, run, reload } = context;
  const [selections, setSelections] = useState(() =>
    template.roles.map(() => ({ key: "", group: "" })),
  );
  const assets = data.assets.filter((asset) => asset.enabled && !asset.stale);
  const choices = selections.map(({ key }) =>
    assets.find((asset) => assetKey(asset) === key),
  );
  // 只按当前应用返回的资产版本生成草稿。组织范围和角色由现有流程核验。
  const steps = choices.flatMap((asset, index): Step[] => {
    const group = selections[index]?.group ?? "";
    if (!asset || (group && !asset.groups.includes(group))) return [];
    return [
      { asset_id: asset.id, version: asset.version, group, chart: "bar" },
    ];
  });
  const ready =
    steps.length === template.roles.length &&
    new Set(steps.map((step) => step.asset_id)).size === steps.length;

  function select(index: number, key: string, group: string) {
    setSelections((before) =>
      before.map((value, offset) =>
        offset === index ? { key, group } : value,
      ),
    );
  }

  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!ready || busy) return;
        void run(async () => {
          const draft = await api<Draft>(`${root}/drafts`, {
            revision: 0,
            body: {
              title: template.title,
              purpose: template.purpose,
              steps,
              rules: [template.rule],
              questions: [],
              references: [],
              cases: [],
            },
          });
          onSaved(draft);
          await reload();
        });
      }}
    >
      <p className="text-muted-foreground text-sm">{template.purpose}</p>
      {new Set(assets.map((asset) => asset.id)).size <
        template.roles.length && (
        <p role="status" className="text-muted-foreground text-sm">
          此模板需要两个不同的指标。请核对当前应用的资产和取数权限。
        </p>
      )}
      <fieldset disabled={busy} className="grid gap-3 sm:grid-cols-2">
        {template.roles.map((role, index) => {
          const asset = choices[index];
          const selection = selections[index];
          return (
            <div key={role} className="space-y-2">
              <label className="block space-y-1 text-sm">
                <span>{role}</span>
                <select
                  className={field}
                  value={asset && selection ? selection.key : ""}
                  onChange={(event) => select(index, event.target.value, "")}
                >
                  <option value="">请选择已审核的指标版本</option>
                  {assets.map((option) => (
                    <option
                      key={assetKey(option)}
                      value={assetKey(option)}
                      disabled={choices.some(
                        (item, offset) =>
                          offset !== index && item?.id === option.id,
                      )}
                    >
                      {option.name} · V{option.version} · {option.unit}
                    </option>
                  ))}
                </select>
              </label>
              {asset && selection && asset.groups.length > 0 && (
                <label className="block space-y-1 text-sm">
                  <span>{role}分组</span>
                  <select
                    className={field}
                    value={selection.group}
                    onChange={(event) =>
                      select(index, selection.key, event.target.value)
                    }
                  >
                    <option value="">授权范围汇总</option>
                    {asset.groups.map((group) => (
                      <option key={group} value={group}>
                        {group}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
          );
        })}
      </fieldset>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" size="sm" disabled={busy || !ready}>
          保存为可编辑草稿
        </Button>
        {assets.length >= template.roles.length && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => {
              const used = new Set<string>();
              const next = template.roles.map((_, index) => {
                const hints = template.hints[index] ?? [];
                const ranked = assets
                  .filter((a) => !used.has(a.id))
                  .map((a) => ({ a, s: scoreAssetForHints(a, hints) }))
                  .sort((x, y) => y.s - x.s || y.a.version - x.a.version);
                const best = ranked[0]?.a;
                if (!best) return { key: "", group: "" };
                used.add(best.id);
                return {
                  key: assetKey(best),
                  group: best.groups.includes("公司") ? "公司" : "",
                };
              });
              setSelections(next);
            }}
          >
            一键智能匹配指标
          </Button>
        )}
      </div>
    </form>
  );
}

export function BlueprintTemplates({
  context,
  onSaved,
}: {
  context: Context;
  onSaved: (draft: Draft) => void;
}) {
  const [selected, setSelected] = useState("");
  const template = templates.find((item) => item.id === selected);
  return (
    <section className={panel}>
      <h2 className="font-semibold">业务技能模板</h2>
      <label className="block space-y-1 text-sm">
        <span>选择模板</span>
        <select
          className={field}
          value={selected}
          disabled={context.busy}
          onChange={(event) => setSelected(event.target.value)}
        >
          <option value="">请选择模板</option>
          {templates.map(({ id, title }) => (
            <option key={id} value={id}>
              {title}
            </option>
          ))}
        </select>
      </label>
      {template && (
        <TemplateForm
          key={template.id}
          template={template}
          context={context}
          onSaved={onSaved}
        />
      )}
    </section>
  );
}
