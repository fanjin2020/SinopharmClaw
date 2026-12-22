import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { Directory, Role } from "@/core/organization/directory";

export function RoleOptions({
  resources,
  role,
  onChange,
  focusSource,
}: {
  focusSource?: string;
  resources: NonNullable<Directory["resources"]>;
  role: Role;
  onChange: (role: Role) => void;
}) {
  const items = resources.filter((item) => item.app_id === role.app_id);
  const [showAll, setShowAll] = useState(false);
  const visible =
    !focusSource || showAll
      ? items
      : items.filter((item) => item.source_id === focusSource);
  return (
    <fieldset className="space-y-2 rounded-xl border p-4 text-sm">
      <legend className="px-1 font-semibold">可用业务数据</legend>
      {focusSource && (
        <div className="flex items-center gap-2">
          <p role="status">
            {items.some((item) => item.source_id === focusSource)
              ? "当前定位到发布来源。新字段请核对用途后授权。"
              : "发布来源暂无可授权资源，请核对发布状态。"}
          </p>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => setShowAll(!showAll)}
          >
            {showAll ? "仅看发布来源" : "查看全部来源"}
          </Button>
        </div>
      )}
      {role.app_id === "hr" && (!focusSource || showAll) && (
        <>
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={role.people_access}
              onChange={(e) =>
                onChange({ ...role, people_access: e.target.checked })
              }
            />
            人员明细与人员统计
          </label>
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={role.payroll_access}
              onChange={(e) =>
                onChange({ ...role, payroll_access: e.target.checked })
              }
            />
            薪资汇总与分析
          </label>
        </>
      )}
      {visible.map(({ source_id, table_key, name, columns }) => {
        const match = (r: Role["resources"][number]) =>
          r.source_id === source_id && r.table_key === table_key;
        const selected = role.resources.find(match);
        return (
          <section key={source_id + "/" + table_key} className="space-y-2">
            <label className="flex gap-2">
              <input
                type="checkbox"
                checked={role.resources.some(match)}
                onChange={(e) =>
                  onChange({
                    ...role,
                    resources: e.target.checked
                      ? [
                          ...role.resources,
                          { source_id, table_key, permissions: {} },
                        ]
                      : role.resources.filter((v) => !match(v)),
                  })
                }
              />
              <span>
                {name}
                {table_key && (
                  <small className="text-muted-foreground ml-2">
                    {table_key}
                  </small>
                )}
              </span>
            </label>
            {selected && columns && (
              <details className="ml-4 rounded-lg border px-3 py-2">
                <summary className="cursor-pointer">
                  字段权限 · 已授权{" "}
                  {
                    Object.values(selected.permissions ?? {}).filter(
                      (v) => v.length > 0,
                    ).length
                  }{" "}
                  / {Object.keys(columns).length}
                </summary>
                <BulkPurposes
                  columns={columns}
                  permissions={selected.permissions ?? {}}
                  apply={(permissions) =>
                    onChange({
                      ...role,
                      resources: role.resources.map((resource) =>
                        match(resource)
                          ? { ...resource, permissions }
                          : resource,
                      ),
                    })
                  }
                />
                <div className="max-h-72 overflow-auto">
                  {Object.entries(columns).map(([col, meta]) => (
                    <div
                      key={col}
                      className="flex flex-wrap items-center gap-3 border-b py-2 text-xs"
                    >
                      <span className="mr-auto">
                        {meta.label} · {col} {meta.sensitive && "（敏感）"}
                      </span>
                      {Object.entries({
                        aggregate: "汇总",
                        group: "分组",
                        export: "导出",
                      }).map(([op, label]) => {
                        const grants = selected.permissions?.[col] ?? [];
                        return (
                          <label key={op} className="flex gap-1">
                            <input
                              type="checkbox"
                              checked={grants.includes(op)}
                              onChange={(e) => {
                                const next = e.target.checked
                                  ? [...grants, op]
                                  : grants.filter((x) => x !== op);
                                onChange({
                                  ...role,
                                  resources: role.resources.map((r) =>
                                    match(r)
                                      ? {
                                          ...r,
                                          permissions: {
                                            ...r.permissions,
                                            [col]: next,
                                          },
                                        }
                                      : r,
                                  ),
                                });
                              }}
                            />
                            {label}
                          </label>
                        );
                      })}
                    </div>
                  ))}
                </div>
              </details>
            )}
          </section>
        );
      })}
      <p className="text-muted-foreground text-xs leading-5">
        这里只列出本应用已发布的业务表、网页和接口。涉及多表关联时，请同时授权关联路径上的表。部门范围沿用用户管理的配置。
      </p>
    </fieldset>
  );
}

const purposes = { aggregate: "汇总", group: "分组", export: "导出" } as const;
type Purpose = keyof typeof purposes;

function BulkPurposes({
  columns,
  permissions,
  apply,
}: {
  columns: Record<string, { label: string; sensitive?: boolean }>;
  permissions: Record<string, string[]>;
  apply: (permissions: Record<string, string[]>) => void;
}) {
  const [fields, setFields] = useState<string[]>([]);
  const [selectedUses, setUses] = useState<Purpose[]>([]);
  const [remove, setRemove] = useState(false);
  const [preview, setPreview] = useState(false);
  const changes = fields
    .filter((key) => Object.hasOwn(columns, key))
    .flatMap((key) => {
      const current = permissions[key] ?? [];
      const next = remove
        ? current.filter((use) => !selectedUses.includes(use as Purpose))
        : Array.from(new Set([...current, ...selectedUses]));
      return next.length === current.length ? [] : [{ key, current, next }];
    });
  const display = (uses: string[]) =>
    uses.map((use) => purposes[use as Purpose] ?? use).join("、") || "无";
  function confirmBatch() {
    if (!changes.length) return;
    if (
      !remove &&
      changes.some(({ key }) => columns[key]?.sensitive) &&
      !window.confirm(
        "本次将增加敏感字段的用途权限。请先核对所选角色及授权范围，确认加入草稿？",
      )
    )
      return;
    apply({
      ...permissions,
      ...Object.fromEntries(changes.map(({ key, next }) => [key, next])),
    });
    setPreview(false);
    setFields([]);
    setUses([]);
  }

  return (
    <details className="my-2 space-y-2 rounded-md border p-2">
      <summary className="cursor-pointer">批量调整字段用途</summary>
      <label className="flex items-center gap-2">
        批量操作
        <select
          aria-label="批量操作"
          className="rounded border p-1"
          value={remove ? "remove" : "add"}
          onChange={(event) => {
            setRemove(event.target.value === "remove");
            setPreview(false);
          }}
        >
          <option value="add">增加用途</option>
          <option value="remove">移除用途</option>
        </select>
      </label>
      <div className="flex flex-wrap gap-3">
        {(Object.keys(purposes) as Purpose[]).map((use) => (
          <label key={use} className="flex gap-1">
            <input
              type="checkbox"
              aria-label={"批量用途" + purposes[use]}
              checked={selectedUses.includes(use)}
              onChange={(event) => {
                setUses(
                  event.target.checked
                    ? [...selectedUses, use]
                    : selectedUses.filter((item) => item !== use),
                );
                setPreview(false);
              }}
            />
            批量用途{purposes[use]}
          </label>
        ))}
      </div>
      <div aria-label="选择批量字段" className="max-h-36 overflow-auto">
        {Object.entries(columns).map(([key, column]) => (
          <label key={key} className="flex gap-2">
            <input
              type="checkbox"
              checked={fields.includes(key)}
              onChange={(event) => {
                setFields(
                  event.target.checked
                    ? [...fields, key]
                    : fields.filter((field) => field !== key),
                );
                setPreview(false);
              }}
            />
            批量选择 {column.label} · {key} {column.sensitive && "（敏感）"}
          </label>
        ))}
      </div>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={!changes.length}
        onClick={() => setPreview(true)}
      >
        预览授权差异
      </Button>
      {preview && changes.length > 0 && (
        <div className="space-y-2">
          <ul className="max-h-36 overflow-auto">
            {changes.map(({ key, current, next }) => (
              <li key={key}>
                {key} · {display(current)} → {display(next)}
              </li>
            ))}
          </ul>
          <Button type="button" size="sm" onClick={confirmBatch}>
            应用到当前草稿
          </Button>
          <p className="text-muted-foreground text-xs">
            保存角色后，改动才会生效。
          </p>
        </div>
      )}
    </details>
  );
}
