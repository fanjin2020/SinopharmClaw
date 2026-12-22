"use client";

import {
  ArrowLeft,
  BookOpen,
  Bot,
  ChartColumn,
  Menu,
  Network,
  PanelsTopLeft,
  UserRound,
  UsersRound,
} from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  ADMIN_PAGES,
  WORKSPACE_ACCOUNT,
  WORKSPACE_ADMIN,
  canManageWorkspace,
} from "@/core/auth/workspace-administration";
import { HANDBOOK_PATH, canReadHandbook } from "@/core/handbook/catalog";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { useWorkspaceReturn } from "../workspace-location";

import { pageTab } from "./page-tabs";

export function AdministrationLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const pathname = usePathname();
  const returnPath = useWorkspaceReturn(user?.id);
  const text = t.administration;
  const nav = text.navigation;
  const admin = user?.system_role === "admin";
  const allowed = canManageWorkspace(user);

  // 菜单与页面共用同一份可见清单。分级管理员直达受限地址时也不挂载业务内容。
  const groups = [
    {
      title: nav.organization,
      icon: Network,
      pages: [
        { href: ADMIN_PAGES.organization, label: text.organization.title },
        { href: ADMIN_PAGES.companies, label: text.directory.companies },
        { href: ADMIN_PAGES.departments, label: text.directory.departments },
        { href: ADMIN_PAGES.employees, label: text.employees.title },
      ],
    },
    {
      title: nav.applications,
      icon: PanelsTopLeft,
      pages: [{ href: ADMIN_PAGES.applications, label: nav.applications }],
    },
    {
      title: nav.agents,
      icon: Bot,
      pages: [
        { href: ADMIN_PAGES.agents, label: nav.agentList },
        { href: ADMIN_PAGES.routing, label: nav.routing },
        { href: ADMIN_PAGES.context, label: nav.context },
      ],
    },
    {
      title: nav.permissions,
      icon: UsersRound,
      pages: [
        { href: ADMIN_PAGES.users, label: text.users.title },
        { href: ADMIN_PAGES.roles, label: nav.roles },
        { href: ADMIN_PAGES.audit, label: nav.audit },
      ],
    },
    {
      title: nav.usage,
      icon: ChartColumn,
      pages: [{ href: ADMIN_PAGES.tokens, label: nav.usage }],
    },
  ]
    .map((group) => ({
      ...group,
      pages: group.pages.filter(
        ({ href }) =>
          admin ||
          href === ADMIN_PAGES.users ||
          href === ADMIN_PAGES.agents ||
          href === ADMIN_PAGES.tokens,
      ),
    }))
    .filter((group) => group.pages.length);
  const active = groups.find((group) =>
    group.pages.some((item) => item.href === pathname),
  );
  const reachable = allowed && (!!active || pathname === WORKSPACE_ADMIN);

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <header className="bg-background shrink-0 border-b">
        <div className="flex flex-wrap items-center justify-between gap-x-3 px-4 md:px-6">
          <div className="flex h-14 items-center gap-2">
            {allowed && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-lg"
                    aria-label={nav.sections}
                    className="size-11 lg:hidden"
                  >
                    <Menu aria-hidden />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="start">
                  {groups.map((group) => (
                    <DropdownMenuItem
                      key={group.title}
                      asChild
                      className="min-h-11"
                    >
                      <Link
                        href={
                          group === active ? pathname : group.pages[0]!.href
                        }
                        aria-current={group === active ? "location" : undefined}
                      >
                        <group.icon aria-hidden />
                        {group.title}
                      </Link>
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            <Image
              className="hidden lg:block"
              src="/images/gorilla.svg"
              alt=""
              width={32}
              height={32}
              unoptimized
            />
            <span className="hidden text-base font-semibold sm:inline">
              {nav.brand}
            </span>
            <span className="text-sm font-medium sm:border-l sm:pl-3">
              <span className="hidden lg:inline">{text.title}</span>
              <span className="lg:hidden">{active?.title ?? text.title}</span>
            </span>
          </div>
          {allowed && (
            <nav
              aria-label={nav.sections}
              className="hidden flex-wrap gap-x-1 lg:flex"
            >
              {groups.map((group) => {
                const { title, icon: Icon, pages } = group;
                const current = active === group;
                return (
                  <Link
                    key={title}
                    href={current ? pathname : pages[0]!.href}
                    aria-current={current ? "location" : undefined}
                    className={cn(
                      "inline-flex min-h-9 items-center gap-2 rounded-md px-2.5 text-sm xl:px-3",
                      current
                        ? "bg-accent text-accent-foreground font-semibold"
                        : "text-muted-foreground hover:text-foreground hover:bg-muted",
                    )}
                  >
                    <Icon className="hidden size-4 xl:block" aria-hidden />
                    {title}
                  </Link>
                );
              })}
            </nav>
          )}
          <div className="flex items-center gap-1">
            {allowed && canReadHandbook(user) && (
              <Button
                asChild
                variant="ghost"
                size="icon"
                className="size-11 md:size-9"
              >
                <Link
                  href={HANDBOOK_PATH}
                  prefetch={false}
                  aria-label={t.sidebar.handbook}
                  title={t.sidebar.handbook}
                >
                  <BookOpen aria-hidden />
                </Link>
              </Button>
            )}
            <Button
              asChild
              variant="ghost"
              size="sm"
              className="min-h-11 min-w-11 md:min-h-9"
            >
              <Link href={returnPath} prefetch={false} aria-label={nav.back}>
                <ArrowLeft aria-hidden />
                <span className="max-sm:sr-only">{nav.back}</span>
              </Link>
            </Button>
            {allowed && (
              <Button
                variant="outline"
                size="icon"
                asChild
                className="size-11 rounded-full md:size-9"
              >
                <Link
                  href={WORKSPACE_ACCOUNT}
                  aria-label={t.account.title}
                  title={t.account.title}
                  prefetch={false}
                >
                  <UserRound aria-hidden />
                </Link>
              </Button>
            )}
          </div>
        </div>
        {allowed && active && active.pages.length > 1 && (
          <nav
            aria-label={nav.pages}
            className="flex flex-wrap gap-x-2 border-t px-4 md:px-6"
          >
            {active.pages.map(({ href, label }) => (
              <Link
                key={href}
                href={href}
                aria-current={pathname === href ? "page" : undefined}
                className={pageTab(pathname === href)}
              >
                {label}
              </Link>
            ))}
          </nav>
        )}
      </header>
      <main
        key={pathname}
        className="min-h-0 min-w-0 flex-1 space-y-5 overflow-auto p-4 md:p-6"
      >
        {reachable ? (
          children
        ) : (
          <div className="flex flex-wrap items-center gap-3">
            <p role="status" className="text-muted-foreground text-sm">
              {text.denied}
            </p>
            {allowed && (
              <Link className="text-primary underline" href={ADMIN_PAGES.users}>
                {nav.openUsers}
              </Link>
            )}
          </div>
        )}
      </main>
    </div>
  );
}
