"use client";

import {
  Bot,
  Building2,
  ChartColumn,
  MessagesSquare,
  Network,
  PanelsTopLeft,
  Route,
  ShieldCheck,
  UsersRound,
  Workflow,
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
  const admin = user?.system_role === "admin";
  // 分组顺序与工作流程一致。受限页面既不展示入口，也不挂载业务组件。
  const groups = [
    {
      title: "系统组织管理",
      items: [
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
      ],
    },
    {
      title: "应用管理",
      items: [
        {
          href: ADMIN_PAGES.applications,
          label: "系统应用管理",
          icon: PanelsTopLeft,
        },
      ],
    },
    {
      title: "智能体管理",
      items: [
        { href: ADMIN_PAGES.agents, label: "智能体管理", icon: Bot },
        { href: ADMIN_PAGES.routing, label: "智能调度中心", icon: Route },
        {
          href: ADMIN_PAGES.context,
          label: "聊天上下文",
          icon: MessagesSquare,
        },
      ],
    },
    {
      title: "用户权限管理",
      items: [
        { href: ADMIN_PAGES.roles, label: "角色管理", icon: ShieldCheck },
        { href: ADMIN_PAGES.users, label: text.users.title, icon: UsersRound },
      ],
    },
    {
      title: "用量统计",
      items: [
        {
          href: ADMIN_PAGES.tokens,
          label: "公司与账号用量",
          icon: ChartColumn,
        },
      ],
    },
  ]
    .map((group) => ({
      ...group,
      items: group.items.filter(
        ({ href }) =>
          admin ||
          href === ADMIN_PAGES.users ||
          href === ADMIN_PAGES.agents ||
          href === ADMIN_PAGES.tokens,
      ),
    }))
    .filter((group) => group.items.length);
  const active = groups.find((group) =>
    group.items.some((item) => item.href === pathname),
  );
  return (
    <WorkspaceSectionFrame title={text.title}>
      {canManageWorkspace(user) ? (
        <div className="bg-muted/25 flex h-full min-h-0 w-full flex-col lg:flex-row">
          <nav
            aria-label={text.title}
            className="bg-background flex shrink-0 gap-1 overflow-auto border-b px-3 py-2 lg:block lg:w-[196px] lg:border-r lg:border-b-0 lg:py-4"
          >
            {groups.map(({ title, items }) => (
              <section
                key={title}
                aria-label={title}
                className="shrink-0 lg:mb-5"
              >
                <h2 className="text-muted-foreground hidden px-3 pb-2 text-xs font-semibold tracking-wider lg:block">
                  {title}
                </h2>
                <ul className="flex gap-1 lg:flex-col">
                  {items.map(({ href, label, icon: Icon }) => (
                    <li key={href}>
                      <Link
                        href={href}
                        aria-current={pathname === href ? "page" : undefined}
                        className={cn(
                          "flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors",
                          pathname === href
                            ? "bg-teal-50 text-teal-800 ring-1 ring-teal-700/15 dark:bg-teal-900/40 dark:text-teal-200"
                            : "hover:bg-muted text-foreground/80",
                        )}
                      >
                        <Icon className="size-4 shrink-0" aria-hidden />
                        {label}
                      </Link>
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </nav>
          <div className="min-h-0 min-w-0 flex-1 overflow-auto">
            <div className="mx-auto w-full max-w-[1440px] p-3 sm:p-5 2xl:p-7">
              {active ? (
                <div className="bg-background space-y-5 rounded-2xl border p-4 shadow-xs xl:p-6">
                  {children}
                </div>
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
