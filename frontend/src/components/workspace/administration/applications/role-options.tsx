import type { Directory, Role } from "@/core/organization/directory";

export function RoleOptions({
  directory,
  role,
  onChange,
}: {
  directory: Directory;
  role: Role;
  onChange: (role: Role) => void;
}) {
  const items =
    directory.resources?.filter((item) => item.app_id === role.app_id) ?? [];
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
      {items.map(({ source_id, table_key, name }) => {
        const match = (r: Role["resources"][number]) =>
          r.source_id === source_id && r.table_key === table_key;
        return (
          <label key={source_id + "/" + table_key} className="flex gap-2">
            <input
              type="checkbox"
              checked={role.resources.some(match)}
              onChange={(e) =>
                onChange({
                  ...role,
                  resources: e.target.checked
                    ? [...role.resources, { source_id, table_key }]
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
        );
      })}
      <p className="text-muted-foreground text-xs leading-5">
        这里只列出本应用已发布的业务表、网页和接口。涉及多表关联时，请同时授权关联路径上的表。公司范围沿用用户管理的配置。
      </p>
    </fieldset>
  );
}
