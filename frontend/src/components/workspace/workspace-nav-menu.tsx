"use client";

import { SettingsIcon } from "lucide-react";

import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { useSettingsDialog } from "./settings";
import { useWorkspaceSidebarExpanded } from "./workspace-sidebar-frame";

export function WorkspaceNavMenu() {
  const { openSettings } = useSettingsDialog();
  const isSidebarOpen = useWorkspaceSidebarExpanded();
  const { t } = useI18n();

  return (
    <SidebarMenu className="w-full">
      <SidebarMenuItem>
        <SidebarMenuButton
          type="button"
          size="lg"
          className={cn(
            "text-muted-foreground",
            !isSidebarOpen && "justify-center",
          )}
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
