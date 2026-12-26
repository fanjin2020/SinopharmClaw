"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

type Rate = {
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
  const query = useQuery({
    queryKey: ["billing", viewer, month],
    enabled: !!month,
    gcTime: 0,
    queryFn: ({ signal }) =>
      directoryApi<Bill>(`billing?month=${month}`, "GET", undefined, signal),
  });
  const data = query.data;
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
          onChange={(e) => changeMonth(e.target.value)}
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
                  <Button disabled={busy}>登记费率</Button>
                </form>
              )}
            </details>
            {!!data.certified_zero && (
              <p>已核实零调用 {data.certified_zero} 条</p>
            )}
            {!data.closed && !!data.review_queue?.length && (
              <details key={month} className="my-3 rounded border p-3">
                <summary>费用归属与零调用核实</summary>
                <p className="text-muted-foreground py-2">
                  仅核定当月费用，不改变数据权限。每批显示前 100
                  个待办，提交后刷新。确认零调用前须核对调用日志。
                </p>
                {data.review_queue.map((row) => (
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
                  !data.records ||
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
