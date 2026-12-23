"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CheckCircle2, AlertCircle } from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";

import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { applicationLink } from "@/core/organization/admin-links";
import type { Application } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

const steps = [
  {
    label: "维护组织与账号",
    detail: "建立部门树，准备可用于验收的账号。",
    href: ADMIN_PAGES.organization,
  },
  {
    label: "创建应用和连接数据源",
    detail: "选择业务表，学习字段，核对指标口径后发布。",
    href: applicationLink("overview"),
  },
  {
    label: "配置业务角色和数据权限",
    detail: "为有权使用应用的账号分配角色及部门范围。",
    href: ADMIN_PAGES.roles,
  },
  {
    label: "发布业务技能",
    detail: "一键同步已发布指标，试跑并审核，发布到目标智能体。",
    href: ADMIN_PAGES.studio,
  },
  {
    label: "配置智能体和验证调度",
    detail: "核对智能体使用名单，用批量 A/B 测试验证后放量。",
    href: ADMIN_PAGES.agents,
  },
];

type DispatchOverview = {
  settings: { enabled: boolean };
  agents: { id: string; skills: Record<string, string> }[];
  samples: { approved: boolean }[];
};

export default function AdminPage() {
  const { user } = useAuth();
  const isAdmin = user?.system_role === "admin";
  const appsQuery = useQuery({
    queryKey: ["admin-home-apps", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<Application[]>("applications", "GET", undefined, signal),
    enabled: isAdmin,
    retry: false,
  });
  const dispatchQuery = useQuery({
    queryKey: ["admin-home-dispatch", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<DispatchOverview>("dispatch", "GET", undefined, signal),
    enabled: isAdmin,
    retry: false,
  });

  if (user?.system_role === "regional_admin") redirect(ADMIN_PAGES.users);
  if (!isAdmin) return null;

  const apps = appsQuery.data ?? [];
  const enabledApps = apps.filter((a) => a.enabled).length;
  const totalSources = apps.reduce((n, a) => n + a.sources.length, 0);
  const dispatch = dispatchQuery.data;
  const pendingSamples =
    dispatch?.samples.filter((s) => !s.approved).length ?? 0;
  const totalSkills =
    dispatch?.agents.reduce((n, a) => n + Object.keys(a.skills).length, 0) ?? 0;

  const todos: { label: string; href: string; action: string }[] = [];
  if (appsQuery.isSuccess && apps.length === 0) {
    todos.push({
      label: "尚未创建业务应用，请先创建应用并连接数据源。",
      href: applicationLink("overview"),
      action: "去创建",
    });
  }
  if (pendingSamples > 0) {
    todos.push({
      label: `智能调度中心有 ${pendingSamples} 条待审核训练样本。`,
      href: ADMIN_PAGES.routing + "?tab=samples",
      action: "去审核",
    });
  }
  if (dispatch && !dispatch.settings.enabled) {
    todos.push({
      label: "自动调度总开关当前已关闭，员工需手动选择智能体。",
      href: ADMIN_PAGES.routing,
      action: "查看策略",
    });
  }

  return (
    <section className="space-y-6">
      <header>
        <h1 className="text-xl font-semibold">管理总览与业务应用上线</h1>
        <p className="text-muted-foreground mt-1 text-sm">
          实时查看应用、智能体与调度运行状态，按需快速处理待办或推进新应用上线。
        </p>
      </header>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="bg-muted/40 rounded-xl border p-4">
          <p className="text-muted-foreground text-xs">已启用应用 / 数据源</p>
          <strong className="mt-1 block text-lg tabular-nums">
            {appsQuery.isLoading ? "…" : `${enabledApps} / ${totalSources}`}
          </strong>
        </div>
        <div className="bg-muted/40 rounded-xl border p-4">
          <p className="text-muted-foreground text-xs">可用智能体 / 绑定技能</p>
          <strong className="mt-1 block text-lg tabular-nums">
            {dispatchQuery.isLoading
              ? "…"
              : `${dispatch?.agents.length ?? 0} / ${totalSkills}`}
          </strong>
        </div>
        <div className="bg-muted/40 rounded-xl border p-4">
          <p className="text-muted-foreground text-xs">待审核调度样本</p>
          <strong className="mt-1 block text-lg tabular-nums">
            {dispatchQuery.isLoading ? "…" : pendingSamples}
          </strong>
        </div>
        <div className="bg-muted/40 rounded-xl border p-4">
          <p className="text-muted-foreground text-xs">自动调度状态</p>
          <strong className="mt-1 block text-lg">
            {dispatchQuery.isLoading
              ? "…"
              : dispatch?.settings.enabled
                ? "已开启"
                : "已关闭"}
          </strong>
        </div>
      </div>

      <section className="space-y-2 rounded-xl border p-4 text-sm">
        <h2 className="flex items-center gap-2 font-semibold">
          {todos.length > 0 ? (
            <AlertCircle size={16} className="text-amber-600" />
          ) : (
            <CheckCircle2 size={16} className="text-teal-600" />
          )}
          待办提醒
        </h2>
        {todos.length === 0 ? (
          <p className="text-muted-foreground text-xs">
            当前没有阻塞待办项，可随时在各模块查看健康度与运行洞察。
          </p>
        ) : (
          <ul className="space-y-2">
            {todos.map((item) => (
              <li
                key={item.label}
                className="flex flex-wrap items-center justify-between gap-2 border-t pt-2 text-xs"
              >
                <span>{item.label}</span>
                <Link
                  href={item.href}
                  className="text-primary shrink-0 underline underline-offset-4"
                >
                  {item.action} →
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>

      <div className="space-y-2">
        <h2 className="text-sm font-semibold">首次配置与上线流程</h2>
        <ol className="grid max-w-3xl gap-2">
          {steps.map(({ label, detail, href }) => (
            <li key={href}>
              <Link
                href={href}
                className="hover:bg-muted/50 flex items-center justify-between gap-3 rounded-lg border p-4"
              >
                <span>
                  <span className="block text-sm font-medium">{label}</span>
                  <span className="text-muted-foreground mt-1 block text-sm">
                    {detail}
                  </span>
                </span>
                <ArrowRight size={16} aria-hidden />
              </Link>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}
