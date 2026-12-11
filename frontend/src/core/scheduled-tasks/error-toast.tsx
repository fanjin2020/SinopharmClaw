"use client";

import { toast } from "sonner";

import type { Translations } from "@/core/i18n/locales/types";

import type { ScheduledTaskErrorDescription } from "./errors";

type ErrorLabels = Pick<Translations, "scheduledTasks">;

/**
 * 崩溃的"细节"披露背后的原始服务器文本( spec T6 ):
 * 保存在默认视图之外， 绝不丢弃。 当本
 * 地化消息全部说出时， 将不显示任何内容。
 */
export function ErrorDetails({
  details,
  label,
}: {
  details: string | null;
  label: string;
}) {
  if (!details) {
    return null;
  }
  return (
    <details className="text-xs" data-testid="scheduled-task-error-details">
      <summary className="w-fit cursor-pointer select-none">{label}</summary>
      <pre className="mt-1 max-h-40 overflow-auto font-mono break-words whitespace-pre-wrap">
        {details}
      </pre>
    </details>
  );
}

/** "未能暂停预定任务:"/"QQ:"与地语的结肠相接。 */
export function errorWithReason(
  t: ErrorLabels,
  action: string,
  reason: string,
): string {
  return t.scheduledTasks.errors.withReason
    .replace("{action}", action)
    .replace("{reason}", reason);
}

/** 向失败的动作提示。 任何原始服务器文本都坐落在"细节"后。 */
export function toastScheduledTaskError(
  t: ErrorLabels,
  action: string,
  { message, details }: ScheduledTaskErrorDescription,
): void {
  toast.error(errorWithReason(t, action, message), {
    description: details ? (
      <ErrorDetails
        details={details}
        label={t.scheduledTasks.history.details}
      />
    ) : undefined,
  });
}
