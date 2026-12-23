"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { withAdminScope } from "@/core/organization/admin-links";
import type {
  BusinessMetric,
  Knowledge,
} from "@/core/organization/applications";
import {
  displayName,
  MAX_METRICS,
  missingColumns,
  removeMetric,
} from "@/core/organization/knowledge-review";

import { EnterpriseGlossary, GlossaryRulesForm } from "./enterprise-glossary";
import { GlossaryWarnings } from "./glossary-reference";

const style = "bg-background block w-full rounded-md border p-2 text-sm";
const knownUnits = [
  "分",
  "元",
  "万元",
  "亿元",
  "美元",
  "万美元",
  "人",
  "人次",
  "笔",
  "单",
  "比例",
  "%",
  "元/人",
  "万元/人",
  "美元/人",
];
const defaultAggregation: NonNullable<BusinessMetric["aggregation"]> = {
  time: "禁止",
  organization: "禁止",
  organization_basis: "",
};
function options(entries: string[]) {
  return entries.map((k) => (
    <option key={k} value={k}>
      {k}
    </option>
  ));
}

export function MetricCenter({
  draft,
  update,
  table,
  system,
  dirty,
  setDirty,
  studioSource,
  initialMetric,
}: {
  draft: Knowledge;
  update: (next: Knowledge) => void;
  table: string;
  system: boolean;
  dirty: boolean;
  setDirty: (value: boolean) => void;
  studioSource?: { app: string; source: string };
  initialMetric?: string;
}) {
  const items = draft.metrics ?? [];
  const published = new Set(
    draft.editions?.[0]?.metrics.map((metric) => metric.name) ?? [],
  );
  function base(key: string): BusinessMetric {
    const t = draft.tables[key];
    // 多列时由管理员明确选择，避免按物理顺序把年月、流水号等数值列当成金额。
    const choices = t?.enabled
      ? Object.keys(t.fields).filter((k) => t.fields[k]?.enabled)
      : [];
    const col = choices.length === 1 ? (choices[0] ?? "") : "";
    const f = t?.fields[col];
    return {
      name: "",
      table: key,
      field: col,
      operation: f?.numeric ? "合计" : "去重数",
      time_key: f?.time_key,
    };
  }
  const [form, set] = useState(() => base(table));
  const activeForm = useRef<BusinessMetric>(null);
  useEffect(() => {
    activeForm.current = form;
    return () => {
      activeForm.current = null;
    };
  }, [form]);
  const [editing, edit] = useState<number>();
  const [error, fail] = useState("");
  const [term, search] = useState(initialMetric ?? "");
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  const composite = !form.table;
  const active = draft.tables[form.table ?? ""];
  function patch(next: Partial<BusinessMetric>) {
    setDirty(true);
    set({ ...form, ...next });
  }
  function reset() {
    setDirty(false);
    edit(undefined);
    set(base(table));
    fail("");
  }
  function columns() {
    return Object.entries(active?.fields ?? {})
      .filter(
        ([k, f]) =>
          f.enabled ||
          form.field === k ||
          form.time_key === k ||
          form.filters?.some((c) => c.field === k),
      )
      .map(([k, f]) => (
        <option value={k} key={k} disabled={!f.enabled}>
          {displayName(k, f.label)}
          {f.enabled ? "" : "（未启用）"}
        </option>
      ));
  }
  function commit() {
    const name = form.name.trim();
    if (!name || items.some((m, i) => i !== editing && m.name === name))
      return fail("请填写不重复的指标名称");
    if (
      form.units &&
      ![form.unit, form.units.storage, form.units.display].every(
        (unit) => unit && knownUnits.includes(unit),
      )
    )
      return fail("请选择存储、计算和展示单位");
    if (composite && !form.formula?.trim())
      return fail("请填写公式或引用已定义的指标");
    if (
      !composite &&
      (!form.field || form.filters?.some((c) => !c.field || !c.value.trim()))
    )
      return fail("请补全字段和条件");
    if (editing === undefined && items.length >= MAX_METRICS)
      return fail("单个来源最多 256 个指标，请先移除不需要的指标");
    const missing = missingColumns(draft, form);
    if (missing.length)
      return fail("请先在字段字典启用业务表和字段 " + missing.join("、"));
    const next = { ...form, name };
    update({
      ...draft,
      metrics:
        editing === undefined
          ? [...items, next]
          : items.map((m, i) => (i === editing ? next : m)),
    });
    reset();
  }
  const [numerator, setNumerator] = useState("");
  const [denominator, setDenominator] = useState("");
  const referenceNames = items
    .filter((_, index) => index !== editing)
    .map((item) => item.name);
  const conditions = form.filters ?? [];
  return (
    <section className="grid gap-4 text-sm xl:grid-cols-[minmax(260px,2fr)_3fr]">
      <div className="space-y-3 rounded-xl border p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <strong>指标目录 · {items.length}</strong>
          <Button size="sm" variant="outline" disabled={dirty} onClick={reset}>
            新增指标
          </Button>
        </div>
        <Input
          placeholder="搜索名称、别名或口径"
          value={term}
          onChange={(e) => search(e.target.value)}
        />
        {!items.length && (
          <p className="text-muted-foreground">
            先创建合计、去重人数等基础指标，再组合成比率或人均值。
          </p>
        )}
        <div className="max-h-[560px] space-y-2 overflow-auto">
          {items.map(
            (m, i) =>
              [m.name, m.aliases, m.definition].join(" ").includes(term) && (
                <div
                  key={m.name}
                  className={
                    "space-y-1 rounded-lg border p-3 " +
                    (editing === i ? "border-primary bg-muted/60" : "")
                  }
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <strong>{m.name}</strong>
                    <span className="text-muted-foreground text-xs">
                      {m.formula ? "复合" : "基础"} ·{" "}
                      {m.units?.display ??
                        (m.unit?.trim() ? m.unit : "未设单位")}
                    </span>
                  </div>
                  <p className="text-muted-foreground text-xs break-all">
                    {m.formula?.trim()
                      ? m.formula
                      : [m.table, m.field, m.operation, m.time_key]
                          .filter(Boolean)
                          .join(" · ")}
                  </p>
                  {!!missingColumns(draft, m).length && (
                    <p className="text-xs text-amber-700 dark:text-amber-300">
                      未启用或缺失 · {missingColumns(draft, m).join("、")}
                    </p>
                  )}
                  <div className="flex flex-wrap gap-1">
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={dirty}
                      onClick={() => {
                        edit(i);
                        set(m);
                        fail("");
                      }}
                    >
                      编辑
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={dirty}
                      aria-label={"移除指标 " + m.name}
                      onClick={() => {
                        update(removeMetric(draft, m.name));
                        reset();
                      }}
                    >
                      移除指标
                    </Button>
                    {studioSource && published.has(m.name) && (
                      <Button variant="outline" size="sm" asChild>
                        <Link
                          href={withAdminScope(ADMIN_PAGES.studio, {
                            ...studioSource,
                            metric: m.name,
                          })}
                          target="_blank"
                          rel="noreferrer"
                        >
                          登记已发布口径
                        </Link>
                      </Button>
                    )}
                  </div>
                </div>
              ),
          )}
        </div>
      </div>
      <div className="bg-muted/20 space-y-4 rounded-xl border p-4">
        <div className="flex gap-2">
          {["基础指标", "复合指标"].map((v, i) => (
            <Button
              size="sm"
              key={v}
              variant={composite === Boolean(i) ? "default" : "outline"}
              onClick={() => {
                if (composite === Boolean(i)) return;
                setDirty(true);
                set({
                  ...(i ? { formula: "" } : base(table)),
                  name: form.name,
                  aliases: form.aliases,
                  unit: form.unit,
                  definition: form.definition,
                  glossary_ref: form.glossary_ref,
                  glossary_rules: form.glossary_rules,
                });
              }}
            >
              {v}
            </Button>
          ))}
        </div>
        <div className="grid gap-3 md:grid-cols-2">
          <label>
            指标名称
            <Input
              value={form.name}
              maxLength={100}
              onChange={(e) => patch({ name: e.target.value })}
            />
          </label>
          <label>
            {form.units ? "计算单位" : "单位"}
            <Input
              maxLength={30}
              placeholder="元、人、%"
              list={form.units ? "metric-allowed-units" : undefined}
              value={form.unit ?? ""}
              onChange={(e) => patch({ unit: e.target.value })}
            />
          </label>
          <label>
            问法别名
            <Input
              maxLength={300}
              placeholder="用逗号分隔"
              value={form.aliases ?? ""}
              onChange={(e) => patch({ aliases: e.target.value })}
            />
          </label>
          <label>
            业务口径
            <Input
              value={form.definition ?? ""}
              maxLength={500}
              placeholder="统计范围、排除条件等"
              onChange={(e) => patch({ definition: e.target.value })}
            />
          </label>
          <div className="space-y-2 md:col-span-2">
            {form.glossary_ref && (
              <div className="flex flex-wrap items-center gap-2">
                已引用术语 V{form.glossary_ref.version}
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => patch({ glossary_ref: null })}
                >
                  移除引用
                </Button>
              </div>
            )}
            <GlossaryWarnings
              warnings={draft.glossary_warnings?.filter(
                (warning) =>
                  warning.kind === "metric" && warning.name === form.name,
              )}
            />
            <GlossaryRulesForm
              rules={form.glossary_rules}
              update={(rules) => patch({ glossary_rules: rules })}
            />
            <Button
              size="sm"
              type="button"
              variant="outline"
              aria-expanded={glossaryOpen}
              onClick={() => setGlossaryOpen((open) => !open)}
            >
              引用企业术语
            </Button>
            {glossaryOpen && (
              <EnterpriseGlossary
                defaultOpen
                fieldLabel={form.name.trim() || undefined}
                onApply={(term, reference) => {
                  if (
                    activeForm.current !== form ||
                    !window.confirm(
                      "将术语「" +
                        term.name +
                        "」V" +
                        reference.version +
                        " 引用到指标草稿？",
                    )
                  )
                    return false;
                  patch({ glossary_ref: reference });
                  return true;
                }}
              />
            )}
          </div>
        </div>
        <details className="space-y-3 rounded-lg border p-3">
          <summary className="cursor-pointer">单位换算与汇总策略</summary>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={!!form.units}
              onChange={(e) =>
                patch({
                  units: e.target.checked
                    ? {
                        storage: form.unit ?? "",
                        display: form.unit ?? "",
                        precision: 2,
                      }
                    : null,
                })
              }
            />
            分开登记存储、计算和展示单位
          </label>
          <datalist id="metric-allowed-units">{options(knownUnits)}</datalist>
          {form.units && (
            <div className="grid gap-3 md:grid-cols-3">
              <label>
                {composite ? "公式结果基准单位" : "存储单位"}
                <Input
                  list="metric-allowed-units"
                  value={form.units.storage}
                  onChange={(e) =>
                    patch({
                      units: { ...form.units!, storage: e.target.value },
                    })
                  }
                />
              </label>
              <label>
                展示单位
                <Input
                  list="metric-allowed-units"
                  value={form.units.display}
                  onChange={(e) =>
                    patch({
                      units: { ...form.units!, display: e.target.value },
                    })
                  }
                />
              </label>
              <label>
                展示小数位
                <Input
                  type="number"
                  min={0}
                  max={8}
                  value={form.units.precision}
                  onChange={(e) =>
                    patch({
                      units: {
                        ...form.units!,
                        precision: Number(e.target.value),
                      },
                    })
                  }
                />
              </label>
            </div>
          )}
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={!!form.aggregation}
              onChange={(e) =>
                patch({
                  aggregation: e.target.checked
                    ? { ...defaultAggregation }
                    : null,
                })
              }
            />
            登记时间及组织汇总策略
          </label>
          {form.aggregation && (
            <div className="grid gap-3 md:grid-cols-2">
              <label>
                跨期汇总
                <select
                  className={style}
                  value={form.aggregation.time}
                  onChange={(e) =>
                    patch({
                      aggregation: {
                        ...form.aggregation!,
                        time: e.target.value as typeof defaultAggregation.time,
                      },
                    })
                  }
                >
                  {options(
                    composite
                      ? ["禁止", "重算"]
                      : ["禁止", "可加", "重算", "期末", "月均"],
                  )}
                </select>
              </label>
              <label>
                跨公司汇总
                <select
                  className={style}
                  value={form.aggregation.organization}
                  onChange={(e) =>
                    patch({
                      aggregation: {
                        ...form.aggregation!,
                        organization: e.target
                          .value as typeof defaultAggregation.organization,
                      },
                    })
                  }
                >
                  {options(
                    composite ? ["禁止", "重算"] : ["禁止", "可加", "重算"],
                  )}
                </select>
              </label>
              {form.aggregation.organization !== "禁止" && (
                <label className="md:col-span-2">
                  组织互斥归属或全局去重口径
                  <Input
                    maxLength={500}
                    value={form.aggregation.organization_basis}
                    onChange={(e) =>
                      patch({
                        aggregation: {
                          ...form.aggregation!,
                          organization_basis: e.target.value,
                        },
                      })
                    }
                  />
                </label>
              )}
            </div>
          )}
        </details>
        {composite ? (
          <div className="space-y-2">
            <details className="space-y-2 rounded-lg border p-3">
              <summary className="cursor-pointer">占比模板</summary>
              <p className="text-muted-foreground text-xs">
                选择同一业务期间、统计范围和计量单位的分子与分母。
              </p>
              <div className="flex flex-wrap items-end gap-2">
                {(
                  [
                    ["分子指标", numerator, setNumerator],
                    ["分母指标", denominator, setDenominator],
                  ] as const
                ).map(([label, value, change]) => (
                  <label key={label}>
                    {label}
                    <select
                      className={style}
                      value={value}
                      onChange={(event) => change(event.target.value)}
                    >
                      <option value="">选择指标</option>
                      {referenceNames.map((name) => (
                        <option key={name}>{name}</option>
                      ))}
                    </select>
                  </label>
                ))}
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={
                    !referenceNames.includes(numerator) ||
                    !referenceNames.includes(denominator) ||
                    numerator === denominator
                  }
                  onClick={() => {
                    if (
                      form.formula?.trim() &&
                      !window.confirm("用占比模板替换当前公式？")
                    )
                      return;
                    patch(
                      form.units
                        ? {
                            formula:
                              "[" + numerator + "]/[" + denominator + "]",
                            unit: "比例",
                            units: {
                              ...form.units,
                              storage: "比例",
                              display: "%",
                            },
                          }
                        : {
                            formula:
                              "[" + numerator + "]/[" + denominator + "]*100",
                            unit: "%",
                          },
                    );
                  }}
                >
                  使用占比公式
                </Button>
              </div>
            </details>
            <label>
              计算公式
              <textarea
                className={style}
                rows={3}
                value={form.formula ?? ""}
                maxLength={500}
                placeholder={
                  form.units
                    ? "例如，毛利润除以营业收入"
                    : "例如，毛利润除以营业收入乘以100"
                }
                onChange={(e) => patch({ formula: e.target.value })}
              />
            </label>
            <p className="text-muted-foreground text-xs">
              可用中文加减乘除、数字、括号。点击指标名插入引用，分母为零时不计算。
            </p>
            <div className="flex flex-wrap gap-1">
              {items.map(
                (m, i) =>
                  i !== editing && (
                    <Button
                      size="sm"
                      key={m.name}
                      variant="outline"
                      onClick={() =>
                        patch({
                          formula: (form.formula ?? "") + "[" + m.name + "]",
                        })
                      }
                    >
                      {m.name}
                    </Button>
                  ),
              )}
            </div>
          </div>
        ) : (
          <>
            <div className="grid gap-3 md:grid-cols-2">
              <label>
                所属业务表
                <select
                  className={style}
                  value={form.table}
                  onChange={(e) => {
                    setDirty(true);
                    set({
                      ...form,
                      ...base(e.target.value),
                      name: form.name,
                      time_mode: "自动",
                      filters: [],
                    });
                  }}
                >
                  {options(
                    Object.keys(draft.tables).filter(
                      (key) =>
                        draft.tables[key]?.enabled === true ||
                        form.table === key,
                    ),
                  )}
                </select>
              </label>
              <label>
                统计字段
                <select
                  className={style}
                  value={form.field}
                  onChange={(e) => {
                    const field = e.target.value;
                    patch({
                      field,
                      time_key:
                        form.time_key ?? active?.fields[field]?.time_key ?? "",
                      operation: active?.fields[field]?.numeric
                        ? "合计"
                        : "去重数",
                    });
                  }}
                >
                  {!form.field && (
                    <option value="">
                      {active?.enabled &&
                      Object.values(active.fields).some((f) => f.enabled)
                        ? "请选择统计字段"
                        : "请先在字段字典勾选字段"}
                    </option>
                  )}
                  {columns()}
                </select>
              </label>
              <label>
                统计方式
                <select
                  className={style}
                  value={form.operation}
                  onChange={(e) => patch({ operation: e.target.value })}
                >
                  {options([
                    "合计",
                    "平均值",
                    "去重数",
                    "记录数",
                    "非空数",
                    "最大值",
                    "最小值",
                  ])}
                </select>
              </label>
              {draft.relations.some(
                (r) => r.enabled && r.left === form.table && r.route,
              ) && (
                <label>
                  组织归属路径
                  <input
                    className={style}
                    value={form.route ?? ""}
                    maxLength={64}
                    list="metric-organization-paths"
                    placeholder="默认路径留空"
                    onChange={(e) => patch({ route: e.target.value })}
                  />
                  <datalist id="metric-organization-paths">
                    {draft.relations
                      .filter(
                        (r) => r.enabled && r.left === form.table && r.route,
                      )
                      .map((r) => (
                        <option key={r.route} value={r.route} />
                      ))}
                  </datalist>
                  <span className="text-muted-foreground text-xs">
                    用 → 连接多段已启用的关系名，例如
                    人员→费用承担。终点需有公司键。
                  </span>
                </label>
              )}
              <label>
                时间字段
                <select
                  className={style}
                  value={form.time_key ?? ""}
                  onChange={(e) => patch({ time_key: e.target.value })}
                >
                  <option value="">不限期间</option>
                  {columns()}
                </select>
              </label>
              <label>
                时间口径
                <select
                  className={style}
                  value={form.time_mode ?? "自动"}
                  onChange={(e) => patch({ time_mode: e.target.value })}
                >
                  {options([
                    "自动",
                    "日期",
                    "年月",
                    ...(system && form.table === "personnel_records"
                      ? ["期初在职", "期末在职", "变动事件"]
                      : []),
                  ])}
                </select>
              </label>
              <p className="text-muted-foreground text-xs">
                自动模式将数值时间列按 YYYYMM
                处理，日期列或标准日期文本按日历区间处理。
              </p>
            </div>
            <div className="space-y-2">
              {conditions.map((c, i) => (
                <div className="flex flex-wrap gap-2" key={i}>
                  <select
                    aria-label="条件字段"
                    className="bg-background max-w-48 rounded-md border"
                    value={c.field}
                    onChange={(e) =>
                      patch({
                        filters: conditions.map((x, j) =>
                          j === i ? { ...x, field: e.target.value } : x,
                        ),
                      })
                    }
                  >
                    {columns()}
                  </select>
                  <select
                    aria-label="比较方式"
                    className="bg-background rounded-md border"
                    value={c.op}
                    onChange={(e) =>
                      patch({
                        filters: conditions.map((x, j) =>
                          j === i ? { ...x, op: e.target.value } : x,
                        ),
                      })
                    }
                  >
                    {options(["=", "!=", "<", ">", "<=", ">="])}
                  </select>
                  <Input
                    aria-label="条件值"
                    maxLength={120}
                    className="w-36"
                    value={c.value}
                    onChange={(e) =>
                      patch({
                        filters: conditions.map((x, j) =>
                          j === i ? { ...x, value: e.target.value } : x,
                        ),
                      })
                    }
                  />
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      patch({ filters: conditions.filter((_, j) => j !== i) })
                    }
                  >
                    移除
                  </Button>
                </div>
              ))}
              <Button
                size="sm"
                disabled={conditions.length >= 8}
                variant="outline"
                onClick={() =>
                  patch({
                    filters: [
                      ...conditions,
                      { field: form.field ?? "", op: "=", value: "" },
                    ],
                  })
                }
              >
                添加筛选条件（同时满足）
              </Button>
            </div>
          </>
        )}
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <div className="flex items-center gap-3">
          {dirty && (
            <Button variant="outline" onClick={reset}>
              放弃本次编辑
            </Button>
          )}
          <Button onClick={commit}>
            {editing === undefined ? "加入草稿" : "更新草稿"}
          </Button>
          <span className="text-muted-foreground text-xs">
            加入目录后，请保存草稿或核对并发布。
          </span>
        </div>
      </div>
    </section>
  );
}
