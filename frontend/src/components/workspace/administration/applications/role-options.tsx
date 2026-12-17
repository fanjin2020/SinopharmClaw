import type { Directory, Role } from "@/core/organization/directory";

export function RoleOptions({
  resources,
  role,
  onChange,
}: {
  resources: NonNullable<Directory["resources"]>;
  role: Role;
  onChange: (role: Role) => void;
}) {
  const items = resources.filter((item) => item.app_id === role.app_id);
  return (
    <fieldset className="space-y-2 rounded-xl border p-4 text-sm">
      <legend className="px-1 font-semibold">可用业务数据</legend>
      {role.app_id === "hr" && (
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
      {items.map(({ source_id, table_key, name, columns }) => {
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
