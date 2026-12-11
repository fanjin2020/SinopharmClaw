"use client";

import { useEffect } from "react";

import { ScrollArea } from "@/components/ui/scroll-area";
import { TrashView } from "@/components/workspace/trash/trash-view";
import {
  WorkspaceBody,
  WorkspaceContainer,
  WorkspaceHeader,
} from "@/components/workspace/workspace-container";
import { useI18n } from "@/core/i18n/hooks";
import { isStaticWebsiteOnly } from "@/core/static-mode";

/**
 * 垃圾生活于 ``/workspace/trash`` -
 * ``/workspace/projects/`` 下刻意地 NOT,其中活性
 * ``[id]`` 部分会吞入一升 ``trash`` 路径(spect §9).
 */
export default function TrashPage() {
  const { t } = useI18n();

  useEffect(() => {
    document.title = `${t.trash.title} - ${t.pages.appName}`;
  }, [t.trash.title, t.pages.appName]);

  // 静态演示模式有没有网关，并隐藏了每个工程表面。
  if (isStaticWebsiteOnly()) {
    return null;
  }

  return (
    <WorkspaceContainer>
      <WorkspaceHeader />
      <WorkspaceBody>
        <ScrollArea className="size-full">
          <TrashView />
        </ScrollArea>
      </WorkspaceBody>
    </WorkspaceContainer>
  );
}
