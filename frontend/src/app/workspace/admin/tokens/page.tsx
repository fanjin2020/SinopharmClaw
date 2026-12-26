"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  BillingPanel,
  CallDetail,
} from "@/components/workspace/administration/billing-panel";
import { OperationsPanel } from "@/components/workspace/administration/operations-panel";
import { PageTabs } from "@/components/workspace/administration/page-tabs";
import {
  UsageGroups,
  type UsageView,
  type UsageGroup,
  type UsageFilter,
} from "@/components/workspace/administration/usage-groups";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { directoryApi } from "@/core/organization/directory";

interface Totals {
  records: number;
  users: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_tokens: number;
  llm_call_count: number;
}
interface Entry extends Omit<Totals, "records" | "users"> {
  run_id: string;
  user_id: string;
  account_label: string | null;
  employee_name: string | null;
  employee_code: string | null;
  company_name: string | null;
  company_code: string | null;
  created_at: string;
  login_at: string | null;
  login_ip: string | null;
  model_name: string | null;
  status: string;
  historical: boolean;
  token_usage_by_model: Record<
    string,
    { total_tokens?: number; input_tokens?: number; output_tokens?: number }
  >;
}
const count = new Intl.NumberFormat("zh-CN");
const dateTime = (value: string | null) =>
  value
    ? new Date(value).toLocaleString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour12: false,
      })
    : "未记录";
const states: Record<string, string> = {
  success: "完成",
  running: "运行中",
  error: "失败",
  pending: "等待",
  interrupted: "中断",
  timeout: "超时",
};
const size = 50;

type UsageTab = UsageView | "billing" | "operations";

export default function TokenUsage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const nav = t.administration.navigation;
  const admin = user?.system_role === "admin";
  const [tool, setTool] = useState<"billing" | "operations">();
  const tabs: [UsageTab, string][] = [
    ["company", nav.companyUsage],
    ["account", nav.userUsage],
    ["detail", nav.detailUsage],
  ];
  if (admin) tabs.push(["billing", nav.billing], ["operations", nav.monitor]);
  const panel = admin ? tool : undefined;
  const [filters, setFilters] = useState({ q: "", start: "", end: "" });
  const [view, setView] = useState<UsageView>("company");
  const [scope, setScope] = useState<UsageFilter>({});
  const [offset, setOffset] = useState(0);
  function select(next: UsageTab, filter?: UsageFilter) {
    if (next === "billing" || next === "operations") {
      if (admin) setTool(next);
      return;
    }
    setTool(undefined);
    setView(next);
    setScope(
      filter
        ? {
            ...scope,
            ...filter,
            label: [scope.label, filter.label].filter(Boolean).join(" / "),
          }
        : {},
    );
    setOffset(0);
  }
  const query = useQuery({
    enabled: !panel && !!user,
    queryKey: ["admin-usage", user?.id, filters, offset, view, scope],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({
        offset: String(offset),
        limit: String(size),
        group_by: view,
        ...(scope.company_id !== undefined
          ? { company_id: scope.company_id }
          : {}),
        ...(scope.user_id !== undefined ? { user_id: scope.user_id } : {}),
      });
      for (const [key, value] of Object.entries(filters))
        if (value) params.set(key, value);
      return directoryApi<{
        summary: Totals;
        items: Entry[] | UsageGroup[];
        total: number;
      }>(`token-usage?${params.toString()}`, "GET", undefined, signal);
    },
    retry: false,
    refetchOnWindowFocus: "always",
  });
  const data = query.data;
  return (
    <section className="space-y-5">
      <h1 className="text-xl font-semibold">{nav.usage}</h1>
      <PageTabs
        label={nav.usage}
        tabs={tabs}
        active={panel ?? view}
        select={select}
      />
      {panel === "operations" && user ? (
        <OperationsPanel viewer={user.id} />
      ) : panel === "billing" && user ? (
        <BillingPanel viewer={user.id} />
      ) : (
        <>
          <p className="text-muted-foreground text-sm">
            按每次运行归集模型用量，时间为北京时间。历史记录未采集的登录地址和任职信息保留为空。模型未返回用量时，不能据此认定实际消耗为零。
          </p>
          {scope.label && (
            <Button variant="outline" size="sm" onClick={() => select(view)}>
              {scope.label} · 清除范围
            </Button>
          )}
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              function textField(name: string) {
                const value = form.get(name);
                return typeof value === "string" ? value.trim() : "";
              }
              setFilters({
                q: textField("q"),
                start: textField("start"),
                end: textField("end"),
              });
              setOffset(0);
            }}
          >
            <label className="flex-1 space-y-1 text-sm">
              关键词
              <Input
                name="q"
                defaultValue={filters.q}
                maxLength={120}
                placeholder="公司、账号、姓名、工号或模型"
                className="mt-1 min-w-48"
              />
            </label>
            <label className="text-sm">
              开始日期
              <Input
                name="start"
                defaultValue={filters.start}
                type="date"
                className="mt-1"
              />
            </label>
            <label className="text-sm">
              结束日期
              <Input
                name="end"
                defaultValue={filters.end}
                type="date"
                className="mt-1"
              />
            </label>
            <Button type="submit">查询</Button>
            <Button
              type="button"
              variant="outline"
              onClick={() => void query.refetch()}
            >
              刷新
            </Button>
          </form>
          {query.isLoading && <p>正在读取用量…</p>}
          {query.isError ? (
            <p role="alert">读取失败，请检查日期与管理权限。</p>
          ) : (
            data && (
              <>
                <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
                  {(
                    [
                      ["使用账号", data.summary.users],
                      ["运行次数", data.summary.records],
                      ["输入 Token", data.summary.total_input_tokens],
                      ["输出 Token", data.summary.total_output_tokens],
                      ["合计 Token", data.summary.total_tokens],
                    ] as const
                  ).map(([label, value]) => (
                    <div key={label} className="rounded-xl border p-3">
                      <div className="text-muted-foreground text-xs">
                        {label}
                      </div>
                      <div className="mt-2 text-xl font-semibold tabular-nums">
                        {count.format(value)}
                      </div>
                    </div>
                  ))}
                </div>
                {view !== "detail" ? (
                  <UsageGroups
                    view={view}
                    rows={data.items as UsageGroup[]}
                    total={data.summary.total_tokens}
                    onSelect={select}
                  />
                ) : (
                  <div className="overflow-x-auto rounded-xl border">
                    <table className="w-full text-left text-sm whitespace-nowrap">
                      <thead className="bg-muted/50">
                        <tr>
                          {[
                            "使用时间 / 状态",
                            "公司 / 编码",
                            "姓名 / 账号",
                            "登录 IP / 登录时间",
                            "模型 / 调用次数",
                            "输入",
                            "输出",
                            "合计",
                          ].map((label) => (
                            <th className="px-3 py-3 font-medium" key={label}>
                              {label}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {(data.items as Entry[]).map((item) => (
                          <tr
                            className="[&_small]:text-muted-foreground border-t text-xs tabular-nums [&_small]:mt-1 [&_small]:block [&_small]:text-xs [&>td]:px-3 [&>td]:py-3"
                            key={item.run_id}
                          >
                            <td title={item.run_id}>
                              {dateTime(item.created_at)}
                              <small>
                                {states[item.status] ?? item.status}
                                {item.historical ? " · 历史记录" : ""}
                              </small>
                            </td>
                            <td>
                              {item.company_name ?? "未记录"}
                              <small>{item.company_code}</small>
                            </td>
                            <td>
                              {item.employee_name ?? "未记录"}{" "}
                              {item.employee_code}
                              <small>
                                {item.account_label ?? item.user_id}
                              </small>
                            </td>
                            <td>
                              {item.login_ip ?? "未记录"}
                              <small>{dateTime(item.login_at)}</small>
                            </td>
                            <td>
                              {item.model_name ?? "默认模型"}
                              {user?.system_role === "admin" && (
                                <CallDetail id={item.run_id} viewer={user.id} />
                              )}
                              <small>{item.llm_call_count} 次</small>
                              {Object.keys(item.token_usage_by_model ?? {})
                                .length > 0 && (
                                <details className="mt-1">
                                  <summary className="cursor-pointer">
                                    按模型
                                  </summary>
                                  {Object.entries(
                                    item.token_usage_by_model,
                                  ).map(([name, value]) => (
                                    <div key={name}>
                                      {name} · 输入 {value.input_tokens ?? "—"}{" "}
                                      · 输出 {value.output_tokens ?? "—"}
                                    </div>
                                  ))}
                                </details>
                              )}
                            </td>
                            <td>{count.format(item.total_input_tokens)}</td>
                            <td>{count.format(item.total_output_tokens)}</td>
                            <td className="font-semibold">
                              {count.format(item.total_tokens)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {!data.items.length && (
                      <p className="text-muted-foreground py-12 text-center text-sm">
                        此范围暂无用量记录
                      </p>
                    )}
                  </div>
                )}
                <footer className="flex items-center justify-end gap-3 text-sm">
                  第 {offset / size + 1} 页，共 {data.total} 条
                  <Button
                    variant="outline"
                    disabled={!offset}
                    onClick={() => setOffset(offset - size)}
                  >
                    上一页
                  </Button>
                  <Button
                    variant="outline"
                    disabled={offset + size >= data.total}
                    onClick={() => setOffset(offset + size)}
                  >
                    下一页
                  </Button>
                </footer>
              </>
            )
          )}
        </>
      )}
    </section>
  );
}
