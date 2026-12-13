"use client";

import {
  Building2,
  PanelsTopLeft,
  Network,
  UsersRound,
  Workflow,
  ShieldCheck,
  Bot,
  ChartColumn,
  MessagesSquare,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { useAuth } from "@/core/auth/AuthProvider";
import {
  ADMIN_PAGES,
  canManageWorkspace,
} from "@/core/auth/workspace-administration";
import { useI18n } from "@/core/i18n/hooks";
import { cn } from "@/lib/utils";

import { WorkspaceSectionFrame } from "../workspace-section-frame";

export function AdministrationLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { t } = useI18n();
  const { user } = useAuth();
  const pathname = usePathname();
  const text = t.administration;
  const sections = [
    {
      href: ADMIN_PAGES.organization,
      label: text.organization.title,
      icon: Workflow,
    },
    {
      href: ADMIN_PAGES.companies,
      label: text.directory.companies,
      icon: Building2,
    },
    {
      href: ADMIN_PAGES.departments,
      label: text.directory.departments,
      icon: Network,
    },
    { href: ADMIN_PAGES.users, label: text.users.title, icon: UsersRound },
    { href: ADMIN_PAGES.roles, label: "角色管理", icon: ShieldCheck },
    {
      href: ADMIN_PAGES.applications,
      label: "系统应用管理",
      icon: PanelsTopLeft,
    },
    { href: ADMIN_PAGES.agents, label: "智能体管理", icon: Bot },
    { href: ADMIN_PAGES.tokens, label: "Token 管理", icon: ChartColumn },
    { href: ADMIN_PAGES.context, label: "聊天上下文", icon: MessagesSquare },
  ].filter(
    (item) =>
      user?.system_role === "admin" ||
      item.href === ADMIN_PAGES.users ||
      item.href === ADMIN_PAGES.agents ||
      item.href === ADMIN_PAGES.tokens,
  );
  return (
    <WorkspaceSectionFrame title={text.title}>
      {canManageWorkspace(user) ? (
        <div className="flex h-full min-h-0 w-full flex-col lg:flex-row">
          <nav
            aria-label={text.title}
            className="bg-sidebar shrink-0 border-b p-3 lg:w-48 lg:border-r lg:border-b-0"
          >
            <ul className="grid grid-cols-2 gap-1 sm:flex sm:flex-wrap lg:block lg:space-y-1">
              {sections.map(({ href, label, icon: Icon }) => (
                <li key={href}>
                  <Link
                    href={href}
                    aria-current={pathname === href ? "page" : undefined}
                    className={cn(
                      "flex items-center gap-2 rounded-md px-3 py-2 text-sm font-medium",
                      pathname === href
                        ? "bg-accent text-accent-foreground"
                        : "text-muted-foreground hover:bg-muted hover:text-foreground",
                    )}
                  >
                    <Icon className="size-4 shrink-0" aria-hidden />
                    {label}
                  </Link>
                </li>
              ))}
            </ul>
          </nav>
          <div className="min-h-0 min-w-0 flex-1 overflow-auto">
            <div className="mx-auto w-full max-w-6xl space-y-6 p-4 sm:p-6 lg:p-8">
              {sections.some((item) => item.href === pathname) ? (
                children
              ) : (
                <Link
                  className="text-primary underline"
                  href={ADMIN_PAGES.users}
                >
                  进入授权范围内的用户管理
                </Link>
              )}
            </div>
          </div>
        </div>
      ) : (
        <p role="status" className="text-muted-foreground p-6 text-sm">
          {text.denied}
        </p>
      )}
    </WorkspaceSectionFrame>
  );
}
