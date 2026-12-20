"use client";

import { Portal } from "@headlessui/react";
import { MenuIcon } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";

export type MobileNavLink = {
  href: string;
  label: string;
};

export function MobileNav({
  links,
  menuLabel = "Open menu",
  search,
}: {
  links: MobileNavLink[];
  menuLabel?: string;
  search?: ReactNode;
}) {
  const pathname = usePathname();
  const contentRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  // 文档路由切换时组件会保留，需主动关闭抽屉。
  const [openedPath, setOpenedPath] = useState(pathname);
  if (pathname !== openedPath) {
    setOpenedPath(pathname);
    setOpen(false);
  }

  useEffect(() => {
    if (!open) return;
    // 同页搜索结果只改变散列。
    const close = () => setOpen(false);
    window.addEventListener("hashchange", close);
    return () => window.removeEventListener("hashchange", close);
  }, [open]);

  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild className="md:hidden">
        <Button variant="ghost" size="icon" aria-label={menuLabel}>
          <MenuIcon className="size-5" />
        </Button>
      </SheetTrigger>
      <SheetContent
        ref={contentRef}
        side="right"
        className="w-64"
        aria-describedby={undefined}
        onClick={(event) => {
          // 再次选择当前锚点不会触发路由和散列变化，点击结果后直接关闭。
          if (
            event.target instanceof Element &&
            event.target.closest(".nextra-search-results a[href]")
          ) {
            setOpen(false);
          }
        }}
        onKeyDownCapture={(event) => {
          if (event.key !== "Enter" || !(event.target instanceof Element))
            return;
          const activeId = event.target.getAttribute("aria-activedescendant");
          const option = activeId ? document.getElementById(activeId) : null;
          if (
            !option?.matches(".nextra-search-results a[href]") ||
            !contentRef.current?.contains(option)
          )
            return;
          // 等待搜索框消费回车事件，中文输入法确认候选词时保持打开。
          const nativeEvent = event.nativeEvent;
          // 一个微任务可以运行在本土捕获和泡沫收听者之间。
          window.setTimeout(() => {
            if (nativeEvent.defaultPrevented && !nativeEvent.isComposing) {
              setOpen(false);
            }
          }, 0);
        }}
      >
        <SheetHeader>
          <SheetTitle className="font-serif text-xl">SinopharmClaw</SheetTitle>
        </SheetHeader>
        {search && (
          // 将搜索结果挂到抽屉内，确保触屏滚动不被对话框的滚动锁拦截。
          <Portal.Group as="div" target={contentRef}>
            <div className="px-4 [&_input]:h-11">{search}</div>
          </Portal.Group>
        )}
        <nav className="flex flex-col gap-1 px-4 text-base font-medium">
          {links.map((link) => (
            <Link
              key={link.href}
              href={link.href}
              onClick={() => setOpen(false)}
              className="text-secondary-foreground hover:text-foreground rounded-md py-2 transition-colors"
            >
              {link.label}
            </Link>
          ))}
        </nav>
      </SheetContent>
    </Sheet>
  );
}
