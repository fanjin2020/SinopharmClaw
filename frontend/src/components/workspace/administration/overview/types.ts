import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import { applicationLink } from "@/core/organization/admin-links";

export const onboardingSteps = [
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

export type DispatchOverview = {
  settings: { enabled: boolean };
  agents: { id: string; skills: Record<string, string> }[];
  samples: { approved: boolean }[];
};

export type OpsJob = {
  job_id: string;
  submitted_at: string;
  delivery_status?:
    | "pending"
    | "sending"
    | "sent"
    | "failed"
    | "skipped"
    | null;
  delivery_attempt?: number;
  kind: string;
  status: "queued" | "running" | "completed" | "failed";
  started_at: string | null;
  finished_at: string | null;
  summary: string;
  result?: {
    scanned?: number;
    clean?: number;
    drifted?: number;
    errors?: number;
  } | null;
};

export type AlertWebhookInfo = {
  available?: boolean;
  enabled: boolean;
  channel: "feishu" | "wecom" | "generic";
  configured: boolean;
  masked_url: string;
  last_sent_at: string | null;
  last_status: string | null;
};

export type OpsHealth = {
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
    status?: "ok" | "failed" | "stale" | "unknown";
    ok: boolean;
    last_backup_at: string | null;
    filename: string | null;
    size_bytes: number | null;
    verified_tables: number | null;
    retention_days: number | null;
    disk_free_gb: number | null;
  };
  alert_webhook?: AlertWebhookInfo;
  async_jobs_status?: "available" | "unavailable";
  async_jobs?: OpsJob[];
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

export function formatBytes(bytes: number | null): string {
  if (!bytes || bytes <= 0) return "—";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}
