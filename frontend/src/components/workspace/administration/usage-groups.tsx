"use client";

import { Button } from "@/components/ui/button";

export type UsageView = "company" | "account" | "detail";
export type UsageFilter = {
  company_id?: string;
  user_id?: string;
  label?: string;
};
export type UsageGroup = {
  company_id?: string | null;
  company_code?: string;
  company_name?: string;
  user_id?: string | null;
  account_label?: string;
  employee_name?: string;
  records: number;
  users: number;
  companies?: number;
  llm_call_count: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
};
const count = new Intl.NumberFormat("zh-CN");

export function UsageGroups({
  view,
  rows,
  total,
  onSelect,
}: {
  view: UsageView;
  rows: UsageGroup[];
  total: number;
  onSelect: (next: UsageView, scope: UsageFilter) => void;
}) {
  const byCompany = view === "company";
  return (
    <div className="overflow-x-auto rounded-xl border">
      <table className="w-full text-left text-sm whitespace-nowrap">
        <thead className="bg-muted/50 text-muted-foreground text-xs">
          <tr>
            {[
              byCompany ? "公司 / 编码" : "账号 / 姓名",
              byCompany ? "使用账号" : "涉及公司",
              "运行次数",
              "调用次数",
              "输入 Token",
              "输出 Token",
              "合计 / 占比",
              "查看",
            ].map((label) => (
              <th className="px-3 py-3 font-medium" key={label}>
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const key = (byCompany ? row.company_id : row.user_id) ?? "";
            const title =
              (byCompany
                ? (row.company_name ?? row.company_code)
                : row.account_label) ??
              (key || "未记录");
            const share = total ? (100 * row.total_tokens) / total : 0;
            const filter = byCompany
              ? { company_id: key, label: title }
              : { user_id: key, label: title };
            return (
              <tr
                key={key}
                className="hover:bg-muted/30 border-t tabular-nums [&>td]:px-3 [&>td]:py-3"
              >
                <td className="font-medium">
                  {title}
                  <small className="text-muted-foreground mt-1 block">
                    {byCompany ? row.company_code : row.employee_name}
                  </small>
                </td>
                {[
                  byCompany ? row.users : (row.companies ?? 0),
                  row.records,
                  row.llm_call_count,
                  row.total_input_tokens,
                  row.total_output_tokens,
                ].map((num, index) => (
                  <td key={index}>{count.format(num)}</td>
                ))}
                <td className="min-w-32">
                  <strong>{count.format(row.total_tokens)}</strong>
                  <span className="text-muted-foreground ml-2 text-xs">
                    {share.toFixed(1)}%
                  </span>
                  <div className="bg-muted mt-1.5 h-1.5 overflow-hidden rounded">
                    <div
                      className="h-full rounded bg-teal-600"
                      style={{ width: share + "%" }}
                    />
                  </div>
                </td>
                <td>
                  {byCompany && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => onSelect("account", filter)}
                    >
                      账号
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => onSelect("detail", filter)}
                  >
                    明细
                  </Button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {!rows.length && (
        <p className="text-muted-foreground py-12 text-center text-sm">
          此范围暂无用量记录
        </p>
      )}
    </div>
  );
}
