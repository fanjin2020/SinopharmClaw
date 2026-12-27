"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { SourcePath } from "@/core/api/business-routes";
import type {
  Knowledge,
  LearningProgress,
  Relation,
  Suggestions,
  BusinessMetric,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";
import {
  adoptFields,
  editFields,
  REVIEW_PAGE_SIZE,
  decision,
  hasMeaning,
  MAX_METRICS,
  missingColumns,
  removeMetric,
} from "@/core/organization/knowledge-review";

export type ReviewNotes = {
  instruction: string;
  pages?: { columns: string[]; result: Suggestions }[];
  session?: {
    state: LearningState;
    progress: LearningProgress;
    revision: number;
    names: string[];
  };
};

type Batch = {
  position: number;
  columns: string[];
  status: string;
  fill_token?: string;
  result?: Suggestions & {
    usage?: { total_tokens?: number };
    fill_token?: string;
  };
};

type LearningState = {
  job: string;
  plan: {
    groups: string[];
    previous_job?: string;
    method?: string;
    review?: string[];
    metric_review?: string[];
  };
  batches: Batch[];
};

function missingKeys(batch: Batch) {
  return batch.columns.filter(
    (k) => !Object.hasOwn(batch.result?.fields ?? {}, k),
  );
}

export function LearningReview({
  draft,
  update,
  table,
  path,
  visible,
  review,
  setBatch,
  notes,
  setNotes,
  advice,
}: {
  draft: Knowledge;
  update: (next: Knowledge) => void;
  table: string;
  path: SourcePath;
  visible: string[];
  review: string[];
  setBatch: (controller: AbortController | null) => void;
  notes: ReviewNotes;
  setNotes: (notes: ReviewNotes) => void;
  advice?: Suggestions;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [progress, setProgress] = useState("");
  const [terms, setTerms] = useState<
    {
      target: string;
      revision: number;
      terms: string[];
      definition: string;
      unit: string;
      active: boolean;
      stamp: string;
    }[]
  >();
  const [semantic, setSemantic] = useState(false);
  const [includeProfileHints, setIncludeProfileHints] = useState(false);
  const [summary, setSummary] = useState<
    Record<
      string,
      {
        restricted: boolean;
        note?: string;
        null_rate?: number;
        distinct_rate?: number;
        month?: boolean;
        date_rate?: number;
        unique_candidate?: boolean;
        low_cardinality?: boolean;
        review_sign?: boolean;
        review_scale?: boolean;
        relation_candidate?: boolean;
        sample_size?: number;
        review_candidates?: { previous: string }[];
      }
    >
  >({});
  const active = draft.tables[table];
  if (!active) return null;
  const local = draft.insights?.tables[table];
  const candidate = advice ?? local;
  const selected = visible.filter((key) => active.fields[key]?.enabled);
  const items = draft.metrics ?? [];
  const proposed = (draft.insights?.relations ?? []).filter(
    (r) =>
      r.left === table &&
      visible.includes(r.column) &&
      !draft.relations.some(
        (old) =>
          old.left === r.left &&
          old.right === r.right &&
          old.column === r.column &&
          old.target === r.target,
      ),
  );
  const proposals = (candidate?.metrics ?? []).filter(
    (m) =>
      !!advice ||
      (m.field &&
        visible.includes(m.field) &&
        !(table === "payroll_records" && m.operation === "去重数")),
  );
  const names = new Set(items.map((m) => m.name));
  const eligible = proposals.filter((m) => {
    const field = active.fields[m.field ?? ""];
    if (
      !field ||
      field.sensitive ||
      candidate?.fields[m.field ?? ""]?.sensitive ||
      missingColumns(draft, m).length ||
      names.has(m.name)
    )
      return false;
    names.add(m.name);
    return true;
  });
  const adoptable = selected.filter(
    (key) => hasMeaning(candidate?.fields[key]) && !decision(draft, table, key),
  );

  // 请求成功可能只返回部分列。按实际返回记录进度，未返回项继续留在补学范围。
  const done = new Set(
    notes.pages?.flatMap((p) =>
      p.columns.filter((k) => Object.hasOwn(p.result.fields, k)),
    ),
  );
  const incomplete = review.filter(
    (k) => !done.has(k) && notes.pages?.some((p) => p.columns.includes(k)),
  );
  const remaining = review.filter((k) => !done.has(k));
  const session =
    notes.session?.revision === draft.revision ? notes.session : undefined;
  const last = session?.progress ?? draft.learning_progress?.[table];
  const enabled = Object.keys(active.fields).filter(
    (k) => active.fields[k]?.enabled,
  );
  const manual = enabled.filter((k) => decision(draft, table, k) === "manual");
  const awaiting =
    session || !last
      ? review.filter((k) => done.has(k)).length
      : last.suggested;
  const eligibleKeys = new Set(remaining);
  const fillable = (session?.state.batches ?? []).flatMap((b) =>
    b.result && b.fill_token
      ? missingKeys(b).filter((key) => eligibleKeys.has(key))
      : [],
  );
  // 仅用本地元数据匹配业务词。推荐需要确认，不自动选择敏感字段、公司键或忽略项。
  const goal = notes.instruction.toLowerCase();
  const suggested = Object.entries(active.fields)
    .filter(([k, f]) => {
      const hint = local?.fields[k];
      if (
        !goal ||
        f.enabled ||
        f.sensitive ||
        hint?.sensitive ||
        active.company_key === k ||
        decision(draft, table, k)
      )
        return false;
      return [k, f.label, f.aliases, hint?.label, hint?.aliases].some((name) =>
        name
          ?.split(/[,，、\s]+/)
          .some(
            (word) => word.length >= 2 && goal.includes(word.toLowerCase()),
          ),
      );
    })
    .map(([k]) => k);
  function recommend() {
    if (!suggested.length) {
      setError("未匹配到未选的业务字段，请补充具体业务词或直接勾选");
      return;
    }
    if (
      window.confirm(
        "仅更新草稿。确认勾选以下字段并启用本表？\n" + suggested.join("、"),
      )
    ) {
      update(
        editFields(
          draft,
          table,
          suggested.map((key) => ({ key, values: { enabled: true } })),
        ),
      );
      setError("");
    }
  }

  async function task(
    action: "recommend" | "profile" | "benchmark" | "learning-jobs",
    relation?: Relation,
    original?: LearningProgress,
    fill = false,
  ) {
    if (!active || busy) return;
    const columns =
      original?.columns ??
      (relation
        ? [relation.column]
        : action === "profile" || action === "benchmark"
          ? selected
          : action === "recommend"
            ? Object.keys(active.fields)
            : review);
    if (!columns.length) return;
    const cores =
      original?.cores ??
      [
        ...new Set(
          [
            active.company_key,
            active.dept_key,
            ...Object.keys(active.keys ?? {}),
            ...items.filter((m) => m.table === table).map((m) => m.time_key),
          ].filter((k): k is string => !!k && !!active.fields[k]?.enabled),
        ),
      ].slice(0, 4);
    const useHints = original?.include_profile_hints ?? includeProfileHints;
    const useSemantic = original?.semantic ?? semantic;
    if (
      action === "benchmark" &&
      !window.confirm(
        "将在已审批的外库按顺序重复读取所选列，最多 3 轮。发生超时或结果不完整时停止，不写入学习快照。确认此表允许性能测试？",
      )
    )
      return;
    if (
      action === "profile" &&
      !window.confirm(
        "将在获准的外库执行只读统计，读取预算 10 秒。有限窗口可能有偏差。保存汇总画像 30 天，不保存明细、不自动发布。确认当前表已获准统计？",
      )
    )
      return;
    const controller = new AbortController();
    setBusy(true);
    setBatch(controller);
    setError("");
    setProgress("");
    setSummary({});
    const input = {
      table,
      revision: draft.revision,
      columns,
      instruction: notes.instruction,
      names: original && session ? session.names : items.map((m) => m.name),
      cores,
      semantic: action === "learning-jobs" && useSemantic,
      ...(action === "learning-jobs" && useHints
        ? { include_profile_hints: true }
        : {}),
    };
    try {
      if (action === "benchmark") {
        const report = await directoryApi<{
          executed: number;
          success: number;
          skipped: number;
          failed: number;
          p95_ms: number | null;
          runs: {
            method?: string;
            ms?: number;
            observed_rows?: number | null;
          }[];
        }>(
          `${path}/profile-benchmark`,
          "POST",
          {
            table,
            revision: draft.revision,
            columns,
            consent: true,
            repeats: 3,
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        const durations = report.runs
          .map(
            (r, i) =>
              "第" +
              (i + 1) +
              "轮 " +
              (r.ms == null ? "失败" : r.ms + " ms") +
              "，观测行数 " +
              (r.observed_rows ?? "未知"),
          )
          .join(" / ");
        setProgress(
          "已执行 " +
            report.executed +
            " 轮，成功 " +
            report.success +
            "，未完成 " +
            report.failed +
            "，跳过 " +
            report.skipped +
            "。成功轮次 P95 " +
            (report.p95_ms == null ? "无数据" : report.p95_ms + " ms") +
            "。" +
            durations +
            "。观测行数为各列最小样本量，实际扫描量未知。",
        );
      } else if (action === "profile") {
        const response = await directoryApi<{
          fields: typeof summary;
          incomplete: boolean;
          method: "bounded" | "full";
        }>(
          `${path}/profile`,
          "POST",
          {
            table,
            revision: draft.revision,
            columns,
            consent: true,
            ...(relation && {
              parent_table: relation.right,
              parent_key: relation.target,
            }),
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setSummary(response.fields);
        const relationStatus = relation
          ? response.fields[relation.column]?.relation_candidate
          : undefined;
        setProgress(
          relation
            ? `${relation.column} → ${relation.right}.${relation.target} · ${relationStatus === undefined ? "现有统计无法验证此关联，请核对数据范围" : relationStatus ? "包含率达到候选阈值，请人工确认业务含义" : "包含率不足，请检查关联口径"}`
            : response.incomplete
              ? "仅完成部分统计，其余列请稍后核对。"
              : response.method === "bounded"
                ? "有限窗口统计，最多 5 万行。行顺序可能影响结果，不据此认定唯一键。"
                : "全表统计完成。年月和唯一键仍需另行确认。",
        );
      } else if (action === "recommend") {
        const result = await directoryApi<{
          semantic: boolean;
          suggestions: { key: string; reason: string }[];
        }>(`${path}/recommend`, "POST", input, controller.signal);
        if (controller.signal.aborted) return;
        setProgress(
          (result.semantic ? "语义与词典" : "本地词典，语义模型未加载") +
            " · " +
            (result.suggestions
              .map((s) => s.key + "（" + s.reason + "）")
              .join("、") || "没有可靠匹配"),
        );
      } else {
        const route = `${path}/learning-jobs` as const;
        let state =
          fill && session
            ? {
                ...session.state,
                batches: session.state.batches.map((b) => ({ ...b })),
              }
            : await directoryApi<LearningState>(
                route,
                "POST",
                original
                  ? { ...input, job: original.job, resume_snapshot: useHints }
                  : input,
                controller.signal,
              );
        if (controller.signal.aborted) return;
        const previousJob = state.plan.previous_job;
        const resume =
          !original &&
          !!previousJob &&
          !window.confirm(
            "画像提示已变化。点确定按最新画像重学受影响的批次，点取消继续原任务和原提示。两种方式均会在调用模型前再次确认。",
          );
        if (resume) {
          state = await directoryApi<LearningState>(
            route,
            "POST",
            { ...input, job: previousJob, resume_snapshot: true },
            controller.signal,
          );
        }
        if (controller.signal.aborted) return;
        const list = state.batches;
        const restore = () => {
          const ready = list.filter((b) => b.result);
          // 新任务已接管全部请求列，未执行的列也必须作废旧建议。手填值仍保存在草稿。
          const saved = new Set(list.flatMap((b) => b.columns));
          const keep = (notes.pages ?? [])
            .map((p) => ({
              ...p,
              columns: p.columns.filter((k) => !saved.has(k)),
            }))
            .filter((p) => p.columns.length);
          setNotes({
            ...notes,
            session: {
              revision: input.revision,
              names: input.names,
              state: { ...state, batches: list.map((b) => ({ ...b })) },
              progress: {
                job: state.job,
                table,
                columns,
                cores,
                semantic: useSemantic,
                include_profile_hints: useHints,
                has_instruction: !!input.instruction,
                total: list.length,
                completed: ready.length,
                suggested: ready.reduce(
                  (n, b) => n + b.columns.length - missingKeys(b).length,
                  0,
                ),
                missing: ready
                  .filter((b) => b.status === "done")
                  .flatMap(missingKeys).length,
                failed: list
                  .filter((b) => b.status === "review")
                  .flatMap(missingKeys).length,
              },
            },
            pages: [
              ...keep,
              ...ready.map((b) => ({ columns: b.columns, result: b.result! })),
            ],
          });
          setProgress(
            "任务 " +
              state.job.slice(0, 8) +
              (state.plan.method === "semantic"
                ? " · 本地语义分批"
                : " · 规则分批") +
              (state.plan.review?.length
                ? " · 核对跨批时间字段 " + state.plan.review.join("、")
                : "") +
              " · " +
              (state.plan.metric_review?.length
                ? "需补审指标 " + state.plan.metric_review.join("、") + " · "
                : "") +
              ready.length +
              "/" +
              list.length +
              " 批 · " +
              [...new Set(state.plan.groups)].join("、") +
              " · 已回报用量 " +
              (ready.every((b) => b.result?.usage?.total_tokens != null) &&
              ready.length
                ? ready.reduce(
                    (n, b) => n + (b.result?.usage?.total_tokens ?? 0),
                    0,
                  ) + " token"
                : "暂无完整记录"),
          );
        };
        if (!fill) restore();
        const requested = (b: Batch) =>
          missingKeys(b).filter((k) => eligibleKeys.has(k));
        const pending = list.filter((b) =>
          fill ? b.result && b.fill_token && requested(b).length : !b.result,
        );
        if (
          original &&
          !fill &&
          pending.some((b) => b.columns.some((k) => !review.includes(k)))
        ) {
          setError(
            "待执行批次的勾选或审核状态已变，已恢复建议，请核对学习范围。",
          );
          return;
        }
        if (
          !pending.length ||
          !window.confirm(
            (state.plan.metric_review?.length
              ? "有 " +
                state.plan.metric_review.length +
                " 项跨批或缺失依赖，完成后仍需复核。可取消并调整共享键。"
              : "") +
              (fill
                ? "只补原任务漏列 " +
                  fillable.length +
                  " 个，预计调用模型 " +
                  pending.length +
                  " 次。"
                : "将按上述分组调用模型 " + pending.length + " 批。") +
              "发送所选列名和类型、学习说明、指标名及共享键 " +
              (cores.join("、") || "无") +
              (useHints
                ? resume || original
                  ? "，以及原任务已冻结的非敏感粗粒度画像提示"
                  : "，以及当前版本已完成的非敏感粗粒度画像提示"
                : "") +
              "。建议保存在服务器，需手工采纳。确认继续？",
          )
        )
          return;
        for (const row of pending) {
          const retry = row.status !== "ready" && row.status !== "done";
          if (
            retry &&
            !window.confirm("上次请求是否计费尚不确定。确认重新请求此批次？")
          )
            break;
          try {
            row.result = await directoryApi<NonNullable<Batch["result"]>>(
              route,
              "POST",
              {
                ...input,
                job: state.job,
                resume_snapshot: resume || (!!original && useHints),
                position: row.position,
                retry,
                consent: true,
                ...(fill && {
                  fill_columns: requested(row),
                  fill_token: row.fill_token,
                }),
              },
              controller.signal,
            );
            row.status = "done";
            row.fill_token = row.result.fill_token ?? "";
          } catch (cause) {
            if (!controller.signal.aborted) {
              row.status = "review";
              // 失败可能已取得新租约，恢复任务后才能再次确认费用。
              row.fill_token = "";
              restore();
            }
            throw cause;
          }
          if (controller.signal.aborted) break;
          restore();
        }
      }
    } catch (exc) {
      setError(
        controller.signal.aborted
          ? "任务已暂停，已完成批次可恢复。"
          : exc instanceof Error
            ? exc.message
            : "操作失败，请检查权限。",
      );
    } finally {
      setBatch(null);
      setBusy(false);
    }
  }

  async function examine(all = false) {
    const keys = all ? remaining : selected;
    if (!keys.length || busy) return;
    if (
      all &&
      !window.confirm(
        "将跨页发送本表 " +
          keys.length +
          " 个已选待确认字段的元数据与学习说明，分 " +
          Math.ceil(keys.length / REVIEW_PAGE_SIZE) +
          " 批调用模型。已处理、手填和忽略项会跳过。确认继续？",
      )
    )
      return;
    const controller = new AbortController();
    setBatch(controller);
    setBusy(true);
    setError("");
    let pages = notes.pages ?? [];
    try {
      for (let i = 0; i < keys.length; i += REVIEW_PAGE_SIZE) {
        const columns = keys.slice(i, i + REVIEW_PAGE_SIZE);
        const result = await directoryApi<Suggestions>(
          `${path}/advice`,
          "POST",
          {
            revision: draft.revision,
            table,
            columns,
            instruction: notes.instruction,
            names: items.map((m) => m.name),
          },
          controller.signal,
        );
        if (controller.signal.aborted) break;
        // 成功一批即保留建议。重新分析单页时，只替换本页字段对应的建议。
        pages = pages
          .map((p) => ({
            ...p,
            columns: p.columns.filter((k) => !columns.includes(k)),
          }))
          .filter((p) => p.columns.length);
        pages.push({ columns, result });
        setNotes({ instruction: notes.instruction, pages });
      }
    } catch (e) {
      setError(
        controller.signal.aborted
          ? "已停止，已完成的建议仍在本页"
          : (e instanceof Error ? e.message : "生成建议失败") +
              (all ? "。可继续分析未完成的字段" : ""),
      );
    } finally {
      setBatch(null);
      setBusy(false);
    }
  }

  function toggle(m: BusinessMetric) {
    if (items.some((x) => x.name === m.name))
      update(removeMetric(draft, m.name));
    else if (items.length < MAX_METRICS)
      update({ ...draft, metrics: [...items, m] });
  }

  return (
    <section className="space-y-3 text-sm">
      <div className="bg-muted/20 space-y-3 rounded-xl border p-4">
        <div className="flex flex-wrap items-center gap-2">
          <strong>{advice ? "模型建议" : "本地推断"}</strong>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={async () => {
              try {
                setTerms(
                  await directoryApi<NonNullable<typeof terms>>(
                    `${path}/concepts`,
                  ),
                );
              } catch {
                setError("暂时无法读取当前来源的概念版本。");
              }
            }}
          >
            查看已审术语版本
          </Button>
          {terms && (
            <div className="max-h-52 w-full space-y-2 overflow-auto rounded-lg border p-3">
              <p>
                当前来源最近 300
                条版本。新发布的指标和别名在这里留档，使用权限仍由角色控制。
              </p>
              {!terms.length && <p>尚无版本记录。</p>}
              {terms.map((row) => (
                <p key={row.target + ":" + row.revision}>
                  <b>
                    {row.target} · V{row.revision} ·{" "}
                    {row.active ? "在用" : "历史"}
                  </b>
                  　{row.terms.slice(1).join("、")}　{row.definition}　
                  {row.unit}　{row.stamp}
                </p>
              ))}
              <Button
                variant="ghost"
                size="sm"
                onClick={() => setTerms(undefined)}
              >
                收起
              </Button>
            </div>
          )}
          <span className="text-muted-foreground text-xs">
            勾选决定分析范围，采纳只更新含义和敏感提示，修改后请保存草稿。
          </span>
        </div>
        <label className="grid gap-1.5">
          学习说明（可选）
          <Input
            aria-label="学习说明"
            value={notes.instruction}
            maxLength={600}
            disabled={busy}
            onChange={(e) => setNotes({ instruction: e.target.value })}
            placeholder="例如，每行是一个部门一个月的人工成本，金额单位为元。"
          />
        </label>
        <div className="space-y-1 rounded-lg border p-3 text-xs">
          <p>
            本表选中 {enabled.length} 列 · 已有人工解释 {manual.length} 列 ·
            建议待人工确认 {awaiting} 列
          </p>
          {last && (
            <>
              <p>
                {last.completed === last.total
                  ? last.total + " 批结束"
                  : last.completed + "/" + last.total + " 批结束"}
                ，{last.suggested}/{last.columns.length} 有建议 · 漏列{" "}
                {last.missing} · 失败 {last.failed}
              </p>
              {last.has_instruction && !notes.instruction && (
                <p>恢复时请重新填写原学习说明，系统不保存说明原文。</p>
              )}
              <Button
                size="sm"
                variant="outline"
                disabled={busy || (last.has_instruction && !notes.instruction)}
                onClick={() => void task("learning-jobs", undefined, last)}
              >
                恢复上次学习
              </Button>
              {!!fillable.length && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() =>
                    void task("learning-jobs", undefined, last, true)
                  }
                >
                  只补漏列（{fillable.length}）
                </Button>
              )}
            </>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            disabled={busy || !selected.length}
            onClick={() => void examine()}
          >
            {busy ? "分析中…" : "生成本页字段建议"}
          </Button>
          <span className="text-muted-foreground text-xs">
            单页分析仅发送本页已选 {selected.length}{" "}
            列的名称与类型、表名、指标名和学习说明。请勿填写真实记录或凭据。
          </span>
        </div>
        <details className="space-y-3">
          <summary className="cursor-pointer text-sm font-medium">
            高级学习操作
          </summary>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={busy || !goal.trim()}
              onClick={recommend}
            >
              按需求推荐字段
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={busy || !goal.trim()}
              onClick={() => void task("recommend")}
            >
              语义检索
            </Button>
            <label className="flex items-center gap-1 text-sm">
              <input
                type="checkbox"
                checked={semantic}
                disabled={busy}
                onChange={(e) => setSemantic(e.target.checked)}
              />
              本地语义分批（模型不可用时按规则）
            </label>
            <Button
              variant="outline"
              size="sm"
              disabled={busy || !review.length}
              onClick={() => void task("learning-jobs")}
            >
              按业务分批学习 / 恢复
            </Button>
            <label className="flex items-center gap-1 text-sm">
              <input
                type="checkbox"
                checked={includeProfileHints}
                disabled={busy}
                onChange={(e) => setIncludeProfileHints(e.target.checked)}
              />
              分批模型学习附带非敏感画像提示
            </label>
            <Button
              variant="outline"
              size="sm"
              disabled={busy || !selected.length || selected.length > 24}
              onClick={() => void task("profile")}
            >
              本页格式预览与画像
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={busy || !selected.length || selected.length > 24}
              onClick={() => void task("benchmark")}
            >
              只读性能测试
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={busy || !remaining.length}
              onClick={() => void examine(true)}
            >
              分析待确认字段（{remaining.length}）
            </Button>
            <span className="text-muted-foreground text-xs">
              {incomplete.length > 0 && (
                <span className="block text-amber-700">
                  尚未返回 {incomplete.length} 列（
                  {incomplete.slice(0, 8).join("、")}
                  {incomplete.length > 8 ? "等" : ""}），
                  {session ? "可按原任务补学。" : "可继续分析剩余列。"}
                </span>
              )}
              整表已分析 {done.size} 列。每批最多 {REVIEW_PAGE_SIZE}{" "}
              列，可停止、重试。修改说明会清空本次分析建议。
            </span>
          </div>
        </details>
        {progress && <p role="status">{progress}</p>}
        {Object.keys(summary).length > 0 && (
          <section
            aria-label="本页字段格式预览"
            className="space-y-2 rounded-lg border p-3"
          >
            <p className="font-medium">本页字段格式预览</p>
            <p className="text-muted-foreground text-xs">
              下列提示来自抽样汇总或全量汇总。格式示例为合成数据，单位需按业务定义核对。
            </p>
            <ul className="space-y-1">
              {Object.entries(summary).map(([key, item]) => (
                <li key={key} className="text-xs">
                  <strong>{key}</strong>
                  {" · "}
                  {item.restricted
                    ? (item.note ?? "未披露画像")
                    : [
                        item.sample_size != null &&
                          "统计 " + item.sample_size + " 行",
                        item.null_rate != null &&
                          "空值率 " + (item.null_rate * 100).toFixed(0) + "%",
                        item.distinct_rate != null &&
                          "基数比 " + item.distinct_rate,
                        item.month && "年月候选（合成示例：202601）",
                        !item.month &&
                          (item.date_rate ?? 0) >= 0.98 &&
                          "日期候选（合成示例：2026-01-01）",
                        item.review_scale && "数值量级需核对，画像无法判定单位",
                        item.unique_candidate && "候选唯一键",
                        item.low_cardinality && "低基数",
                        item.review_sign && "注意冲销",
                        item.review_candidates?.length &&
                          "疑似旧列（需人工核对） " +
                            item.review_candidates
                              .map((candidate) => candidate.previous)
                              .join("、"),
                        item.note,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                </li>
              ))}
            </ul>
          </section>
        )}
        {!selected.length && (
          <p className="text-xs">
            勾选下方本页字段后可生成建议，也可以直接填写业务含义和定义。
          </p>
        )}
        {error && (
          <p role="alert" className="text-destructive">
            {error}。已有草稿未改变。
          </p>
        )}
        {advice && (
          <div className="space-y-1">
            <p>
              收到 {Object.keys(advice.fields).length}{" "}
              条字段建议。分批任务可恢复，采纳仅更新草稿。
            </p>
            {advice.warnings?.map((w) => (
              <p key={w} className="text-muted-foreground text-xs">
                {w}
              </p>
            ))}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          {advice && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setNotes({ instruction: notes.instruction })}
            >
              切回本地推断
            </Button>
          )}
          {candidate && candidate.label !== active.label && (
            <Button
              size="sm"
              variant="outline"
              onClick={() =>
                update({
                  ...draft,
                  tables: {
                    ...draft.tables,
                    [table]: { ...active, label: candidate.label },
                  },
                })
              }
            >
              采用对象名 · {candidate.label}
            </Button>
          )}
          {candidate && (
            <Button
              size="sm"
              variant="outline"
              disabled={!adoptable.length}
              onClick={() =>
                update(
                  adoptFields(
                    draft,
                    table,
                    adoptable,
                    candidate,
                    advice ? "model" : "local",
                  ),
                )
              }
            >
              采纳本页已选且未编辑的建议（{adoptable.length}）
            </Button>
          )}
        </div>
      </div>
      {!!proposals.length && (
        <details open className="rounded-xl border p-3">
          <summary className="cursor-pointer font-medium">
            本页指标建议 · {proposals.length}
          </summary>
          <div className="my-2 flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={
                !eligible.length || items.length + eligible.length > MAX_METRICS
              }
              onClick={() =>
                update({ ...draft, metrics: [...items, ...eligible] })
              }
            >
              批量加入草稿（{eligible.length}）
            </Button>
            <span className="text-muted-foreground text-xs">
              批量仅加入已启用、非敏感的基础指标。移除后请核对依赖公式。
            </span>
          </div>
          {proposals.map((m, i) => {
            const included = items.some((x) => x.name === m.name);
            const missing = missingColumns(draft, m);
            return (
              <div
                key={m.name + i}
                className="flex flex-wrap items-center gap-2 border-t py-2"
              >
                <span className="min-w-0 flex-1 break-words">
                  {m.name} ·{" "}
                  {m.formula?.trim()
                    ? m.formula
                    : [m.field, m.operation, m.time_key]
                        .filter(Boolean)
                        .join(" · ")}
                  {m.filters?.map((x) => " · " + x.field + x.op + x.value)}
                  {!!missing.length && (
                    <small className="text-muted-foreground block">
                      请先启用 {missing.join("、")} 及所属表
                    </small>
                  )}
                </span>
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={(included ? "移除指标 " : "加入指标 ") + m.name}
                  disabled={
                    !included &&
                    (items.length >= MAX_METRICS || !!missing.length)
                  }
                  onClick={() => toggle(m)}
                >
                  {included ? "已加入 · 移除" : "加入指标"}
                </Button>
              </div>
            );
          })}
        </details>
      )}
      {proposed.map((r) => (
        <div
          className="flex flex-wrap items-center gap-2 rounded-lg border p-2"
          key={JSON.stringify(r)}
        >
          <span>
            {r.left}.{r.column} → {r.right}.{r.target} · 目标字段唯一
          </span>
          <Button
            size="sm"
            variant="outline"
            disabled={busy || !active.fields[r.column]?.enabled}
            onClick={() => void task("profile", r)}
          >
            核对关联画像
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() =>
              update({
                ...draft,
                relations: [...draft.relations, { ...r, enabled: false }],
              })
            }
          >
            加入关联待审
          </Button>
        </div>
      ))}
    </section>
  );
}
