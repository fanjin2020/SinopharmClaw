import type { Role } from "@/core/organization/directory";

export function RoleOptions({
  roles,
  value,
  onChange,
}: {
  roles: Role[];
  value: string[];
  onChange: (ids: string[]) => void;
}) {
  return (
    <div className="flex flex-wrap gap-3 text-sm">
      {roles.map((role) => (
        <label key={role.id} className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={value.includes(role.id)}
            onChange={(e) =>
              onChange(
                e.target.checked
                  ? [...value, role.id]
                  : value.filter((x) => x !== role.id),
              )
            }
          />
          {role.name}
        </label>
      ))}
      {!roles.length && <span>请先在角色管理中添加业务角色</span>}
    </div>
  );
}
