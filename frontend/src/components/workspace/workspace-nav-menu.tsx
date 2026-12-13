"use client";

import { SettingsIcon, ShieldCheck, UserRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  WORKSPACE_ACCOUNT,
  ADMIN_PAGES,
  WORKSPACE_ADMIN,
  canManageWorkspace,
} from "@/core/auth/workspace-administration";
import { useI18n } from "@/core/i18n/hooks";
import { isStaticWebsiteOnly } from "@/core/static-mode";
import { cn } from "@/lib/utils";

import { useSettingsDialog } from "./settings";
import { useWorkspaceSidebarExpanded } from "./workspace-sidebar-frame";

export function WorkspaceNavMenu() {
  const { openSettings } = useSettingsDialog();
  const isSidebarOpen = useWorkspaceSidebarExpanded();
  const { t } = useI18n();
  const { user } = useAuth();
  const pathname = usePathname();
  const alignment = !isSidebarOpen && "justify-center";

  return (
    <SidebarMenu className="w-full">
      {canManageWorkspace(user) && (
        <SidebarMenuItem>
          <SidebarMenuButton
            asChild
            size="lg"
            isActive={
              pathname === WORKSPACE_ADMIN ||
              pathname.startsWith(WORKSPACE_ADMIN + "/")
            }
            className={cn("text-muted-foreground", alignment)}
          >
            <Link
              href={
                user?.system_role === "regional_admin"
                  ? ADMIN_PAGES.users
                  : WORKSPACE_ADMIN
              }
              aria-label={t.administration.title}
            >
              <ShieldCheck className="size-4" />
              {isSidebarOpen && <span>{t.administration.title}</span>}
            </Link>
          </SidebarMenuButton>
        </SidebarMenuItem>
      )}
      {user && !isStaticWebsiteOnly() && (
        <SidebarMenuItem>
          <SidebarMenuButton
            asChild
            size="lg"
            isActive={pathname === WORKSPACE_ACCOUNT}
            className={cn("text-muted-foreground", alignment)}
          >
            <Link href={WORKSPACE_ACCOUNT} aria-label={t.account.title}>
              <UserRound className="size-4" />
              {isSidebarOpen && <span>{t.account.title}</span>}
            </Link>
          </SidebarMenuButton>
        </SidebarMenuItem>
      )}
      <SidebarMenuItem>
        <SidebarMenuButton
          type="button"
          size="lg"
          className={cn("text-muted-foreground", alignment)}
          aria-haspopup="dialog"
          aria-label={t.common.settings}
          onClick={() => openSettings("appearance")}
        >
          <SettingsIcon className="size-4" />
          {isSidebarOpen && <span>{t.common.settings}</span>}
        </SidebarMenuButton>
      </SidebarMenuItem>
    </SidebarMenu>
  );
}
