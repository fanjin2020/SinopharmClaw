import { isStaticWebsiteOnly } from "@/core/static-mode";

import type { User } from "./types";

export const WORKSPACE_ACCOUNT = "/workspace/account";
export const WORKSPACE_ADMIN = "/workspace/admin";

export const ADMIN_PAGES = {
  organization: "/workspace/admin/organization",
  companies: "/workspace/admin/companies",
  departments: "/workspace/admin/departments",
  users: "/workspace/admin/users",
  roles: "/workspace/admin/roles",
} as const;

export function canManageWorkspace(user: User | null | undefined) {
  return (
    user?.system_role === "admin" && !user.disabled && !isStaticWebsiteOnly()
  );
}
