"use client";

import {
  ArrowLeft,
  BookOpen,
  Bot,
  ChartColumn,
  Layers3,
  Menu,
  Network,
  PanelsTopLeft,
  UserRound,
} from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { useCallback, useRef } from "react";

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
import {
  applicationLink,
  applicationView,
  withAdminScope,
} from "@/core/organization/admin-links";
import { cn } from "@/lib/utils";

import { useWorkspaceReturn } from "../workspace-location";

import { AdministrationGuard } from "./navigation-guard";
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

  const params = useSearchParams();
  const scope = { app: params?.get("app") ?? undefined };
  const view = applicationView(params?.get("view") ?? null);
  const guard = useRef<(() => boolean) | undefined>(undefined);
  const registerGuard = useCallback((check: () => boolean) => {
    guard.current = check;
    return () => {
      if (guard.current === check) guard.current = undefined;
    };
  }, []);
  const confirmNavigation = (event: { preventDefault: () => void }) => {
    if (guard.current && !guard.current()) event.preventDefault();
  };
  const organize = [
    ADMIN_PAGES.organization,
    ADMIN_PAGES.companies,
    ADMIN_PAGES.departments,
  ];
  const inOrganization = organize.some((page) => page === pathname);
  const pages = (
    href: string,
    label: string,
    regional = false,
    current = pathname === href,
  ) => ({ href, label, regional, current, path: href.split("?")[0] });
  const activeView =
    view === "knowledge" ? "sources" : view === "joint" ? "metrics" : view;
  const applications = (value: typeof view, label: string) =>
    pages(
      applicationLink(value, scope),
      label,
      false,
      pathname === ADMIN_PAGES.applications && activeView === value,
    );
  // 页面准入仍以原系统角色为准。链接携带应用标识只用于恢复界面。
  const groups = [
    {
      title: nav.organization,
      icon: Network,
      pages: [
        pages(
          ADMIN_PAGES.organization,
          text.organization.title,
          false,
          inOrganization,
        ),
        pages(ADMIN_PAGES.employees, text.employees.title),
        pages(ADMIN_PAGES.users, text.users.title, true),
        pages(ADMIN_PAGES.roles, nav.roles),
      ],
    },
    {
      title: nav.applications,
      icon: PanelsTopLeft,
      pages: [
        applications("overview", nav.applicationOverview),
        applications("sources", nav.sourcesAndDictionary),
        applications("metrics", nav.metricsAndJoint),
        applications("quality", nav.qualityCases),
        pages(ADMIN_PAGES.systemSources, nav.systemConnections),
      ],
    },
    {
      title: nav.studio,
      icon: Layers3,
      pages: [
        pages(
          withAdminScope(ADMIN_PAGES.studio, scope),
          nav.studioDesk,
          false,
          pathname === ADMIN_PAGES.studio,
        ),
      ],
    },
    {
      title: nav.agents,
      icon: Bot,
      pages: [
        pages(ADMIN_PAGES.agents, nav.agentList, true),
        pages(ADMIN_PAGES.routing, nav.routing),
        pages(ADMIN_PAGES.context, nav.context),
      ],
    },
    {
      title: nav.operations,
      icon: ChartColumn,
      pages: [
        pages(ADMIN_PAGES.tokens, nav.usage, true),
        pages(ADMIN_PAGES.audit, nav.audit),
        pages(ADMIN_PAGES.runtime, nav.runtime, true),
      ],
    },
  ]
    .map((group) => ({
      ...group,
      pages: group.pages.filter((page) => admin || page.regional),
    }))
    .filter((group) => group.pages.length);
  const active = groups.find((group) =>
    group.pages.some((page) => page.current || page.path === pathname),
  );
  const reachable = allowed && (!!active || pathname === WORKSPACE_ADMIN);
  const currentHref = params?.size
    ? pathname + "?" + params.toString()
    : pathname;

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
                  {admin && (
                    <DropdownMenuItem asChild className="min-h-11">
                      <Link
                        href={WORKSPACE_ADMIN}
                        onNavigate={confirmNavigation}
                      >
                        {text.title}
                      </Link>
                    </DropdownMenuItem>
                  )}
                  {groups.map((group) => (
                    <DropdownMenuItem
                      key={group.title}
                      asChild
                      className="min-h-11"
                    >
                      <Link
                        href={
                          group === active ? currentHref : group.pages[0]!.href
                        }
                        onNavigate={confirmNavigation}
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
              <Link
                href={WORKSPACE_ADMIN}
                onNavigate={confirmNavigation}
                className="hidden hover:underline lg:inline"
              >
                {text.title}
              </Link>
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
                    href={current ? currentHref : pages[0]!.href}
                    onNavigate={confirmNavigation}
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
                  onNavigate={confirmNavigation}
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
              <Link
                href={returnPath}
                onNavigate={confirmNavigation}
                prefetch={false}
                aria-label={nav.back}
              >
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
                  onNavigate={confirmNavigation}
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
            {active.pages.map(({ href, label, current }) => (
              <Link
                key={href}
                href={href}
                onNavigate={confirmNavigation}
                aria-current={current ? "page" : undefined}
                className={pageTab(current)}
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
          <AdministrationGuard.Provider value={registerGuard}>
            {inOrganization && (
              <nav
                aria-label={nav.organizationViews}
                className="flex flex-wrap gap-2 border-b"
              >
                {[
                  [ADMIN_PAGES.organization, nav.organizationTree],
                  [ADMIN_PAGES.companies, text.directory.companies],
                  [ADMIN_PAGES.departments, text.directory.departments],
                ].map(([href, label]) => (
                  <Link
                    key={href}
                    href={href!}
                    aria-current={pathname === href ? "page" : undefined}
                    className={pageTab(pathname === href)}
                  >
                    {label}
                  </Link>
                ))}
              </nav>
            )}
            {children}
          </AdministrationGuard.Provider>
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
