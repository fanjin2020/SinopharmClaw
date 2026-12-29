import {
  useEffect,
  useEffectEvent,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";

import { Button } from "@/components/ui/button";

import type { Cell, Case, Context, Step, Trial } from "./api";
import { BalanceInputs, type Baseline } from "./balance";
import { EvidenceChart } from "./evidence-chart";
import { field, month } from "./fields";
import { TrialAvailability } from "./trial-availability";
import {
  comparisonPeriod,
  monthCount,
  periodLabel,
  shiftMonth,
} from "./trial-period";
import {
  liveTrial,
  useTrialExecution,
  type TrialExecution,
} from "./use-trial-execution";

const status: Record<string, string> = {
  pending: "待结账",
  undefined: "不可计算",
  unavailable: "无可披露数据",
  sample: "合成",
  value: "有值",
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

function scopeLabel(trial: Trial, companies: Context["data"]["companies"]) {
  const names = trial.companies.map((code) => {
    const company = companies.find((c) => c.code === code);
    return company ? company.name + "（" + code + "）" : code;
  });
  return [
    periodLabel(trial.month, trial.end_month) || "请选择统计月份",
    names.length ? names.join("、") : "全部授权公司",
    trial.comparison
      ? trial.comparison + "基期 " + comparisonPeriod(trial)
      : "不比较",
  ].join(" · ");
}

export function TrialPanel({
  context,
  restored,
  record,
  published,
  steps,
  onPassed,
  onTrialChange,
  onAddCase,
  saveForTrial,
  comparisonControl,
  cases = [],
}: TrialExecution & {
  steps: Step[];
  onTrialChange?: (trial: Trial) => void;
  comparisonControl?: {
    value: NonNullable<Trial["comparison"]>;
    onChange: (value: NonNullable<Trial["comparison"]>) => void;
  };
  onAddCase?: (candidate: Case) => void;
}) {
  const { data, busy, run } = context;
  const [period, setPeriod] = useState(() => restored?.trial.month ?? month());
  const evidencePrefix = useId();
  const [end, setEnd] = useState(restored?.trial.end_month ?? "");
  const [localComparison, setLocalComparison] = useState<
    NonNullable<Trial["comparison"]>
  >(restored?.trial.comparison ?? "");
  const comparison = comparisonControl?.value ?? localComparison;
  const setComparison = comparisonControl?.onChange ?? setLocalComparison;
  const [codes, setCodes] = useState<string[]>(restored?.trial.companies ?? []);
  const [term, setTerm] = useState("");
  const [perspective, setPerspective] = useState("self");
  const [baselines, setBaselines] = useState<Baseline[]>([]);
  const months = cases.map((c) => c.month);
  const targets = data.assets.filter((a) =>
    steps.some((s) => s.asset_id === a.id && s.version === a.version),
  );
  const trial = useMemo(
    () => liveTrial(period, end, comparison, codes),
    [period, end, comparison, codes],
  );
  const notifyTrialChange = useEffectEvent((next: Trial) =>
    onTrialChange?.(next),
  );
  const balance = useRef<HTMLDivElement>(null);
  const { path, current, issue, reset, execute, exportReport } =
    useTrialExecution({
      context,
      restored,
      record,
      published,
      saveForTrial,
      cases,
      onPassed,
      trial,
      perspective,
      baselines,
    });
  const request = current?.trial;
  const result = current?.result;
  // 未筛公司时优先传本次实际范围，避免刷新目录时把新增授权带进固定订阅。
  useEffect(() => {
    notifyTrialChange(
      result?.mode === "live" &&
        result.companies.length &&
        !trial.companies.length
        ? { ...trial, companies: result.companies }
        : trial,
    );
  }, [trial, result]);
  // 回归候选只采纳服务端返回的状态。不能将筛选、区间、截断排名的预览当作预期。
  const ranked = steps.some((s) => s.ranking);
  const candidate =
    !request?.companies.length &&
    !request?.end_month &&
    !request?.comparison &&
    (!ranked || current?.regression) &&
    result?.case_candidate &&
    result.case_candidate.month === request?.month
      ? result.case_candidate
      : undefined;
  const existingCase = cases.some((c) => c.month === request?.month);
  const trendEnd = end || period;
  const invalidPeriod =
    !monthCount(period, end) || (!!comparison && !comparisonPeriod(trial));
  const invalidBaselines = baselines.some(
    (row) =>
      !months.includes(row.month) ||
      !targets.some((a) => a.id === row.asset_id),
  );
  const disabled = (!path && !saveForTrial) || busy || invalidPeriod;
  function tryRegression(target: string) {
    setPeriod(target);
    setEnd("");
    setComparison("");
    setCodes([]);
    void execute("live", {
      month: target,
      end_month: "",
      comparison: "",
      regression: true,
    });
  }
  function openBalance() {
    const details = balance.current?.querySelector("details");
    if (!details) return;
    details.open = true;
    details.focus();
  }
  const visible = data.companies
    .filter((c) => (c.code + c.name).includes(term))
    .slice(0, 100);
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <span className="text-muted-foreground">快捷期间</span>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={busy || invalidPeriod}
          onClick={() => {
            reset();
            setPeriod(shiftMonth(trendEnd, -5));
            setEnd(trendEnd);
          }}
        >
          近 6 个月趋势{!invalidPeriod && "（截至 " + trendEnd + "）"}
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
          {comparison === "环比" && end && end !== period && (
            <span className="block text-xs">与紧邻的上一等长区间逐月对齐</span>
          )}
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
      {invalidPeriod ? (
        <p role="alert">
          请选择有效期间，结束月不能早于统计月份，最多连续十二个月。支持 1900 至
          2099 年，比较请从 1901 年起选。
        </p>
      ) : (
        <TrialAvailability
          context={context}
          published={published}
          record={record}
          steps={steps}
          trial={trial}
          onSelect={(start, finish) => {
            reset();
            setPeriod(start);
            setEnd(finish);
          }}
        />
      )}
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
        <div ref={balance}>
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
        </div>
      )}
      {!invalidPeriod && (
        <dl className="grid gap-3 sm:grid-cols-2">
          <div className="min-w-0 rounded-lg border p-3">
            <dt className="font-medium">本次预览</dt>
            <dd className="max-h-28 overflow-auto break-words">
              {scopeLabel(trial, data.companies)} ·{" "}
              {ranked ? "按技能排名截取" : "不截断排名"}
            </dd>
          </div>
          {!published && (
            <div className="rounded-lg border p-3">
              <dt className="font-medium">回归核验</dt>
              <dd>
                {months.length ? months.join("、") : period} · 逐个单月 ·
                全部授权公司 · 不比较 · 不截断排名
              </dd>
              {!months.length && (
                <dd className="text-muted-foreground">
                  尚未设置预期，本次只预览。试跑后可确认逐组状态，或手动添加待结账等案例。
                </dd>
              )}
            </div>
          )}
        </dl>
      )}
      {invalidBaselines && (
        <p role="alert">
          对账基准与当前回归月份或指标不一致，请重新选择或移除不再适用的基准。
        </p>
      )}
      {issue && (
        <div role="alert" className="space-y-2 rounded-lg border p-3">
          <p>{issue}</p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() =>
              void run(async () => {
                reset();
                await context.reload();
              })
            }
          >
            刷新可用范围
          </Button>
        </div>
      )}
      <Button
        disabled={disabled || invalidBaselines}
        onClick={() => void execute("live")}
      >
        {published
          ? "立即执行"
          : saveForTrial && !path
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
          {result.mode === "live" && (
            <h4 className="max-h-36 overflow-auto font-medium break-words">
              {result.title ?? published?.title ?? record?.body.title} ·
              技能版本 V
              {result.revision ?? published?.revision ?? record?.revision}
              {" · "}
              {scopeLabel(
                { ...request, companies: result.companies },
                data.companies,
              )}
              {current?.regression
                ? " · 回归试算，不截断排名"
                : ranked
                  ? " · 按技能排名截取"
                  : ""}
            </h4>
          )}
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
                {result.proof && (
                  <span className="text-muted-foreground ml-2">
                    核验号 <code>{result.proof.slice(0, 16)}</code>
                  </span>
                )}
              </p>
              {!published &&
                onAddCase &&
                (existingCase || cases.length < 5) && (
                  <div className="bg-muted/40 w-full space-y-2 rounded-lg p-3">
                    <p>
                      回归范围为 {request.month}{" "}
                      单月、全部授权公司，不比较、不截断排名。
                    </p>
                    <p>
                      建议回归场景
                      {!cases.some((item) => item.expected === "available") &&
                        " · 选已关账且有数据的月份，按独立台账核对"}
                      {!cases.some(
                        (item) =>
                          item.expected === "pending" ||
                          item.expected === "mixed",
                      ) && " · 另选待结账月份，确认缺数未计为零"}
                      {ranked && " · 核对排名之外的全部可披露分组"}
                      {" · 口径变更后复算既有月份"}
                    </p>
                    {candidate ? (
                      <>
                        <p>
                          预期为{status[candidate.expected]}，按指标和分组核对{" "}
                          {candidate.states?.length ?? 0}{" "}
                          格。金额和单位仍需独立基准核验。
                        </p>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={busy}
                          onClick={() => onAddCase(candidate)}
                        >
                          {existingCase
                            ? `更新 ${request.month} 回归用例`
                            : `将 ${request.month} 存为回归用例`}
                        </Button>
                      </>
                    ) : (
                      <p>当前预览不能直接保存。重新试算会切换到上述范围。</p>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => tryRegression(request.month)}
                    >
                      按回归口径重新试算
                    </Button>
                  </div>
                )}
            </div>
          )}
          {result.status === "partial_available" && (
            <p className="bg-muted rounded-lg p-3">
              仅部分结果可用。待结账、受限和不可计算的格子均未补零。
            </p>
          )}
          {result.mode === "live" &&
            result.cells.some((cell) => cell.state === "unavailable") && (
              <p>
                当前范围有无法披露的结果。可核对公司授权或联系管理员确认可用的汇总方式。
              </p>
            )}
          {result.mode === "live" &&
            result.cells.some((cell) => cell.state === "pending") && (
              <p>
                待结账项保留原状态。可在期间预检中另选完整期间，或等关账后按当前条件复算。
              </p>
            )}
          <div className="space-y-4">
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
                    values={result.cells.filter(
                      (c) => c.asset_id === s.asset_id,
                    )}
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
                    <td className="p-3">
                      {c.group?.length ? c.group : "授权汇总"}
                    </td>
                    <td className="p-3 tabular-nums">
                      {c.value ?? status[c.state] ?? "无可披露数据"} {c.unit}
                      {c.state === "pending" &&
                        `（${c.pending_reason ?? "本期关账尚未完成"}）`}
                    </td>
                    <td className="p-3">V{c.version}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {result.cells.map((cell) =>
            cell.evidence?.length || cell.diagnostic_note ? (
              <p key={cell.id} className="text-muted-foreground text-xs">
                <a href={"#" + evidencePrefix + cell.id}>{cell.id}</a>{" "}
                {cell.diagnostic_note}
                {cell.evidence?.length ? (
                  <>
                    {cell.method} · 引用 {cell.evidence.join("、")}。
                    {cell.threshold &&
                      `同期间 ${cell.sample_size} 组，中位数 ${cell.median}，绝对中位差 ${cell.mad}，阈值 ${cell.threshold}。偏离仅供复核。`}
                    {cell.net &&
                      `同期间全部可比公司净变化为 ${cell.net}。比例可能为负或超过 100%。`}
                  </>
                ) : null}
              </p>
            ) : null,
          )}
          {result.checks?.map((check) => (
            <p key={check.month}>
              {check.month} · {status[check.actual]} ·{" "}
              {check.passed ? "回归通过" : "回归未通过"} ·{" "}
              {check.states_matched === false && "预期状态或分组不符 · "}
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
              {check.states_matched === false && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => tryRegression(check.month)}
                >
                  复核 {check.month} 的单月全部授权分组
                </Button>
              )}
            </p>
          ))}
          {!!result.unverified_assets?.length && (
            <p role="status">
              以下必核指标仍需至少一个有数据的回归月份和相符的独立基准，暂不能共享：
              {result.unverified_assets
                .map(
                  (id) =>
                    targets.find((a) => a.id === id)?.name ??
                    "当前不可用的指标",
                )
                .join("、")}
            </p>
          )}
          {!published &&
            targets.length > 0 &&
            (!!result.unverified_assets?.length ||
              result.checks?.some(
                (check) =>
                  !!check.missing ||
                  (check.compared ?? 0) > (check.matched ?? 0),
              )) && (
              <div className="space-y-2">
                <p>
                  {months.length
                    ? "请按上方回归月份核对独立台账中的分组、单位和金额，补齐后在此重新试跑。"
                    : "先确认有数据的回归用例，再按该月独立台账补充基准。"}
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={openBalance}
                >
                  补充独立基准
                </Button>
              </div>
            )}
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
          {result.mode === "live" &&
          result.export_allowed &&
          result.proof &&
          path ? (
            <div className="flex flex-wrap gap-2">
              {["pdf", "docx", "xlsx", "html"]
                .filter(
                  (kind) =>
                    result.export_formats === undefined ||
                    result.export_formats.includes(kind),
                )
                .map((kind) => (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    key={kind}
                    onClick={() => void exportReport(kind)}
                  >
                    {kind === "html"
                      ? "下载经营简报（可打印）"
                      : `导出 ${kind.toUpperCase()}`}
                  </Button>
                ))}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
