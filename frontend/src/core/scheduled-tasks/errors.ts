import { GatewayApiError, UnauthorizedError } from "@/core/api/errors";
import type { Translations } from "@/core/i18n/locales/types";

import { browserTimeZone, formatTaskTime } from "./format";

type ApiErrorKey = keyof Translations["scheduledTasks"]["apiErrors"];

/**
 * 合同代码( 3)`detail.code`合同/合同scheduled_task_errors_contract.json
 * `ui_codes`) → `t.scheduledTasks.apiErrors` 键。
 * `limits_exhausted` 选择两个键之间的键 `params.limit`,所以它地图到 null 给
 */
export const SCHEDULED_TASK_ERROR_KEYS: Readonly<
  Record<string, ApiErrorKey | null>
> = {
  invalid_request: "invalidRequest",
  invalid_schedule: "invalidSchedule",
  invalid_schedule_type: "invalidScheduleType",
  invalid_timezone: "invalidTimezone",
  interval_too_short: "intervalTooShort",
  interval_too_long: "intervalTooLong",
  once_in_past: "onceInPast",
  once_too_soon: "onceTooSoon",
  once_time_passed: "onceTimePassed",
  invalid_context_mode: "invalidContextMode",
  reuse_thread_requires_thread: "reuseThreadRequiresThread",
  thread_not_found: "threadNotFound",
  invalid_assistant: "invalidAssistant",
  unknown_assistant: "unknownAssistant",
  invalid_goal: "invalidGoal",
  goal_requires_fresh_thread: "goalRequiresFreshThread",
  invalid_stop_condition: "invalidStopCondition",
  invalid_notification_group: "invalidNotificationGroup",
  invalid_max_runs: "invalidMaxRuns",
  end_at_in_past: "endAtInPast",
  end_at_before_first_run: "endAtBeforeFirstRun",
  frequent_requires_limit: "frequentRequiresLimit",
  max_runs_not_above_used: "maxRunsNotAboveUsed",
  limits_exhausted: null,
  task_not_found: "taskNotFound",
  task_running: "taskRunning",
  run_queued: "runQueued",
  task_changed: "taskChanged",
  task_finished: "taskFinished",
  task_quota_exceeded: "taskQuotaExceeded",
  scheduler_not_running: "schedulerNotRunning",
  scheduler_unavailable: "schedulerUnavailable",
  trigger_failed: "triggerFailed",
};

export type ScheduledTaskErrorDescription = {
  /** 本地化的文本，用于敬酒或内含信息。 */
  message: string;
  /** 原始服务器文本用于"细节"的披露。 null 当消息中全部说出时。 */
  details: string | null;
};

export type DescribeErrorOptions = {
  /** App 地區，用于格式化消息内部的时间。 */
  locale?: string;
  /** 信件内时间的分区(任务显示区);默认为取景者。 */
  timeZone?: string;
  now?: Date;
};

/** False,用于不能产生干杯的错误(一个401已经重新定向到登录). */
export function shouldReportScheduledTaskError(error: unknown): boolean {
  return !(error instanceof UnauthorizedError);
}

function interpolate(
  template: string,
  params: Record<string, unknown>,
): string {
  return template.replace(/\{([a-z_]+)\}/g, (match, name: string) => {
    const value = params[name];
    return typeof value === "string" || typeof value === "number"
      ? String(value)
      : match;
  });
}

/**
 * 本地化的已排定任务 API 错误。已知的合同代码使用其 `apiErrors`
 * 键，其中包含参数(时间格式化，永远不 ISO );403个带有平
 * 整字符串细节(共享权限装饰)的字串代码为 `permissionDenied`;
 * FastAPI 的验证列表为 `invalidRequest`;
 * 其它任何内容都读作 `generic`,服务器文本为 `details`.
 */
export function describeScheduledTaskError(
  error: unknown,
  t: Pick<Translations, "scheduledTasks">,
  options: DescribeErrorOptions = {},
): ScheduledTaskErrorDescription {
  const labels = t.scheduledTasks.apiErrors;
  if (!(error instanceof GatewayApiError)) {
    const raw = error instanceof Error && error.message ? error.message : null;
    return { message: labels.generic, details: raw };
  }
  if (error.code === null && error.status === 403) {
    return { message: labels.permissionDenied, details: null };
  }
  const code = error.code;
  if (code === "limits_exhausted") {
    const params = { ...error.params };
    if (params.limit === "end_at") {
      const endAt = typeof params.end_at === "string" ? params.end_at : "";
      params.end_at = formatTaskTime(endAt, {
        timeZone: options.timeZone ?? browserTimeZone(),
        locale: options.locale ?? "en-US",
        labels: t.scheduledTasks.time,
        now: options.now,
      });
      return {
        message: interpolate(labels.limitsExhaustedEnd, params),
        details: null,
      };
    }
    return {
      message: interpolate(labels.limitsExhaustedRuns, params),
      details: null,
    };
  }
  const key = code ? SCHEDULED_TASK_ERROR_KEYS[code] : undefined;
  if (key) {
    return {
      message: interpolate(labels[key], error.params),
      details: code === "invalid_request" ? error.rawMessage || null : null,
    };
  }
  return { message: labels.generic, details: error.rawMessage || null };
}
