"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import { firstPage, Pager, ReviewFilter } from "../review-paging";

import { VendorBilling } from "./vendor-billing";

type Rate = {
  id: string;
  model: string;
  month: string;
  input_rate: string;
  output_rate: string;
  cache_rate: string;
};
type Line = {
  company: string | null;
  account: string | null;
  app: string | null;
  agent: string | null;
  model: string;
  calls: number;
  inputs: number;
  outputs: number;
  cache: number;
  amount: string | null;
  issues: string[];
};
type ChargeReview = {
  kind: "account" | "zero";
  subject: string;
  label: string;
  company?: string;
  revision: number;
};
type Bill = {
  page_size?: number;
  item_count?: number;
  review_count?: number;
  adjusted?: string;
  difference?: {
    delta: string | null;
    revision: number;
    pending: number;
    runs: string[];
    approved: { target: string; reference: string; delta: string }[];
  };
  review_queue?: ChargeReview[];
  certified_zero?: number;
  month: string;
  total: string;
  records: number;
  pending: number;
  unassigned: number;
  closed: boolean;
  rates: Rate[];
  items: Line[];
};
function businessMonth() {
  const d = new Date(Date.now() + 8 * 3600000);
  return d.toISOString().slice(0, 7);
}
export function BillingPanel({ viewer }: { viewer: string }) {
  const [month, changeMonth] = useState(businessMonth);
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState(firstPage);
  const [linePage, setLinePage] = useState(1);
  const params = new URLSearchParams({
    month,
    page: String(linePage),
    review_page: String(filter.page),
    state: filter.state || "all",
    search: filter.search,
  });
  const query = useQuery({
    queryKey: ["billing", viewer, month, filter, linePage],
    enabled: !!month,
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Bill>(`billing?${params}`, "GET", undefined, signal),
  });
  const data = query.data;
  async function approveDifference(form: FormData) {
    const diff = data?.difference;
    if (
      !diff?.delta ||
      busy ||
      !window.confirm("确认将已复核的差额计入所选账期？原账单保持封存。")
    )
      return;
    setBusy(true);
    try {
      await directoryApi("billing/review", "POST", {
        kind: "adjustment",
        month,
        target: form.get("target"),
        reference: form.get("reference"),
        revision: diff.revision,
        delta: diff.delta,
      });
      await query.refetch();
      toast.success("补差已登记");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "补差登记失败");
    } finally {
      setBusy(false);
    }
  }
  async function review(row: ChargeReview, form: FormData) {
    if (
      busy ||
      !window.confirm(
        row.kind === "zero"
          ? "已核查调用日志并确认此运行没有发起模型调用？"
          : "本月该账号无归属的费用将计入指定公司。确认核定？",
      )
    )
      return;
    setBusy(true);
    try {
      await directoryApi("billing/review", "POST", {
        kind: row.kind,
        subject: row.subject,
        revision: row.revision,
        month,
        reference: form.get("reference"),
        company_code: form.get("company_code") ?? "",
      });
      await query.refetch();
      toast.success("已记录核账依据，原始用量保持不变");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "核账失败");
    } finally {
      setBusy(false);
    }
  }
  async function change(price?: FormData) {
    if (busy) return;
    if (
      !window.confirm(
        price
          ? "确定登记每百万 Token 的人民币价格？生效后保留历史版本。"
          : "确认锁定本账期？关账后不能修改该月费率。",
      )
    )
      return;
    setBusy(true);
    try {
      await directoryApi(
        price ? "billing/prices" : `billing/close?month=${month}`,
        "POST",
        price ? { ...Object.fromEntries(price), month } : undefined,
      );
      await query.refetch();
      toast.success(price ? "已登记费率" : "已锁定账单");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="rounded-xl border p-4 text-sm">
      <h2 className="font-semibold">费用结算 · 模型价格与月度对账</h2>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Input
          aria-label="账期"
          className="w-44"
          type="month"
          value={month}
          disabled={busy}
          onChange={(e) => {
            setFilter(firstPage);
            setLinePage(1);
            changeMonth(e.target.value);
          }}
        />
        <Button
          variant="outline"
          disabled={!month || query.isFetching}
          onClick={() => void query.refetch()}
        >
          刷新账单
        </Button>
        <span className="text-muted-foreground">
          北京时间，按运行发起日归集。待核实运行暂不计入金额。
        </span>
      </div>
      {query.isError ? (
        <p role="alert">无法读取费用，请稍后重试</p>
      ) : (
        data && (
          <>
            <div className="my-4 grid gap-3 md:grid-cols-3">
              {[
                [data.closed ? "已关账" : "已核对金额", "¥ " + data.total],
                ["待核实 / 全部运行", data.pending + " / " + data.records],
                ["归属不明", data.unassigned],
              ].map(([label, value]) => (
                <div key={label} className="bg-muted/60 rounded-xl p-3">
                  {label}
                  <div className="mt-1 text-lg font-medium tabular-nums">
                    {value}
                  </div>
                </div>
              ))}
            </div>
            <details className="mb-3">
              <summary className="cursor-pointer">
                模型费率 · 人民币 / 百万 Token
              </summary>
              <p className="text-muted-foreground my-2">
                每种模型按最近生效月份计价，缓存命中部分单列。
              </p>
              {data.rates.map((r) => (
                <div key={r.model} className="my-1 break-all">
                  {r.model} · {r.month} 起　输入 {r.input_rate}　输出{" "}
                  {r.output_rate}　缓存 {r.cache_rate}
                </div>
              ))}
              {!data.closed && (
                <form
                  className="my-2 flex flex-wrap items-end gap-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void change(new FormData(e.currentTarget));
                  }}
                >
                  {Object.entries({
                    model: "精确模型名",
                    input_rate: "输入单价",
                    output_rate: "输出单价",
                    cache_rate: "缓存读取单价",
                  }).map(([name, label]) => (
                    <label key={name}>
                      {label}
                      <Input
                        className="mt-1 w-40"
                        name={name}
                        type={name === "model" ? "text" : "number"}
                        min="0"
                        step="0.00000001"
                        required
                      />
                    </label>
                  ))}
                  <label>
                    登记方式
                    <select
                      className="block rounded border p-2"
                      name="replaces"
                    >
                      <option value="">新增生效价格</option>
                      {data.rates
                        .filter((r) => r.month === month)
                        .map((r) => (
                          <option key={r.id} value={r.id}>
                            更正 {r.model}
                          </option>
                        ))}
                    </select>
                  </label>
                  <label>
                    更正凭证
                    <Input
                      name="reference"
                      placeholder="更正时必填"
                      maxLength={80}
                    />
                  </label>
                  <Button disabled={busy}>登记费率</Button>
                </form>
              )}
            </details>
            <VendorBilling key={viewer + month} viewer={viewer} month={month} />
            {!!data.certified_zero && (
              <p>已核实零调用 {data.certified_zero} 条</p>
            )}
            {Number(data.adjusted ?? 0) !== 0 && (
              <p>本期已计入历史补差 ¥ {data.adjusted}</p>
            )}
            {data.difference && (
              <section className="space-y-2 rounded border p-3">
                <h3>封存后核对</h3>
                {data.difference.approved.map((item) => (
                  <p key={item.reference + item.target}>
                    计入 {item.target} · ¥ {item.delta} · 凭证 {item.reference}
                  </p>
                ))}
                {data.difference.pending > 0 ? (
                  <p role="alert">
                    当前有 {data.difference.pending} 项待核实，暂不可补差。
                  </p>
                ) : (
                  <p>未处理差额 ¥ {data.difference.delta}</p>
                )}
                {data.difference.runs.length > 0 && (
                  <details>
                    <summary>迟到运行编号（最多显示 100 项）</summary>
                    {data.difference.runs.join("、")}
                  </details>
                )}
                {Number(data.difference.delta) !== 0 && (
                  <form
                    className="flex flex-wrap gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void approveDifference(new FormData(e.currentTarget));
                    }}
                  >
                    <label>
                      计入月份
                      <Input
                        name="target"
                        type="month"
                        required
                        defaultValue={businessMonth()}
                      />
                    </label>
                    <label>
                      补差凭证
                      <Input
                        name="reference"
                        required
                        minLength={3}
                        maxLength={80}
                      />
                    </label>
                    <Button disabled={busy}>复核并登记补差</Button>
                  </form>
                )}
              </section>
            )}
            {!data.closed && (
              <details
                key={month}
                open={!!filter.state || !!filter.search || filter.page > 1}
                className="my-3 rounded border p-3"
              >
                <summary>费用归属与零调用核实</summary>
                <p className="text-muted-foreground py-2">
                  仅核定当月费用，不改变数据权限。可按账号或运行编号检索，提交后刷新。确认零调用前须核对调用日志。
                </p>
                <ReviewFilter
                  value={filter}
                  change={setFilter}
                  states={{ pending: "待核实", assigned: "已核定归属" }}
                  placeholder="账号或运行编号"
                />
                <Pager
                  label="核账清单"
                  page={filter.page}
                  change={(page) => setFilter({ ...filter, page })}
                  count={data.review_count ?? 0}
                  size={data.page_size ?? 100}
                />
                {!data.review_queue?.length && <p>没有匹配的核账记录</p>}
                {data.review_queue?.map((row) => (
                  <form
                    key={row.kind + row.subject + row.revision}
                    className="flex flex-wrap items-center gap-2 border-t py-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void review(row, new FormData(e.currentTarget));
                    }}
                  >
                    <span>
                      {row.kind === "account" ? "账号" : "中断运行"} {row.label}{" "}
                      {row.company && "已计入" + row.company}
                    </span>
                    {row.kind === "account" && (
                      <Input
                        name="company_code"
                        aria-label="费用公司编码"
                        placeholder="费用公司编码"
                        required
                        className="w-40"
                      />
                    )}
                    <Input
                      name="reference"
                      aria-label="核账凭证编号"
                      placeholder="核账凭证编号"
                      required
                      minLength={3}
                      maxLength={80}
                      className="w-44"
                    />
                    <Button size="sm" disabled={busy || query.isFetching}>
                      {row.kind === "zero"
                        ? "核实零调用"
                        : row.revision
                          ? "更正归属"
                          : "核定归属"}
                    </Button>
                  </form>
                ))}
              </details>
            )}
            <Pager
              label="费用明细"
              page={linePage}
              count={data.item_count ?? 0}
              size={data.page_size ?? 100}
              change={setLinePage}
            />
            <div className="max-h-96 overflow-auto">
              <table className="w-full text-left text-xs whitespace-nowrap">
                <thead className="bg-muted sticky top-0">
                  <tr>
                    {[
                      "公司",
                      "账号",
                      "应用 / 智能体",
                      "模型",
                      "调用",
                      "输入",
                      "输出",
                      "缓存",
                      "金额或待核实原因",
                    ].map((col) => (
                      <th className="p-2" key={col}>
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((r, i) => (
                    <tr key={i} className="border-b [&>td]:p-2">
                      <td>{r.company ?? "未知"}</td>
                      <td>{r.account ?? "未记录"}</td>
                      <td>
                        {r.app ?? "—"} / {r.agent ?? "—"}
                      </td>
                      <td>{r.model}</td>
                      <td>{r.calls}</td>
                      <td>{r.inputs}</td>
                      <td>{r.outputs}</td>
                      <td>{r.cache}</td>
                      <td>{r.amount ?? r.issues.join("、")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!data.closed && (
              <Button
                className="mt-3"
                disabled={
                  busy ||
                  (!data.records && !Number(data.adjusted)) ||
                  !!data.pending ||
                  month >= businessMonth()
                }
                onClick={() => void change()}
              >
                确认关账
              </Button>
            )}
          </>
        )
      )}
    </section>
  );
}
export function CallDetail({ id, viewer }: { id: string; viewer: string }) {
  const [show, toggle] = useState(false);
  const query = useQuery({
    queryKey: ["run-calls", viewer, id],
    enabled: show,
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<
        {
          id: string;
          model: string;
          input_tokens: number;
          output_tokens: number;
          cache_tokens: number;
        }[]
      >(`billing/calls/${encodeURIComponent(id)}`, "GET", undefined, signal),
  });
  return (
    <details onToggle={(e) => toggle(e.currentTarget.open)}>
      <summary className="cursor-pointer">调用明细</summary>
      {query.isError
        ? "读取失败"
        : query.isFetching
          ? "读取中"
          : !query.data?.length
            ? "尚无调用明细"
            : query.data.map((row) => (
                <p key={row.id}>
                  {row.model} · 输入 {row.input_tokens} / 输出{" "}
                  {row.output_tokens} / 缓存 {row.cache_tokens}
                </p>
              ))}
    </details>
  );
}
