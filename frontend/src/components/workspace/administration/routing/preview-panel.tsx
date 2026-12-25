"use client";

import { ArrowRight, Search } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { directoryApi } from "@/core/organization/directory";

import { tierName } from "./governance";
import {
  label,
  percent,
  statusNames,
  versionName,
  type State,
  type Trial,
} from "./types";

export function Preview({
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
          {result.candidates.length >= 2 &&
            (() => {
              const top1 = result.candidates[0]!;
              const top2 = result.candidates[1]!;
              const gap = top1.score - top2.score;
              return (
                <p className="text-muted-foreground text-xs">
                  归因对比：首选「{top1.name}」领先次优「{top2.name}」{" "}
                  <strong>{(gap * 100).toFixed(1)}%</strong>
                  {gap < 0.08
                    ? "（分差较小，易触发澄清或受上下文影响）"
                    : "（区分度清晰）"}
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
