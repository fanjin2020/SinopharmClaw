"use client";

import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";
import { useI18n } from "@/core/i18n/hooks";
import { useIsMobile } from "@/hooks/use-mobile";

// 业务树只控制本页筛选。桌面收起时保留树的搜索和展开状态，移动端选中节点后关闭抽屉。
export function TreeLayout({
  tree,
  children,
  kind = "tree",
}: {
  tree: (close: () => void) => ReactNode;
  children: ReactNode;
  kind?: "tree" | "agentTree";
}) {
  const { t } = useI18n();
  const nav = t.administration.navigation;
  const id = useId();
  const mobile = useIsMobile();
  const [collapsed, setCollapsed] = useState(false);
  const [open, setOpen] = useState(false);

  return (
    <div className="flex min-w-0 flex-col items-start gap-4 md:flex-row">
      {mobile ? (
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetTrigger asChild>
            <Button variant="outline" className="min-h-11">
              <PanelLeftOpen aria-hidden />
              {nav[kind]}
            </Button>
          </SheetTrigger>
          <SheetContent
            side="left"
            aria-describedby={undefined}
            className="w-[min(90vw,22rem)] overflow-auto p-4"
          >
            <SheetHeader className="p-0">
              <SheetTitle>{nav[kind]}</SheetTitle>
            </SheetHeader>
            {open && tree(() => setOpen(false))}
          </SheetContent>
        </Sheet>
      ) : (
        <div
          className="sticky top-0 w-[230px] min-w-0 shrink-0 max-md:hidden"
          hidden={collapsed}
        >
          <div className="mb-2 flex items-center justify-between">
            <span className="text-sm font-medium">{nav[kind]}</span>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={nav.collapse}
              title={nav.collapse}
              aria-controls={id}
              aria-expanded={true}
              onClick={() => setCollapsed(true)}
            >
              <PanelLeftClose aria-hidden />
            </Button>
          </div>
          <div id={id}>{tree(() => undefined)}</div>
        </div>
      )}
      <div className="w-full min-w-0 md:flex-1">
        {!mobile && collapsed && (
          <Button
            variant="outline"
            size="sm"
            className="mb-3"
            aria-label={nav.expand}
            aria-controls={id}
            aria-expanded={false}
            onClick={() => setCollapsed(false)}
          >
            <PanelLeftOpen aria-hidden />
            {nav[kind]}
          </Button>
        )}
        {children}
      </div>
    </div>
  );
}
