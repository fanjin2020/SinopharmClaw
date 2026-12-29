import type { Review, ReviewSnapshot } from "./api";
import { describeStep } from "./blueprint-diff";

const expectations = {
  available: "有值",
  pending: "待结账",
  empty: "无可用值",
  mixed: "混合结果",
};

function assetLabels(snapshot: ReviewSnapshot) {
  return snapshot.body.steps.map((step, index) => ({
    id: step.asset_id,
    version: step.version,
    name: snapshot.asset_names?.[index] ?? "指标 " + (index + 1),
  }));
}

// 每侧只使用随该版本返回的可见口径。禁止从当前目录按名称或编号补齐历史定义。
function describe(snapshot: ReviewSnapshot) {
  const { body } = snapshot;
  const labels = assetLabels(snapshot);
  const steps = body.steps.map((step, index) => {
    const info = snapshot.asset_details?.[index];
    const factor = step.factor_asset;
    const safeStep =
      factor && !labels.some((value) => value.id === factor)
        ? { ...step, factor_asset: "口径不可见" }
        : step;
    return [
      describeStep(safeStep, labels),
      info?.definition,
      info?.unit,
      info?.require_balance && "必核",
    ]
      .filter(Boolean)
      .join(" · ");
  });
  return {
    技能名称: [body.title],
    业务任务: [body.purpose],
    指标与展示: steps,
    报告规则: body.rules,
    调度问法: body.questions,
    调度方式: [snapshot.automatic ? "自动调度和手选" : "仅手选"],
    回归预期: body.cases.map((c) => c.month + " · " + expectations[c.expected]),
    制度版本: body.references.map((r) => r.edition),
  };
}

type Group = keyof ReturnType<typeof describe>;

// 保留相同文案出现的次数。若只调整顺序，仍展示调整前后的排列。
function subtract(rows: string[], other: string[]) {
  const remaining = other.slice();
  return rows.filter((line) => {
    const index = remaining.indexOf(line);
    if (index < 0) return true;
    remaining.splice(index, 1);
    return false;
  });
}

function Changes({
  item,
  baseline,
}: {
  item: Review;
  baseline: ReviewSnapshot;
}) {
  const previous = describe(baseline);
  const current = describe(item);
  const groups = Object.keys(current) as Group[];
  const changes = groups.flatMap((group) => {
    const oldRows = previous[group];
    const newRows = current[group];
    // 同名同版仍可能更换了指标或分解因子，不能仅比较展示文本。
    const ids = (version: ReviewSnapshot) =>
      version.body.steps.map((step) => [
        step.asset_id,
        step.factor_asset ?? null,
      ]);
    const replaced =
      group === "指标与展示" &&
      JSON.stringify(ids(baseline)) !== JSON.stringify(ids(item));
    if (replaced)
      return [
        {
          group,
          before: oldRows,
          after: newRows,
          note: "所用指标、分解因子或顺序已变更",
        },
      ];
    if (JSON.stringify(oldRows) === JSON.stringify(newRows)) return [];
    const before = subtract(oldRows, newRows);
    const after = subtract(newRows, oldRows);
    return before.length || after.length
      ? [{ group, before, after, note: "" }]
      : [{ group, before: oldRows, after: newRows, note: "顺序调整" }];
  });
  return (
    <section aria-label="版本对比" className="space-y-2 rounded-lg border p-3">
      <h3 className="font-medium">
        {baseline.live ? "当前绑定" : "已退役绑定"} V{baseline.revision} →
        拟发布 V{item.revision}
      </h3>
      {!changes.length && <p>可见内容没有变化。</p>}
      {changes.map(({ group, before, after, note }) => (
        <div key={group} className="space-y-1 border-t pt-2">
          <h4 className="font-medium">
            {group}
            {note && " · " + note}
          </h4>
          <div className="grid gap-2 sm:grid-cols-2">
            {[before, after].map((rows, i) => (
              <div className="bg-muted/50 space-y-1 rounded-md p-2" key={i}>
                <p className="text-muted-foreground">
                  {i ? "拟发布版" : "上版"}
                </p>
                {rows.map((line, index) => (
                  <p key={index}>{line}</p>
                ))}
                {!rows.length && <p>{i ? "无新增" : "无移除"}</p>}
              </div>
            ))}
          </div>
        </div>
      ))}
      {!changes.some((change) => change.group === "指标与展示") &&
        current.指标与展示.map((line, index) => <p key={index}>{line}</p>)}
    </section>
  );
}

function Checks({ item }: { item: Review }) {
  const checks = item.body.cases.map(({ month }) =>
    item.checks?.find((check) => check.month === month),
  );
  const required = assetLabels(item).filter(
    (_, index) => item.asset_details?.[index]?.require_balance,
  );
  // 必核指标各自至少有一个月与独立基准匹配。总核对数和试跑成功事件不能证明覆盖。
  const complete =
    checks.length > 0 &&
    checks.every((check) => Array.isArray(check?.matched_assets));
  const matched: string[] = [];
  const unresolved: string[] = [];
  for (const asset of required) {
    const verified = checks.some((check) =>
      check?.matched_assets?.includes(asset.id),
    );
    (verified ? matched : unresolved).push(asset.name);
  }
  return (
    <section aria-label="申请时的核验" className="space-y-1">
      <h3 className="font-medium">申请时的回归与对账</h3>
      <p className="text-muted-foreground">
        按作者当时全部授权范围逐月核验，不比较、不截断排名。
      </p>
      <p>
        {item.compared == null
          ? "未记录数字对账"
          : item.compared === 0
            ? "仅核对状态，未核对数字"
            : "申请时已核对 " + item.compared + " 项数字"}
      </p>
      {!checks.some(Boolean) ? (
        <p>未提供逐月回归结果，请核对试跑记录。</p>
      ) : (
        item.body.cases.map(({ month }, index) => {
          const check = checks[index];
          if (!check) return <p key={month}>{month} · 未提供回归结果</p>;
          return (
            <p key={month}>
              {month} · {check.passed ? "通过" : "未通过"}
              {!!check.compared &&
                check.matched != null &&
                " · 数字相符 " + check.matched + "/" + check.compared}
              {check.states_matched === false &&
                " · 预期状态不符，请复核回归案例"}
              {!!check.missing && " · 缺少 " + check.missing + " 项必核基准"}
            </p>
          );
        })
      )}
      {matched.length > 0 && <p>必核指标已核对 · {matched.join("、")}</p>}
      {unresolved.length > 0 && (
        <p>
          {complete ? "请补充独立基准并重新试跑" : "必核指标待确认"} ·{" "}
          {unresolved.join("、")}
        </p>
      )}
      {item.body.steps.some((_, index) => !item.asset_details?.[index]) && (
        <p>部分指标未提供必核要求，请复核批准口径。</p>
      )}
    </section>
  );
}

export function ReviewSummary({ item }: { item: Review }) {
  if (item.content_restricted) return <p>当前账号无权查看完整业务口径。</p>;
  const pending =
    !item.revoked && (item.status === "pending" || item.status === "approved");
  const { baseline } = item;
  const current = describe(item);
  return (
    <>
      <p>{item.body.purpose}</p>
      {pending && (
        <>
          {baseline ? (
            <Changes item={item} baseline={baseline} />
          ) : (
            <div className="space-y-1">
              <p>
                {baseline === null
                  ? "首次发布到此智能体"
                  : "未提供可比较的绑定版本，请核实当前绑定。"}
              </p>
              {current.指标与展示.map((line, index) => (
                <p key={index}>{line}</p>
              ))}
            </div>
          )}
          <p>
            受影响订阅数未提供。
            {baseline?.automatic &&
              !item.automatic &&
              "改为仅手选后，依赖此绑定的订阅将无法自动执行，请先核对订阅安排。"}
            {baseline &&
              baseline.revision !== item.revision &&
              "换版前请提醒固定旧版的订阅人重新确认版本。"}
            {item.automatic && "请确认允许自动调度并复核示例问法。"}
          </p>
        </>
      )}
      <Checks item={item} />
      <details>
        <summary className="cursor-pointer">查看审核内容</summary>
        <div className="space-y-2 pt-3">
          {Object.entries(current).map(([name, rows]) => (
            <p key={name}>
              {name}　{rows.join("、") || "无"}
            </p>
          ))}
          <p>申请账号编号　{item.author}</p>
          <p>申请单　{item.id}</p>
        </div>
      </details>
    </>
  );
}
