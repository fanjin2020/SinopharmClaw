"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, ArrowRight, CheckCircle2 } from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";

import { OpsHealthPanel } from "@/components/workspace/administration/overview/ops-health-panel";
import {
  onboardingSteps,
  type DispatchOverview,
  type OpsHealth,
  type OpsJob,
} from "@/components/workspace/administration/overview/types";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { applicationLink } from "@/core/organization/admin-links";
import type { Application } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

export default function AdminPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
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
  const opsQuery = useQuery({
    queryKey: ["admin-home-ops-health", user?.id],
    queryFn: ({ signal }) =>
      directoryApi<OpsHealth>("system/ops-health", "GET", undefined, signal),
    enabled: isAdmin,
    retry: false,
    refetchInterval: 60000,
  });

  const latest = opsQuery.data?.async_jobs?.[0];
  const active = latest?.status === "queued" || latest?.status === "running";
  const jobQuery = useQuery({
    queryKey: ["admin-drift-job", user?.id, latest?.job_id],
    enabled: isAdmin && active,
    queryFn: async ({ signal }) => {
      const job = await directoryApi<OpsJob>(
        `system/drift-scan/${latest!.job_id}`,
        "GET",
        undefined,
        signal,
      );
      if (job.status === "completed" || job.status === "failed") {
        void queryClient.invalidateQueries({
          queryKey: ["admin-home-ops-health", user?.id],
        });
      }
      return job;
    },
    retry: 1,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "completed" || status === "failed" ? false : 5000;
    },
  });

  if (user?.system_role === "regional_admin") redirect(ADMIN_PAGES.users);
  if (!isAdmin) return null;

  const apps = appsQuery.data ?? [];
  const enabledApps = apps.filter((a) => a.enabled).length;
  const totalSources = apps.reduce((n, a) => n + a.sources.length, 0);
  const dispatch = dispatchQuery.data;
  const ops = opsQuery.data;
  const pendingSamples =
    dispatch?.samples.filter((s) => !s.approved).length ?? 0;
  const totalSkills =
    dispatch?.agents.reduce((n, a) => n + Object.keys(a.skills).length, 0) ?? 0;
  const driftAlerts = ops?.drift_alerts ?? [];
  const job = active ? (jobQuery.data ?? latest) : latest;
  const counts = job?.result;

  const scanText = (() => {
    if (opsQuery.isLoading) return "正在读取巡检状态";
    if (
      opsQuery.isError ||
      ops?.async_jobs_status === "unavailable" ||
      (active && jobQuery.isError)
    ) {
      return "巡检状态暂不可用";
    }
    if (!job) return "暂无全库巡检记录";
    if (job.status === "queued") return "等待巡检";
    if (job.status === "running") return "正在巡检";
    if (job.status === "failed") return "巡检失败";
    if (!counts?.scanned) return "没有已检来源";
    if (counts.errors)
      return `${counts.errors} 个来源检查异常，${counts.drifted ?? 0} 个漂移`;
    if (counts.drifted) return `${counts.drifted} 个来源存在漂移`;
    if (driftAlerts.length) return "仍有历史漂移告警待核对";
    return counts.clean === counts.scanned
      ? "全部已检外库结构一致"
      : "结果不完整";
  })();

  const todos: { label: string; href: string; action: string }[] = [];
  if (appsQuery.isSuccess && apps.length === 0) {
    todos.push({
      label: "尚未创建业务应用，请先创建应用并连接数据源。",
      href: applicationLink("overview"),
      action: "去创建",
    });
  }
  for (const alert of driftAlerts) {
    todos.push({
      label: `数据源「${alert.source_name}」检测到结构漂移（缺表 ${alert.missing_tables_count} / 缺列 ${alert.missing_columns_count}，影响 ${alert.impacted_metrics_count} 个指标、${alert.impacted_skills_count} 个技能）。`,
      href: applicationLink("knowledge", {
        app: alert.app_id,
        source: alert.source_id,
      }),
      action: "去治理修复",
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
          实时查看应用、智能体、生产存储底座、企业 SSO 与飞书/企微运维告警状态。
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

      <OpsHealthPanel
        ops={ops}
        isLoading={opsQuery.isLoading}
        scanText={scanText}
        onRefetch={() => opsQuery.refetch()}
      />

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
          {onboardingSteps.map(({ label, detail, href }) => (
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
