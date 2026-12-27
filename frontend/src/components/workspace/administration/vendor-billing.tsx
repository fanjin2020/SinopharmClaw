"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { directoryApi } from "@/core/organization/directory";
import {
  categories,
  parseVendorCopy,
  type Preview,
  type Terms,
  type VendorCopy,
  vendorExample,
  type VendorHistory,
  type VendorItem,
} from "@/core/organization/vendor-billing";

import { Pager } from "../review-paging";

function Scope({ terms: t }: { terms: Terms }) {
  return (
    <div className="space-y-1 break-all">
      <p className="font-medium">
        {t.provider} · 项目 {t.project} / 应用 {t.app_id} · {t.model}
      </p>
      <p>
        {t.month} · {t.timezone} · {t.currency} · 折扣系数 {t.discount} ·{" "}
        {t.cache_included ? "输入已含缓存" : "输入未含缓存"} · 每组保留{" "}
        {t.decimals} 位（{t.rounding === "half_up" ? "四舍五入" : "五取偶"}）
      </p>
      <p className="text-muted-foreground text-xs">
        口径凭证 {t.reference} · {t.sealed ? "封存" : "当期"}费率{" "}
        {t.rate
          ? t.rate.month +
            " 起，输入 / 输出 / 缓存 " +
            [t.rate.input_rate, t.rate.output_rate, t.rate.cache_rate].join(
              " / ",
            ) +
            " 元每百万 Token · " +
            t.rate.id
          : "缺失"}
      </p>
    </div>
  );
}

function usage(row: VendorItem["measured"]) {
  return [row.inputs, row.outputs, row.cache].join(" / ");
}

function Evidence({ item, currency }: { item: VendorItem; currency: string }) {
  return (
    <details className="my-2 border-t py-2">
      <summary className="cursor-pointer">
        {categories[item.category]} ·{" "}
        {item.method === "request" ? "按请求号" : "按范围汇总"} · 厂商{" "}
        {item.actual ?? "—"} {currency} / 平台 {item.expected ?? "—"} CNY
      </summary>
      <p className="my-1">{item.reason}</p>
      <p>
        输入（含缓存） / 输出 / 缓存 · 厂商{" "}
        {item.vendor.length ? usage(item.billed) : "—"} · 平台{" "}
        {item.platform.length ? usage(item.measured) : "—"}
      </p>
      <div className="text-muted-foreground max-h-56 space-y-1 overflow-auto py-2 text-xs break-all">
        {item.vendor.map((row) => (
          <p key={row.line_id}>
            原行 {row.line_id} · {row.timestamp} · {usage(row)} · 实付{" "}
            {row.amount} · 请求号 {row.request_id ?? "未提供"}
          </p>
        ))}
        {item.platform.map((row) => (
          <p key={row.call_id ?? row.run_id}>
            运行 {row.run_id} · {row.started} · 调用 {row.call_id ?? "缺失"} ·{" "}
            {row.issue ? "计数待核实" : usage(row)}
            {row.request_id &&
              " · 请求号 " + row.request_id + " · 凭证 " + row.reference}
          </p>
        ))}
      </div>
    </details>
  );
}

export function VendorBilling({
  viewer,
  month,
}: {
  viewer: string;
  month: string;
}) {
  const [open, setOpen] = useState(false);
  const [raw, setRaw] = useState("");
  const [busy, setBusy] = useState(false);
  const [page, setPage] = useState(1);
  const [preview, setPreview] = useState<
    (Preview & { bill: VendorCopy }) | null
  >(null);
  const [error, setError] = useState("");
  const query = useQuery({
    enabled: open,
    queryKey: ["vendor-billing", viewer, month, page],
    gcTime: 0,
    retry: false,
    queryFn: ({ signal }) =>
      directoryApi<VendorHistory>(
        `billing/vendor?month=${month}&page=${page}`,
        "GET",
        undefined,
        signal,
      ),
  });

  async function perform(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "请核对脱敏副本和账期");
    } finally {
      setBusy(false);
    }
  }

  function inspect() {
    void perform(async () => {
      setPreview(null);
      const bill = parseVendorCopy(raw, month);
      const data = await directoryApi<Preview>(
        "billing/vendor/preview",
        "POST",
        bill,
      );
      setPreview({ ...data, bill });
    });
  }

  function save() {
    if (
      !preview ||
      !window.confirm(
        "已确认脱敏、独占项目映射、完整月度范围和舍入规则？导入后不能覆盖，不会自动补差。",
      )
    )
      return;
    void perform(async () => {
      const result = await directoryApi<{ added: number }>(
        "billing/vendor/import",
        "POST",
        {
          bill: preview.bill,
          digest: preview.digest,
          redacted: true,
        },
      );
      setPreview(null);
      setRaw("");
      toast.success("新增 " + result.added + " 条脱敏账单行");
      if (page === 1) await query.refetch();
      else setPage(1);
    });
  }

  function resolve(id: string, form: FormData) {
    if (!window.confirm("登记处理结论后将保留原始差异，不调整费用。确认登记？"))
      return;
    void perform(async () => {
      await directoryApi(`billing/vendor/${id}/resolve`, "POST", {
        decision: form.get("decision"),
        reference: form.get("reference"),
      });
      await query.refetch();
      toast.success("已登记处理凭证");
    });
  }

  return (
    <details
      className="my-3 rounded border p-3"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary className="cursor-pointer font-medium">
        厂商账单对账与差异处理
      </summary>
      <p className="text-muted-foreground my-2">
        仅粘贴脱敏 JSON，每次提交一个项目、一个模型的完整北京账期，双方各限 1000
        条。 须确认该模型在所选应用内仅对应此厂商项目。不会改写关账或自动补差。
      </p>
      <details className="my-2">
        <summary className="cursor-pointer">查看脱敏示例与口径说明</summary>
        <p className="my-2">
          reference 填项目映射与舍入规则凭证号。amount 为折后实付，discount
          为平台计价折扣系数。 输入已含缓存时填 true，每个可比组汇总后按 half_up
          四舍五入或 half_even 五取偶。
          时间戳带时区偏移。请移除人员、账号、原文和密钥。
        </p>
        <p>
          仅在另有日志凭据时，可给账单行加 request_id，并在 links 提供
          call_id、request_id 和 reference。无共同请求号时仅汇总核对。
        </p>
        <pre className="bg-muted mt-2 overflow-auto rounded p-2 text-xs">
          {JSON.stringify(vendorExample(month), null, 2)}
        </pre>
      </details>
      <Textarea
        aria-label="脱敏账单副本"
        className="max-h-60 font-mono"
        value={raw}
        disabled={busy}
        maxLength={800000}
        spellCheck={false}
        placeholder="粘贴已脱敏的 JSON 副本"
        onChange={(event) => {
          setRaw(event.target.value);
          setPreview(null);
          setError("");
        }}
      />
      <Button
        className="my-2"
        variant="outline"
        disabled={!raw.trim() || busy}
        onClick={inspect}
      >
        预览厂商对账
      </Button>
      {error && <p role="alert">{error}</p>}
      {preview && (
        <section className="bg-muted/40 my-2 rounded p-3">
          <Scope terms={preview.terms} />
          <p className="mt-2">
            {preview.bill.rows.length} 行 · {preview.items.length} 组 ·{" "}
            {preview.items.filter((i) => i.category !== "matched").length}{" "}
            组差异
          </p>
          <div className="max-h-80 overflow-auto">
            {preview.items.map((item, i) => (
              <Evidence key={i} item={item} currency={preview.terms.currency} />
            ))}
          </div>
          {preview.existing ? (
            <p>该副本已导入，新增 0 条。下方可查看处理记录。</p>
          ) : (
            <Button disabled={busy} onClick={save}>
              确认导入脱敏副本
            </Button>
          )}
        </section>
      )}
      <div className="mt-3 flex items-center gap-2">
        <h3 className="font-medium">本期对账记录 · 待处理优先</h3>
        <Button
          size="sm"
          variant="outline"
          disabled={query.isFetching || busy}
          onClick={() => void query.refetch()}
        >
          刷新对账记录
        </Button>
      </div>
      {query.isError && <p role="alert">读取对账记录失败</p>}
      {query.data && (
        <>
          <Pager
            label="厂商对账"
            page={page}
            count={query.data.count}
            size={query.data.page_size}
            change={setPage}
          />
          {!query.data.count && <p>暂无导入记录</p>}
          {query.data.items.map((item) => (
            <article key={item.id} className="my-2 rounded border p-3">
              <Scope terms={item} />
              <p className="text-muted-foreground text-xs">
                导入人 {item.actor} · {item.created_at}
              </p>
              <Evidence item={item} currency={item.currency} />
              {item.decision ? (
                <p>
                  {item.decision === "verified" ? "已核实" : "已转交"} · 凭证{" "}
                  {item.resolution_reference} · {item.reviewer} ·{" "}
                  {item.reviewed_at}
                </p>
              ) : (
                item.category !== "matched" && (
                  <form
                    className="flex flex-wrap items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      resolve(item.id, new FormData(e.currentTarget));
                    }}
                  >
                    <select
                      name="decision"
                      aria-label="处理结论"
                      className="rounded border p-2"
                    >
                      <option value="verified">已核实</option>
                      <option value="escalated">已转交</option>
                    </select>
                    <Input
                      className="w-44"
                      name="reference"
                      aria-label="差异处理凭证"
                      placeholder="差异处理凭证号"
                      required
                      minLength={3}
                      maxLength={80}
                    />
                    <Button size="sm" disabled={busy || query.isFetching}>
                      登记处理
                    </Button>
                  </form>
                )
              )}
            </article>
          ))}
        </>
      )}
    </details>
  );
}
