"use client";

import { ArrowRight, Route, Search } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useState, useEffect } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import { Preferences, tierName, failures } from "./governance";
import { Lab } from "./lab";
import { Monitor } from "./monitor";
import { Versions, Policy } from "./policy";
import { SampleManager } from "./samples";
import {
  label,
  percent,
  statusNames,
  versionName,
  type State,
  type Trial,
  type Props,
} from "./types";

const tabs = [
  "调度测试",
  "能力目录",
  "训练样本",
  "模型版本",
  "偏好审核",
  "调度记录",
  "效果监控",
  "策略设置",
] as const;
type Tab = (typeof tabs)[number];
function Preview({
  state,
  correct,
}: {
  state: State;
  correct: (id: string, skill: string, question: string) => void;
}) {
  const [text, input] = useState("");
  const [previous, setPrevious] = useState("");
  const [candidate, setCandidate] = useState("");
  const [result, render] = useState<Trial>();
  const [error, fail] = useState("");
  const [running, pending] = useState(false);
  async function preview() {
    const history = previous
      .split(/\r?\n/)
      .map((q) => q.trim())
      .filter(Boolean);
    if (history.length > 12 || history.some((q) => q.length > 2000)) {
      fail("临时上文最多 12 轮，每轮不超过 2000 字。");
      return;
    }
    pending(true);
    fail("");
    render(undefined);
    try {
      render(
        await directoryApi<Trial>("dispatch/preview", "POST", {
          question: text.trim(),
          ...(history.length > 1
            ? { previous_questions: history }
            : history.length
              ? { previous_question: history[0] }
              : {}),
          ...(candidate ? { model_id: candidate } : {}),
        }),
      );
    } catch (e) {
      fail(e instanceof Error ? e.message : "试问失败");
    } finally {
      pending(false);
    }
  }
  return (
    <section className="space-y-4">
      <div>
        <h2 className="font-semibold">试问一句，查看匹配路径</h2>
        <p className="text-muted-foreground mt-1 text-xs">
          按当前账号可用范围独立测试，忽略自动调度开关。不会访问外部数据、调用付费模型或写入聊天记录。
        </p>
      </div>
      <form
        className="flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void preview();
        }}
      >
        <div className="grid w-full gap-2 md:grid-cols-[minmax(0,1fr)_14rem]">
          <textarea
            aria-label="上一轮问题"
            rows={2}
            className="bg-background rounded-md border px-3 py-2 text-sm"
            placeholder="可选，每行一轮，按时间顺序填入最多 12 轮临时上文"
            maxLength={24012}
            disabled={running}
            value={previous}
            onChange={(e) => {
              setPrevious(e.target.value);
              render(undefined);
            }}
          />
          <select
            aria-label="试问模型"
            className="bg-background h-9 rounded-md border px-2"
            value={candidate}
            disabled={running}
            onChange={(e) => {
              setCandidate(e.target.value);
              render(undefined);
            }}
          >
            <option value="">当前使用的模型</option>
            <option value="builtin">内置模型</option>
            {state.versions.map((v) => (
              <option value={v.id} key={v.id}>
                {versionName(v.id)} · {v.summary.size} 条
              </option>
            ))}
          </select>
        </div>
        <Input
          className="min-w-48 flex-1"
          aria-label="试问内容"
          placeholder="例如，生成 2026 年上半年各公司薪酬报告"
          value={text}
          maxLength={2000}
          disabled={running}
          onChange={(e) => {
            input(e.target.value);
            render(undefined);
          }}
        />
        <Button type="submit" disabled={!text.trim() || running}>
          <Search />
          {running ? "匹配中…" : "测试调度"}
        </Button>
      </form>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {result && (
        <div className="space-y-4 rounded-xl border p-4">
          <div className="flex flex-wrap items-center gap-2">
            <span>{statusNames[result.state]}</span>
            {result.routing_tier && (
              <span>{tierName(result.routing_tier)}</span>
            )}
            {!result.tasks?.length &&
              !["cancelled", "clarify"].includes(result.state) && (
                <>
                  <ArrowRight size={16} />
                  <strong>
                    {result.state === "ambiguous"
                      ? "等待确认"
                      : label(state, result.agent, result.skill)}
                  </strong>
                  <span className="text-muted-foreground">
                    {percent(result.score)} 匹配分
                  </span>
                </>
              )}
            {result.elapsed_ms !== undefined && (
              <span className="text-muted-foreground ml-auto text-xs">
                调度耗时 {result.elapsed_ms} ms
              </span>
            )}
          </div>
          <p className="bg-muted rounded-md p-3 text-sm" role="status">
            {!state.settings.enabled
              ? "仅可手选，系统未启用自动调度"
              : !state.settings.auto_agents
                ? "需用户先选智能体，未开启自动选择智能体"
                : result.skill && !state.settings.auto_skills
                  ? "仅可手选，未开启自动选择技能"
                  : result.invalid_plan
                    ? "计划未通过校验，请核对技能与数据范围"
                    : result.state === "skill" &&
                        result.skill?.startsWith("studio-") &&
                        !result.period
                      ? "已匹配工坊技能，请补充明确的统计月份"
                      : result.state === "skill"
                        ? "自动匹配候选，正式执行仍会检查实时权限和参数"
                        : result.state === "agent"
                          ? "已定位智能体，未确定业务技能"
                          : result.state === "ambiguous"
                            ? "匹配结果接近，请补充应用或业务目标"
                            : "本次未执行技能，可检查已授权能力和示例问法"}
          </p>
          <p className="text-muted-foreground text-xs">
            {[
              result.intent,
              result.period,
              result.company,
              result.group && "按" + result.group,
              result.depth ? "继承 " + result.depth + " 轮" : null,
              result.compose ? "可组合执行，试问未取数" : null,
              versionName(result.version),
              result.app && "应用 " + result.app,
              result.source_names?.length
                ? "候选来源 " + result.source_names.join("、")
                : "来源候选 " + result.sources.length + " 项",
              ...(result.reasons ?? []),
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
          {!!result.plan_json?.steps.length && (
            <ol className="space-y-1 text-xs">
              {result.plan_json.steps.map((node) => (
                <li key={node.step_id} className="break-all">
                  {node.step_id} · {node.target} · {node.source_kind} ·{" "}
                  {node.depends_on.length
                    ? "依赖 " + node.depends_on.join("、")
                    : "可独立执行"}
                </li>
              ))}
            </ol>
          )}
          {!!result.tasks?.length && (
            <ol className="list-decimal space-y-2 pl-5">
              {result.tasks.map((t) => (
                <li key={t.agent + "/" + t.skill}>
                  {label(state, t.agent, t.skill)}
                </li>
              ))}
            </ol>
          )}
          {result.candidates.length >= 2 && (() => {
            const top1 = result.candidates[0]!;
            const top2 = result.candidates[1]!;
            const gap = top1.score - top2.score;
            return (
              <p className="text-muted-foreground text-xs">
                归因对比：首选「{top1.name}」领先次优「{top2.name}」{" "}
                <strong>{(gap * 100).toFixed(1)}%</strong>
                {gap < 0.08 ? "（分差较小，易触发澄清或受上下文影响）" : "（区分度清晰）"}
              </p>
            );
          })()}
          {result.candidates.map((c, idx) => (
            <div
              key={c.id}
              className="grid grid-cols-[minmax(5rem,1fr)_2fr_3rem] items-center gap-3"
            >
              <span className={"truncate " + (idx === 0 ? "font-medium" : "")}>
                {c.name}
              </span>
              <div className="bg-muted h-2 overflow-hidden rounded-full">
                <div
                  className={
                    "h-full " + (idx === 0 ? "bg-teal-600" : "bg-teal-600/45")
                  }
                  style={{ width: percent(c.score) }}
                />
              </div>
              <span>{percent(c.score)}</span>
            </div>
          ))}
          <Button
            size="sm"
            variant="outline"
            onClick={() => correct(result.agent, result.skill, text)}
          >
            标注正确去向
          </Button>
        </div>
      )}
      <p className="text-muted-foreground text-xs">
        分数反映匹配程度。置信度不足时沿用原入口，技能难以区分时要求补充信息。手动选择的智能体和技能优先。
      </p>
    </section>
  );
}

function BatchPreview({
  state,
  correct,
}: {
  state: State;
  correct: (id: string, skill: string, question: string) => void;
}) {
  const [lines, setLines] = useState("");
  const [compareModel, setCompareModel] = useState("");
  const [running, setRunning] = useState(false);
  const [rows, setRows] = useState<
    { question: string; base: Trial; candidate?: Trial }[]
  >([]);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [error, setError] = useState("");

  function loadSampleQuestions() {
    const generated: string[] = [];
    for (const agent of state.agents) {
      const skillNames = Object.keys(agent.skills);
      if (skillNames.length) {
        generated.push(`用${agent.name}查一下上月${skillNames[0]}`);
      } else {
        generated.push(`让${agent.name}帮我分析本月情况`);
      }
      if (generated.length >= 10) break;
    }
    if (generated.length) setLines(generated.join("\n"));
  }

  async function runBatch() {
    const questions = lines
      .split(/\r?\n/)
      .map((q) => q.trim())
      .filter(Boolean)
      .slice(0, 20);
    if (!questions.length) return;
    setRunning(true);
    setError("");
    setRows([]);
    try {
      const results: { question: string; base: Trial; candidate?: Trial }[] =
        [];
      for (const question of questions) {
        const base = await directoryApi<Trial>("dispatch/preview", "POST", {
          question,
        });
        const candidate = compareModel
          ? await directoryApi<Trial>("dispatch/preview", "POST", {
              question,
              model_id: compareModel,
            })
          : undefined;
        results.push({ question, base, candidate });
      }
      setRows(results);
    } catch (e) {
      setError(e instanceof Error ? e.message : "批量测试失败");
    } finally {
      setRunning(false);
    }
  }

  const diffCount = rows.filter(
    (r) =>
      r.candidate &&
      (r.base.agent !== r.candidate.agent ||
        r.base.skill !== r.candidate.skill ||
        r.base.state !== r.candidate.state),
  ).length;
  const clarifyCount = rows.filter((r) => r.base.state === "clarify").length;

  return (
    <details className="rounded-xl border p-4">
      <summary className="cursor-pointer font-medium">
        批量回归测试与新旧模型 A/B 对比（最多 20 句）
      </summary>
      <div className="mt-3 space-y-3">
        <div className="grid gap-2 md:grid-cols-[minmax(0,1fr)_14rem]">
          <textarea
            aria-label="批量测试问法"
            rows={4}
            className="bg-background rounded-md border px-3 py-2 text-sm"
            placeholder="每行输入一条业务问法，例如：&#10;查看上月各公司人工成本&#10;对比今年上半年营收同比"
            disabled={running}
            value={lines}
            onChange={(e) => setLines(e.target.value)}
          />
          <div className="space-y-2">
            <select
              aria-label="A/B 对比模型"
              className="bg-background h-9 w-full rounded-md border px-2"
              value={compareModel}
              disabled={running}
              onChange={(e) => setCompareModel(e.target.value)}
            >
              <option value="">仅测当前模型（不做对比）</option>
              <option value="builtin">对比内置模型</option>
              {state.versions.map((v) => (
                <option value={v.id} key={v.id}>
                  对比 {versionName(v.id)}
                </option>
              ))}
            </select>
            <Button
              type="button"
              size="sm"
              className="w-full"
              disabled={running || !lines.trim()}
              onClick={() => void runBatch()}
            >
              {running ? "批量匹配中…" : "运行批量对比"}
            </Button>
            {state.agents.length > 0 && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="w-full"
                disabled={running}
                onClick={loadSampleQuestions}
              >
                载入当前能力演练题
              </Button>
            )}
          </div>
        </div>
        {error && (
          <p role="alert" className="text-destructive text-xs">
            {error}
          </p>
        )}
        {rows.length > 0 && (
          <div className="space-y-2" role="status">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <p className="font-medium">
                共测试 {rows.length} 句 · 需澄清 {clarifyCount} 句
                {compareModel ? ` · 模型差异 ${diffCount} 句` : ""}
              </p>
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={onlyIssues}
                  onChange={(e) => setOnlyIssues(e.target.checked)}
                />
                仅看差异或澄清项
              </label>
            </div>
            <div className="max-h-72 overflow-auto rounded-lg border">
              <table className="w-full text-left text-xs">
                <thead className="bg-muted sticky top-0">
                  <tr>
                    <th className="p-2">问法</th>
                    <th className="p-2">当前模型命中</th>
                    {compareModel && <th className="p-2">对比模型命中</th>}
                    <th className="p-2">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {rows
                    .filter((r) => {
                      if (!onlyIssues) return true;
                      const changed =
                        r.candidate &&
                        (r.base.agent !== r.candidate.agent ||
                          r.base.skill !== r.candidate.skill ||
                          r.base.state !== r.candidate.state);
                      return (
                        Boolean(changed) ||
                        r.base.state === "clarify" ||
                        r.base.state === "ambiguous"
                      );
                    })
                    .map((r, idx) => {
                    const changed =
                      r.candidate &&
                      (r.base.agent !== r.candidate.agent ||
                        r.base.skill !== r.candidate.skill ||
                        r.base.state !== r.candidate.state);
                    return (
                      <tr
                        key={idx}
                        className={
                          "border-t " +
                          (changed ? "bg-amber-500/10" : "")
                        }
                      >
                        <td className="p-2 break-words">{r.question}</td>
                        <td className="p-2">
                          {label(state, r.base.agent, r.base.skill)} ·{" "}
                          {statusNames[r.base.state]} · {percent(r.base.score)}
                        </td>
                        {compareModel && r.candidate && (
                          <td className="p-2">
                            {label(state, r.candidate.agent, r.candidate.skill)}{" "}
                            · {statusNames[r.candidate.state]} ·{" "}
                            {percent(r.candidate.score)}
                            {changed && (
                              <span className="ml-1 font-medium text-amber-700 dark:text-amber-300">
                                （差异）
                              </span>
                            )}
                          </td>
                        )}
                        <td className="p-2">
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={() =>
                              correct(r.base.agent, r.base.skill, r.question)
                            }
                          >
                            纠正
                          </Button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </details>
  );
}

export function DispatchConsole() {
  const [state, setState] = useState<State>();
  const samples = useSearchParams()?.get("tab") === "samples";
  const [tab, select] = useState<Tab>(samples ? "训练样本" : "调度测试");
  const [advanced, expand] = useState(samples);
  const daily: Tab[] = ["调度测试", "调度记录", "效果监控"];
  const [eventFilter, setEventFilter] = useState<
    "all" | "uncorrected" | "issues"
  >("all");
  const [error, fail] = useState("");
  const [busy, pending] = useState(false);
  const [prefill, fill] = useState<{
    agent_id: string;
    skill: string;
    question: string;
    event_id?: string;
  }>({ agent_id: "", skill: "", question: "" });
  function correct(
    agent_id: string,
    skill: string,
    question: string,
    event_id?: string,
  ) {
    fill({ agent_id, skill, question, event_id });
    expand(true);
    select("训练样本");
  }
  useEffect(() => {
    const stop = new AbortController();
    void directoryApi<State>("dispatch", "GET", undefined, stop.signal)
      .then((s) => {
        if (!stop.signal.aborted) setState(s);
      })
      .catch((e: unknown) => {
        if (!stop.signal.aborted)
          fail(e instanceof Error ? e.message : "加载失败");
      });
    return () => stop.abort();
  }, []);
  const save: Props["save"] = async (path, body, method = "POST") => {
    if (busy) return false;
    pending(true);
    fail("");
    try {
      const result = path
        ? await directoryApi<{ count?: number; skipped?: number }>(
            "dispatch/" + path,
            method,
            body,
          )
        : undefined;
      setState(await directoryApi<State>("dispatch"));
      if (path)
        toast.success(
          path === "evolve/run"
            ? "重演完成，新增 " + (result?.count ?? 0) + " 条待审偏好对"
            : path === "train"
              ? "训练完成，请核对验证集结果后启用"
              : path === "samples/import"
                ? "已送审 " +
                  (result?.count ?? 0) +
                  " 条，跳过重复 " +
                  (result?.skipped ?? 0) +
                  " 条"
                : "配置已更新",
        );
      return true;
    } catch (e) {
      fail(e instanceof Error ? e.message : "操作失败，请刷新确认");
      return false;
    } finally {
      pending(false);
    }
  };
  return (
    <div className="space-y-5 text-sm">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <Route size={22} />
            智能调度中心
          </h1>
          <p className="text-muted-foreground mt-1">
            按应用权限选择智能体，再选择本轮需要的技能
          </p>
        </div>
        <Button
          variant="outline"
          disabled={busy}
          size="sm"
          onClick={() => void save("")}
        >
          刷新
        </Button>
      </header>
      {error && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {state ? (
        <>
          <div className="bg-muted/40 grid grid-cols-2 gap-4 rounded-xl border p-4 md:grid-cols-4">
            {[
              ["自动调度", state.settings.enabled ? "已开启" : "已关闭"],
              ["当前模型", versionName(state.active)],
              [
                "可用智能体 / 技能绑定",
                state.agents.length +
                  " / " +
                  state.agents.reduce(
                    (n, a) => n + Object.keys(a.skills).length,
                    0,
                  ),
              ],
              ["待审核样本", state.samples.filter((s) => !s.approved).length],
            ].map(([title, value]) => (
              <div key={title}>
                <p className="text-muted-foreground text-xs">{title}</p>
                <strong className="mt-1 block text-base">{value}</strong>
              </div>
            ))}
          </div>
          {(() => {
            const checks: [string, boolean][] = [
              ["自动调度总开关", Boolean(state.settings.enabled)],
              ["Router V3 引擎", Boolean(state.settings.router_v3)],
              ["技能自动调度", Boolean(state.settings.auto_skills)],
              ["定时增量训练", Boolean(state.settings.scheduled)],
              ["门控模型训练", Boolean(state.settings.train_gated)],
              ["自动离线评估", Boolean(state.settings.auto_evaluate)],
              ["自动影子放量", Boolean(state.settings.auto_release)],
              ["异常自动回滚", Boolean(state.settings.auto_rollback)],
            ];
            const readyCount = checks.filter(([, ok]) => ok).length;
            return (
              <details className="rounded-xl border px-4 py-2.5 text-xs">
                <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2">
                  <span>
                    自动调度与全自动放量就绪度：<strong>{readyCount} / 8</strong>{" "}
                    项已开启
                  </span>
                  <span className="text-muted-foreground">
                    {readyCount === 8
                      ? "全自动闭环已就绪"
                      : "展开查看未开启项"}
                  </span>
                </summary>
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  {checks.map(([name, ok]) => (
                    <span
                      key={name}
                      className={
                        "rounded-full border px-2 py-0.5 " +
                        (ok
                          ? "border-teal-600/40 bg-teal-600/10 text-teal-700 dark:text-teal-300"
                          : "text-muted-foreground")
                      }
                    >
                      {ok ? "✓ " : "○ "}
                      {name}
                    </span>
                  ))}
                  <Button
                    type="button"
                    size="sm"
                    variant="link"
                    className="ml-auto h-auto p-0 text-xs"
                    onClick={() => {
                      expand(true);
                      select("策略设置");
                    }}
                  >
                    前往策略设置调整 →
                  </Button>
                </div>
              </details>
            );
          })()}
          <nav
            aria-label="调度功能"
            className="flex flex-wrap gap-1 border-b pb-2"
          >
            {(advanced
              ? [...daily, ...tabs.filter((t) => !daily.includes(t))]
              : daily
            ).map((t) => (
              <Button
                disabled={busy}
                key={t}
                size="sm"
                variant={tab === t ? "secondary" : "ghost"}
                aria-pressed={tab === t}
                onClick={() => {
                  if (t === "训练样本")
                    fill({ agent_id: "", skill: "", question: "" });
                  select(t);
                }}
              >
                {t === "调度测试"
                  ? "试问与诊断"
                  : t === "效果监控"
                    ? "运行情况"
                    : t === "调度记录"
                      ? "待纠正问题"
                      : t}
              </Button>
            ))}
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              aria-expanded={advanced}
              onClick={() => {
                if (advanced && !daily.includes(tab)) select("调度测试");
                expand(!advanced);
              }}
            >
              {advanced ? "收起高级管理" : "高级管理"}
            </Button>
          </nav>
          {!state.agents.length && (
            <p className="text-muted-foreground">
              当前没有可调度的智能体。请核对应用成员、角色、智能体分配和自动调度设置。
            </p>
          )}
          {tab === "调度测试" && (
            <>
              <Preview state={state} correct={correct} />
              <BatchPreview state={state} correct={correct} />
              <Lab />
            </>
          )}
          {tab === "能力目录" && (
            <div className="grid gap-3 xl:grid-cols-2">
              {state.agents.map((a) => (
                <section className="space-y-2 rounded-xl border p-4" key={a.id}>
                  <h3 className="font-semibold">{a.name}</h3>
                  <p className="text-muted-foreground text-xs break-words">
                    {a.description}
                  </p>
                  {Object.entries(a.skills).map(([name, desc]) => (
                    <details key={name} className="border-t pt-2">
                      <summary className="cursor-pointer break-all">
                        {name}
                      </summary>
                      <p className="text-muted-foreground py-2">{desc}</p>
                    </details>
                  ))}
                  {!Object.keys(a.skills).length && <p>未绑定可用技能</p>}
                </section>
              ))}
            </div>
          )}
          {tab === "训练样本" && (
            <SampleManager
              state={state}
              busy={busy}
              save={save}
              initial={prefill}
            />
          )}
          {tab === "偏好审核" && (
            <Preferences state={state} busy={busy} save={save} />
          )}
          {tab === "模型版本" && (
            <Versions state={state} busy={busy} save={save} />
          )}
          {tab === "策略设置" && (
            <Policy
              key={state.revision}
              state={state}
              busy={busy}
              save={save}
            />
          )}
          {tab === "效果监控" && <Monitor key={state.revision} />}
          {tab === "调度记录" && (
            <section>
              <p className="text-muted-foreground pb-3 text-xs">
                最近 100
                次分配。不保存原提问或回答，纠正时请填写脱敏后的代表问法。
              </p>
              {state.behavior?.cards && (
                <p className="mb-2 text-xs">
                  近 30 天发出候选 {state.behavior.cards.issued} 次，已确认{" "}
                  {state.behavior.cards.selected} 次，待选择{" "}
                  {state.behavior.cards.pending} 次，过期未选{" "}
                  {state.behavior.cards.expired} 次。确认率{" "}
                  {state.behavior.cards.issued
                    ? percent(
                        state.behavior.cards.selected /
                          state.behavior.cards.issued,
                      )
                    : "暂无数据"}
                  。确认只表明选择已受理。
                </p>
              )}
              {state.behavior?.events && (
                <p className="text-muted-foreground mb-3 text-xs">
                  近 30 天最多统计最近 5000 条授权事件。本人选择{" "}
                  {state.behavior.events.selection ?? 0} 次，建议复核的负向反馈{" "}
                  {state.behavior.signals?.review_negative ?? 0} 条，冲突{" "}
                  {state.behavior.signals?.conflict ?? 0}{" "}
                  条。请用“纠正”提交脱敏样本。
                </p>
              )}
              {!state.events.length && <p>尚无调度记录</p>}
              {state.events.length > 0 && (
                <div className="mb-3 flex flex-wrap gap-1.5 text-xs">
                  {(
                    [
                      ["all", "全部"],
                      ["uncorrected", "仅看未纠正"],
                      ["issues", "仅看异常或澄清"],
                    ] as const
                  ).map(([key, name]) => (
                    <Button
                      key={key}
                      type="button"
                      size="sm"
                      variant={eventFilter === key ? "secondary" : "outline"}
                      onClick={() => setEventFilter(key)}
                    >
                      {name}
                    </Button>
                  ))}
                </div>
              )}
              {state.events
                .filter((e) => {
                  if (eventFilter === "uncorrected") return !e.corrected;
                  if (eventFilter === "issues")
                    return (
                      Boolean(e.failure_type) ||
                      e.state === "clarify" ||
                      e.state === "ambiguous" ||
                      e.signal === "wrong" ||
                      e.signal === "review_negative"
                    );
                  return true;
                })
                .map((e, i) => (
                <div
                  className="flex flex-wrap items-center justify-between gap-2 border-t py-3"
                  key={i}
                >
                  <div>
                    <strong>{label(state, e.agent_id, e.skill)}</strong>
                    <p className="text-muted-foreground text-xs">
                      {new Date(e.created_at).toLocaleString()} ·{" "}
                      {versionName(e.version)}
                    </p>
                  </div>
                  <span>
                    {tierName(e.routing_tier)} · {statusNames[e.state]} ·{" "}
                    {percent(e.score)}
                    {e.reward_score != null &&
                      " · 评分 " + e.reward_score.toFixed(2)}
                    {e.inherited && " · 继承上文"}
                    {e.elapsed_ms != null && " · " + e.elapsed_ms + " ms"}
                    {e.signal && " · " + (signalNames[e.signal] ?? "待复核")}
                    {e.failure_type &&
                      " · " + (failures[e.failure_type] ?? e.failure_type)}
                  </span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy || e.corrected}
                    onClick={() => correct(e.agent_id, e.skill, "", e.id)}
                  >
                    {e.corrected ? "已送审" : "纠正"}
                  </Button>
                </div>
              ))}
            </section>
          )}
        </>
      ) : (
        !error && <p role="status">正在加载可用能力…</p>
      )}
    </div>
  );
}

const signalNames: Record<string, string> = {
  good: "用户认可",
  wrong: "用户否定",
  suggest: "用户建议",
  selected: "本人选择",
  review_positive: "正向待核",
  review_negative: "负向待核",
  conflict: "反馈冲突",
  changed: "条件变化",
};
