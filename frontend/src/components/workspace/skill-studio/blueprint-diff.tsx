import type { Asset, Blueprint, BlueprintDifference, Case, Step } from "./api";

const fields: Record<keyof Blueprint, string> = {
  title: "名称",
  purpose: "业务任务",
  steps: "取数规则",
  rules: "报告规则",
  questions: "调度问法",
  cases: "回归案例",
  references: "制度依据",
};

const charts: Record<Step["chart"], string> = {
  table: "表格",
  bar: "柱状图",
  pie: "饼图",
  trend: "趋势图",
  diverging: "正负对比图",
  stacked: "堆叠图",
  dual: "双轴图",
};

const expectations = {
  available: "预期有数据",
  pending: "预期待结账",
  empty: "预期无数据",
  mixed: "预期混合结果",
};

const stateLabels = {
  value: "有值",
  pending: "待结账",
  unavailable: "无可披露数据",
  undefined: "不可计算",
};

export function describeCase(item: Case, assets: Asset[]) {
  const counts = new Map<string, number>();
  for (const row of item.states ?? []) {
    const asset = assets.find((a) => a.id === row.asset_id);
    const label =
      (asset?.name ?? row.asset_id) + " · " + stateLabels[row.state];
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return Array.from(counts, ([label, count]) => label + " " + count + " 格");
}

export function describeStep(
  step: Step,
  assets: Pick<Asset, "id" | "version" | "name">[],
) {
  const asset = assets.find(
    (value) => value.id === step.asset_id && value.version === step.version,
  );
  const factor = assets.find((value) => value.id === step.factor_asset);
  const descriptions = [
    (asset?.name ?? step.asset_id) + " · V" + step.version,
    step.group ? "按" + step.group + "分组" : "汇总",
    charts[step.chart],
    step.ranking &&
      (step.ranking === "top" ? "前" : "后") + (step.limit ?? 10) + "名",
    step.distribution && "累计占比",
    step.diagnostics && "统计偏离",
    step.factor_asset &&
      (step.method === "lmdi" ? "LMDI" : "对称") +
        "量价分解（" +
        (factor?.name ?? step.factor_asset) +
        "）",
  ];
  return descriptions.filter(Boolean).join(" · ");
}

function description(
  change: BlueprintDifference,
  side: "before" | "after",
  assets: Asset[],
): string[] {
  switch (change.field) {
    case "title":
    case "purpose":
      return change[side] ? [change[side]] : [];
    case "steps":
      return (change[side] ?? []).map((step) => describeStep(step, assets));
    case "cases":
      return (change[side] ?? []).map((item) =>
        [
          item.month,
          expectations[item.expected],
          ...describeCase(item, assets),
        ].join(" · "),
      );
    case "references":
      return (change[side] ?? []).map((ref) =>
        [
          ref.edition,
          ref.valid_from + " 至 " + ref.valid_until,
          ref.companies.length
            ? "适用 " + ref.companies.length + " 家公司"
            : "适用已授权公司",
          ref.condition &&
            ref.condition.clause +
              " " +
              { gt: ">", ge: "≥", lt: "<", le: "≤" }[ref.condition.op] +
              " " +
              ref.condition.threshold +
              " " +
              ref.condition.unit,
        ]
          .filter(Boolean)
          .join(" · "),
      );
    case "rules":
    case "questions":
      return change[side] ?? [];
  }
}

export function BlueprintDiff({
  diff,
  assets,
}: {
  diff: BlueprintDifference[];
  assets: Asset[];
}) {
  if (!diff.length)
    return <p className="text-muted-foreground text-sm">此修订没有变更。</p>;

  return (
    <div className="space-y-3 text-sm">
      {diff.map((change) => (
        <section key={change.field} className="space-y-2">
          <h4 className="font-medium">{fields[change.field]}</h4>
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-1 2xl:grid-cols-2">
            {(["before", "after"] as const).map((side) => {
              const lines = description(change, side, assets);
              return (
                <div
                  key={side}
                  className={
                    side === "before"
                      ? "rounded-md border border-rose-600/30 p-2 break-words"
                      : "rounded-md border border-teal-600/30 p-2 break-words"
                  }
                >
                  <p className="text-muted-foreground mb-1">
                    {side === "before" ? "修改前" : "修改后"}
                  </p>
                  {lines.length ? (
                    <ol className="list-inside list-decimal">
                      {lines.map((line, index) => (
                        <li key={index}>{line}</li>
                      ))}
                    </ol>
                  ) : (
                    <p className="text-muted-foreground">未配置</p>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
