"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import {
  label,
  percent,
  selectStyle,
  versionName,
  type Props,
  type Version,
  type Plan,
} from "./types";

interface Metrics {
  golden_acc: number | null;
  dag_f1: number;
  cases_pass_rate: number;
  quality_application_passed?: number;
  quality_route_passed?: number;
  quality_unverified?: number;
  regression_fix_rate: number;
  recurrence_rate: number;
  p95_ms: number;
  invalid_json_count: number;
  auth_leak_count: number;
  control_errors?: number;
  followup_errors?: number;
  totals: {
    golden: number;
    dag: number;
    quality: number;
    errors: number;
    controls?: number;
    followups?: number;
    derived?: number;
  };
  confusion: [string, string, string, string, number][];
}
interface Report {
  passed_gate: boolean;
  failures: string[];
  candidate?: Metrics;
  baseline?: Metrics;
}
const kinds: Record<string, string> = {
  single: "单应用",
  multi: "多应用",
  followup: "追问",
  control: "控制",
  unknown: "未分类",
};
const stages: Record<string, string> = {
  candidate: "待评估",
  active: "当前使用",
  shadow: "旁路对比",
  rolled_back: "已回滚",
  superseded: "已替换",
};
export const failures: Record<string, string> = {
  TIMEOUT: "数据查询超时",
  READ_ERROR: "数据读取失败",
  DRIFT: "来源或口径已变更",
  EMPTY: "查询结果为空",
  DENIED: "权限拒绝",
  OVER_CALL: "重复调用",
  INVALID_PLAN: "计划未通过校验",
  MISS_APP: "应用未命中",
  WRONG_SKILL: "技能不匹配",
  QUERY_REVIEW: "查询条件或术语待核",
  FALSE_INHERIT: "错误继承",
  BAD_DAG: "计划异常",
};
export const tierName = (name?: string) =>
  name === "bge"
    ? "BGE 候选"
    : name === "selection"
      ? "本人确认"
      : name === "stage2_slm"
        ? "本机小模型"
        : name === "anchor"
          ? "已核验锚点"
          : "轻量分类";

export function ReleaseGate({
  version: v,
  state,
  busy,
  save,
}: Props & { version: Version }) {
  const [report, setReport] = useState<Report | null>();
  const [error, fail] = useState("");
  const [waiting, setWaiting] = useState(false);
  const path = `dispatch/eval-runs/${encodeURIComponent(v.id)}` as const;
  const data = { model_id: v.id, revision: state.revision };
  const locked = waiting || busy;
  async function inspect(run: boolean) {
    setWaiting(true);
    fail("");
    setReport(undefined);
    try {
      if (run) setReport(await directoryApi<Report>(path, "POST"));
      else
        setReport((await directoryApi<{ report: Report | null }>(path)).report);
    } catch (e) {
      fail(e instanceof Error ? e.message : "评估读取失败");
    } finally {
      setWaiting(false);
    }
  }
  const metrics = report?.candidate;
  return (
    <div className="space-y-2 rounded-lg border p-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <strong>{stages[v.status] ?? v.status}</strong>
        <span className="text-muted-foreground">
          基线为{versionName(v.parent_id)}
        </span>
        {v.status === "candidate" && (
          <Button
            size="sm"
            disabled={locked || !state.settings.router_v3}
            onClick={() => void inspect(true)}
          >
            运行回归评估
          </Button>
        )}
        <Button
          size="sm"
          variant="outline"
          disabled={locked}
          onClick={() => void inspect(false)}
        >
          查看评估
        </Button>
        {v.status === "candidate" && report?.passed_gate && (
          <Button
            size="sm"
            disabled={locked}
            onClick={() => void save("shadow/start", data)}
          >
            开始 20% 旁路对比
          </Button>
        )}
        {v.status === "shadow" && (
          <Button
            size="sm"
            variant="outline"
            disabled={locked}
            onClick={() => void save("shadow/stop", data)}
          >
            停止旁路
          </Button>
        )}
        {v.status === "shadow" && (
          <Button
            size="sm"
            disabled={
              locked ||
              !v.comparison?.ready ||
              !v.shadow_at ||
              !v.window_complete
            }
            onClick={() => {
              if (window.confirm("确认将新请求切换到此候选？"))
                void save("activate", data);
            }}
          >
            确认上线
          </Button>
        )}
      </div>
      {v.status === "shadow" && v.comparison && (
        <div className="space-y-2">
          <p>
            从 {new Date(v.shadow_at!).toLocaleString()} 起对比{" "}
            {v.comparison.count} 次，差异 {v.comparison.changed} 次，无效计划{" "}
            {v.comparison.invalid} 次。合法计划 {v.comparison.valid} 次，完成率{" "}
            {percent(v.comparison.coverage)}。待处理 {v.comparison.pending}
            ，跳过 {v.comparison.skipped}，超时 {v.comparison.timeout}，失败{" "}
            {v.comparison.failed}。
          </p>
          <p>
            规则直接命中 {v.comparison.rule_hits ?? 0} 次 · 候选有效样本{" "}
            {v.comparison.effective ?? 0} 条 · 有效样本计划差异率{" "}
            {v.comparison.effective_change_rate == null
              ? "不可估计"
              : percent(v.comparison.effective_change_rate)}
            。旁路准确率不可估计，计划一致性不能证明业务正确。
          </p>
          <p>
            有效 / 抽中 ·{" "}
            {Object.entries(v.comparison.kinds ?? {})
              .map(([key, counts]) =>
                [kinds[key], counts.effective + "/" + counts.total].join(" "),
              )
              .join(" · ")}
          </p>
          {Object.entries(v.comparison.applications ?? {}).map(
            ([app, totals]) => (
              <p key={app}>
                应用 {app} · 有效 {totals.effective} 条 · 最低要求{" "}
                {totals.minimum == null
                  ? "待业务负责人确认"
                  : totals.minimum + " 条"}
              </p>
            ),
          )}
          {!v.comparison.ready && (
            <p className="text-destructive">
              {v.comparison.reasons?.length
                ? v.comparison.reasons.join(" · ")
                : "请核对样本和完成率"}
            </p>
          )}
          <p>满 24 小时后刷新，达标后由管理员确认上线。</p>
        </div>
      )}
      {waiting && <p role="status">正在核验回归证据…</p>}
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {report === null && <p>还没有评估记录。</p>}
      {report && (
        <p
          className={
            report.passed_gate
              ? "text-emerald-700 dark:text-emerald-300"
              : "text-destructive"
          }
        >
          {report.passed_gate ? "回归通过" : report.failures.join(" · ")}
        </p>
      )}
      {metrics && report?.baseline && (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-left whitespace-nowrap tabular-nums">
              <thead>
                <tr>
                  {[
                    "版本",
                    "准确率",
                    "计划 F1",
                    "用例复核",
                    "错题修复",
                    "复发",
                    "P95",
                    "越权 / 非法计划",
                  ].map((x) => (
                    <th className="p-1" key={x}>
                      {x}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {(
                  [
                    ["基线", report.baseline],
                    ["候选", metrics],
                  ] as const
                ).map(([title, r]) => (
                  <tr className="border-t" key={title}>
                    <th className="p-1">{title}</th>
                    <td>
                      {r.totals.golden && r.golden_acc != null
                        ? percent(r.golden_acc)
                        : "不可估计"}
                    </td>
                    <td>
                      {r.totals.dag ? r.dag_f1.toFixed(3) : "暂无跨应用题"}
                    </td>
                    <td>
                      {r.totals.quality ? (
                        r.quality_unverified === undefined ? (
                          "旧报告，需复评"
                        ) : (
                          <>
                            实测通过 {percent(r.cases_pass_rate)}
                            <br />
                            应用通过 {
                              r.quality_application_passed
                            }，目标命中 {r.quality_route_passed}，未验证{" "}
                            {r.quality_unverified}
                          </>
                        )
                      ) : (
                        "暂无用例"
                      )}
                    </td>
                    <td>
                      {r.totals.errors
                        ? percent(r.regression_fix_rate)
                        : "暂无错题"}
                    </td>
                    <td>
                      {r.totals.errors ? percent(r.recurrence_rate) : "—"}
                    </td>
                    <td>{r.p95_ms.toFixed(2)} ms</td>
                    <td>
                      {r.auth_leak_count} / {r.invalid_json_count}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>
            独立业务验证 {metrics.totals.golden} 题 · 自动派生{" "}
            {metrics.totals.derived ?? "未记录"} 题（含跨应用{" "}
            {metrics.totals.dag} 题） · 标准用例 {metrics.totals.quality} 题 ·
            独立错题 {metrics.totals.errors} 题
          </p>
          {metrics.totals.controls !== undefined && (
            <p>
              候选控制意图 {metrics.totals.controls} 题，失败{" "}
              {metrics.control_errors ?? 0} 题
            </p>
          )}
          {metrics.totals.followups !== undefined && (
            <p>
              候选追问与取消 {metrics.totals.followups} 组，失败{" "}
              {metrics.followup_errors ?? 0} 组。派生用例不计入独立验证准确率。
            </p>
          )}
          {metrics.confusion.map(([a, s, b, t, n], i) => (
            <p key={i}>
              预期 {label(state, a, s)}，实际 {label(state, b, t)}，共 {n} 条
            </p>
          ))}
        </>
      )}
    </div>
  );
}

interface Pair {
  id: string;
  review: string;
  failure_type: string;
  prompt_messages: { content: string }[];
  chosen_dag: Plan;
  rejected_dag: Plan;
}
export function Preferences({ state, busy, save }: Props) {
  const [items, setItems] = useState<Pair[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [more, setMore] = useState(false);
  const [offset, setOffset] = useState(0);
  const [kind, setKind] = useState("");
  const [name, setName] = useState("");
  const [error, fail] = useState("");
  const [loading, pending] = useState(true);
  const [exporting, start] = useState(false);
  function page(next: number) {
    pending(true);
    fail("");
    setSelected([]);
    setItems([]);
    setOffset(next);
  }
  useEffect(() => {
    const stop = new AbortController();
    void directoryApi<{ items: Pair[]; more: boolean }>(
      `dispatch/dpo-pairs?offset=${offset}&failure_type=${encodeURIComponent(kind)}`,
      "GET",
      undefined,
      stop.signal,
    )
      .then((result) => {
        if (!stop.signal.aborted) {
          setSelected([]);
          fail("");
          setItems(result.items);
          setMore(result.more);
        }
      })
      .catch((e: unknown) => {
        if (!stop.signal.aborted)
          fail(e instanceof Error ? e.message : "偏好记录加载失败");
      })
      .finally(() => {
        if (!stop.signal.aborted) pending(false);
      });
    return () => stop.abort();
  }, [offset, kind, state]);
  async function download() {
    start(true);
    fail("");
    try {
      const { rows } = await directoryApi<{ rows: unknown[] }>(
        "dispatch/dpo-pairs/export",
        "POST",
      );
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(rows)], { type: "application/json" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = "sc-router-dpo.json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      fail(e instanceof Error ? e.message : "训练集导出失败");
    } finally {
      start(false);
    }
  }
  function target(plan: Plan) {
    return (
      plan.steps
        .map((s) => {
          const [, id, skill] = s.target.split("::");
          return label(state, id ?? "", skill ?? "");
        })
        .join("、") || "未分配"
    );
  }
  return (
    <section className="space-y-4">
      <p className="text-muted-foreground text-xs">
        只重演经审核的脱敏问法。重演将分别运行基线和候选的只读用例。可回答和数值题须有同应用、同问法的唯一审核验证题并通过已发布工坊技能复核。未验证不计通过。训练资料只下载到本机。
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={busy || loading}
          onClick={() => void save("evolve/run")}
        >
          重演历史错题
        </Button>
        <select
          className={selectStyle}
          aria-label="失败原因"
          value={kind}
          onChange={(e) => {
            setKind(e.target.value);
            page(0);
          }}
        >
          <option value="">全部原因</option>
          {/* 只有可由重新调度纠正的事件才会进入偏好审核。 */}
          {Object.entries(failures)
            .filter(([key]) =>
              ["MISS_APP", "WRONG_SKILL", "FALSE_INHERIT", "BAD_DAG"].includes(
                key,
              ),
            )
            .map(([k, n]) => (
              <option value={k} key={k}>
                {n}
              </option>
            ))}
        </select>
        {[true, false].map((approve) => (
          <Button
            key={String(approve)}
            variant="outline"
            disabled={busy || !selected.length}
            onClick={() =>
              void save("dpo-pairs/approve", { ids: selected, approve })
            }
          >
            {approve ? "通过" : "驳回"}所选 {selected.length} 条
          </Button>
        ))}
      </div>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {loading ? (
        <p role="status">正在加载偏好记录…</p>
      ) : (
        !items.length && <p>当前没有可审核的偏好对。</p>
      )}
      {items.map((p) => (
        <label
          className="flex items-start gap-3 rounded-lg border p-3"
          key={p.id}
        >
          <input
            className="mt-1"
            type="checkbox"
            disabled={busy || p.review !== "pending"}
            checked={selected.includes(p.id)}
            onChange={(e) =>
              setSelected(
                e.target.checked
                  ? [...selected, p.id]
                  : selected.filter((x) => x !== p.id),
              )
            }
          />
          <div className="min-w-0 space-y-1 break-words">
            <strong>{p.prompt_messages[0]?.content}</strong>
            <p>
              原路径 {target(p.rejected_dag)} → 核验路径 {target(p.chosen_dag)}
            </p>
            <p className="text-muted-foreground text-xs">
              {failures[p.failure_type] ?? p.failure_type} ·{" "}
              {p.review === "pending"
                ? "待审"
                : p.review === "approved"
                  ? "已通过"
                  : p.review === "withdrawn"
                    ? "已撤回"
                    : "已驳回"}
            </p>
          </div>
        </label>
      ))}
      <div className="flex gap-2">
        <Button
          variant="outline"
          disabled={!offset || loading}
          onClick={() => page(offset - 20)}
        >
          上一页
        </Button>
        <Button
          variant="outline"
          disabled={!more || loading}
          onClick={() => page(offset + 20)}
        >
          下一页
        </Button>
      </div>
      <div className="flex flex-wrap gap-2 border-t pt-4">
        <Button
          disabled={busy || exporting}
          variant="outline"
          onClick={() => void download()}
        >
          导出本地训练集
        </Button>
        <Input
          className="max-w-64"
          aria-label="本地适配器名"
          placeholder="本地适配器目录名"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <Button
          disabled={
            busy ||
            !state.settings.router_v3 ||
            !state.settings.local_planner ||
            !name.trim()
          }
          onClick={() => void save("adapters", { name: name.trim() })}
        >
          注册候选适配器
        </Button>
      </div>
    </section>
  );
}
