"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/core/i18n/hooks";
import {
  sourcePath,
  knowledgePayload,
  type BusinessTable,
  type Knowledge,
  type Source,
  type EditorProps,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";
import {
  decision,
  displayName,
  editFields,
  publishBlocker,
  REVIEW_PAGE_SIZE,
} from "@/core/organization/knowledge-review";

import { FieldReview } from "./field-review";
import { describeImpact, type Impact } from "./impact";
import { LearningReview, type ReviewNotes } from "./learning-review";
import { MetricCenter } from "./metric-center";
import { RelationEditor } from "./relation-editor";
import { RuleCheck } from "./rule-check";

const style = "bg-background w-full min-w-0 rounded-md border p-2 text-sm";
type Tab = "fields" | "learning" | "relations" | "metrics" | "check";
type Filter = "all" | "enabled" | "ignored" | "review";

export function KnowledgeEditor({
  app,
  source,
  initial,
  refresh,
  close,
  startOnMetrics = false,
  initialMetric,
  onPublished,
  initialTab,
  onDirtyChange,
}: EditorProps & {
  source: Source;
  initial: Knowledge;
  close: () => void;
  startOnMetrics?: boolean;
  initialMetric?: string;
  onPublished?: () => void;
  initialTab?: "fields" | "relations" | "metrics";
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState(initial);
  const [table, select] = useState(
    initial.workspace?.table && initial.tables[initial.workspace.table]
      ? initial.workspace.table
      : (Object.keys(initial.tables ?? {})[0] ?? ""),
  );
  const [tab, setTab] = useState<Tab>(
    initialTab ?? (startOnMetrics ? "metrics" : "fields"),
  );
  const [term, search] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [page, go] = useState(0);
  const [pending, setPending] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [metricDirty, setMetricDirty] = useState(false);
  const [error, setError] = useState("");
  const [notice, notify] = useState("");
  const [memory, remember] = useState<Record<string, ReviewNotes>>({});
  const path = sourcePath(app.id, source.id);
  const [batch, setBatch] = useState<AbortController | null>(null);
  useEffect(() => () => batch?.abort(), [batch]);
  const [comparison, setComparison] = useState("");
  const unsaved = dirty || metricDirty || pending || !!batch;
  useEffect(() => {
    onDirtyChange?.(unsaved);
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      onDirtyChange?.(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [onDirtyChange, unsaved]);

  const active = draft.tables?.[table];
  if (!active)
    return (
      <div>
        <p>暂无可编辑草稿，请先学习数据源。</p>
        <Button onClick={close}>返回列表</Button>
      </div>
    );
  const fields = Object.entries(active.fields);
  const enabled = fields.filter(([, field]) => field.enabled).length;
  const ignored = fields.filter(
    ([key]) => decision(draft, table, key) === "ignored",
  ).length;
  const review = fields
    .filter(([key, f]) => f.enabled && !decision(draft, table, key))
    .map(([key]) => key);
  const chosenOnly = tab === "learning" && filter === "enabled";
  const list = fields.filter(([key, f]) => {
    const excluded = decision(draft, table, key) === "ignored";
    if (filter === "ignored" ? !excluded : excluded) return false;
    if (filter === "review" && (!f.enabled || decision(draft, table, key)))
      return false;
    if (filter === "enabled" && !f.enabled) return false;
    return [key, f.label, f.aliases, f.definition]
      .join(" ")
      .toLowerCase()
      .includes(term.trim().toLowerCase());
  });
  const pages = Math.max(1, Math.ceil(list.length / REVIEW_PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  const visible = list
    .slice(current * REVIEW_PAGE_SIZE, (current + 1) * REVIEW_PAGE_SIZE)
    .map(([key]) => key);
  const selected = visible.filter((key) => active.fields[key]?.enabled);
  const notes = memory[table] ?? { instruction: "" };
  const pieces =
    notes.pages?.filter((part) =>
      part.columns.some((k) => selected.includes(k)),
    ) ?? [];
  const advice = pieces.length
    ? {
        label: pieces[0]?.result.label ?? "",
        fields: Object.fromEntries(
          pieces.flatMap(({ result, columns }) =>
            Object.entries(result.fields).filter(
              ([key]) => columns.includes(key) && selected.includes(key),
            ),
          ),
        ),
        warnings: [
          ...new Set(pieces.flatMap(({ result }) => result.warnings ?? [])),
        ],
        metrics: pieces
          .flatMap(({ result, columns }) =>
            (result.metrics ?? []).filter(
              (m) => !m.field || columns.includes(m.field),
            ),
          )
          .filter((m) => !m.field || selected.includes(m.field)),
      }
    : undefined;
  const blocker = publishBlocker(draft, source.kind === "api");
  const issue = blocker?.message;
  const fieldCount = Object.values(draft.tables)
    .filter((entry) => entry.enabled)
    .reduce(
      (count, entry) =>
        count +
        Object.values(entry.fields).filter((field) => field.enabled).length,
      0,
    );
  const workflow: { tab: Tab; title: string; detail: string }[] = [
    {
      tab: "fields",
      title: "核对业务字段",
      detail: `${fieldCount} 个拟发布字段`,
    },
    {
      tab: "learning",
      title: "补充业务说明",
      detail: review.length
        ? `当前表 ${review.length} 列待复核`
        : "当前表无待复核的已选字段",
    },
    {
      tab: "relations",
      title: "核对权限路径",
      detail: `${draft.relations.filter((entry) => entry.enabled).length} 条已选关联`,
    },
    {
      tab: "metrics",
      title: "核对指标草稿",
      detail: `${draft.metrics?.length ?? 0} 个指标`,
    },
    {
      tab: "check",
      title: "试算后发布",
      detail: issue ? "先处理草稿待办" : "可进入试算，发布由服务端核验",
    },
  ];
  const tabs: [Tab, string][] = [
    ["fields", "字段字典"],
    ["learning", "智能学习"],
    ["relations", "表关联关系（" + draft.relations.length + "）"],
    ["metrics", "指标中心（" + (draft.metrics?.length ?? 0) + "）"],
    ["check", "试算与版本"],
  ];

  function update(next: Knowledge) {
    setDraft(next);
    setDirty(true);
    setError("");
    notify("");
  }
  function patch(next: Partial<BusinessTable>) {
    if (active)
      update({
        ...draft,
        tables: { ...draft.tables, [table]: { ...active, ...next } },
      });
  }
  function view(mode: Filter) {
    setFilter(mode);
    go(0);
  }
  function choose(name: string) {
    select(name);
    search("");
    setError("");
    notify("");
    const hasEnabled = Object.values(draft.tables[name]?.fields ?? {}).some(
      (f) => f.enabled,
    );
    view(tab === "learning" && hasEnabled ? "enabled" : "all");
  }
  function navigate(key: Tab) {
    if (metricDirty || key === tab) return;
    setTab(key);
    setError("");
    // 字典和学习共用当前批次。切到已选列表时按首个选中字段定位，避免分析错页。
    if (
      (tab === "fields" && key === "learning") ||
      (tab === "learning" && key === "fields")
    ) {
      if (key === "learning" && filter === "all" && enabled && !term.trim()) {
        const index = list
          .filter(([, f]) => f.enabled)
          .findIndex(([k]) => k === selected[0]);
        setFilter("enabled");
        go(index < 0 ? 0 : Math.floor(index / REVIEW_PAGE_SIZE));
      }
      return;
    }
    search("");
    view(key === "learning" && enabled > 0 ? "enabled" : "all");
  }

  async function publish(saveOnly = false) {
    if (metricDirty || pending || batch) return;
    if (!saveOnly && issue) {
      setError(issue);
      return;
    }
    setPending(true);
    setError("");
    notify("");
    const payload = knowledgePayload({
      ...draft,
      workspace: { table, decisions: draft.workspace?.decisions ?? {} },
    });
    try {
      let stamp: string | undefined;
      if (!saveOnly && source.published) {
        const info = await directoryApi<Impact>(
          path + "/impact",
          "POST",
          payload,
        );
        if (
          !window.confirm(
            describeImpact(info) +
              "\n变更已发布口径可能暂停相关查询。确认发布？",
          )
        )
          return;
        stamp = info.stamp;
      }
      const next = await directoryApi<Knowledge>(
        path + (saveOnly ? "/draft" : "/knowledge"),
        "PUT",
        stamp ? { ...payload, impact_stamp: stamp } : payload,
      );
      setComparison("");
      remember({});
      if (saveOnly) {
        // 以服务器返回的字典为准，同时兼容仅返回版本号的旧网关。
        setDraft(
          next.tables
            ? next
            : { ...draft, ...next, workspace: payload.workspace },
        );
        setDirty(false);
        notify(
          "草稿已保存 · 版本 " + next.revision + "。已发布的配置保持不变。",
        );
        await refresh();
      } else {
        setDirty(false);
        toast.success("字段字典已发布，请在角色管理中核对表和字段授权");
        await refresh();
        onPublished?.();
        close();
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "提交失败，请重试");
      if (e instanceof Error && "status" in e && e.status === 409) {
        try {
          const latest = await directoryApi<Knowledge>(path + "/knowledge");
          const changed = Object.keys({
            ...draft.tables,
            ...latest.tables,
          }).flatMap((name) => {
            const a = draft.tables[name],
              b = latest.tables[name];
            if (JSON.stringify(a) === JSON.stringify(b)) return [];
            const columns = Object.keys({ ...a?.fields, ...b?.fields }).filter(
              (k) =>
                JSON.stringify(a?.fields[k]) !== JSON.stringify(b?.fields[k]),
            );
            return [
              name +
                "（" +
                (columns.length
                  ? columns.slice(0, 10).join("、") +
                    " 等 " +
                    columns.length +
                    " 列"
                  : "表设置") +
                "）",
            ];
          });
          if (JSON.stringify(draft.metrics) !== JSON.stringify(latest.metrics))
            changed.push("指标");
          if (
            JSON.stringify(draft.relations) !== JSON.stringify(latest.relations)
          )
            changed.push("关联");
          setComparison(
            "服务器版本 " +
              latest.revision +
              "。与当前编辑内容不同的部分为 " +
              (changed.join("、") || "版本或审核记录") +
              "。已保留当前编辑内容，请核对后重新打开。",
          );
        } catch {
          setComparison(
            "当前编辑内容已保留。暂时无法获取服务器版本，请稍后重新核对。",
          );
        }
      }
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="min-w-0 space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant="outline"
          disabled={pending || !!batch}
          onClick={() => {
            if (
              !unsaved ||
              window.confirm("草稿有未保存的修改，确认放弃并返回？")
            )
              close();
          }}
        >
          {t.administration.navigation.backToList}
        </Button>
        <h2 className="font-semibold">{source.name}</h2>
        <a
          href="/handbook/SinopharmClaw-learning-review-zh.md"
          download="国药云智-智能学习训练与验收.md"
          className="text-muted-foreground hover:text-foreground text-xs underline underline-offset-4"
        >
          下载训练与验收手册
        </a>
        <span className="bg-muted rounded-full px-2 py-1 text-xs">
          版本 {draft.revision} ·{" "}
          {dirty || metricDirty
            ? "有未保存修改"
            : draft.saved_at
              ? "已保存草稿"
              : source.published
                ? "已发布"
                : "待审核"}
        </span>
        <span className="text-muted-foreground text-xs">
          {Object.keys(draft.tables).length} 张表 ·{" "}
          {Object.values(draft.tables).reduce(
            (n, t) => n + Object.keys(t.fields).length,
            0,
          )}{" "}
          个字段
          {draft.saved_at
            ? " · 上次保存 " + new Date(draft.saved_at).toLocaleString("zh-CN")
            : ""}
        </span>
      </div>
      {draft.changes && Object.keys(draft.changes).length > 0 && (
        <details
          open
          className="bg-muted/30 space-y-2 rounded-lg border p-3 text-sm"
        >
          <summary className="cursor-pointer font-medium">
            结构变动待复核
          </summary>
          <p>
            新增字段默认关闭。已发布的字段缺失、类型或唯一性变化会暂停发布，请复核依赖指标与角色授权。
          </p>
          {(["added", "removed", "changed"] as const).map((k) => {
            const items = draft.changes?.[k];
            return items?.length ? (
              <p key={k} className="max-h-32 overflow-y-auto break-all">
                <strong>
                  {
                    {
                      added: "新增",
                      removed: "缺失",
                      changed: "类型或唯一性变化",
                    }[k]
                  }{" "}
                  · {items.length}
                </strong>
                　{items.join("、")}
              </p>
            ) : null;
          })}
        </details>
      )}
      {source.kind === "api" && (
        <p className="text-muted-foreground text-xs">
          接口对应一张响应表，仅配置公司编码时不能查询局部部门数据。请选择允许使用的字段并添加指标，发布后在角色管理中按用途授权。
        </p>
      )}

      {comparison && (
        <p role="status" className="text-sm">
          {comparison}
        </p>
      )}
      {batch && (
        <Button variant="outline" onClick={() => batch.abort()}>
          停止分析，保留完成的建议
        </Button>
      )}
      <fieldset disabled={pending || !!batch} className="min-w-0 space-y-4">
        <section
          aria-label="上线检查清单"
          className="bg-muted/30 space-y-2 rounded-lg border p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-medium">上线检查清单</h3>
            {source.published && (
              <Link
                href="/workspace/admin/roles"
                aria-disabled={pending || !!batch}
                className="text-sm underline underline-offset-4"
                onClick={(event) => {
                  if (
                    pending ||
                    !!batch ||
                    (unsaved &&
                      !window.confirm(
                        "当前草稿尚未保存。确认离开并前往角色管理？",
                      ))
                  )
                    event.preventDefault();
                }}
              >
                前往角色管理复核授权
              </Link>
            )}
          </div>
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5">
            {workflow.map((step) => (
              <button
                type="button"
                key={step.tab}
                disabled={metricDirty}
                aria-current={tab === step.tab ? "step" : undefined}
                className="bg-background hover:border-primary focus-visible:ring-ring min-w-0 rounded-md border p-2 text-left focus-visible:ring-2 disabled:opacity-50"
                onClick={() => {
                  if (
                    blocker?.step === step.tab &&
                    blocker.table &&
                    blocker.table !== table
                  )
                    choose(blocker.table);
                  navigate(step.tab);
                }}
              >
                <span className="block text-sm font-medium">{step.title}</span>
                <span className="text-muted-foreground block text-xs">
                  {blocker?.step === step.tab ? "待处理 · " : ""}
                  {step.detail}
                </span>
              </button>
            ))}
          </div>
          {issue && <p className="text-muted-foreground text-xs">{issue}</p>}
        </section>
        <div className="flex flex-wrap gap-2">
          {tabs
            .filter(([key]) => source.kind !== "api" || key !== "relations")
            .map(([key, label]) => (
              <Button
                key={key}
                size="sm"
                variant={tab === key ? "default" : "outline"}
                aria-pressed={tab === key}
                disabled={metricDirty && tab !== key}
                onClick={() => navigate(key)}
              >
                {label}
              </Button>
            ))}
        </div>
        {(tab === "fields" || tab === "learning") && (
          <>
            <div className="bg-muted/25 space-y-3 rounded-xl border p-4 text-sm">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
                <label className="grid min-w-0 gap-1">
                  业务表
                  <select
                    className={style}
                    aria-label="业务表"
                    value={table}
                    onChange={(event) => choose(event.target.value)}
                  >
                    {Object.entries(draft.tables).map(([key, t]) => (
                      <option key={key} value={key}>
                        {displayName(key, t.label)}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  业务名称
                  <Input
                    maxLength={100}
                    value={active.label}
                    onChange={(e) => patch({ label: e.target.value })}
                  />
                </label>
                <label className="flex flex-col gap-1">
                  公司过滤字段
                  <select
                    className={style}
                    disabled={source.kind === "api"}
                    value={active.company_key}
                    onChange={(e) =>
                      patch({
                        company_key: e.target.value,
                        dept_key: "",
                        dept_map: {},
                        mode: Object.keys(source.company_map ?? {}).length
                          ? "code"
                          : active.mode,
                      })
                    }
                  >
                    <option value="">沿已确认的关联查找公司</option>
                    {Object.keys(active.fields).map((key) => (
                      <option value={key} key={key}>
                        {displayName(key, active.fields[key]?.label)}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex flex-col gap-1">
                  与组织表匹配
                  <select
                    className={style}
                    value={active.mode}
                    disabled={
                      !active.company_key ||
                      source.kind === "api" ||
                      !!Object.keys(source.company_map ?? {}).length
                    }
                    onChange={(e) =>
                      patch({
                        mode: e.target.value === "id" ? "id" : "code",
                        dept_key: "",
                        dept_map: {},
                      })
                    }
                  >
                    <option value="code">公司编码</option>
                    <option value="id">公司内部 ID</option>
                  </select>
                </label>
              </div>
              {source.kind === "database" &&
                source.connection !== "system-hr" &&
                active.company_key &&
                active.mode === "code" && (
                  <details className="space-y-2 rounded-xl border p-3">
                    <summary className="cursor-pointer">
                      部门级过滤 ·{" "}
                      {active.dept_key?.trim().length
                        ? active.dept_key
                        : "未配置，局部部门账号不可查"}
                    </summary>
                    <label>
                      本表部门编码
                      <select
                        className={style}
                        value={active.dept_key ?? ""}
                        onChange={(e) =>
                          patch({ dept_key: e.target.value, dept_map: {} })
                        }
                      >
                        <option value="">仅公司级</option>
                        {Object.keys(active.fields)
                          .filter((k) => k !== active.company_key)
                          .map((k) => (
                            <option key={k} value={k}>
                              {k} · {active.fields[k]?.label}
                            </option>
                          ))}
                      </select>
                    </label>
                    {active.dept_key && (
                      <label className="grid gap-1">
                        异构映射（每行填写平台部门主键=来源部门编码，留空按部门编码直接匹配）
                        <textarea
                          key={table + active.dept_key}
                          className={style}
                          defaultValue={Object.entries(active.dept_map ?? {})
                            .map(([k, v]) => k + "=" + v)
                            .join("\n")}
                          onChange={(e) => {
                            const pairs = e.target.value
                              .split(/\r?\n/)
                              .filter((x) => x.trim())
                              .map((x) => x.split("=").map((k) => k.trim()));
                            const invalid =
                              pairs.some(
                                (x) => x.length !== 2 || !x[0] || !x[1],
                              ) ||
                              new Set(pairs.map((x) => x[0])).size !==
                                pairs.length;
                            e.target.setCustomValidity(
                              invalid ? "请核对映射格式与重复项" : "",
                            );
                            patch({
                              dept_map: invalid
                                ? { "": "" }
                                : Object.fromEntries(pairs),
                            });
                          }}
                        />
                      </label>
                    )}
                    <p className="text-muted-foreground text-xs">
                      只使用已审核的公司与部门组合。缺少映射或同公司内重码时停止查询。变更后请重新发布并复核角色。
                    </p>
                  </details>
                )}
              <div className="flex flex-wrap gap-4">
                <label className="font-medium">
                  <input
                    type="checkbox"
                    checked={active.enabled}
                    onChange={(e) => patch({ enabled: e.target.checked })}
                  />{" "}
                  启用此表
                </label>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Input
                className="w-full max-w-xs"
                aria-label="搜索字段"
                placeholder="搜索字段、含义、定义或别名"
                value={term}
                onChange={(e) => {
                  search(e.target.value);
                  go(0);
                }}
              />
              {(["all", "enabled", "review", "ignored"] as const).map(
                (mode) => (
                  <Button
                    size="sm"
                    variant={mode === filter ? "secondary" : "ghost"}
                    key={mode}
                    aria-pressed={filter === mode}
                    onClick={() => view(mode)}
                  >
                    {
                      {
                        all: "全部字段",
                        enabled: "已选择",
                        review: "待确认",
                        ignored: "已忽略",
                      }[mode]
                    }
                    （
                    {mode === "all"
                      ? fields.length - ignored
                      : mode === "enabled"
                        ? enabled
                        : mode === "review"
                          ? review.length
                          : ignored}
                    ）
                  </Button>
                ),
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {filter !== "ignored" && (
                <>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={
                      !visible.length || selected.length === visible.length
                    }
                    onClick={() =>
                      update(
                        editFields(
                          draft,
                          table,
                          visible.map((key) => ({
                            key,
                            values: { enabled: true },
                          })),
                        ),
                      )
                    }
                  >
                    选择本页
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={!selected.length}
                    onClick={() =>
                      update(
                        editFields(
                          draft,
                          table,
                          selected.map((key) => ({
                            key,
                            values: { enabled: false },
                          })),
                        ),
                      )
                    }
                  >
                    取消本页选择
                  </Button>
                </>
              )}
              <span className="text-muted-foreground">
                本表已选 {enabled} / {fields.length} ·{" "}
                {active.enabled ? "表已启用" : "表未启用"}
              </span>
              {chosenOnly && <span>仅显示已选字段</span>}
              {pages > 1 && (
                <div className="ml-auto flex items-center gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={!current}
                    onClick={() => go(current - 1)}
                  >
                    上一页
                  </Button>
                  {current + 1} / {pages}
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={current + 1 === pages}
                    onClick={() => go(current + 1)}
                  >
                    下一页
                  </Button>
                </div>
              )}
            </div>
            {filter === "ignored" ? (
              <p className="text-muted-foreground text-xs">
                忽略仅从业务候选中隐藏并取消勾选，仍保留原始列及技术关联。恢复后须重新勾选。
              </p>
            ) : (
              <LearningReview
                key={JSON.stringify([table, current, filter, term])}
                draft={draft}
                update={update}
                table={table}
                path={path}
                visible={visible}
                review={review}
                setBatch={setBatch}
                notes={notes}
                advice={advice}
                setNotes={(next) =>
                  remember((old) => ({ ...old, [table]: next }))
                }
              />
            )}
            <FieldReview
              draft={draft}
              table={table}
              update={update}
              visible={visible}
              learning={filter !== "ignored"}
              advice={advice}
            />
          </>
        )}
        {tab === "relations" && (
          <RelationEditor
            key={table}
            draft={draft}
            table={table}
            select={choose}
            update={update}
          />
        )}
        {tab === "metrics" && (
          <MetricCenter
            initialMetric={initialMetric}
            draft={draft}
            table={table}
            update={update}
            system={source.connection === "system-hr"}
            dirty={metricDirty}
            setDirty={setMetricDirty}
            studioSource={
              source.published && source.kind !== "web"
                ? { app: app.id, source: source.id }
                : undefined
            }
          />
        )}
        {tab === "check" && (
          <RuleCheck
            draft={draft}
            path={path}
            published={source.published}
            update={update}
          />
        )}
      </fieldset>
      <div className="bg-background sticky bottom-0 z-10 space-y-2 border-t py-3 text-sm break-words">
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        {notice && (
          <p role="status" className="text-teal-700 dark:text-teal-300">
            {notice}
          </p>
        )}
        {metricDirty && (
          <p role="status">
            指标表单尚未提交，请先点「加入草稿」或「更新草稿」，也可放弃本次编辑。
          </p>
        )}
        {!error && !metricDirty && issue && (
          <p className="text-xs text-amber-700 dark:text-amber-300">
            发布前待处理 · {issue}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-muted-foreground mr-auto text-xs">
            {Object.values(draft.tables).filter((t) => t.enabled).length}{" "}
            张已启用表 ·{" "}
            {Object.values(draft.tables).reduce(
              (n, t) =>
                n +
                (t.enabled
                  ? Object.values(t.fields).filter((f) => f.enabled).length
                  : 0),
              0,
            )}{" "}
            个发布字段 · {draft.metrics?.length ?? 0} 个指标
          </span>
          <Button
            variant="outline"
            disabled={pending || metricDirty || !!batch}
            onClick={() => void publish(true)}
          >
            保存草稿
          </Button>
          <Button
            disabled={pending || metricDirty || !!batch}
            onClick={() => void publish()}
          >
            确认并发布
          </Button>
        </div>
      </div>
    </div>
  );
}
