"use client";

import { WorkspaceBody, WorkspaceContainer } from "./workspace-container";
import { WorkspaceSidebarTrigger } from "./workspace-sidebar-trigger";

export function WorkspaceSectionFrame({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <WorkspaceContainer>
      <header className="flex h-14 shrink-0 items-center gap-3 border-b px-4 sm:px-6">
        <WorkspaceSidebarTrigger className="md:hidden" />
        <span className="text-sm font-medium">{title}</span>
      </header>
      <WorkspaceBody>{children}</WorkspaceBody>
    </WorkspaceContainer>
  );
}
