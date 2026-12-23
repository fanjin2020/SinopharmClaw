"use client";

import dynamic from "next/dynamic";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";

import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { useWorkspaceLocation } from "@/components/workspace/workspace-location";
import { isAdministrationPath } from "@/core/auth/workspace-administration";
import { HANDBOOK_PATH } from "@/core/handbook/catalog";

// 后台直达时不加载聊天导航，也不注册会话轮询和工作台快捷键。
const WorkspaceSidebar = dynamic(() =>
  import("@/components/workspace/workspace-sidebar").then(
    (m) => m.WorkspaceSidebar,
  ),
);
const CommandPalette = dynamic(() =>
  import("@/components/workspace/command-palette").then(
    (m) => m.CommandPalette,
  ),
);

export function WorkspaceSurface({
  children,
  defaultOpen = true,
}: {
  children: ReactNode;
  defaultOpen?: boolean;
}) {
  const pathname = usePathname();
  // 桌面侧栏偏好跟随工作台，后台的树形筛选器有独立的展开状态。
  const [open, setOpen] = useState(defaultOpen);
  useWorkspaceLocation(pathname);

  const isHandbookPath =
    pathname === HANDBOOK_PATH || pathname.startsWith(`${HANDBOOK_PATH}/`);

  if (isAdministrationPath(pathname) || isHandbookPath) {
    return (
      <div className="bg-background flex h-dvh min-w-0 flex-col">
        {children}
      </div>
    );
  }
  return (
    <>
      <SidebarProvider className="h-screen" open={open} onOpenChange={setOpen}>
        <WorkspaceSidebar />
        <SidebarInset className="min-w-0">{children}</SidebarInset>
      </SidebarProvider>
      <CommandPalette />
    </>
  );
}
