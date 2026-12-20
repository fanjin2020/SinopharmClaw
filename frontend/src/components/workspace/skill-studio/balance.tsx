import { Button } from "@/components/ui/button";

import type { Asset } from "./api";
import { field } from "./fields";

export type Baseline = {
  month: string;
  asset_id: string;
  unit: string;
  group: string;
  amount: string;
  tolerance: string;
  basis: string;
};

export function BalanceInputs({
  assets,
  months,
  values,
  change,
}: {
  assets: Asset[];
  months: string[];
  values: Baseline[];
  change: (rows: Baseline[]) => void;
}) {
  const first = assets[0];
  if (!first) return null;
  const required = assets.filter((a) => a.require_balance).map((a) => a.name);
  return (
    <details
      className="space-y-2 rounded-md border p-3 text-sm"
      open={required.length > 0 || undefined}
    >
      <summary className="cursor-pointer">
        数字对账 · {required.length ? "必核 " + required.join("、") : "可选"} ·{" "}
        {values.length} 项
      </summary>
      <p>
        按回归月份和本人全部授权范围核对。逐组填独立报表中的数值，无分组时组名留空。容差按绝对差计算。基准不写入技能或导出文件。
      </p>
      {values.map((row, i) => {
        const patch = (part: Partial<Baseline>) =>
          change(values.map((x, j) => (j === i ? { ...x, ...part } : x)));
        return (
          <div className="grid grid-cols-2 gap-2 border-t pt-2" key={i}>
            <label>
              回归月份
              <select
                className={field}
                value={row.month}
                onChange={(e) => patch({ month: e.target.value })}
              >
                {!months.includes(row.month) && (
                  <option value={row.month}>重新选择月份</option>
                )}
                {months.map((m) => (
                  <option key={m}>{m}</option>
                ))}
              </select>
            </label>
            <label>
              对账指标
              <select
                value={row.asset_id}
                className={field}
                onChange={(e) => {
                  const a = assets.find((x) => x.id === e.target.value);
                  if (a)
                    patch({
                      asset_id: a.id,
                      unit: a.unit,
                      amount: "",
                      group: "",
                    });
                }}
              >
                {!assets.some((a) => a.id === row.asset_id) && (
                  <option value={row.asset_id}>重新选择指标</option>
                )}
                {assets.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name} · {a.unit}
                  </option>
                ))}
              </select>
            </label>
            {(["group", "amount", "tolerance", "basis"] as const).map((k) => (
              <label key={k}>
                {
                  {
                    group: "分组名称",
                    amount: "基准值（" + row.unit + "）",
                    tolerance: "允许差额",
                    basis: "独立报表编号",
                  }[k]
                }
                <input
                  className={field}
                  value={row[k]}
                  maxLength={k === "group" ? 200 : 80}
                  onChange={(e) => patch({ [k]: e.target.value })}
                />
              </label>
            ))}
            <Button
              size="sm"
              variant="ghost"
              onClick={() => change(values.filter((_, j) => i !== j))}
            >
              移除基准
            </Button>
          </div>
        );
      })}
      <Button
        size="sm"
        variant="outline"
        disabled={!months[0] || values.length >= 2000}
        onClick={() =>
          change([
            ...values,
            {
              month: months[0] ?? "",
              asset_id: first.id,
              group: "",
              unit: first.unit,
              amount: "",
              tolerance: "0",
              basis: "",
            },
          ])
        }
      >
        添加对账基准
      </Button>
    </details>
  );
}
