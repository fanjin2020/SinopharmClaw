"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";

import { failures, tierName } from "./governance";
import { label, percent, statusNames, versionName, type State } from "./types";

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

export function DispatchReadinessBanner({
  state,
  onOpenPolicy,
}: {
  state: State;
  onOpenPolicy: () => void;
}) {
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
          {readyCount === 8 ? "全自动闭环已就绪" : "展开查看未开启项"}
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
          onClick={onOpenPolicy}
        >
          前往策略设置调整 →
        </Button>
      </div>
    </details>
  );
}

export function DispatchEventsPanel({
  state,
  busy,
  correct,
}: {
  state: State;
  busy: boolean;
  correct: (
    agent_id: string,
    skill: string,
    question: string,
    event_id?: string,
  ) => void;
}) {
  const [eventFilter, setEventFilter] = useState<
    "all" | "uncorrected" | "issues"
  >("all");

  return (
    <section>
      <p className="text-muted-foreground pb-3 text-xs">
        最近 100 次分配。不保存原提问或回答，纠正时请填写脱敏后的代表问法。
      </p>
      {state.behavior?.cards && (
        <p className="mb-2 text-xs">
          近 30 天发出候选 {state.behavior.cards.issued} 次，已确认{" "}
          {state.behavior.cards.selected} 次，待选择{" "}
          {state.behavior.cards.pending} 次，过期未选{" "}
          {state.behavior.cards.expired} 次。确认率{" "}
          {state.behavior.cards.issued
            ? percent(
                state.behavior.cards.selected / state.behavior.cards.issued,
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
          {state.behavior.signals?.conflict ?? 0} 条。请用“纠正”提交脱敏样本。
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
  );
}
