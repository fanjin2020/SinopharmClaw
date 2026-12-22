"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import type { BusinessField, Knowledge } from "@/core/organization/applications";
import { decision, displayName, editFields } from "@/core/organization/knowledge-review";

import { EnterpriseGlossary } from "./enterprise-glossary";

export function GlossaryReference({
  draft,
  table,
  update,
  disabled,
}: {
  draft: Knowledge;
  table: string;
  update: (next: Knowledge) => void;
  disabled: boolean;
}) {
  const [column, select] = useState("");
  const current = useRef<{ draft: Knowledge; column: string }>(null);
  useEffect(() => {
    current.current = disabled ? null : { draft, column };
    return () => { current.current = null; };
  }, [draft, column, disabled]);
  const fields = Object.entries(draft.tables[table]?.fields ?? {}).filter(
    ([key]) => decision(draft, table, key) !== "ignored",
  );
  const from = fields.find(([key]) => key === column);
  return (
    <div className="space-y-3">
      <label className="block max-w-md space-y-1 text-sm">
        <span>写入草稿字段</span>
        <select
          className="bg-background block w-full rounded-md border p-2"
          value={from ? column : ""}
          onChange={(event) => select(event.target.value)}
          disabled={disabled}
        >
          <option value="">选择本表的业务字段</option>
          {fields.map(([key, field]) => (
            <option key={key} value={key}>{displayName(key, field.label)}</option>
          ))}
        </select>
      </label>
      <EnterpriseGlossary
        defaultOpen
        disabled={disabled}
        fieldLabel={from ? displayName(from[0], from[1].label) : undefined}
        onApply={(term) => {
          // 等待版本确认期间，草稿或字段可能已经切换。
          if (!from || current.current?.draft !== draft || current.current.column !== column) {
            toast.error("字段或草稿已变动，请重新选择并引用。");
            return false;
          }
          const [key, field] = from;
          const values: Partial<BusinessField> = {
            label: term.name,
            definition: term.definition || field.definition,
            unit: term.unit || field.unit,
            aliases: term.aliases || field.aliases,
          };
          if (!window.confirm("将术语「" + term.name + "」填入字段「" + key + "」的草稿？")) return false;
          update(editFields(draft, table, [{ key, values, mark: "manual" }]));
          return true;
        }}
      />
    </div>
  );
}
