"use client";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  type DerivedDimension,
  type Knowledge,
} from "@/core/organization/applications";

type Props = {
  draft: Knowledge;
  table: string;
  update: (change: Partial<Knowledge>) => void;
};

const inputStyle = "space-y-1 text-sm";
const selectStyle = "border-input bg-background w-full rounded-md border p-2";

export function DerivedDimensionEditor({ draft, table, update }: Props) {
  const rules = draft.derived_dimensions ?? [];
  const fields = Object.entries(draft.tables[table]?.fields ?? {}).filter(
    ([key, field]) =>
      draft.tables[table]?.enabled &&
      field.enabled &&
      !field.sensitive &&
      (field.minimum ?? 1) <= 1 &&
      key !== draft.tables[table].company_key &&
      key !== draft.tables[table].dept_key &&
      /^((SMALLINT|INTEGER|BIGINT|INT[248]?|NUMERIC|DECIMAL|VARCHAR|CHARACTER VARYING)(\(\d+(,\s*\d+)?\))?|NUMBER|TEXT)$/i.test(
        field.type,
      ),
  );

  function add(kind: DerivedDimension["kind"]) {
    const first = fields.find(
      ([, field]) => field.numeric === (kind === "numeric"),
    );
    if (!first || rules.length >= 32) return;
    const [field, metadata] = first;
    const base = {
      table,
      field,
      name: "",
      null_label: "未记录",
      default_label: "其他",
    };
    const rule: DerivedDimension =
      kind === "numeric"
        ? {
            ...base,
            kind: "numeric",
            unit: metadata.unit ?? "",
            buckets: [{ label: "", lower: null, upper: null }],
          }
        : { ...base, kind: "enum", buckets: [{ label: "", values: [""] }] };
    update({ derived_dimensions: [...rules, rule] });
  }

  function replace(index: number, rule: DerivedDimension) {
    update({
      derived_dimensions: rules.map((existing, i) =>
        i === index ? rule : existing,
      ),
    });
  }

  return (
    <section className="mt-6 space-y-4 border-t pt-4" aria-label="派生维度">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="font-medium">派生维度</h3>
          <p className="text-muted-foreground text-sm">
            以已审核字段分组。分桶沿用字段权限和披露阈值，随字典一起发布。
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={
              !fields.some(([, field]) => field.numeric) || rules.length >= 32
            }
            onClick={() => add("numeric")}
          >
            添加数值分桶
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={
              !fields.some(([, field]) => !field.numeric) || rules.length >= 32
            }
            onClick={() => add("enum")}
          >
            添加枚举分桶
          </Button>
        </div>
      </div>
      {rules.map((rule, index) => {
        const fieldOptions =
          rule.table === table
            ? fields.filter(
                ([, field]) => field.numeric === (rule.kind === "numeric"),
              )
            : [];
        const previous = draft.tables[rule.table]?.fields[rule.field];
        return (
          <fieldset key={index} className="space-y-3 rounded-md border p-3">
            <legend className="px-1 text-sm font-medium">
              {rule.kind === "numeric" ? "数值分桶" : "枚举分桶"} ·{" "}
              {draft.tables[rule.table]?.label ?? rule.table}
            </legend>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className={inputStyle}>
                分组名称
                <Input
                  maxLength={100}
                  value={rule.name}
                  onChange={(event) =>
                    replace(index, { ...rule, name: event.target.value })
                  }
                />
              </label>
              <label className={inputStyle}>
                依赖字段
                <select
                  className={selectStyle}
                  disabled={rule.table !== table}
                  value={rule.field}
                  onChange={(event) => {
                    const field = event.target.value;
                    const unit =
                      draft.tables[rule.table]?.fields[field]?.unit ?? "";
                    replace(
                      index,
                      rule.kind === "numeric"
                        ? { ...rule, field, unit }
                        : { ...rule, field },
                    );
                  }}
                >
                  {!fieldOptions.some(([key]) => key === rule.field) && (
                    <option value={rule.field}>
                      {previous?.label ?? rule.field}
                    </option>
                  )}
                  {fieldOptions.map(([key, field]) => (
                    <option key={key} value={key}>
                      {field.label || key}
                    </option>
                  ))}
                </select>
              </label>
              <label className={inputStyle}>
                空值类别
                <Input
                  maxLength={100}
                  value={rule.null_label}
                  onChange={(event) =>
                    replace(index, { ...rule, null_label: event.target.value })
                  }
                />
              </label>
              <label className={inputStyle}>
                其他值类别
                <Input
                  maxLength={100}
                  value={rule.default_label}
                  onChange={(event) =>
                    replace(index, {
                      ...rule,
                      default_label: event.target.value,
                    })
                  }
                />
              </label>
            </div>
            <p className="text-muted-foreground text-sm">
              {rule.kind === "numeric"
                ? `单位 ${rule.unit || "无"}。下限含边界，上限不含边界，单边留空表示开放区间。请按边界升序填写。`
                : "原值按完整文本区分大小写和空格。类别依照填写顺序显示。"}
            </p>
            {rule.kind === "numeric"
              ? rule.buckets.map((bucket, i) => {
                  const patch = (change: Partial<typeof bucket>) =>
                    replace(index, {
                      ...rule,
                      buckets: rule.buckets.map((item, j) =>
                        j === i ? { ...item, ...change } : item,
                      ),
                    });
                  return (
                    <div
                      key={i}
                      className="grid items-end gap-2 sm:grid-cols-[1fr_1fr_1fr_auto]"
                    >
                      <label className={inputStyle}>
                        类别
                        <Input
                          maxLength={100}
                          value={bucket.label}
                          onChange={(e) => patch({ label: e.target.value })}
                        />
                      </label>
                      <label className={inputStyle}>
                        下限
                        <Input
                          inputMode="decimal"
                          value={bucket.lower ?? ""}
                          onChange={(e) =>
                            patch({ lower: e.target.value || null })
                          }
                        />
                      </label>
                      <label className={inputStyle}>
                        上限
                        <Input
                          inputMode="decimal"
                          value={bucket.upper ?? ""}
                          onChange={(e) =>
                            patch({ upper: e.target.value || null })
                          }
                        />
                      </label>
                      <Button
                        type="button"
                        variant="ghost"
                        disabled={rule.buckets.length === 1}
                        onClick={() =>
                          replace(index, {
                            ...rule,
                            buckets: rule.buckets.filter((_, j) => j !== i),
                          })
                        }
                      >
                        移除类别
                      </Button>
                    </div>
                  );
                })
              : rule.buckets.map((bucket, i) => {
                  const patch = (change: Partial<typeof bucket>) =>
                    replace(index, {
                      ...rule,
                      buckets: rule.buckets.map((item, j) =>
                        j === i ? { ...item, ...change } : item,
                      ),
                    });
                  return (
                    <div key={i} className="space-y-2 rounded-md border p-2">
                      <label className={inputStyle}>
                        类别
                        <Input
                          maxLength={100}
                          value={bucket.label}
                          onChange={(e) => patch({ label: e.target.value })}
                        />
                      </label>
                      {bucket.values.map((value, j) => (
                        <div key={j} className="flex items-end gap-2">
                          <label className={`${inputStyle} flex-1`}>
                            原值
                            <Input
                              maxLength={120}
                              value={value}
                              onChange={(e) =>
                                patch({
                                  values: bucket.values.map((v, k) =>
                                    k === j ? e.target.value : v,
                                  ),
                                })
                              }
                            />
                          </label>
                          <Button
                            type="button"
                            variant="ghost"
                            disabled={bucket.values.length === 1}
                            onClick={() =>
                              patch({
                                values: bucket.values.filter((_, k) => k !== j),
                              })
                            }
                          >
                            移除原值
                          </Button>
                        </div>
                      ))}
                      <Button
                        type="button"
                        variant="outline"
                        disabled={
                          bucket.values.length >= 16 ||
                          rule.buckets.reduce(
                            (n, b) => n + b.values.length,
                            0,
                          ) >= 80
                        }
                        onClick={() =>
                          patch({ values: [...bucket.values, ""] })
                        }
                      >
                        添加原值
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        disabled={rule.buckets.length === 1}
                        onClick={() =>
                          replace(index, {
                            ...rule,
                            buckets: rule.buckets.filter((_, j) => j !== i),
                          })
                        }
                      >
                        移除类别
                      </Button>
                    </div>
                  );
                })}
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="outline"
                disabled={
                  rule.buckets.length >= 20 ||
                  (rule.kind === "enum" &&
                    rule.buckets.reduce((n, b) => n + b.values.length, 0) >= 80)
                }
                onClick={() =>
                  replace(
                    index,
                    rule.kind === "numeric"
                      ? {
                          ...rule,
                          buckets: [
                            ...rule.buckets,
                            { label: "", lower: null, upper: null },
                          ],
                        }
                      : {
                          ...rule,
                          buckets: [
                            ...rule.buckets,
                            { label: "", values: [""] },
                          ],
                        },
                  )
                }
              >
                添加类别
              </Button>
              <Button
                type="button"
                variant="ghost"
                onClick={() =>
                  update({
                    derived_dimensions: rules.filter((_, i) => i !== index),
                  })
                }
              >
                移除派生维度
              </Button>
            </div>
          </fieldset>
        );
      })}
    </section>
  );
}
