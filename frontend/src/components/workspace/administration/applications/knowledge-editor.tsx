"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/core/i18n/hooks";
import {
  sourcePath,
  knowledgePayload,
  type BusinessField,
  type BusinessTable,
  type Knowledge,
  type Relation,
  type Source,
  type EditorProps,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

import { LearningReview } from "./learning-review";
import { MetricCenter } from "./metric-center";
import { RelationMap } from "./relation-map";
import { RuleCheck } from "./rule-check";

const style = "bg-background min-w-0 rounded-md border p-2 text-sm";
export function KnowledgeEditor({
  app,
  source,
  initial,
  refresh,
  close,
  startOnMetrics = false,
  initialTab,
}: EditorProps & {
  source: Source;
  initial: Knowledge;
  close: () => void;
  startOnMetrics?: boolean;
  initialTab?: "fields" | "relations" | "metrics";
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState(initial);
  const [table, select] = useState(Object.keys(initial.tables)[0] ?? "");
  const [term, filter] = useState("");
  const [tab, setTab] = useState<
    "fields" | "relations" | "learning" | "metrics" | "check"
  >(initialTab ?? (startOnMetrics ? "metrics" : "fields"));
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [created, setCreated] = useState<Relation>({
    left: table,
    column: "",
    right: "",
    target: "",
    enabled: false,
  });
  const [page, go] = useState(0);
  const active = draft.tables[table];
  if (!active) return <p>请重新学习数据源。</p>;
  function patch(next: Partial<BusinessTable>) {
    if (!active) return;
    setDraft({
      ...draft,
      tables: { ...draft.tables, [table]: { ...active, ...next } },
    });
  }
  function field(key: string, x: BusinessField, next: Partial<BusinessField>) {
    patch({ fields: { ...active?.fields, [key]: { ...x, ...next } } });
  }
  const path = sourcePath(app.id, source.id);
  async function publish(saveOnly = false) {
    setPending(true);
    setError("");
    try {
      const next = await directoryApi<{ revision: number }>(
        path + (saveOnly ? "/draft" : "/knowledge"),
        "PUT",
        knowledgePayload(draft),
      );
      if (saveOnly) {
        setDraft((old) => ({
          ...old,
          revision: next.revision,
          saved_at: new Date().toISOString(),
        }));
        toast.success("草稿已保存，当前线上口径保持不变");
        return;
      }
      await refresh();
      toast.success("字段字典已发布，请在角色管理中分配业务表");
      close();
    } catch (e) {
      setError(e instanceof Error ? e.message : "无法发布");
    } finally {
      setPending(false);
    }
  }
  const tables = Object.keys(draft.tables);
  const fields = Object.entries(active.fields);
  const list = fields.filter(([k, x]) =>
    (k + x.label + x.aliases).toLowerCase().includes(term.toLowerCase()),
  );
  const pageSize = 25;
  const pageCount = Math.max(1, Math.ceil(list.length / pageSize));
  const current = Math.min(page, pageCount - 1);
  function options(keys: string[]) {
    return keys.map((k) => (
      <option key={k} value={k}>
        {k}
      </option>
    ));
  }
  function add() {
    setDraft({ ...draft, relations: [...draft.relations, created] });
    setCreated({ ...created, column: "", target: "" });
  }
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" onClick={close}>
          {t.administration.navigation.backToList}
        </Button>
        <h2 className="font-semibold">{source.name}</h2>
        <span className="bg-muted rounded-full px-2 py-1 text-xs">
          版本 {draft.revision}
          {draft.saved_at ? " · 含待审草稿" : ""}
        </span>
        <span className="text-muted-foreground text-xs">
          {tables.length} 张表 ·{" "}
          {Object.values(draft.tables).reduce(
            (n, t) => n + Object.keys(t.fields).length,
            0,
          )}{" "}
          个字段 · {new Date(draft.scanned_at).toLocaleString("zh-CN")}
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
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant={tab === "learning" ? "default" : "outline"}
          onClick={() => setTab("learning")}
        >
          智能学习
        </Button>
        <Button
          size="sm"
          variant={tab === "fields" ? "default" : "outline"}
          onClick={() => setTab("fields")}
        >
          字段字典
        </Button>
        {source.kind !== "api" && (
          <Button
            size="sm"
            variant={tab === "relations" ? "default" : "outline"}
            onClick={() => setTab("relations")}
          >
            表关联关系（{draft.relations.length}）
          </Button>
        )}
        <Button
          size="sm"
          variant={tab === "metrics" ? "default" : "outline"}
          onClick={() => setTab("metrics")}
        >
          指标中心（{draft.metrics?.length ?? 0}）
        </Button>
        <Button
          size="sm"
          variant={tab === "check" ? "default" : "outline"}
          onClick={() => setTab("check")}
        >
          试算与版本
        </Button>
      </div>
      {tab === "learning" ? (
        <LearningReview
          key={table}
          draft={draft}
          update={setDraft}
          table={table}
          select={select}
          path={path}
        />
      ) : tab === "metrics" ? (
        <MetricCenter
          draft={draft}
          update={setDraft}
          table={table}
          system={source.connection === "system-hr"}
        />
      ) : tab === "check" ? (
        <RuleCheck
          draft={draft}
          update={setDraft}
          path={path}
          published={source.published}
        />
      ) : tab === "fields" ? (
        <>
          <div className="bg-muted/30 space-y-3 rounded-xl border p-4 text-sm">
            <div className="grid gap-3 md:grid-cols-2">
              <label className="flex flex-col gap-1">
                业务表
                <select
                  className={style}
                  value={table}
                  onChange={(e) => {
                    select(e.target.value);
                    go(0);
                    filter("");
                  }}
                >
                  {options(tables)}
                </select>
              </label>
              <label>
                业务名称
                <Input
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
                  onChange={(e) => patch({ company_key: e.target.value })}
                >
                  <option value="">沿已确认的关联查找公司</option>
                  {options(Object.keys(active.fields))}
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
                    patch({ mode: e.target.value === "id" ? "id" : "code" })
                  }
                >
                  <option value="code">公司编码</option>
                  <option value="id">公司内部 ID</option>
                </select>
              </label>
            </div>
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
          <div className="flex items-center justify-between gap-3">
            <Input
              placeholder="搜索字段、含义或别名"
              className="max-w-sm"
              value={term}
              onChange={(e) => {
                filter(e.target.value);
                go(0);
              }}
            />
            <span className="text-muted-foreground text-xs">
              已确认 {fields.filter(([, x]) => x.enabled).length} /{" "}
              {fields.length}
            </span>
          </div>
          <div className="overflow-x-auto rounded-xl border">
            <table className="w-full min-w-[620px] text-left text-sm">
              <thead className="bg-muted/60">
                <tr>
                  {[
                    "启用",
                    "原字段 / 类型",
                    "业务含义",
                    "问答别名（逗号分隔）",
                    "指标口径与披露规则",
                  ].map((t) => (
                    <th key={t} className="p-2 font-medium">
                      {t}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {list
                  .slice(current * pageSize, (current + 1) * pageSize)
                  .map(([k, x]) => (
                    <tr className="border-t [&>td]:p-2" key={k}>
                      <td>
                        <input
                          type="checkbox"
                          aria-label={"启用 " + k}
                          checked={x.enabled}
                          onChange={(e) =>
                            field(k, x, { enabled: e.target.checked })
                          }
                        />
                      </td>
                      <td>
                        {k}
                        <small className="text-muted-foreground block">
                          {x.type}
                          {x.unique ? " · 唯一键" : ""}
                        </small>
                      </td>
                      <td>
                        <Input
                          aria-label={k + " 含义"}
                          value={x.label}
                          onChange={(e) =>
                            field(k, x, { label: e.target.value })
                          }
                        />
                      </td>
                      <td>
                        <Input
                          aria-label={k + " 别名"}
                          value={x.aliases}
                          onChange={(e) =>
                            field(k, x, { aliases: e.target.value })
                          }
                        />
                      </td>
                      <td>
                        <details className="min-w-40">
                          <summary className="cursor-pointer">
                            {x.calculation ?? "自动"} ·{" "}
                            {x.sensitive ? "敏感" : "普通"}
                          </summary>
                          <div className="mt-2 grid min-w-60 gap-2 text-xs">
                            <label>
                              统计口径
                              <select
                                className="bg-background w-full rounded border p-1"
                                value={x.calculation ?? "自动"}
                                onChange={(e) =>
                                  field(k, x, { calculation: e.target.value })
                                }
                              >
                                {options([
                                  "自动",
                                  "记录数",
                                  "非空数",
                                  "去重数",
                                  "合计",
                                  "平均值",
                                  "分布",
                                  "最大值",
                                  "最小值",
                                ])}
                              </select>
                            </label>
                            {(
                              [
                                "definition",
                                "unit",
                                "owner",
                                "grain",
                                "example",
                              ] as const
                            ).map((attr) => (
                              <label key={attr}>
                                {
                                  {
                                    definition: "业务定义",
                                    unit: "单位",
                                    owner: "负责人",
                                    grain: "统计粒度",
                                    example: "标准问题样例",
                                  }[attr]
                                }
                                <Input
                                  value={x[attr] ?? ""}
                                  onChange={(e) =>
                                    field(k, x, { [attr]: e.target.value })
                                  }
                                />
                              </label>
                            ))}
                            <label>
                              时间字段
                              <select
                                value={x.time_key ?? ""}
                                className="bg-background w-full rounded border p-1"
                                onChange={(e) =>
                                  field(k, x, { time_key: e.target.value })
                                }
                              >
                                <option value="">未指定</option>
                                {options(Object.keys(active.fields))}
                              </select>
                            </label>
                            <label>
                              <input
                                type="checkbox"
                                checked={x.sensitive ?? false}
                                onChange={(e) =>
                                  field(k, x, {
                                    sensitive: e.target.checked,
                                    minimum: e.target.checked
                                      ? Math.max(2, x.minimum ?? 5)
                                      : x.minimum,
                                  })
                                }
                              />{" "}
                              敏感指标
                            </label>
                            <label>
                              最小样本量
                              <Input
                                type="number"
                                min={x.sensitive ? 2 : 1}
                                max={10000}
                                value={x.minimum ?? 1}
                                onChange={(e) =>
                                  field(k, x, {
                                    minimum: Number(e.target.value),
                                  })
                                }
                              />
                            </label>
                          </div>
                        </details>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center justify-end gap-3 text-xs">
            <Button
              variant="outline"
              size="sm"
              disabled={current === 0}
              onClick={() => go(current - 1)}
            >
              上一页
            </Button>
            {current + 1} / {pageCount}
            <Button
              variant="outline"
              size="sm"
              disabled={current + 1 === pageCount}
              onClick={() => go(current + 1)}
            >
              下一页
            </Button>
          </div>
        </>
      ) : (
        <>
          <RelationMap draft={draft} initial={table} />
          {draft.relations.map((r, i) => (
            <div
              className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm"
              key={i}
            >
              <label className="flex flex-1 items-center gap-3 break-all">
                <input
                  type="checkbox"
                  checked={r.enabled}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      relations: draft.relations.map((item, j) =>
                        j === i ? { ...item, enabled: e.target.checked } : item,
                      ),
                    })
                  }
                />
                {r.left}.{r.column} → {r.right}.{r.target}
                <span className="text-muted-foreground text-xs">
                  {r.origin === "foreign"
                    ? "数据库外键"
                    : r.origin === "suggested"
                      ? "同名唯一键"
                      : r.origin === "semantic"
                        ? "语义候选"
                        : "人工确认"}
                </span>
              </label>
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  setDraft({
                    ...draft,
                    relations: draft.relations.filter((_, j) => i !== j),
                  })
                }
              >
                移除
              </Button>
            </div>
          ))}
          <div className="grid gap-2 rounded-lg border p-3 md:grid-cols-2">
            <select
              className={style}
              aria-label="来源表"
              value={created.left}
              onChange={(e) =>
                setCreated({ ...created, left: e.target.value, column: "" })
              }
            >
              {options(tables)}
            </select>
            <select
              className={style}
              aria-label="关联字段"
              value={created.column}
              onChange={(e) =>
                setCreated({ ...created, column: e.target.value })
              }
            >
              <option value="">选择关联字段</option>
              {options(Object.keys(draft.tables[created.left]?.fields ?? {}))}
            </select>
            <select
              className={style}
              aria-label="关联表"
              value={created.right}
              onChange={(e) =>
                setCreated({ ...created, right: e.target.value, target: "" })
              }
            >
              <option value="">选择被关联的表</option>
              {options(tables)}
            </select>
            <select
              className={style}
              aria-label="唯一键"
              value={created.target}
              onChange={(e) =>
                setCreated({ ...created, target: e.target.value })
              }
            >
              <option value="">选择唯一键</option>
              {options(
                Object.entries(draft.tables[created.right]?.fields ?? {})
                  .filter(([, x]) => x.unique)
                  .map(([k]) => k),
              )}
            </select>
            <Button
              variant="outline"
              disabled={!created.column || !created.target}
              onClick={add}
            >
              添加候选关联
            </Button>
          </div>
        </>
      )}
      <div className="bg-background sticky bottom-0 space-y-2 border-t py-3">
        {error && (
          <p className="text-destructive text-sm" role="alert">
            {error}
          </p>
        )}
        <div className="flex items-center justify-between gap-3">
          <p className="text-muted-foreground text-xs">
            审核本来源的字段、公司路径与 {draft.metrics?.length ?? 0}{" "}
            个指标。发布后仍受角色与部门范围限制。
          </p>
          <Button
            variant="outline"
            disabled={pending}
            onClick={() => void publish(true)}
          >
            保存草稿
          </Button>
          <Button disabled={pending} onClick={() => void publish()}>
            确认并发布
          </Button>
        </div>
      </div>
    </div>
  );
}
