import { useQuery, type QueryClient } from "@tanstack/react-query";

import type { AdminCall } from "@/core/api/business-routes";
import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";

import { ORGANIZATION_QUERY_KEY } from "./api";

export type Unit = {
  id: string;
  kind: "company" | "department";
  name: string;
  code: string;
  parent_id: string | null;
  company_id: string | null;
  active: boolean;
  set_id: string | null;
};
export type Permission = {
  source_id: string;
  table_key: string;
  permissions?: Record<string, string[]>;
  columns?: Record<string, { label: string; sensitive: boolean }>;
};
export type ApplicationOption = { id: string; name: string; enabled: boolean };
export type Role = {
  revision?: number;
  app_id: string;
  resources: Permission[];
  id: string;
  name: string;
  people_access: boolean;
  payroll_access: boolean;
};
export type RoleSummary = Omit<Role, "resources"> & {
  account_count: number;
  resource_count: number;
};
export type Employee = {
  record_id: number;
  psncode: string;
  psnname: string;
  deptname: string;
  postname?: string | null;
};
export type Assignment = {
  revision?: number;
  system_role?: string;
  company_id: string | null;
  record_id: number | null;
  include_descendants: boolean | null;
  valid_until?: string | null;
  role_ids: string[];
  app_ids: string[];
  inherited_app_ids?: string[];
};
export type Directory = {
  grantable_roles?: string[];
  grantable_apps?: string[];
  applications: ApplicationOption[];
  resources?: (Permission & { name: string; app_id: string })[];
  units: Unit[];
  roles: Role[];
  accounts: Record<
    string,
    Assignment & { company_id: string } & (Employee | { record_id: null })
  >;
};

export async function directoryApi<T>(
  ...[path, method = "GET", body, signal]: AdminCall
): Promise<T> {
  const res = await gatewayFetchRelative("/api/v1/admin/" + path, {
    method,
    signal,
    ...(body
      ? {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!res.ok) await throwGatewayApiError(res, "操作失败，请核对输入及权限");
  return (await res.json()) as T;
}
export function useDirectory(viewerId: string, params = "") {
  return useQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "business-directory", params],
    queryFn: ({ signal }) =>
      directoryApi<Directory>(
        params ? `directory?${params.replace(/^\?/, "")}` : "directory",
        "GET",
        undefined,
        signal,
      ),
    enabled: !!viewerId,
    retry: false,
  });
}
export function useRoleSummary(viewerId: string) {
  return useQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "role-summary"],
    queryFn: ({ signal }) =>
      directoryApi<{ roles: RoleSummary[]; applications: ApplicationOption[] }>(
        "directory/roles",
        "GET",
        undefined,
        signal,
      ),
    enabled: !!viewerId,
    retry: false,
  });
}

export function useRoleResources(viewerId: string, appId: string) {
  return useQuery({
    queryKey: [ORGANIZATION_QUERY_KEY, viewerId, "role-resources", appId],
    queryFn: ({ signal }) =>
      directoryApi<NonNullable<Directory["resources"]>>(
        `directory/role-resources?app_id=${encodeURIComponent(appId)}`,
        "GET",
        undefined,
        signal,
      ),
    enabled: !!viewerId && !!appId,
    retry: false,
  });
}

export async function refreshDirectory(client: QueryClient, viewerId: string) {
  await Promise.all(
    [
      ["admin-users"],
      [ORGANIZATION_QUERY_KEY, viewerId],
      ["agents"],
      ["system-applications"],
      ["managed-agents"],
      ["employee-search"],
      ["data-sources"],
    ].map((queryKey) => client.invalidateQueries({ queryKey })),
  );
}
