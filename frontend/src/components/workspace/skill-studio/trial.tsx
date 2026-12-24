import { FileDown, Printer } from "lucide-react";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { useAuth } from "@/core/auth/AuthProvider";

import {
  api,
  download,
  type Cell,
  type Case,
  type Context,
  type Draft,
  type Published,
  type Result,
  type Step,
  type Trial,
} from "./api";
import { BalanceInputs, type Baseline } from "./balance";
import {
  briefingTitleFor,
  buildExecutiveBriefingHtml,
  captureChartSvgs,
  downloadExecutiveBriefingHtml,
  printExecutiveBriefing,
} from "./briefing-export";
import { EvidenceChart } from "./evidence-chart";
import { field, month } from "./fields";

const status: Record<string, string> = {
  pending: "待结账",
  undefined: "不可计算",
  unavailable: "无可披露数据",
  sample: "合成",
  value: "已核验",
  mixed: "混合结果",
  available: "有值",
  empty: "无可用值",
};
const colors = [
  "#0e9186",
  "#3680c8",
  "#eeac42",
  "#8371bb",
  "#dc786a",
  "#679765",
  "#1d5a80",
  "#bc6987",
];

function Chart({ values, kind }: { values: Cell[]; kind: string }) {
  if (
    kind === "table" ||
    !values.length ||
    values.length > 24 ||
    values.some(
      (c) => !c.group || c.value === null || !Number.isFinite(Number(c.value)),
    )
  )
    return null;
  const nums = values.map((c) => Number(c.value));
  const sum = nums.reduce((a, b) => a + b, 0);
  const max = Math.max(...nums);
  if (max <= 0 || Math.min(...nums) < 0) return null;
  const pie = kind === "pie" && values.length <= 8;
  const slices = nums
    .map((n, i) => {
      const start =
        (nums.slice(0, i).reduce((total, item) => total + item, 0) / sum) * 100;
      const turn = start + (n / sum) * 100;
      return colors[i % colors.length] + " " + start + "% " + turn + "%";
    })
    .join(",");
  return (
    <figure className="space-y-3 rounded-lg border p-4">
      <figcaption className="font-medium">
        {values[0]?.label} · {values[0]?.dimension}
      </figcaption>
      <div className="flex flex-wrap items-center gap-6">
        {pie && (
          <div
            aria-hidden="true"
            className="size-32 rounded-full"
            style={{ background: "conic-gradient(" + slices + ")" }}
          />
        )}
        <div className="min-w-44 flex-1 space-y-2">
          {values.map((c, i) => (
            <div className="flex items-center gap-3 text-xs" key={c.id}>
              {pie && (
                <span
                  className="size-3 rounded-sm"
                  style={{ background: colors[i % colors.length] }}
                />
              )}
              <span className="min-w-20">{c.group}</span>
              {!pie && (
                <span className="bg-muted h-2 flex-1 overflow-hidden rounded">
                  <span
                    className="block h-full rounded bg-teal-600"
                    style={{ width: (Number(c.value) / max) * 100 + "%" }}
                  />
                </span>
              )}
              <span className="ml-auto tabular-nums">
                {c.value} {c.unit}
              </span>
            </div>
          ))}
        </div>
      </div>
    </figure>
  );
}

function shiftMonth(ym: string, delta: number): string {
  const [yStr, mStr] = ym.split("-");
  const y = Number(yStr);
  const m = Number(mStr);
  if (!Number.isFinite(y) || !Number.isFinite(m)) return ym;
  const idx = y * 12 + (m - 1) + delta;
  const ny = Math.floor(idx / 12);
  const nm = ((idx % 12) + 12) % 12;
  return `${String(ny).padStart(4, "0")}-${String(nm + 1).padStart(2, "0")}`;
}

export function TrialPanel({
  context,
  record,
  published,
  steps,
  onPassed,
  onAddCase,
  saveForTrial,
  comparisonControl,
  cases = [],
}: {
  context: Context;
  record?: Draft;
  published?: Published;
  steps: Step[];
  saveForTrial?: (period?: string) => Promise<Draft>;
  comparisonControl?: {
    value: NonNullable<Trial["comparison"]>;
    onChange: (value: NonNullable<Trial["comparison"]>) => void;
  };
  cases?: Case[];
  onPassed?: (passed: boolean) => void;
  onAddCase?: (month: string, expected: Case["expected"]) => void;
}) {
  const { root, data, busy, run } = context;
  const { user } = useAuth();
  const chartsContainerRef = useRef<HTMLDivElement>(null);
  const [period, setPeriod] = useState(month);
  const evidencePrefix = useId();
  const [end, setEnd] = useState("");
  const [localComparison, setLocalComparison] =
    useState<NonNullable<Trial["comparison"]>>("");
  const comparison = comparisonControl?.value ?? localComparison;
  const setComparison = comparisonControl?.onChange ?? setLocalComparison;
  const [codes, setCodes] = useState<string[]>([]);
  const [term, setTerm] = useState("");
  const [perspective, setPerspective] = useState("self");
  const [replyData, setResult] = useState<Result>();
  const [executed, setExecuted] = useState("");
  const [baselines, setBaselines] = useState<Baseline[]>([]);
  const months = cases.length ? cases.map((c) => c.month) : [period];
  const targets = data.assets.filter((a) =>
    steps.some((s) => s.asset_id === a.id && s.version === a.version),
  );
  const [request, setRequest] = useState<Trial>();
  const path = published
    ? root + "/published/" + published.agent_id + "/" + published.id
    : record
      ? root + "/drafts/" + record.id + "/" + record.revision
      : "";
  const result =
    path && path === executed && (request?.comparison ?? "") === comparison
      ? replyData
      : undefined;
  const reset = () => {
    setResult(undefined);
    setRequest(undefined);
    onPassed?.(false);
  };
  const execute = (
    mode: Trial["mode"],
    overrides?: {
      month?: string;
      end_month?: string;
      comparison?: NonNullable<Trial["comparison"]>;
    },
  ) =>
    run(async () => {
      reset();
      const targetMonth = overrides?.month ?? period;
      const targetEnd =
        overrides && "end_month" in overrides ? (overrides.end_month ?? "") : end;
      const targetComp =
        overrides && "comparison" in overrides
          ? (overrides.comparison ?? "")
          : comparison;
      const query: Trial = {
        mode,
        month: targetMonth,
        ...(targetEnd ? { end_month: targetEnd } : {}),
        ...(targetComp ? { comparison: targetComp } : {}),
        companies: mode === "live" ? codes : [],
        perspective: mode === "live" ? "self" : perspective,
      };
      // 保存与试跑共用服务端返回的修订号。失败后保留已保存的草稿，重试不再生成相同版本。
      const saved =
        !published && saveForTrial
          ? await saveForTrial(mode === "live" ? targetMonth : undefined)
          : undefined;
      const actual = saved
        ? root + "/drafts/" + saved.id + "/" + saved.revision
        : path;
      if (!actual) return;
      const reply = await api<Result>(
        actual + (published ? "/execute" : "/test"),
        !published && mode === "live" && baselines.length
          ? { ...query, baselines }
          : query,
      );
      setExecuted(actual);
      setResult(reply);
      setRequest(query);
      onPassed?.(!!reply.checks?.length && reply.checks.every((c) => c.passed));
    });
  const closedMonths = targets
    .map((a) => a.closed_through)
    .filter((v): v is string => typeof v === "string" && /^\d{4}-\d{2}$/.test(v))
    .sort();
  const latestClosed = closedMonths[0] ?? month();
  const disabled = (!path && !saveForTrial) || busy || !period;
  const visible = data.companies
    .filter((c) => (c.code + c.name).includes(term))
    .slice(0, 100);
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <span className="text-muted-foreground">快捷期间：</span>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-7 px-2 text-xs"
          disabled={busy}
          onClick={() => {
            reset();
            setPeriod(latestClosed);
            setEnd("");
          }}
        >
          {closedMonths.length ? `最新已关账（${latestClosed}）` : "上月"}
        </Button>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-7 px-2 text-xs"
          disabled={busy}
          onClick={() => {
            reset();
            setPeriod(shiftMonth(latestClosed, -5));
            setEnd(latestClosed);
          }}
        >
          近 6 个月趋势
        </Button>
        {end && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-xs"
            disabled={busy}
            onClick={() => {
              reset();
              setPeriod(end);
              setEnd("");
            }}
          >
            切回单月
          </Button>
        )}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="space-y-1">
          统计月份
          <input
            type="month"
            className={field}
            value={period}
            onChange={(e) => {
              reset();
              setPeriod(e.target.value);
            }}
          />
        </label>
        <label className="space-y-1">
          结束月（选填，最多连续十二个月）
          <input
            className={field}
            type="month"
            min={period}
            value={end}
            onChange={(e) => {
              reset();
              setEnd(e.target.value);
            }}
          />
        </label>
        <label>
          比较方式
          <select
            className={field}
            value={comparison}
            onChange={(e) => {
              reset();
              setComparison(e.target.value as NonNullable<Trial["comparison"]>);
            }}
          >
            <option value="">不比较</option>
            <option>同比</option>
            <option>环比</option>
          </select>
        </label>
        <details className="relative self-end">
          <summary className={field + " cursor-pointer"}>
            {codes.length ? "已选 " + codes.length + " 家公司" : "全部授权公司"}
          </summary>
          <div className="bg-popover mt-2 max-h-60 space-y-2 overflow-y-auto rounded-lg border p-3">
            <input
              type="search"
              placeholder="搜索名称或编码"
              aria-label="搜索公司"
              className={field}
              value={term}
              onChange={(e) => setTerm(e.target.value)}
            />
            {codes.length > 0 && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  reset();
                  setCodes([]);
                }}
              >
                恢复授权范围
              </Button>
            )}
            {visible.map((c) => (
              <label key={c.code} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={codes.includes(c.code)}
                  onChange={(e) => {
                    reset();
                    setCodes(
                      e.target.checked
                        ? [...codes, c.code]
                        : codes.filter((x) => x !== c.code),
                    );
                  }}
                />
                {c.name} · {c.code}
              </label>
            ))}
            {data.companies.length > 100 && (
              <p>最多显示 100 项，请搜索定位。</p>
            )}
          </div>
        </details>
      </div>
      {!published && (
        <div className="bg-muted/40 flex flex-wrap items-center gap-2 rounded-lg p-3">
          <select
            className={field + " max-w-48"}
            aria-label="模拟视角"
            value={perspective}
            onChange={(e) => {
              reset();
              setPerspective(e.target.value);
            }}
          >
            <option value="self">合成样例</option>
            <option value="company">单公司视角</option>
            <option value="group">多公司视角</option>
            <option value="denied">无权限视角</option>
          </select>
          <Button
            variant="outline"
            disabled={disabled}
            onClick={() => void execute("synthetic")}
          >
            模拟预览
          </Button>
          <span className="text-muted-foreground text-xs">
            只看合成数据，不计入回归
          </span>
        </div>
      )}
      {!published && (
        <BalanceInputs
          assets={targets}
          steps={steps}
          companies={data.companies}
          months={months}
          values={baselines}
          change={(next) => {
            reset();
            setBaselines(next);
          }}
        />
      )}
      {saveForTrial && !cases.length && (
        <p>首次试跑会将所选月加入回归，预期为有数据。可在案例中修改。</p>
      )}
      <Button disabled={disabled} onClick={() => void execute("live")}>
        {published
          ? "立即执行"
          : saveForTrial && (!path || !cases.length)
            ? "保存并试跑"
            : "本人试跑"}
      </Button>
      {!path && !saveForTrial && (
        <p className="text-muted-foreground">请先保存本次修订。</p>
      )}
      {published && (
        <details className="text-muted-foreground">
          <summary className="cursor-pointer">在该智能体聊天中手动调用</summary>
          <code className="mt-2 block break-all">
            /{published.skill} {period}
            {end && "至" + end}
            {comparison} {codes.map((c) => "公司=" + c).join(" ")}
          </code>
        </details>
      )}
      {result && request && (
        <div className="space-y-4">
          {result.mode === "synthetic" ? (
            <p className="rounded-lg bg-amber-500/10 p-3">
              {result.cells.length
                ? "合成演示，不代表业务数据"
                : "模拟拒绝，未读取业务数据"}
            </p>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p>
                实际查询 {result.companies.length} 家公司 ·{" "}
                {result.cells.length} 个单元格
              </p>
              {!published &&
                onAddCase &&
                cases.length < 5 &&
                !cases.some((c) => c.month === request.month) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() =>
                      onAddCase(
                        request.month,
                        result.cells.some((c) => c.value !== null)
                          ? "available"
                          : "empty",
                      )
                    }
                  >
                    将 {request.month} 存为回归用例
                  </Button>
                )}
            </div>
          )}
          {result.status === "partial_available" && (
            <p className="rounded-lg bg-amber-500/10 p-3">
              仅部分结果可用。待结账、受限和不可计算的格子均未补零。
            </p>
          )}
          <div ref={chartsContainerRef} className="space-y-4">
            {result.charts
              ? result.charts.map((chart, i) => (
                  <EvidenceChart
                    chart={chart}
                    evidencePrefix={evidencePrefix}
                    key={i}
                  />
                ))
              : steps.map((s) => (
                  <Chart
                    key={s.asset_id}
                    kind={s.chart}
                    values={result.cells.filter((c) => c.asset_id === s.asset_id)}
                  />
                ))}
          </div>
          <div className="max-h-96 overflow-auto rounded-lg border">
            <table className="w-full text-left text-xs whitespace-nowrap">
              <thead className="bg-muted sticky top-0">
                <tr>
                  {["证据", "期间", "指标", "分组", "数值", "口径"].map((t) => (
                    <th key={t} className="p-3">
                      {t}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.cells.map((c) => (
                  <tr
                    id={evidencePrefix + c.id}
                    key={c.id}
                    className="target:bg-primary/10 scroll-mt-10 border-t"
                    tabIndex={-1}
                  >
                    <td className="p-3">{c.id}</td>
                    <td className="p-3">{c.period}</td>
                    <td className="p-3">{c.label}</td>
                    <td className="p-3">{c.group || "授权汇总"}</td>
                    <td className="p-3 tabular-nums">
                      {c.value === null
                        ? status[c.state]
                        : c.value + " " + c.unit}
                    </td>
                    <td className="p-3">V{c.version}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {result.checks?.map((check) => (
            <p key={check.month}>
              {check.month} · {status[check.actual]} ·{" "}
              {check.passed ? "回归通过" : "回归未通过"} ·{" "}
              {check.compared || check.missing
                ? "数字相符 " +
                  (check.matched ?? 0) +
                  "/" +
                  (check.compared ?? 0) +
                  "，未匹配或超差 " +
                  ((check.compared ?? 0) - (check.matched ?? 0)) +
                  "，缺基准 " +
                  (check.missing ?? 0)
                : "仅核对状态，未核对数值"}
            </p>
          ))}
          {result.citations.map((c) => (
            <p key={c.title}>
              制度依据　{c.title} {c.page ? "第 " + c.page + " 页" : ""}
              {c.clause && (
                <>
                  {" "}
                  · {c.clause} · 待复核证据{" "}
                  {c.review?.length ? c.review.join("、") : "无可确认项"}
                </>
              )}
            </p>
          ))}
          {result.mode === "live" && (
            <div className="flex flex-wrap items-center gap-2 border-t pt-3 text-xs">
              <span className="text-muted-foreground">快捷追问：</span>
              {comparison !== "同比" && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    setComparison("同比");
                    void execute("live", { comparison: "同比" });
                  }}
                >
                  查看同比
                </Button>
              )}
              {comparison !== "环比" && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    setComparison("环比");
                    void execute("live", { comparison: "环比" });
                  }}
                >
                  查看环比
                </Button>
              )}
              {!end ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    const start6 = shiftMonth(period, -5);
                    setPeriod(start6);
                    setEnd(period);
                    void execute("live", { month: start6, end_month: period });
                  }}
                >
                  看近 6 个月趋势
                </Button>
              ) : (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    setPeriod(end);
                    setEnd("");
                    void execute("live", { month: end, end_month: "" });
                  }}
                >
                  切回单月（{end}）
                </Button>
              )}
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  const prev = shiftMonth(period, -1);
                  setPeriod(prev);
                  setEnd("");
                  void execute("live", { month: prev, end_month: "" });
                }}
              >
                查上一个月
              </Button>
            </div>
          )}
          {result.export_allowed ? (
            <div className="flex flex-wrap gap-2">
              {["pdf", "docx", "xlsx"].map((kind) => (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  key={kind}
                  onClick={() =>
                    void run(() => download(path, request, result.proof, kind))
                  }
                >
                  导出 {kind.toUpperCase()}
                </Button>
              ))}
              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={busy}
                onClick={() => {
                  const html = buildExecutiveBriefingHtml({
                    title: briefingTitleFor(published),
                    purpose: published?.purpose,
                    agentName: published?.agent_name,
                    exporterName: [user?.email, user?.id].find(Boolean) ?? "授权用户",
                    request,
                    result,
                    chartSvgs: captureChartSvgs(chartsContainerRef.current),
                  });
                  if (!printExecutiveBriefing(html)) {
                    toast.error("浏览器拦截了打印弹窗，请允许弹窗或改用下载归档简报");
                  }
                }}
              >
                <Printer size={14} />
                打印 / PDF 经营简报（含图与水印）
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  const title = briefingTitleFor(published);
                  const html = buildExecutiveBriefingHtml({
                    title,
                    purpose: published?.purpose,
                    agentName: published?.agent_name,
                    exporterName: [user?.email, user?.id].find(Boolean) ?? "授权用户",
                    request,
                    result,
                    chartSvgs: captureChartSvgs(chartsContainerRef.current),
                  });
                  downloadExecutiveBriefingHtml(html, title, request?.month);
                  toast.success("已下载带图表与核验水印的经营分析简报");
                }}
              >
                <FileDown size={14} />
                下载归档简报 (.html)
              </Button>
            </div>
          ) : result.mode === "live" ? (
            <p className="text-muted-foreground">
              当前口径或账号没有导出权限。
            </p>
          ) : null}
        </div>
      )}
    </div>
  );
}
