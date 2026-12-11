import type { Message } from "@langchain/langgraph-sdk";
import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef, type RefObject } from "react";

import { GatewayApiError } from "@/core/api/errors";
import { useRenderActivity } from "@/core/dom/render-activity";
import { useI18n } from "@/core/i18n/hooks";
import type { Translations } from "@/core/i18n/locales/types";

import {
  createScheduledTask,
  deleteScheduledTask,
  fetchScheduledTask,
  fetchScheduledTasks,
  fetchThreadScheduledTasks,
  pauseScheduledTask,
  resumeScheduledTask,
  triggerScheduledTask,
  updateScheduledTask,
  type ScheduledTaskPayload,
  type ScheduledTaskUpdatePayload,
} from "./api";
import { toastScheduledTaskError } from "./error-toast";
import {
  describeScheduledTaskError,
  shouldReportScheduledTaskError,
} from "./errors";
import { ACTIVE_POLL_MS, IDLE_POLL_MS } from "./polling";
import {
  parseScheduleToolResult,
  SCHEDULE_TASK_TOOL_NAME,
} from "./tool-result";
import {
  hasActiveRun,
  type ScheduledTask,
  type ScheduledTaskRenewal,
} from "./types";

export { ACTIVE_POLL_MS, IDLE_POLL_MS } from "./polling";

const SCHEDULED_TASKS_KEY = ["scheduled-tasks"] as const;

/** 名单投票:快速，而任何任务都有活动运行(在运行时会保留一个反复出现的任务 `enabled` ). */
export function scheduledTasksRefetchInterval(
  tasks: readonly ScheduledTask[] | undefined,
): number {
  return (tasks ?? []).some(hasActiveRun) ? ACTIVE_POLL_MS : IDLE_POLL_MS;
}

/** 单任务投票。除非消费者在屏幕上 `live`,否则取消投票。 */
export function scheduledTaskRefetchInterval(
  task: ScheduledTask | undefined,
  live: boolean,
): number | false {
  if (!live) {
    return false;
  }
  return task && hasActiveRun(task) ? ACTIVE_POLL_MS : IDLE_POLL_MS;
}

function isNotFound(error: unknown): boolean {
  return error instanceof GatewayApiError && error.status === 404;
}

export function useScheduledTasks() {
  return useQuery({
    queryKey: SCHEDULED_TASKS_KEY,
    queryFn: fetchScheduledTasks,
    refetchInterval: (query) => scheduledTasksRefetchInterval(query.state.data),
    refetchIntervalInBackground: false,
  });
}

export function useThreadScheduledTasks(
  threadId: string | null | undefined,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: ["scheduled-tasks", "thread", threadId],
    queryFn: () => fetchThreadScheduledTasks(threadId ?? ""),
    enabled: enabled && Boolean(threadId),
    refetchInterval: (query) => scheduledTasksRefetchInterval(query.state.data),
    refetchIntervalInBackground: false,
  });
}

/**
 * 一项任务，由同一代号 React 的每个消费者按键来分享Query
 * dedupes,因此一个任务的多张卡会提出一个请求。 Polls
 * 只使用 `live` e.g.. 该卡在屏幕上被显示，当它再次成
 * 为活的后会重新出现。 A 404是最终的(没有重试):任务被删除。
 */
export function useScheduledTask(
  taskId: string | null | undefined,
  {
    enabled = true,
    initialData,
    live = true,
  }: {
    enabled?: boolean;
    initialData?: ScheduledTask;
    live?: boolean;
  } = {},
) {
  const query = useQuery({
    queryKey: ["scheduled-tasks", "task", taskId],
    queryFn: () => fetchScheduledTask(taskId ?? ""),
    enabled: enabled && Boolean(taskId),
    initialData,
    staleTime: 0,
    refetchOnMount: true,
    retry: (failureCount, error) => !isNotFound(error) && failureCount < 2,
    // 一个被删除的任务仍然被删除:404后停止投票。
    refetchInterval: (q) =>
      isNotFound(q.state.error)
        ? false
        : scheduledTaskRefetchInterval(q.state.data, live),
    refetchIntervalInBackground: false,
  });
  const { refetch } = query;
  const wasLive = useRef(live);
  useEffect(() => {
    if (live && !wasLive.current && enabled && taskId) {
      void refetch();
    }
    wasLive.current = live;
  }, [enabled, live, refetch, taskId]);
  return query;
}

/**
 * 更新此聊天的排行查询， 等一个 `schedule_task`
 * 结果( 创建、 更新、 暂停、 恢复、 审判、 删除) 到达后，
 * 才会更新， 所以信头按钮和牌子不会等待下一次闲置的民意调查。
 *
 * 首个非空信件列表 a 会话 (它已载入的
 * 历史) 是基线: 已经随页获取到的结果，
 * 所以只有随后得到的结果才会使会话的任
 * 务列表，任务列表和它们所命名的任务无效。
 */
export function useScheduleToolResultRefresh(
  threadId: string | null | undefined,
  messages: readonly Message[],
) {
  const queryClient = useQueryClient();
  const seen = useRef<{ threadId: string; ids: Set<string> } | null>(null);
  useEffect(() => {
    if (!threadId || messages.length === 0) {
      return;
    }
    const baseline = seen.current?.threadId !== threadId;
    if (baseline) {
      seen.current = { threadId, ids: new Set() };
    }
    const ids = seen.current!.ids;
    const taskIds = new Set<string>();
    for (const message of messages) {
      if (message.type !== "tool" || message.name !== SCHEDULE_TASK_TOOL_NAME) {
        continue;
      }
      const key = message.id ?? message.tool_call_id;
      if (!key || ids.has(key)) {
        continue;
      }
      const result = parseScheduleToolResult(message.content);
      if (!result) {
        continue;
      }
      ids.add(key);
      taskIds.add(result.task.id);
    }
    if (baseline || taskIds.size === 0) {
      return;
    }
    void queryClient.invalidateQueries({
      queryKey: [...SCHEDULED_TASKS_KEY, "thread", threadId],
    });
    void queryClient.invalidateQueries({
      queryKey: SCHEDULED_TASKS_KEY,
      exact: true,
    });
    for (const taskId of taskIds) {
      void queryClient.invalidateQueries({
        queryKey: [...SCHEDULED_TASKS_KEY, "task", taskId],
      });
    }
  }, [messages, queryClient, threadId]);
}

/** True,而元素在屏幕上(并可见页面). */
export function useInView(ref: RefObject<Element | null>): boolean {
  return useRenderActivity(ref, false, false);
}

function invalidateScheduledTasks(queryClient: QueryClient) {
  // 前缀包括列表， 会话列表，单项任务和运行历史。
  void queryClient.invalidateQueries({ queryKey: SCHEDULED_TASKS_KEY });
}

function useErrorToast(action: keyof Translations["scheduledTasks"]["errors"]) {
  const { t, locale } = useI18n();
  return (error: Error) => {
    if (!shouldReportScheduledTaskError(error)) {
      return;
    }
    toastScheduledTaskError(
      t,
      t.scheduledTasks.errors[action],
      describeScheduledTaskError(error, t, { locale }),
    );
  };
}

export function useCreateScheduledTask() {
  const queryClient = useQueryClient();
  const onError = useErrorToast("create");
  return useMutation({
    mutationFn: (payload: ScheduledTaskPayload) => createScheduledTask(payload),
    onSuccess: () => invalidateScheduledTasks(queryClient),
    onError,
  });
}

export function useUpdateScheduledTask(taskId: string) {
  const queryClient = useQueryClient();
  const onError = useErrorToast("update");
  return useMutation({
    mutationFn: (payload: ScheduledTaskUpdatePayload) =>
      updateScheduledTask(taskId, payload),
    onSuccess: () => invalidateScheduledTasks(queryClient),
    onError,
  });
}

export function usePauseScheduledTask() {
  const queryClient = useQueryClient();
  const onError = useErrorToast("pause");
  return useMutation({
    mutationFn: (taskId: string) => pauseScheduledTask(taskId),
    onSuccess: () => invalidateScheduledTasks(queryClient),
    onError,
  });
}

export function useResumeScheduledTask({
  toastOnError = true,
}: {
  /** False 当呼叫者处理错误本身 e.g. `limits_exhausted` 打开更新对话框时。 */
  toastOnError?: boolean;
} = {}) {
  const queryClient = useQueryClient();
  const onError = useErrorToast("resume");
  return useMutation({
    mutationFn: ({
      taskId,
      renewal,
    }: {
      taskId: string;
      renewal?: ScheduledTaskRenewal;
    }) => resumeScheduledTask(taskId, renewal),
    onSuccess: () => invalidateScheduledTasks(queryClient),
    onError: toastOnError ? onError : undefined,
  });
}

export function useTriggerScheduledTask() {
  const queryClient = useQueryClient();
  const onError = useErrorToast("trigger");
  return useMutation({
    mutationFn: (taskId: string) => triggerScheduledTask(taskId),
    onSuccess: () => invalidateScheduledTasks(queryClient),
    onError,
  });
}

export function useDeleteScheduledTask() {
  const queryClient = useQueryClient();
  const onError = useErrorToast("delete");
  return useMutation({
    mutationFn: (taskId: string) => deleteScheduledTask(taskId),
    onSuccess: () => invalidateScheduledTasks(queryClient),
    onError,
  });
}
