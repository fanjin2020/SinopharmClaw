"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ownerLabels, reasonLabels } from "@/core/analysis-feedback";

import {
  selectStyle,
  type DeskProps,
  type Quality,
} from "./intelligence-types";

const labels: Record<string, string> = {
  ok: "成功",
  empty: "无可用数据",
  denied: "权限不足",
  miss: "未命中",
  ambiguous: "有歧义",
  drift: "口径变化",
  condition: "需澄清",
  read_error: "来源异常",
  timeout: "超时",
};
const box = "space-y-3 rounded-xl border p-4";
function Review({
  catalog,
  run,
  busy,
  item,
}: DeskProps & { item: Quality["pending"][number] }) {
  const [alias, setAlias] = useState(item.suggestion);
  const [target, pick] = useState("");
  const choices = catalog.sources.flatMap((s) =>
    s.metrics.map((m) => ({
      key: JSON.stringify([s.source_id, m.name]),
      source_id: s.source_id,
      source: s.name,
      metric: m.name,
    })),
  );
  // 根据来源和指标的实际标识复核，列表刷新或排序不会改变待审批对象。
  const selected = choices.find((choice) => choice.key === target);
  const path = `quality/review/${encodeURIComponent(item.id)}` as const;
  if (item.reason) {
    const dispatch = item.owner === "dispatch";
    return (
      <div className="space-y-2 border-t pt-3 text-sm">
        <strong>
          {ownerLabels[item.owner ?? "metrics"]} · {reasonLabels[item.reason]}
        </strong>
        <p className="text-muted-foreground text-xs">
          {new Date(item.created_at).toLocaleString()} · {labels[item.outcome]}{" "}
          · {item.metric || "未定位指标"}
        </p>
        {item.suggestion && <p className="break-all">{item.suggestion}</p>}
        <p className="text-muted-foreground text-xs">
          {dispatch
            ? "确认实际错派后，调度负责人可另行提交脱敏纠正样本。"
            : "请核对条件、口径、来源或报告。确认后不调整技能路由。"}
        </p>
        <div className="flex gap-2">
          <Button
            size="sm"
            disabled={busy}
            onClick={() => void run(path, "POST", { accept: true })}
          >
            {dispatch ? "确认错派" : "已复核处理"}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void run(path, "POST", { accept: false })}
          >
            未发现问题
          </Button>
        </div>
      </div>
    );
  }
  return (
    <div className="space-y-2 border-t pt-3">
      <p className="text-muted-foreground text-xs">
        {new Date(item.created_at).toLocaleString()} · {labels[item.outcome]} ·{" "}
        {item.metric ? item.metric : "未定位指标"} ·{" "}
        {item.rating === "suggest" ? "建议别名" : "需要纠正"}
        {item.frequency && item.frequency > 1
          ? " · 同类待审 " + item.frequency + " 条"
          : ""}
      </p>
      <p className="break-all">
        {item.suggestion ? item.suggestion : "用户标记为需要纠正"}
      </p>
      <div className="grid gap-2 md:grid-cols-2">
        <Input
          aria-label="修订别名"
          placeholder="审核后的业务别名"
          value={alias}
          onChange={(e) => setAlias(e.target.value)}
        />
        <select
          className={selectStyle}
          aria-label="目标指标"
          value={selected?.key ?? ""}
          onChange={(e) => pick(e.target.value)}
        >
          <option value="">选择本应用已发布指标</option>
          {choices.map((v) => (
            <option key={v.key} value={v.key}>
              {v.source} / {v.metric}
            </option>
          ))}
        </select>
      </div>
      <div className="flex gap-2">
        <Button
          size="sm"
          disabled={busy || !selected || !alias.trim()}
          onClick={() =>
            selected &&
            void run(path, "POST", {
              accept: true,
              alias,
              source_id: selected.source_id,
              metric: selected.metric,
            })
          }
        >
          批准别名
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => void run(path, "POST", { accept: false })}
        >
          关闭建议
        </Button>
      </div>
    </div>
  );
}

export function QualityPanel({
  catalog,
  run,
  busy,
  data,
}: DeskProps & { data: Quality }) {
  const { stats, pending, terms, cases } = data;
  const [owner, filter] = useState("");
  const tried = cases.filter((c) => c.last_result);
  const current = tried.filter((c) => !c.last_result?.stale);
  const passed = current.filter((c) => c.last_result?.passed);
  const last = tried.reduce((latest, useCase) => {
    const at = useCase.last_result?.at ?? "";
    return at > latest ? at : latest;
  }, "");
  const coverage = [
    {
      label: "数字对账",
      matches: (expected: string) => /^-?\d/.test(expected),
    },
    {
      label: "缺条件需澄清",
      matches: (expected: string) => expected === "澄清",
    },
    {
      label: "越权请求拒绝",
      matches: (expected: string) => expected === "拒绝",
    },
  ];
  return (
    <div className="space-y-4">
      <section className={box} aria-label="验收摘要">
        <h3 className="font-semibold">验收摘要</h3>
        <p className="text-muted-foreground text-sm">
          当前口径通过 {passed.length} 条 · 待复测{" "}
          {tried.length - current.length} 条
          {last ? " · 最近复测 " + new Date(last).toLocaleString() : ""}
        </p>
        <ul className="grid gap-2 sm:grid-cols-3">
          {coverage.map(({ label, matches }) => {
            const relevant = cases.filter((entry) => matches(entry.expected));
            const valid = passed.filter((entry) =>
              matches(entry.expected),
            ).length;
            return (
              <li key={label} className="rounded-lg border p-2">
                <strong className="block text-sm">{label}</strong>
                <span className="text-muted-foreground text-xs">
                  {relevant.length
                    ? "当前口径通过 " + valid + " / " + relevant.length + " 条"
                    : "尚未添加用例"}
                </span>
              </li>
            );
          })}
        </ul>
        <p className="text-muted-foreground text-xs">
          结果对应复测账号的实时权限。请分别用授权账号和受限账号验收，角色或部门范围有调整时重新复测。
        </p>
      </section>
      <section className={box}>
        <h3 className="font-semibold">
          近 30 天问答诊断 · {stats.reduce((n, s) => n + s.count, 0)} 次
        </h3>
        <div className="bg-muted/30 flex flex-wrap gap-4 rounded-lg p-3 text-sm">
          <span>
            数据正确 <strong>{data.feedback?.good ?? 0}</strong>
          </span>
          <span>
            需要纠正 <strong>{data.feedback?.wrong ?? 0}</strong>
          </span>
          <span>
            建议别名 <strong>{data.feedback?.suggest ?? 0}</strong>
          </span>
        </div>
        {!stats.length && (
          <p className="text-muted-foreground">暂无业务问答记录</p>
        )}
        {stats.map((s) => (
          <div
            key={s.kind}
            className="grid gap-1 border-t pt-2 sm:grid-cols-[8rem_8rem_1fr]"
          >
            <span>
              {labels[s.kind]} · {s.count} 次
            </span>
            <span>平均 {s.ms} ms</span>
            <span className="text-muted-foreground">{s.hint}</span>
          </div>
        ))}
      </section>
      <section className={box}>
        <h3 className="font-semibold">待审建议 · {pending.length}</h3>
        <p className="text-muted-foreground text-xs">
          优先显示高频建议，每次最多 100
          条。仅批准能明确对应已有指标的业务用语。涉及数据或计算口径的纠正，请在来源与知识中处理。
        </p>
        <select
          aria-label="按复核负责人筛选"
          className={selectStyle}
          value={owner}
          onChange={(event) => filter(event.target.value)}
        >
          <option value="">全部待审建议</option>
          {Object.entries(ownerLabels).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
        {pending
          .filter((item) => !owner || item.owner === owner)
          .map((item) => (
            <Review
              key={item.id}
              catalog={catalog}
              run={run}
              busy={busy}
              item={item}
            />
          ))}
      </section>
      <section className={box}>
        <h3 className="font-semibold">已审核别名 · {terms.length}</h3>
        {terms.map((t) => (
          <div
            className="flex flex-wrap items-center justify-between gap-2 border-t pt-2"
            key={t.id}
          >
            <span>
              {t.alias} →{" "}
              {catalog.sources.find((s) => s.source_id === t.source_id)?.name} /{" "}
              {t.metric} · {t.active ? "使用中" : "已失效"}
            </span>
            <Button
              disabled={busy}
              size="sm"
              variant="outline"
              onClick={() => {
                if (window.confirm("确认撤回此别名？"))
                  void run(`quality/terms/${t.id}/remove`, "POST");
              }}
            >
              撤回
            </Button>
          </div>
        ))}
      </section>
      <section className={box}>
        <h3 className="font-semibold">
          我的质量用例 · 当前口径已测 {current.length} / {cases.length}，通过{" "}
          {passed.length}
        </h3>
        <p className="text-muted-foreground text-xs">
          手动复测时按您当前的授权实时取数。请使用脱敏问题。数字仅用于单一结果，按绝对误差比对。
        </p>
        <form
          className="grid items-end gap-2 sm:grid-cols-2"
          onSubmit={(e) => {
            e.preventDefault();
            const form = e.currentTarget;
            const body = Object.fromEntries(new FormData(form));
            void run("quality/cases", "POST", body).then((ok) => {
              if (ok) form.reset();
            });
          }}
        >
          <label className="sm:col-span-2">
            测试问题
            <Input
              name="question"
              required
              maxLength={300}
              placeholder="202601 人均收入"
            />
          </label>
          <label>
            预期结果
            <Input
              name="expected"
              required
              placeholder="数字、可回答、拒绝或澄清"
            />
          </label>
          <label>
            绝对误差
            <Input
              name="tolerance"
              required
              inputMode="decimal"
              defaultValue="0"
            />
          </label>
          <Button disabled={busy} type="submit" className="w-fit">
            添加用例
          </Button>
        </form>
        {cases.map((c) => (
          <article
            key={c.id}
            className="flex flex-wrap items-center justify-between gap-2 border-t pt-3"
          >
            <div className="min-w-0 space-y-1 break-all">
              <strong>{c.question}</strong>
              <p>
                预期 {c.expected}
                {c.tolerance !== "0" ? " ± " + c.tolerance : ""}
              </p>
              {c.last_result ? (
                <p
                  className={
                    c.last_result.passed && !c.last_result.stale
                      ? "text-muted-foreground"
                      : "text-destructive"
                  }
                >
                  {c.last_result.stale
                    ? "待复测 · 来源或指标口径已变更，或历史结果缺少版本记录"
                    : c.last_result.passed
                      ? "通过"
                      : "未通过"}{" "}
                  · {labels[c.last_result.outcome]} ·{" "}
                  {new Date(c.last_result.at).toLocaleString()}
                </p>
              ) : (
                <p>未复测</p>
              )}
            </div>
            <div className="flex gap-2">
              <Button
                size="sm"
                disabled={busy}
                onClick={() => void run(`quality/cases/${c.id}/run`, "POST")}
              >
                复测
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => {
                  if (window.confirm("确认删除这条用例？"))
                    void run(`quality/cases/${c.id}/remove`, "POST");
                }}
              >
                删除
              </Button>
            </div>
          </article>
        ))}
      </section>
    </div>
  );
}
