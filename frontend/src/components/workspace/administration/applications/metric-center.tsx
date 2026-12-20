"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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

const style = "bg-background block w-full rounded-md border p-2 text-sm";
function options(entries: string[]) {
  return entries.map((k) => (
    <option key={k} value={k}>
      {k}
    </option>
  ));
}

// 模板只引用业务字段，不会自动勾选表、关联、角色权限。
function payrollTemplates(): BusinessMetric[] {
  const pay = {
    table: "payroll_records",
    field: "gross",
    time_key: "pay_month",
    operation: "合计",
    unit: "元",
  };
  const staff = {
    table: "personnel_records",
    field: "psncode",
    time_key: "begindate",
    operation: "去重数",
    unit: "人",
  };
  return [
    { ...pay, name: "应发薪酬", aliases: "应发总额" },
    { ...pay, name: "实发薪酬", field: "net" },
    {
      ...pay,
      name: "常规工资",
      filters: [{ field: "pay_kind", op: "=", value: "regular" }],
    },
    {
      ...pay,
      name: "年终奖总额",
      filters: [{ field: "pay_kind", op: "=", value: "bonus" }],
    },
    { ...staff, name: "期初在职人数", time_mode: "期初在职" },
    { ...staff, name: "期末在职人数", time_mode: "期末在职" },
    {
      ...staff,
      name: "离职人数",
      time_mode: "变动事件",
      filters: [{ field: "trnsevent", op: "=", value: "4" }],
    },
    {
      name: "平均在职人数",
      formula: "([期初在职人数]+[期末在职人数])/2",
      unit: "人",
    },
    { name: "离职率", formula: "[离职人数]/[平均在职人数]*100", unit: "%" },
    { name: "人均应发薪酬", formula: "[应发薪酬]/[平均在职人数]", unit: "元" },
  ];
}

export function MetricCenter({
  draft,
  update,
  table,
  system,
  dirty,
  setDirty,
}: {
  draft: Knowledge;
  update: (next: Knowledge) => void;
  table: string;
  system: boolean;
  dirty: boolean;
  setDirty: (value: boolean) => void;
}) {
  const items = draft.metrics ?? [];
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
  const [editing, edit] = useState<number>();
  const [error, fail] = useState("");
  const [term, search] = useState("");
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
        {system && (
          <details>
            <summary className="cursor-pointer">人力与薪酬模板</summary>
            <p className="text-muted-foreground my-2 text-xs">
              按需加入。请核对有效主职、工资类型、离职事件和期初期末平均口径，涉及字段需另行启用和授权。
            </p>
            {payrollTemplates().map((m) => (
              <div
                key={m.name}
                className="flex items-center justify-between gap-2 py-1"
              >
                <span>{m.name}</span>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={
                    dirty ||
                    (!items.some((x) => x.name === m.name) &&
                      (items.length >= MAX_METRICS ||
                        !!missingColumns(draft, m).length))
                  }
                  onClick={() => {
                    update(
                      items.some((x) => x.name === m.name)
                        ? removeMetric(draft, m.name)
                        : { ...draft, metrics: [...items, m] },
                    );
                    reset();
                  }}
                >
                  {items.some((x) => x.name === m.name) ? "移除" : "加入"}
                </Button>
              </div>
            ))}
          </details>
        )}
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
                      {m.unit?.trim() ? m.unit : "未设单位"}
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
                  <div className="flex gap-1">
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
            单位
            <Input
              maxLength={30}
              placeholder="元、人、%"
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
        </div>
        {composite ? (
          <div className="space-y-2">
            <label>
              计算公式
              <textarea
                className={style}
                rows={3}
                value={form.formula ?? ""}
                maxLength={500}
                placeholder="例如，毛利润除以营业收入乘以100"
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
