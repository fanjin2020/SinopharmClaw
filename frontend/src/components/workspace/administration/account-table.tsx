import type { ReactNode } from "react";

import type { AdminUser } from "@/core/auth/admin-users";
import { useI18n } from "@/core/i18n/hooks";
import type { Directory } from "@/core/organization/directory";

// 管理身份只控制后台操作。业务角色按应用列出，数据范围仍以有效权限为准。
export function AccountTable({
  rows,
  directory,
  loading,
  actions,
}: {
  rows: AdminUser[];
  directory?: Directory;
  loading: boolean;
  actions: (row: AdminUser) => ReactNode;
}) {
  const { t } = useI18n();
  const text = t.administration.users;
  const units = new Map(directory?.units.map((unit) => [unit.id, unit.name]));
  if (!rows.length) return null;
  return (
    <div className="@container">
      <table
        aria-label={text.title}
        className="block w-full text-left text-sm @4xl:table @4xl:table-fixed"
      >
        <thead className="text-muted-foreground hidden @4xl:table-header-group">
          <tr className="border-b">
            <th scope="col" className="w-[21%] p-3 font-medium">
              {text.member}
            </th>
            <th scope="col" className="w-[20%] p-3 font-medium">
              {text.unit}
            </th>
            <th scope="col" className="w-[12%] p-3 font-medium">
              {text.authority}
            </th>
            <th scope="col" className="p-3 font-medium">
              {text.applications}
            </th>
            <th scope="col" className="w-72 p-3 text-right font-medium">
              {t.administration.records.actions}
            </th>
          </tr>
        </thead>
        <tbody className="block space-y-3 @4xl:table-row-group @4xl:space-y-0">
          {rows.map((row) => {
            const account = directory?.accounts[row.id];
            const appIds = new Set([
              ...(account?.app_ids ?? []),
              ...(account?.inherited_app_ids ?? []),
            ]);
            const apps = directory?.applications?.filter((app) =>
              appIds.has(app.id),
            );
            const identity =
              row.system_role === "admin"
                ? text.system
                : row.system_role === "regional_admin"
                  ? text.regional
                  : row.system_role === "user"
                    ? text.employee
                    : row.system_role;
            return (
              <tr
                key={row.id}
                className="hover:bg-muted/30 grid gap-3 rounded-lg border p-4 wrap-anywhere @xl:grid-cols-2 @4xl:table-row @4xl:rounded-none @4xl:border-0 @4xl:border-b @4xl:[&>*]:p-3"
              >
                <th scope="row" className="text-left font-normal">
                  {account?.record_id != null && (
                    <p className="font-medium">
                      {account.psnname} · {account.psncode}
                    </p>
                  )}
                  <p
                    className={
                      account?.record_id != null
                        ? "text-muted-foreground"
                        : "font-medium"
                    }
                  >
                    {row.email}
                  </p>
                  {account && account.record_id == null && (
                    <p className="text-muted-foreground">
                      {row.oauth_provider ? text.checkSSO : text.pending}
                    </p>
                  )}
                </th>
                <td>
                  {!account ? (
                    <span role="status">
                      {loading ? text.loading : text.unavailable}
                    </span>
                  ) : account.company_id ? (
                    <>
                      <p>{units.get(account.company_id) ?? text.unknown}</p>
                      {account.record_id != null && <p>{account.deptname}</p>}
                      <p className="text-muted-foreground">
                        {account.include_descendants == null
                          ? text.noScope
                          : account.include_descendants
                            ? text.branch
                            : text.own}
                        {account.valid_until && (
                          <>
                            {" "}
                            · {text.until} {account.valid_until}
                          </>
                        )}
                      </p>
                    </>
                  ) : (
                    text.unbound
                  )}
                </td>
                <td>
                  <p>{identity}</p>
                  <p className="text-muted-foreground inline-flex items-center gap-1.5">
                    <span
                      aria-hidden
                      className={
                        row.disabled
                          ? "bg-destructive size-1.5 rounded-full"
                          : "bg-chart-2 size-1.5 rounded-full"
                      }
                    />
                    {row.disabled ? text.disabled : text.active}
                  </p>
                </td>
                <td>
                  {account &&
                    (apps?.length
                      ? apps.map((app) => (
                          <p key={app.id}>
                            {app.name}
                            <span className="text-muted-foreground">
                              {" "}
                              ·{" "}
                              {directory?.roles
                                .filter(
                                  (r) =>
                                    r.app_id === app.id &&
                                    account.role_ids.includes(r.id),
                                )
                                .map((r) => r.name)
                                .join("、") || text.missingRole}
                            </span>
                          </p>
                        ))
                      : text.missingApp)}
                </td>
                <td className="flex flex-wrap items-center gap-2 @xl:col-span-2 @4xl:table-cell">
                  <div className="flex flex-wrap gap-1 @4xl:justify-end">
                    {actions(row)}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
