import { isStaticWebsiteOnly } from "@/core/static-mode";

import type { User } from "./types";

export const WORKSPACE_ACCOUNT = "/workspace/account";
export const WORKSPACE_ADMIN = "/workspace/admin";

export const ADMIN_PAGES = {
  organization: "/workspace/admin/organization",
  companies: "/workspace/admin/companies",
  departments: "/workspace/admin/departments",
  employees: "/workspace/admin/employees",
  users: "/workspace/admin/users",
  roles: "/workspace/admin/roles",
  agents: "/workspace/admin/agents",
  applications: "/workspace/admin/applications",
  tokens: "/workspace/admin/tokens",
  audit: "/workspace/admin/audit",
  context: "/workspace/admin/context",
  routing: "/workspace/admin/routing",
  systemSources: "/workspace/admin/system-connections",
  glossary: "/workspace/admin/glossary",
  studio: "/workspace/admin/studio",
  runtime: "/workspace/admin/runtime",
} as const;

export function isAdministrationPath(path: string) {
  return path === WORKSPACE_ADMIN || path.startsWith(WORKSPACE_ADMIN + "/");
}

export function canManageWorkspace(user: User | null | undefined) {
  return (
    (user?.system_role === "admin" || user?.system_role === "regional_admin") &&
    !user.disabled &&
    !isStaticWebsiteOnly()
  );
}
