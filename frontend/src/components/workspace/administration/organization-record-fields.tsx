"use client";

import { Input } from "@/components/ui/input";
import { useI18n } from "@/core/i18n/hooks";
import type { OrganizationSourceField } from "@/core/organization/api";

const groups = ["basic", "detail", "source", "extension"] as const;

export function OrganizationRecordFields({
  fields,
  values,
  isEditing,
  readOnly,
  onChange,
}: {
  fields: OrganizationSourceField[];
  values: Record<string, string>;
  isEditing: boolean;
  readOnly: boolean;
  onChange: (name: string, value: string) => void;
}) {
  const { t } = useI18n();
  const text = t.administration.records;
  return (
    <div className="space-y-4">
      {groups.map((group) => (
        <details
          key={group}
          open={group === "basic" || group === "detail"}
          className="rounded-lg border p-3"
        >
          <summary className="cursor-pointer px-1 py-1 text-sm font-medium">
            {text[group]}
          </summary>
          <div className="mt-3 grid min-w-0 gap-4 sm:grid-cols-2">
            {fields
              .filter((field) => field.group === group)
              .map((field) => {
                const locked = isEditing && field.identity;
                const value = values[field.name] ?? "";
                const caption = `${field.label} (${field.name})`;
                return (
                  <label
                    key={field.name}
                    className="min-w-0 space-y-1.5 text-sm"
                  >
                    <span className="block">
                      {field.label}
                      <code className="text-muted-foreground ml-2 text-xs">
                        {field.name}
                      </code>
                      {field.required && !readOnly && (
                        <span aria-hidden className="ml-1">
                          *
                        </span>
                      )}
                    </span>
                    {readOnly ? (
                      <span className="block min-h-9 overflow-auto rounded border px-3 py-2 break-all whitespace-pre-wrap">
                        {value.length ? value : "—"}
                      </span>
                    ) : (
                      <Input
                        aria-label={caption}
                        title={
                          locked
                            ? text.identity
                            : field.source_type === "TIMESTAMP"
                              ? text.timestamp
                              : undefined
                        }
                        inputMode={
                          field.source_type === "NUMBER" ||
                          field.source_type === "INT"
                            ? "decimal"
                            : undefined
                        }
                        maxLength={
                          field.source_type === "VARCHAR2"
                            ? (field.length ?? undefined)
                            : undefined
                        }
                        readOnly={locked}
                        required={field.required && !locked}
                        value={value}
                        onChange={(event) =>
                          onChange(field.name, event.target.value)
                        }
                      />
                    )}
                  </label>
                );
              })}
          </div>
        </details>
      ))}
    </div>
  );
}
