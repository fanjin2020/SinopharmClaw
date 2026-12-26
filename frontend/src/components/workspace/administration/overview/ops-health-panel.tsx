"use client";

import { useQueryClient } from "@tanstack/react-query";
import {
  Database,
  HardDrive,
  KeyRound,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { directoryApi } from "@/core/organization/directory";

import { AlertWebhookDrawer } from "./alert-webhook-drawer";
import { formatBytes, type OpsHealth } from "./types";

const DELIVERY_LABELS = {
  pending: "待发送",
  sending: "发送中",
  sent: "已受理",
  failed: "失败",
  skipped: "未启用",
} as const;

export function OpsHealthPanel({
  ops,
  isLoading,
  scanText,
  onRefetch,
}: {
  ops?: OpsHealth;
  isLoading: boolean;
  scanText: string;
  onRefetch: () => Promise<unknown>;
}) {
  const queryClient = useQueryClient();
  const [scanningDrift, setScanningDrift] = useState(false);
  const [clearingCache, setClearingCache] = useState(false);

  async function runFullDriftScan() {
    setScanningDrift(true);
    try {
      const result = await directoryApi<{ queued: boolean }>(
        "system/drift-scan",
        "POST",
      );
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      toast.success(
        result.queued ? "已提交全库漂移巡检" : "已有巡检任务，继续跟踪现有任务",
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "全库漂移巡检失败");
    } finally {
      setScanningDrift(false);
    }
  }

  async function handleClearCache() {
    setClearingCache(true);
    try {
      const res = await directoryApi<{
        cleared: number;
        status: string;
        shared: boolean;
      }>("system/closing-cache/clear", "POST");
      await queryClient.invalidateQueries({
        queryKey: ["admin-home-ops-health"],
      });
      if (res.status !== "success") {
        toast.error(
          `共享缓存失效未确认，本地清理 ${res.cleared} 条，请检查 Redis`,
        );
      } else {
        toast.success(
          `已清理本地 ${res.cleared} 条${res.shared ? "，共享缓存版本已切换" : ""}`,
        );
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "清理缓存失败");
    } finally {
      setClearingCache(false);
    }
  }

  async function retryAlert(id: string) {
    try {
      await directoryApi(`system/drift-scan/${id}/retry-alert`, "POST");
      toast.success("告警已重新排队");
      await onRefetch();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "告警重发失败");
    }
  }

  return (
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
            onClick={() => void runFullDriftScan()}
          >
            <RefreshCw
              size={14}
              className={scanningDrift ? "animate-spin" : ""}
            />
            {scanningDrift ? "提交中…" : "提交全库漂移巡检"}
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
            {isLoading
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
            {isLoading
              ? "…"
              : ops?.backup.status === "failed"
                ? "最近一次备份失败"
                : ops?.backup.status === "stale"
                  ? "备份已超出有效期"
                  : ops?.backup.ok && ops.backup.last_backup_at
                    ? new Date(ops.backup.last_backup_at).toLocaleString(
                        "zh-CN",
                      )
                    : "暂无可信备份记录"}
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
              (scanText === "全部已检外库结构一致"
                ? "text-teal-700 dark:text-teal-300"
                : "text-amber-700 dark:text-amber-300")
            }
          >
            {scanText}
          </p>
          <p className="text-muted-foreground">
            {ops?.async_jobs_status === "unavailable"
              ? "暂时无法读取巡检任务状态"
              : ops?.async_jobs?.[0]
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
            {isLoading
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
        <summary className="cursor-pointer font-medium">
          巡检任务与告警记录（最近 10 次）
        </summary>
        {!ops || ops.async_jobs_status === "unavailable"
          ? "任务状态暂不可用"
          : !ops.async_jobs?.length
            ? "暂无任务"
            : ops.async_jobs.map((entry) => (
                <div
                  key={entry.job_id}
                  className="mt-2 flex flex-wrap items-center gap-2 border-t pt-2"
                >
                  <time>{new Date(entry.submitted_at).toLocaleString()}</time>
                  <code className="break-all">{entry.job_id}</code>
                  <span>{entry.summary}</span>
                  {entry.delivery_status && (
                    <span>
                      告警：{DELIVERY_LABELS[entry.delivery_status]} · 尝试{" "}
                      {entry.delivery_attempt} 次
                    </span>
                  )}
                  {entry.delivery_status === "failed" && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => void retryAlert(entry.job_id)}
                    >
                      重发告警
                    </Button>
                  )}
                </div>
              ))}
      </details>

      <AlertWebhookDrawer info={ops?.alert_webhook} />
    </section>
  );
}
