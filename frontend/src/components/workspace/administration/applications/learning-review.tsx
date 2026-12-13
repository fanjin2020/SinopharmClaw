"use client";

import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { Knowledge, Suggestions } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

export function LearningReview({
  draft,
  update,
  table,
  select,
  path,
}: {
  draft: Knowledge;
  update: (next: Knowledge) => void;
  table: string;
  select: (key: string) => void;
  path: string;
}) {
  const [advice, show] = useState<Suggestions>();
  const [offset, page] = useState(0);
  const [busy, setBusy] = useState(false);
  const [instruction, describe] = useState("");
  const [error, setError] = useState("");
  const active = draft.tables[table];
  if (!active) return null;
  const hints = draft.insights?.tables[table];
  const fields = Object.keys(active.fields);
  const visible = fields.slice(offset, offset + 24);
  const proposed = (draft.insights?.relations ?? []).filter(
    (r) =>
      r.left === table &&
      !draft.relations.some(
        (old) =>
          old.left === r.left &&
          r.right === old.right &&
          r.column === old.column &&
          r.target === old.target,
      ),
  );
  const candidate = advice ?? hints;
  const items = draft.metrics ?? [];
  const local = (hints?.metrics ?? []).filter(
    (m) =>
      m.field &&
      visible.includes(m.field) &&
      !(table === "payroll_records" && m.operation === "去重数"),
  );
  const names = new Set(items.map((m) => m.name));
  const eligible = local.filter((m) => {
    const field = active.fields[m.field ?? ""];
    if (
      !active.enabled ||
      !field?.enabled ||
      field.sensitive ||
      hints?.fields[m.field ?? ""]?.sensitive ||
      names.has(m.name) ||
      (m.time_key && !active.fields[m.time_key]?.enabled)
    )
      return false;
    names.add(m.name);
    return true;
  });
  function adopt(keys: string[]) {
    if (!active || !candidate) return;
    const copy = { ...active.fields };
    for (const key of keys) {
      const h = candidate.fields[key];
      const f = copy[key];
      if (!h || !f) continue;
      // 推断仅更新含义，不改变字段开关、公司条件或已有的保密约束。
      copy[key] = {
        ...f,
        label: h.label,
        aliases: h.aliases?.trim() ? h.aliases : f.aliases,
        definition: h.definition?.trim() ? h.definition : f.definition,
        sensitive: f.sensitive === true || h.sensitive === true,
      };
    }
    update({
      ...draft,
      tables: { ...draft.tables, [table]: { ...active, fields: copy } },
    });
    toast.success("已采纳到草稿，请在字段字典中审核");
  }
  async function examine() {
    setBusy(true);
    setError("");
    try {
      show(
        await directoryApi<Suggestions>(path + "/advice", "POST", {
          revision: draft.revision,
          table,
          offset,
          instruction,
          names: (draft.metrics ?? []).map((m) => m.name),
        }),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "生成建议失败");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="space-y-4 text-sm">
      <div className="bg-muted/25 grid gap-3 rounded-xl border p-4 md:grid-cols-2">
        <label className="space-y-1">
          业务对象
          <select
            value={table}
            className="bg-background block w-full rounded-md border p-2"
            onChange={(e) => select(e.target.value)}
          >
            {Object.keys(draft.tables).map((k) => (
              <option value={k} key={k}>
                {draft.tables[k]?.label} · {k}
              </option>
            ))}
          </select>
        </label>
        <div className="flex flex-wrap items-end gap-2">
          <span className="py-2">
            建议名称 · {candidate?.label ?? active.label}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={!candidate}
            onClick={() =>
              update({
                ...draft,
                tables: {
                  ...draft.tables,
                  [table]: {
                    ...active,
                    label: candidate?.label ?? active.label,
                  },
                },
              })
            }
          >
            采用对象名
          </Button>
        </div>
        <div className="space-y-2 md:col-span-2">
          <Input
            aria-label="学习说明"
            placeholder="例如，以订单金额求和作为销售额，退货不计入。请勿填写个人数据。"
            value={instruction}
            maxLength={600}
            onChange={(e) => describe(e.target.value)}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={busy} onClick={() => void examine()}>
              {busy ? "生成中…" : "调用模型分析本页"}
            </Button>
            {advice && (
              <Button size="sm" variant="ghost" onClick={() => show(undefined)}>
                切回本地推断
              </Button>
            )}
            <span className="text-muted-foreground text-xs">
              按需向默认模型发送表名、本页字段名及类型、指标名和上述说明。模型不读取业务记录。
            </span>
          </div>
          {error && (
            <p role="alert" className="text-destructive">
              {error}
            </p>
          )}
        </div>
      </div>
      {advice?.metrics?.map((m) => (
        <div
          className="flex flex-wrap items-center gap-3 rounded-lg border p-3"
          key={m.name}
        >
          <strong>{m.name}</strong>
          <span>
            {m.formula?.trim()
              ? m.formula
              : [m.table, m.field, m.operation, m.time_key]
                  .filter(Boolean)
                  .join(" · ")}
          </span>
          <span>
            {m.filters?.map((x) => x.field + x.op + x.value).join(" 且 ")}
          </span>
          <Button
            size="sm"
            variant="outline"
            disabled={draft.metrics?.some((item) => item.name === m.name)}
            onClick={() =>
              update({ ...draft, metrics: [...(draft.metrics ?? []), m] })
            }
          >
            添加为待审指标
          </Button>
        </div>
      ))}
      {!advice && local.length > 0 && (
        <details className="rounded-xl border p-3">
          <summary className="cursor-pointer font-medium">
            本页基础指标建议 · {local.length}
          </summary>
          <p className="text-muted-foreground my-2 text-xs">
            仅批量添加已启用且未标记敏感的候选项。请在指标中心确认时间、单位和统计方式。
          </p>
          <Button
            size="sm"
            variant="outline"
            disabled={!eligible.length || items.length + eligible.length > 256}
            onClick={() =>
              update({ ...draft, metrics: [...items, ...eligible] })
            }
          >
            批量加入草稿（{eligible.length}）
          </Button>
          {local.map((m) => (
            <div
              key={m.field}
              className="flex flex-wrap items-center gap-2 border-b py-2"
            >
              <span className="flex-1">
                {m.name} · {m.field} ·{" "}
                {m.time_key ? "期间 " + m.time_key : "未指定时间"}
              </span>
              <Button
                size="sm"
                variant="ghost"
                disabled={
                  items.length >= 256 || items.some((x) => x.name === m.name)
                }
                onClick={() => update({ ...draft, metrics: [...items, m] })}
              >
                单独加入
              </Button>
            </div>
          ))}
        </details>
      )}
      {proposed.map((r) => (
        <div
          className="flex flex-wrap items-center gap-3 rounded-lg border p-3"
          key={[r.left, r.column, r.right, r.target].join("/")}
        >
          <span>
            {r.left}.{r.column} → {r.right}.{r.target}
          </span>
          <span className="text-muted-foreground text-xs">
            名称归一后相同 · 目标字段唯一
          </span>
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
      <div className="flex flex-wrap items-center gap-2">
        <strong>
          {advice ? "模型建议" : "本地推断"} · {offset + 1}–
          {offset + visible.length} / {fields.length}
        </strong>
        <Button
          size="sm"
          variant="outline"
          disabled={busy || !offset}
          onClick={() => {
            page(offset - 24);
            show(undefined);
          }}
        >
          上一页
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={busy || offset + 24 >= fields.length}
          onClick={() => {
            page(offset + 24);
            show(undefined);
          }}
        >
          下一页
        </Button>
        <Button
          size="sm"
          variant="secondary"
          disabled={!candidate}
          onClick={() =>
            adopt(visible.filter((k) => !active.fields[k]?.enabled))
          }
        >
          采纳本页未启用字段的解释
        </Button>
      </div>
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-left text-sm">
          <thead className="bg-muted/40">
            <tr>
              {["字段", "当前名称", "业务建议", "判断依据", "审核"].map((k) => (
                <th key={k} className="p-3">
                  {k}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((k) => {
              const v = candidate?.fields[k];
              return (
                <tr key={k} className="border-t">
                  <td className="p-3 font-mono text-xs">{k}</td>
                  <td className="p-3">{active.fields[k]?.label}</td>
                  <td className="p-3">
                    {v?.label}{" "}
                    {v?.sensitive && (
                      <span className="text-amber-700">敏感</span>
                    )}
                    <p className="text-muted-foreground text-xs">
                      {v?.definition} {v?.aliases}
                    </p>
                  </td>
                  <td className="p-3 text-xs">{v?.evidence ?? "未生成"}</td>
                  <td className="p-3">
                    <Button
                      aria-label={"采纳 " + k}
                      size="sm"
                      variant="outline"
                      disabled={!v}
                      onClick={() => adopt([k])}
                    >
                      采纳
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
