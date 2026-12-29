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
import {
  NotificationGroupSelect,
  NotificationGroupSummary,
} from "@/components/workspace/scheduled-tasks/notification-group";
import { useI18n } from "@/core/i18n/hooks";
import { createScheduledTask } from "@/core/scheduled-tasks/api";
import { describeTaskSchedule } from "@/core/scheduled-tasks/cron";
import { describeScheduledTaskError } from "@/core/scheduled-tasks/errors";
import { browserTimeZone } from "@/core/scheduled-tasks/format";

import type { Published, Trial, Workspace } from "./api";
import { field } from "./fields";
import { useTrialAvailability } from "./trial-availability";
import {
  comparisonPeriod,
  monthCount,
  periodLabel,
  shiftMonth,
} from "./trial-period";

const SCHEDULE_PRESETS = [
  { label: "每月 5 号 09:00（月报推荐）", cron: "0 9 5 * *" },
  { label: "每月 1 号 09:00", cron: "0 9 1 * *" },
  { label: "每周一 09:00（周报）", cron: "0 9 * * 1" },
  { label: "每天 09:00（日报）", cron: "0 9 * * *" },
] as const;

const PERIOD_MODES = [
  { value: "latest_closed", label: "最新共同关账月" },
  { value: "last_month", label: "必须是上月（未关账时提示）" },
  { value: "last_6_months", label: "截至共同关账月的近 6 个月" },
] as const;

export function buildReportSubscription(
  skill: Pick<Published, "app_id" | "agent_id" | "id" | "revision">,
  periodMode: string,
  comparison: string,
  version: "fixed" | "latest",
  scope: Scope,
) {
  if (!skill.app_id) throw new Error("缺少所属应用，请刷新技能目录。");
  if (scope.scope_mode === "fixed" && !scope.companies.length)
    throw new Error("固定范围至少需要一家公司。");
  return {
    ...scope,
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
  scope?: Scope,
): string {
  const range =
    scope?.scope_mode === "fixed"
      ? "订阅固定的 " + scope.companies.length + " 家公司及当时的部门授权"
      : "执行时的动态全部授权范围";
  const periodText =
    periodMode === "last_6_months"
      ? "截至共同关账月的近 6 个月连续趋势"
      : periodMode === "last_month"
        ? "上一个月（未关账时提示，不替换月份）"
        : "最新已关账月份";
  const compText = comparison ? `，并附带${comparison}分析` : "";
  return `请按${range}，执行已发布业务技能「${skill.title}」（技能标识：${skill.id}），统计期间取${periodText}${compText}。请附带核验编号与摘要表。`;
}

type Scope =
  | { scope_mode: "fixed"; companies: string[] }
  | { scope_mode: "dynamic" };

type SubscribeProps = {
  skill: Published;
  trial?: Trial;
  companies?: Workspace["companies"];
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

function CompanyNames({ items }: { items: Workspace["companies"] }) {
  return (
    <div className="max-h-24 overflow-y-auto break-all">
      {items.map(({ name, code }) => name || code).join("、")}
    </div>
  );
}

// 只用当前元数据提示关账进度，未来执行月份仍由调度按届时的授权和关账记录确定。
function SubscriptionAvailability({
  skill,
  scope,
  periodMode,
  comparison,
}: {
  skill: Published;
  scope: Scope;
  periodMode: string;
  comparison: Trial["comparison"];
}) {
  const now = new Date();
  const current =
    String(now.getFullYear()) +
    "-" +
    String(now.getMonth() + 1).padStart(2, "0");
  const end = shiftMonth(current, -1);
  const six = periodMode === "last_6_months";
  const { result, retry } = useTrialAvailability(
    `/${encodeURIComponent(skill.app_id ?? "")}`,
    {
      published: skill,
      trial: {
        mode: "live",
        perspective: "self",
        comparison,
        companies: scope.scope_mode === "fixed" ? scope.companies : [],
        month: six ? shiftMonth(end, -5) : end,
        ...(six ? { end_month: end } : {}),
      },
    },
  );
  const latest = result?.latest_closed;
  const first = latest && shiftMonth(latest, six ? -5 : 0);
  return (
    <div className="text-muted-foreground flex items-center gap-2 text-xs">
      <p role="status">
        {result === undefined
          ? "正在核验订阅条件…"
          : !result
            ? "暂时无法核验，请检查版本与授权后重试。"
            : periodMode === "last_month"
              ? "按当前日期，上月 " +
                end +
                (result.state === "closed"
                  ? " 已共同关账。"
                  : result.state === "pending"
                    ? " 尚未共同关账。"
                    : " 关账状态未知。")
              : first && latest && monthCount(first, latest)
                ? "按当前版本和范围，最新可用期间为 " +
                  periodLabel(first, latest) +
                  "。"
                : "当前未核实到符合订阅条件的已关账期间。"}
        触发时将重新核验。
      </p>
      {result === null && (
        <Button size="sm" variant="outline" onClick={retry}>
          重新核验
        </Button>
      )}
    </div>
  );
}

export function SubscribeSkillDialog(props: SubscribeProps) {
  if (!props.open) return null;
  const { skill, trial, companies } = props;
  // 打开时读取最新条件。应用、技能、版本或授权变化后不能复用上一次的范围确认。
  return (
    <SubscriptionForm
      key={JSON.stringify([
        skill.app_id,
        skill.agent_id,
        skill.id,
        skill.revision,
        trial,
        companies,
      ])}
      {...props}
    />
  );
}

function SubscriptionForm({
  skill,
  trial,
  companies = [],
  open,
  onOpenChange,
}: SubscribeProps) {
  const { t } = useI18n();
  const length = trial ? monthCount(trial.month, trial.end_month) : 0;
  const [title, setTitle] = useState("定时推送 · " + skill.title);
  const [cron, setCron] = useState<string>(SCHEDULE_PRESETS[0].cron);
  const [periodMode, setPeriodMode] = useState(
    length === 6 ? "last_6_months" : "latest_closed",
  );
  const [comparison, setComparison] = useState<
    NonNullable<Trial["comparison"]>
  >(trial?.comparison ?? "");
  const [version, setVersion] = useState<"fixed" | "latest">("fixed");
  const [dynamic, setDynamic] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [notificationGroupId, setNotificationGroupId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [createdId, setCreatedId] = useState<string | null>(null);

  // 手动查询的空筛选表示当前全部授权。固定订阅保存此刻的公司快照，绝不丢弃未匹配项。
  const directory = new Map(
    companies.map((company) => [company.code, company]),
  );
  const codes = !trial
    ? []
    : Array.from(
        new Set(trial.companies.length ? trial.companies : directory.keys()),
      );
  const current = codes.flatMap((code) => directory.get(code) ?? []);
  const missing = current.length !== codes.length;
  const baseline = trial ? comparisonPeriod(trial) : "";
  const problem =
    !skill.automatic || !skill.reference || !skill.app_id
      ? "仅支持已获自动执行授权且绑定完整的技能，请核对发布设置。"
      : trial?.mode !== "live" || !length || (trial.comparison && !baseline)
        ? "请先在技能页核对本次的执行条件和统计期间。"
        : !codes.length ||
            missing ||
            directory.size !== companies.length ||
            codes.some((code) => !code.trim())
          ? "无法核对本次全部公司的授权。请刷新目录并重新选择公司。"
          : !dynamic && codes.length > 1500
            ? "固定范围最多支持 1500 家公司，请缩小范围或选择动态全部授权。"
            : "";
  const scope: Scope = dynamic
    ? { scope_mode: "dynamic" }
    : { scope_mode: "fixed", companies: codes };
  const canSubmit =
    !problem &&
    (!dynamic || confirmed) &&
    !busy &&
    !!title.trim() &&
    !!cron.trim();
  const timezone = browserTimeZone();
  const frequency = describeTaskSchedule(
    { schedule_type: "cron", schedule_spec: { cron }, timezone },
    "zh-CN",
  ).text;
  const futureComparison =
    comparison === "同比"
      ? "同比 · 上年同期"
      : comparison === "环比"
        ? periodMode === "last_6_months"
          ? "环比 · 紧邻的前 6 个月"
          : "环比 · 前一个月"
        : "不比较";
  async function submit() {
    if (!canSubmit) return;
    setBusy(true);
    setError("");
    try {
      const task = await createScheduledTask({
        context_mode: "fresh_thread_per_run",
        assistant_id: skill.reference,
        title: title.trim().slice(0, 120),
        prompt: buildSubscriptionPrompt(skill, periodMode, comparison, scope),
        schedule_type: "cron",
        schedule_spec: {
          cron: cron.trim(),
          report_subscription: buildReportSubscription(
            skill,
            periodMode,
            comparison,
            version,
            scope,
          ),
        },
        timezone,
        notification_group_connection_id: notificationGroupId || null,
      });
      setCreatedId(task.id);
      toast.success("已创建技能定时订阅推送");
    } catch (err) {
      setError(describeScheduledTaskError(err, t).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!busy) onOpenChange(next);
      }}
    >
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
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
                  {frequency} · 归属助手：{skill.agent_name}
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
                  onChange={(e) =>
                    setComparison(
                      e.target.value as NonNullable<Trial["comparison"]>,
                    )
                  }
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
              onChange={(id) => {
                setNotificationGroupId(id);
                setConfirmed(false);
              }}
            />

            <label className="block space-y-1">
              <span className="font-medium">订阅公司范围</span>
              <select
                className={field}
                value={dynamic ? "dynamic" : "fixed"}
                disabled={busy || !trial || missing}
                onChange={(event) => {
                  setDynamic(event.target.value === "dynamic");
                  setConfirmed(false);
                }}
              >
                <option value="fixed">固定本次公司</option>
                <option value="dynamic">动态全部授权</option>
              </select>
            </label>

            {trial && !missing && codes.length > 0 && (
              <div className="space-y-2">
                <div className="overflow-hidden rounded-lg border">
                  <table className="w-full table-fixed text-left text-xs leading-relaxed [&_td]:p-2 [&_th]:p-2 [&_tr]:align-top">
                    <caption className="sr-only">本次与订阅对比</caption>
                    <thead className="bg-muted">
                      <tr>
                        <th scope="col" className="w-16">
                          项目
                        </th>
                        <th scope="col">本次条件</th>
                        <th scope="col">下次订阅</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      <tr>
                        <th scope="row">公司</th>
                        <td>
                          {trial.companies.length
                            ? "已选 " + codes.length + " 家"
                            : "当前全部授权"}
                          <CompanyNames items={current} />
                        </td>
                        <td>
                          {dynamic
                            ? "动态全部授权，当前 " + companies.length + " 家"
                            : "固定 " + codes.length + " 家"}
                          <CompanyNames items={dynamic ? companies : current} />
                        </td>
                      </tr>
                      <tr>
                        <th scope="row">期间</th>
                        <td>
                          {length
                            ? periodLabel(trial.month, trial.end_month)
                            : "待核对"}
                        </td>
                        <td>
                          {
                            PERIOD_MODES.find(
                              (item) => item.value === periodMode,
                            )?.label
                          }
                        </td>
                      </tr>
                      <tr>
                        <th scope="row">基期</th>
                        <td>
                          {trial.comparison
                            ? trial.comparison +
                              " · " +
                              (baseline ? baseline : "待核对")
                            : "不比较"}
                        </td>
                        <td>{futureComparison}</td>
                      </tr>
                      <tr>
                        <th scope="row">版本</th>
                        <td>V{skill.revision}</td>
                        <td>
                          {version === "fixed"
                            ? "固定 V" + skill.revision
                            : "跟随最新已发布版本"}
                        </td>
                      </tr>
                      <tr>
                        <th scope="row">触发</th>
                        <td>手动执行</td>
                        <td>{frequency}</td>
                      </tr>
                      <tr>
                        <th scope="row">通知</th>
                        <td>本人查看</td>
                        <td>
                          本人按通知设置接收提醒
                          {notificationGroupId && (
                            <NotificationGroupSummary
                              connectionId={notificationGroupId}
                            />
                          )}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                {length > 0 &&
                  length !== (periodMode === "last_6_months" ? 6 : 1) && (
                    <p className="text-xs font-medium">
                      本次统计 {length} 个月，订阅将改为
                      {periodMode === "last_6_months" ? "近 6 个月" : "单月"}。
                    </p>
                  )}
                {dynamic ? (
                  <div className="space-y-2 rounded-lg border border-amber-500/50 bg-amber-500/10 p-3">
                    <p className="text-xs">
                      {companies.length > codes.length
                        ? "按当前授权将新增 " +
                          (companies.length - codes.length) +
                          " 家公司。"
                        : "当前公司数量不变。"}
                      今后新增的授权公司也会自动加入。
                    </p>
                    <label className="flex items-start gap-2">
                      <input
                        type="checkbox"
                        className="mt-1"
                        checked={confirmed}
                        disabled={busy}
                        onChange={(e) => setConfirmed(e.target.checked)}
                      />
                      我确认按每次执行时的动态全部授权范围订阅
                    </label>
                  </div>
                ) : (
                  <p className="text-muted-foreground text-xs">
                    新增授权公司不会自动加入。固定公司被撤权时，订阅将暂停并提示重新确认。
                  </p>
                )}
                {!problem && (!dynamic || confirmed) && (
                  <SubscriptionAvailability
                    skill={skill}
                    scope={scope}
                    periodMode={periodMode}
                    comparison={comparison}
                  />
                )}
              </div>
            )}
            <p className="text-muted-foreground text-xs">
              公司筛选仅限已授权部门。所选群按配置接收可见的通知内容，查看报告时重新核验权限。
            </p>
            {problem && (
              <p role="alert" className="text-destructive text-xs">
                {problem}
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
                disabled={!canSubmit}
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
