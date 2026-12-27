"use client";

import { BellRing, CalendarClock, CheckCircle2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { NotificationGroupSelect } from "@/components/workspace/scheduled-tasks/notification-group";
import { createScheduledTask } from "@/core/scheduled-tasks/api";
import { browserTimeZone } from "@/core/scheduled-tasks/format";

import type { Published } from "./api";
import { field } from "./fields";

const SCHEDULE_PRESETS = [
  { label: "每月 5 号 09:00（月报推荐）", cron: "0 9 5 * *" },
  { label: "每月 1 号 09:00", cron: "0 9 1 * *" },
  { label: "每周一 09:00（周报）", cron: "0 9 * * 1" },
  { label: "每天 09:00（日报）", cron: "0 9 * * *" },
] as const;

const PERIOD_MODES = [
  { value: "latest_closed", label: "最新已关账月份（推荐，防未结账）" },
  { value: "last_month", label: "必须是上月（未关账时提示）" },
  { value: "last_6_months", label: "截至共同关账月的近 6 个月" },
] as const;

export function buildReportSubscription(
  skill: Pick<Published, "app_id" | "agent_id" | "id" | "revision">,
  periodMode: string,
  comparison: string,
  version: "fixed" | "latest",
) {
  if (!skill.app_id) throw new Error("缺少所属应用，请刷新技能目录。");
  return {
    application_id: skill.app_id,
    agent_id: skill.agent_id,
    skill_id: skill.id,
    revision: version === "fixed" ? skill.revision : null,
    period_mode: periodMode,
    comparison,
  };
}

export function buildSubscriptionPrompt(
  skill: Published,
  periodMode: string,
  comparison: string,
): string {
  const periodText =
    periodMode === "last_6_months"
      ? "截至共同关账月的近 6 个月连续趋势"
      : periodMode === "last_month"
        ? "上一个月（未关账时提示，不替换月份）"
        : "最新已关账月份";
  const compText = comparison ? `，并附带${comparison}分析` : "";
  return `请按我当前授权的数据范围，执行已发布业务技能「${skill.title}」（技能标识：${skill.id}），统计期间取${periodText}${compText}。请附带核验编号与摘要表。`;
}

export function SubscribeSkillDialog({
  skill,
  open,
  onOpenChange,
}: {
  skill: Published;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [title, setTitle] = useState(`定时推送 · ${skill.title}`);
  const [cron, setCron] = useState<string>(SCHEDULE_PRESETS[0].cron);
  const [periodMode, setPeriodMode] = useState<string>("latest_closed");
  const [comparison, setComparison] = useState<string>("同比");
  const [version, setVersion] = useState<"fixed" | "latest">("fixed");
  const available = Boolean(skill.automatic && skill.reference && skill.app_id);
  const [notificationGroupId, setNotificationGroupId] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [createdId, setCreatedId] = useState<string | null>(null);

  async function submit() {
    if (!available || !title.trim() || !cron.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const task = await createScheduledTask({
        context_mode: "fresh_thread_per_run",
        assistant_id: skill.reference,
        title: title.trim().slice(0, 120),
        prompt: buildSubscriptionPrompt(skill, periodMode, comparison),
        schedule_type: "cron",
        schedule_spec: {
          cron: cron.trim(),
          report_subscription: buildReportSubscription(
            skill,
            periodMode,
            comparison,
            version,
          ),
        },
        timezone: browserTimeZone(),
        notification_group_connection_id: notificationGroupId || null,
      });
      setCreatedId(task.id);
      toast.success("已创建技能定时订阅推送");
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建定时订阅失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          setError("");
          setCreatedId(null);
        }
        onOpenChange(next);
      }}
    >
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <BellRing size={18} className="text-teal-600" />
            订阅技能定时推送
          </DialogTitle>
          <DialogDescription>
            每次执行「{skill.title}」前核对您的实时角色和组织范围。
          </DialogDescription>
        </DialogHeader>

        {createdId ? (
          <div className="space-y-4 py-3 text-sm">
            <div className="flex items-start gap-2 rounded-lg border border-teal-600/30 bg-teal-600/10 p-3 text-teal-800 dark:text-teal-200">
              <CheckCircle2 size={18} className="mt-0.5 shrink-0" />
              <div>
                <p className="font-medium">定时订阅创建成功！</p>
                <p className="mt-1 text-xs opacity-90">
                  计划表达式：<code>{cron}</code> · 归属助手：{skill.agent_name}
                </p>
              </div>
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                onClick={() => onOpenChange(false)}
              >
                关闭
              </Button>
              <Button asChild>
                <Link
                  href={`/workspace/scheduled-tasks?task_id=${encodeURIComponent(createdId)}`}
                >
                  前往定时任务管理 →
                </Link>
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <div className="space-y-4 text-sm">
            <label className="block space-y-1">
              <span className="font-medium">订阅任务名称</span>
              <Input
                value={title}
                maxLength={120}
                disabled={busy}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>

            <div className="space-y-1.5">
              <span className="flex items-center gap-1.5 font-medium">
                <CalendarClock size={14} />
                推送频率
              </span>
              <div className="flex flex-wrap gap-1.5">
                {SCHEDULE_PRESETS.map((preset) => (
                  <Button
                    key={preset.cron}
                    type="button"
                    size="sm"
                    variant={cron === preset.cron ? "default" : "outline"}
                    className="h-7 text-xs"
                    disabled={busy}
                    onClick={() => setCron(preset.cron)}
                  >
                    {preset.label}
                  </Button>
                ))}
              </div>
              <Input
                aria-label="Cron 表达式"
                value={cron}
                disabled={busy}
                onChange={(e) => setCron(e.target.value)}
                placeholder="5 段 Cron 表达式，例如 0 9 5 * *"
                className="font-mono text-xs"
              />
            </div>

            <label className="block space-y-1">
              <span className="font-medium">技能版本</span>
              <select
                className={field}
                value={version}
                disabled={busy}
                onChange={(e) =>
                  setVersion(e.target.value === "fixed" ? "fixed" : "latest")
                }
              >
                <option value="fixed">
                  固定当前版本 V{skill.revision}（失效时提示）
                </option>
                <option value="latest">跟随最新已发布版本</option>
              </select>
            </label>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="block space-y-1">
                <span className="font-medium">统计期间策略</span>
                <select
                  className={field}
                  value={periodMode}
                  disabled={busy}
                  onChange={(e) => setPeriodMode(e.target.value)}
                >
                  {PERIOD_MODES.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block space-y-1">
                <span className="font-medium">对比方式</span>
                <select
                  className={field}
                  value={comparison}
                  disabled={busy}
                  onChange={(e) => setComparison(e.target.value)}
                >
                  <option value="">不比较</option>
                  <option value="同比">同比</option>
                  <option value="环比">环比</option>
                </select>
              </label>
            </div>

            <NotificationGroupSelect
              id="skill-subscribe-notify-group"
              value={notificationGroupId}
              onChange={setNotificationGroupId}
            />
            <p className="text-muted-foreground text-xs">
              按 {browserTimeZone()}{" "}
              计算上月。本人按通知设置接收结果提醒，所选群仅接收任务通知。查看报告时重新核验权限。
            </p>
            {!available && (
              <p role="alert" className="text-destructive text-xs">
                仅支持已获自动执行授权且绑定完整的技能，请核对发布设置。
              </p>
            )}

            {error && (
              <p role="alert" className="text-destructive text-xs">
                {error}
              </p>
            )}

            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => onOpenChange(false)}
              >
                取消
              </Button>
              <Button
                type="button"
                disabled={!available || busy || !title.trim() || !cron.trim()}
                onClick={() => void submit()}
              >
                {busy ? "创建中…" : "确认订阅定时推送"}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
