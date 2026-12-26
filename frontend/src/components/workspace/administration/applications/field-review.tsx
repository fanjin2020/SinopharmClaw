"use client";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type {
  BusinessField,
  Knowledge,
  Suggestions,
} from "@/core/organization/applications";
import {
  adoptFields,
  decision,
  editFields,
  hasMeaning,
  metricColumns,
} from "@/core/organization/knowledge-review";

function options(keys: string[]) {
  return keys.map((key) => (
    <option key={key} value={key}>
      {key}
    </option>
  ));
}

function FieldRules({
  x,
  patch,
  timeOptions,
}: {
  x: BusinessField;
  patch: (values: Partial<BusinessField>) => void;
  timeOptions: string[];
}) {
  return (
    <details className="min-w-32">
      <summary className="cursor-pointer">
        {x.calculation ?? "自动"} · {x.sensitive ? "敏感" : "普通"}
      </summary>
      <div className="mt-2 grid min-w-60 gap-2 text-xs">
        <label>
          统计口径
          <select
            className="bg-background w-full rounded border p-1"
            value={x.calculation ?? "自动"}
            onChange={(e) => patch({ calculation: e.target.value })}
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
        {(["unit", "owner", "grain", "example"] as const).map((attr) => (
          <label key={attr}>
            {
              {
                unit: "单位",
                owner: "负责人",
                grain: "统计粒度",
                example: "标准问题样例",
              }[attr]
            }
            <Input
              maxLength={
                { unit: 50, owner: 80, grain: 100, example: 200 }[attr]
              }
              value={x[attr] ?? ""}
              onChange={(e) => patch({ [attr]: e.target.value })}
            />
          </label>
        ))}
        <label>
          时间字段
          <select
            value={x.time_key ?? ""}
            className="bg-background w-full rounded border p-1"
            onChange={(e) => patch({ time_key: e.target.value })}
          >
            <option value="">未指定</option>
            {x.time_key && !timeOptions.includes(x.time_key) && (
              <option value={x.time_key} disabled>
                {x.time_key}（已忽略或缺失）
              </option>
            )}
            {options(timeOptions)}
          </select>
        </label>
        <label>
          <input
            type="checkbox"
            checked={x.sensitive ?? false}
            onChange={(e) =>
              patch({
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
          <input
            type="checkbox"
            checked={x.breakdown ?? false}
            disabled={
              !x.enabled || Boolean(x.sensitive) || (x.minimum ?? 1) > 1
            }
            onChange={(e) => patch({ breakdown: e.target.checked })}
          />{" "}
          批准此字段与公司交叉分组
        </label>
        <label>
          最小样本量
          <Input
            type="number"
            min={x.sensitive ? 2 : 1}
            max={10000}
            value={x.minimum ?? 1}
            onChange={(e) =>
              patch({
                minimum: Number(e.target.value),
              })
            }
          />
        </label>
      </div>
    </details>
  );
}

const labels = {
  local: "已采纳本地建议",
  model: "已采纳模型建议",
  manual: "已手动编辑",
  ignored: "已忽略",
};

export function FieldReview({
  draft,
  update,
  table,
  visible,
  learning,
  advice,
}: {
  draft: Knowledge;
  update: (draft: Knowledge) => void;
  table: string;
  visible: string[];
  learning: boolean;
  advice?: Suggestions;
}) {
  const active = draft.tables[table];
  if (!active) return null;
  const hints = advice ?? draft.insights?.tables[table];
  const timeOptions = Object.keys(active.fields).filter(
    (k) => decision(draft, table, k) !== "ignored",
  );
  return (
    <div className="divide-y rounded-xl border">
      {visible.map((key) => {
        const field = active.fields[key];
        if (!field) return null;
        const mark = decision(draft, table, key);
        const hint = hints?.fields[key];
        const ignored = mark === "ignored";
        const technical =
          active.company_key === key ||
          draft.relations.some(
            (r) =>
              r.enabled &&
              ((r.left === table && r.column === key) ||
                (r.right === table && r.target === key)),
          );
        const references = (draft.metrics ?? []).filter(
          (m) => m.table === table && metricColumns(m).includes(key),
        );
        function edit(values: Partial<BusinessField>, manual = false) {
          update(
            editFields(draft, table, [
              { key, values, mark: manual ? "manual" : undefined },
            ]),
          );
        }
        return (
          <div key={key} className="space-y-3 p-3 text-sm">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              {!ignored && (
                <input
                  type="checkbox"
                  className="size-4"
                  aria-label={"启用 " + key}
                  checked={field.enabled}
                  onChange={(event) => edit({ enabled: event.target.checked })}
                />
              )}
              <strong className="font-mono break-all">{key}</strong>
              <span className="text-muted-foreground text-xs">
                {field.type}
                {field.unique ? " · " + (active.keys?.[key] ?? "唯一键") : ""}
              </span>
              {field.enabled && (
                <span className="text-xs text-teal-700 dark:text-teal-300">
                  {active.enabled ? "已选择" : "已选 · 表未启用"}
                </span>
              )}
              {mark && (
                <span className="bg-muted rounded-md px-2 py-1 text-xs">
                  {labels[mark]}
                </span>
              )}
              {technical && (
                <span className="text-muted-foreground text-xs">
                  公司过滤或关联用列
                </span>
              )}
              {ignored && <span>{field.label}</span>}
              <Button
                className="ml-auto"
                size="sm"
                variant="ghost"
                aria-label={(ignored ? "恢复 " : "忽略 ") + key}
                onClick={() =>
                  update(
                    editFields(draft, table, [
                      {
                        key,
                        values: { enabled: false },
                        mark: ignored ? null : "ignored",
                      },
                    ]),
                  )
                }
              >
                {ignored ? "恢复" : "忽略"}
              </Button>
            </div>
            {!ignored && (
              <>
                {learning && (
                  <div className="bg-muted/35 flex flex-wrap items-center gap-3 rounded-md p-2">
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-muted-foreground text-xs">
                          {advice ? "模型建议" : "本地推断"}
                        </span>
                        <strong className="break-all">
                          {hint?.label ?? "未返回此字段的建议"}
                        </strong>
                        {hint?.category && (
                          <span className="text-xs">{hint.category}</span>
                        )}
                        {hint?.sensitive && (
                          <span className="text-xs text-amber-700 dark:text-amber-300">
                            可能敏感
                          </span>
                        )}
                      </div>
                      <p className="text-muted-foreground text-xs break-words">
                        {[
                          hint?.definition,
                          hint?.aliases,
                          mark === "manual" && !hasMeaning(hint)
                            ? "已手动填写，保存草稿后刷新本地推断"
                            : hint?.evidence,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </p>
                    </div>
                    {hint && !hasMeaning(hint) && mark !== "manual" && (
                      <span className="text-muted-foreground text-xs">
                        请在下方填写「业务含义」和「业务定义」，保存草稿后重新核对。
                      </span>
                    )}
                    {hint && hints && hasMeaning(hint) && (
                      <Button
                        size="sm"
                        variant="outline"
                        aria-label={"采纳 " + key}
                        disabled={
                          mark === (advice ? "model" : "local") &&
                          field.label === hint.label &&
                          (!hint.definition ||
                            hint.definition === field.definition) &&
                          (!hint.aliases || hint.aliases === field.aliases)
                        }
                        onClick={() =>
                          update(
                            adoptFields(
                              draft,
                              table,
                              [key],
                              hints,
                              advice ? "model" : "local",
                            ),
                          )
                        }
                      >
                        采纳
                      </Button>
                    )}
                  </div>
                )}
                <div className="grid gap-3 md:grid-cols-[minmax(8rem,1fr)_minmax(10rem,1.6fr)_minmax(8rem,1fr)]">
                  <label className="grid min-w-0 gap-1 text-xs">
                    业务含义
                    <Input
                      aria-label={key + " 含义"}
                      value={field.label}
                      maxLength={100}
                      placeholder="例如，人工成本金额"
                      onChange={(event) =>
                        edit({ label: event.target.value }, true)
                      }
                    />
                  </label>
                  <label className="grid min-w-0 gap-1 text-xs">
                    业务定义
                    <Input
                      aria-label={key + " 业务定义"}
                      value={field.definition ?? ""}
                      maxLength={500}
                      placeholder="补充计算范围、单位和例外情况"
                      onChange={(event) =>
                        edit({ definition: event.target.value }, true)
                      }
                    />
                  </label>
                  <label className="grid min-w-0 gap-1 text-xs">
                    问答别名
                    <Input
                      aria-label={key + " 别名"}
                      value={field.aliases}
                      maxLength={300}
                      placeholder="多个别名用逗号分隔"
                      onChange={(event) =>
                        edit({ aliases: event.target.value }, true)
                      }
                    />
                  </label>
                </div>
                <FieldRules x={field} patch={edit} timeOptions={timeOptions} />
              </>
            )}
            {!!references.length && (
              <p
                className={
                  field.enabled
                    ? "text-muted-foreground text-xs"
                    : "text-xs text-amber-700 dark:text-amber-300"
                }
              >
                {field.enabled
                  ? "关联指标"
                  : "请恢复并启用该字段，或移除依赖指标"}{" "}
                · {references.map((m) => m.name).join("、")}
              </p>
            )}
          </div>
        );
      })}
      {!visible.length && (
        <p className="text-muted-foreground p-6 text-center text-sm">
          当前筛选没有字段。请切换到全部字段或清空搜索。
        </p>
      )}
    </div>
  );
}
