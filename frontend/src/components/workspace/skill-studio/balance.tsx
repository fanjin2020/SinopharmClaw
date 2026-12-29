import { useState } from "react";

import { Button } from "@/components/ui/button";

import type { Asset, Step, Workspace } from "./api";
import { baselineLimit, parseBaselineRows } from "./balance-import";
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
  steps,
  companies,
  values,
  change,
}: {
  assets: Asset[];
  months: string[];
  steps: Step[];
  companies: Workspace["companies"];
  values: Baseline[];
  change: (rows: Baseline[]) => void;
}) {
  const [clipboard, setClipboard] = useState("");
  const [notice, setNotice] = useState<{ error: boolean; text: string }>();
  const first = assets[0];
  if (!first) return null;
  const required = assets.filter((a) => a.require_balance).map((a) => a.name);
  const importRows = () => {
    try {
      const rows = parseBaselineRows(clipboard, {
        assets,
        months,
        steps,
        companies,
        existing: values,
      });
      change([...values, ...rows]);
      setClipboard("");
      setNotice({ error: false, text: `已加入 ${rows.length} 项待试跑基准。` });
    } catch (issue) {
      setNotice({
        error: true,
        text: issue instanceof Error ? issue.message : "对账基准解析失败。",
      });
    }
  };
  return (
    <details
      data-review-field="balance"
      tabIndex={-1}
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
      {!months.length && <p>请先确认回归月份和预期状态，再填写独立基准。</p>}
      <details className="space-y-2 border-t pt-2">
        <summary className="cursor-pointer font-medium">
          从 Excel 粘贴基准
        </summary>
        <p className="text-muted-foreground">
          依次复制月份、指标、分组、单位、基准值、允许差额、独立报表编号七列。可带同名表头。
          月份使用 YYYY-MM，按公司分组时优先填公司编码，留空的容差按零核对。
          粘贴值仅保留在当前页面，点击试跑后由服务端核对。
        </p>
        <label className="block">
          Excel 对账数据
          <textarea
            className={field}
            rows={4}
            value={clipboard}
            onChange={(e) => {
              setClipboard(e.target.value);
              setNotice(undefined);
            }}
          />
        </label>
        <Button
          size="sm"
          variant="outline"
          disabled={!months[0] || !clipboard.trim()}
          onClick={importRows}
        >
          核对并加入基准
        </Button>
        {notice && (
          <p
            className={notice.error ? "text-destructive" : undefined}
            role={notice.error ? "alert" : "status"}
          >
            {notice.text}
          </p>
        )}
      </details>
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
        disabled={!months[0] || values.length >= baselineLimit}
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
