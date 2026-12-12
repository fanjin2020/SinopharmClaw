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
  // 关闭导航( e.g )。 文档布局会保留
  // 此组件在页面之间挂载， 因此在渲染过程
  // 中重置， 而不是在路径不同时隐藏工作表。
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
      <SheetTrigger asChild className="sm:hidden">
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
          // 当前散列的输出结果既不是路径名，也不是变化。
          // 结果的导航处理器运行后会起泡。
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
          // 无头 UI 停止 Enter 传播。 选择处理器先运行，
          // 只有在处理密钥( 不是 IME 成分) 时才关闭。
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
          // 拉迪克斯的模式卷轴锁只允许其内容的后人。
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
