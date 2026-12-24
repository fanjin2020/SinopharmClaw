"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowRight,
  BellRing,
  CheckCircle2,
  Database,
  HardDrive,
  KeyRound,
  RefreshCw,
  Send,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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

type OpsHealth = {
  database: { backend: string; healthy: boolean };
  redis: { configured: boolean; healthy: boolean };
  sso?: {
    oidc_configured: boolean;
    providers: string[];
    local_login_enabled: boolean;
  };
  closing_cache: {
    hits: number;
    misses: number;
    redis_hits: number;
    hit_rate: number;
    entries: number;
    ttl_seconds: number;
    redis_enabled: boolean;
  };
  backup: {
    available: boolean;
    ok: boolean;
    last_backup_at: string | null;
    filename: string | null;
    size_bytes: number | null;
    verified_tables: number | null;
    retention_days: number | null;
    disk_free_gb: number | null;
  };
  alert_webhook?: {
    enabled: boolean;
    channel: "feishu" | "wecom" | "generic";
    configured: boolean;
    masked_url: string;
    last_sent_at: string | null;
    last_status: string | null;
  };
  async_jobs?: {
    job_id: string;
    kind: string;
    status: "running" | "completed" | "failed";
    started_at: string;
    finished_at: string | null;
    summary: string;
  }[];
  drift_alerts: {
    app_id: string;
    source_id: string;
    source_name: string;
    checked_at: string;
    missing_tables_count: number;
    missing_columns_count: number;
    impacted_metrics_count: number;
    impacted_skills_count: number;
  }[];
};

function formatBytes(bytes: number | null): string {
  if (!bytes || bytes <= 0) return "—";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

export default function AdminPage() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const isAdmin = user?.system_role === "admin";
  const [scanningDrift, setScanningDrift] = useState(false);
  const [clearingCache, setClearingCache] = useState(false);
  const [savingWebhook, setSavingWebhook] = useState(false);
  const [testingWebhook, setTestingWebhook] = useState(false);
  const [webhookChannel, setWebhookChannel] = useState<
    "feishu" | "wecom" | "generic"
  >("feishu");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookEnabled, setWebhookEnabled] = useState(true);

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
  });

  if (user?.system_role === "regional_admin") redirect(ADMIN_PAGES.users);
  if (!isAdmin) return null;

  async function runFullDriftScan(asyncMode: boolean) {
    setScanningDrift(true);
    try {
      if (asyncMode) {
        await directoryApi("system/drift-scan?async_mode=true", "POST");
        await queryClient.invalidateQueries({
          queryKey: ["admin-home-ops-health"],
        });
        toast.success("已提交后台异步全库漂移巡检任务，稍后刷新查看结果");
      } else {
        const res = await directoryApi<{
          scanned: number;
          drifted: number;
          clean: number;
          errors: number;
        }>("system/drift-scan", "POST");
        await queryClient.invalidateQueries({
          queryKey: ["admin-home-ops-health"],
        });
        toast.success(
          `全库漂移巡检完成：共检 ${res.scanned} 个外库 · 正常 ${res.clean} · 漂移 ${res.drifted}${res.errors ? ` · 异常 ${res.errors}` : ""}`,
        );
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "全库漂移巡检失败");
    } finally {
      setScanningDrift(false);
    }
  }

  async function handleClearCache() {
    setClearingCache(true);
    try {
      const res = await directoryApi<{ cleared: number }>(
        "system/closing-cache/clear",
        "POST",
      );
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      toast.success(`已清理关账汇总缓存（共 ${res.cleared} 条）`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "清理缓存失败");
    } finally {
      setClearingCache(false);
    }
  }

  async function handleSaveWebhook() {
    setSavingWebhook(true);
    try {
      await directoryApi("system/alert-webhook", "PUT", {
        enabled: webhookEnabled,
        channel: webhookChannel,
        url: webhookUrl.trim(),
      });
      setWebhookUrl("");
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      toast.success("运维告警 Webhook 已保存");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存告警配置失败");
    } finally {
      setSavingWebhook(false);
    }
  }

  async function handleTestWebhook() {
    setTestingWebhook(true);
    try {
      await directoryApi("system/alert-webhook/test", "POST");
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      toast.success("测试告警已发送，请在飞书/企微群查收");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "测试告警发送失败");
    } finally {
      setTestingWebhook(false);
    }
  }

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

      <section className="space-y-3 rounded-xl border p-4 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 font-semibold">
            <Database size={16} className="text-teal-600" />
            生产底座、SSO 与数据治理健康
          </h2>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={scanningDrift}
              onClick={() => void runFullDriftScan(false)}
            >
              <RefreshCw
                size={14}
                className={scanningDrift ? "animate-spin" : ""}
              />
              {scanningDrift ? "巡检中…" : "立即全库漂移巡检"}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={scanningDrift}
              onClick={() => void runFullDriftScan(true)}
            >
              后台异步巡检
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={clearingCache}
              onClick={() => void handleClearCache()}
            >
              <Trash2 size={14} />
              {clearingCache ? "清理中…" : "清空关账缓存"}
            </Button>
          </div>
        </div>
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
          <div className="bg-muted/30 space-y-1 rounded-lg border p-3 text-xs">
            <p className="text-muted-foreground font-medium">主数据库与 Redis</p>
            <p className="text-sm font-semibold">
              {opsQuery.isLoading
                ? "…"
                : `${ops?.database.backend === "postgres" ? "PostgreSQL" : (ops?.database.backend ?? "未知")} · ${
                    ops?.redis.configured
                      ? ops.redis.healthy
                        ? "Redis 正常"
                        : "Redis 异常"
                      : "Redis 未配置"
                  }`}
            </p>
            <p className="text-muted-foreground">
              关账缓存命中率{" "}
              {ops
                ? `${(ops.closing_cache.hit_rate * 100).toFixed(1)}%（命中 ${ops.closing_cache.hits} / 本地 ${ops.closing_cache.entries} 条）`
                : "—"}
            </p>
          </div>
          <div className="bg-muted/30 space-y-1 rounded-lg border p-3 text-xs">
            <p className="text-muted-foreground flex items-center gap-1 font-medium">
              <HardDrive size={13} />
              自动备份与磁盘余量
            </p>
            <p className="text-sm font-semibold">
              {opsQuery.isLoading
                ? "…"
                : ops?.backup.available && ops.backup.ok
                  ? new Date(ops.backup.last_backup_at!).toLocaleString("zh-CN")
                  : "暂无自动备份记录"}
            </p>
            <p className="text-muted-foreground">
              {ops?.backup.available
                ? `${formatBytes(ops.backup.size_bytes)} · ${ops.backup.verified_tables ?? 0} 表 · 磁盘余 ${ops.backup.disk_free_gb ?? "—"} GB`
                : `磁盘可用 ${ops?.backup.disk_free_gb ?? "—"} GB`}
            </p>
          </div>
          <div className="bg-muted/30 space-y-1 rounded-lg border p-3 text-xs">
            <p className="text-muted-foreground flex items-center gap-1 font-medium">
              <ShieldAlert size={13} />
              外库结构漂移告警
            </p>
            <p
              className={
                "text-sm font-semibold " +
                (driftAlerts.length > 0
                  ? "text-amber-700 dark:text-amber-300"
                  : "text-teal-700 dark:text-teal-300")
              }
            >
              {opsQuery.isLoading
                ? "…"
                : driftAlerts.length > 0
                  ? `${driftAlerts.length} 个数据源存在漂移`
                  : "全部已检外库结构一致"}
            </p>
            <p className="text-muted-foreground">
              {ops?.async_jobs?.[0]
                ? `最近任务：${ops.async_jobs[0].summary}`
                : "检测到漂移将自动推送至运维告警群"}
            </p>
          </div>
          <div className="bg-muted/30 space-y-1 rounded-lg border p-3 text-xs">
            <p className="text-muted-foreground flex items-center gap-1 font-medium">
              <KeyRound size={13} />
              企业 SSO 单点登录
            </p>
            <p className="text-sm font-semibold">
              {opsQuery.isLoading
                ? "…"
                : ops?.sso?.providers.length
                  ? ops.sso.providers.join(" / ")
                  : "仅本地账号密码"}
            </p>
            <p className="text-muted-foreground">
              {ops?.sso?.oidc_configured
                ? "OIDC 企业单点登录已就绪"
                : "可在环境变量配置 OIDC / 飞书 / 企微 SSO"}
            </p>
          </div>
        </div>

        <details className="rounded-lg border p-3 text-xs">
          <summary className="flex cursor-pointer items-center justify-between gap-2 font-medium">
            <span className="flex items-center gap-1.5">
              <BellRing size={14} className="text-teal-600" />
              飞书 / 企微运维告警 Webhook 配置
            </span>
            <span className="text-muted-foreground">
              {ops?.alert_webhook?.configured
                ? `${ops.alert_webhook.enabled ? "已启用" : "已暂停"} · ${ops.alert_webhook.masked_url}${ops.alert_webhook.last_status ? ` · 最近：${ops.alert_webhook.last_status}` : ""}`
                : "未配置"}
            </span>
          </summary>
          <div className="mt-3 grid gap-2 md:grid-cols-[10rem_minmax(0,1fr)_auto]">
            <select
              aria-label="告警通道类型"
              className="bg-background h-9 rounded-md border px-2"
              value={webhookChannel}
              onChange={(e) =>
                setWebhookChannel(
                  e.target.value as "feishu" | "wecom" | "generic",
                )
              }
            >
              <option value="feishu">飞书机器人</option>
              <option value="wecom">企业微信机器人</option>
              <option value="generic">通用 Webhook</option>
            </select>
            <Input
              aria-label="Webhook 地址"
              placeholder={
                ops?.alert_webhook?.configured
                  ? "留空保留现有地址，或粘贴新 https:// Webhook 地址"
                  : "粘贴飞书/企微群机器人 https:// Webhook 地址"
              }
              value={webhookUrl}
              onChange={(e) => setWebhookUrl(e.target.value)}
            />
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-1.5 whitespace-nowrap">
                <input
                  type="checkbox"
                  checked={webhookEnabled}
                  onChange={(e) => setWebhookEnabled(e.target.checked)}
                />
                自动推送
              </label>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={savingWebhook}
                onClick={() => void handleSaveWebhook()}
              >
                {savingWebhook ? "保存中…" : "保存配置"}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={testingWebhook || !ops?.alert_webhook?.configured}
                onClick={() => void handleTestWebhook()}
              >
                <Send size={13} />
                {testingWebhook ? "发送中…" : "测试告警"}
              </Button>
            </div>
          </div>
        </details>
      </section>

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
