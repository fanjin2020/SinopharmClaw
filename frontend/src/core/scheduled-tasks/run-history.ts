import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { fetchScheduledTaskRuns } from "./api";
import { ACTIVE_POLL_MS, IDLE_POLL_MS } from "./polling";
import type { ScheduledTaskRun } from "./types";

export const RUN_HISTORY_PAGE_SIZE = 50;

const ACTIVE_RUN_STATUSES: ReadonlySet<ScheduledTaskRun["status"]> = new Set([
  "queued",
  "launching",
  "running",
]);

export function isActiveRun(run: Pick<ScheduledTaskRun, "status">): boolean {
  return ACTIVE_RUN_STATUSES.has(run.status);
}

/** 仅更新的页面民调: 快速， 而一个已装入的运行被排队， 开始或运行。 */
export function runHistoryRefetchInterval(
  runs: readonly ScheduledTaskRun[] | undefined,
  page: number,
): number | false {
  if (page !== 0) {
    return false;
  }
  return (runs ?? []).some(isActiveRun) ? ACTIVE_POLL_MS : IDLE_POLL_MS;
}

/** 历史页，加上一条跑来判断是否存在更古老的页。 */
function runPageQuery(taskId: string | undefined, page: number) {
  return {
    queryKey: ["scheduled-tasks", "runs", taskId, page],
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      fetchScheduledTaskRuns(taskId ?? "", {
        limit: RUN_HISTORY_PAGE_SIZE + 1,
        offset: page * RUN_HISTORY_PAGE_SIZE,
        signal,
      }),
    enabled: Boolean(taskId),
  };
}

/**
 * 最新运行( 最新历史页), 以历史显示的页
 * 面为准， 用于描述当前的任务状态。 它共享
 * 最新页面的缓存项， 并给历史留下刷新， 仅
 * 显示时更新最新页面: 旧页面不会触发请求。
 */
export function useLatestScheduledTaskRuns(
  taskId: string | undefined,
): readonly ScheduledTaskRun[] {
  const { data } = useQuery({
    ...runPageQuery(taskId, 0),
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  return data?.slice(0, RUN_HISTORY_PAGE_SIZE) ?? NO_RUNS;
}

const NO_RUNS: readonly ScheduledTaskRun[] = [];

export function useScheduledTaskRunHistory(taskId: string | undefined) {
  const client = useQueryClient();
  const [position, setPosition] = useState({ taskId, page: 0 });
  const page = position.taskId === taskId ? position.page : 0;
  if (position.taskId !== taskId) {
    setPosition({ taskId, page: 0 });
  }
  const query = useQuery({
    ...runPageQuery(taskId, page),
    refetchInterval: (q) => runHistoryRefetchInterval(q.state.data, page),
    refetchIntervalInBackground: false,
    refetchOnMount: page === 0,
    refetchOnWindowFocus: page === 0,
    refetchOnReconnect: page === 0,
  });

  // 当在最新页面上运行的运行完成时，任务本身也发生了
  // 变化(状态，上次运行，运行使用):刷新任务查询。
  const activeRuns = useRef<{ taskId: string | undefined; ids: Set<string> }>({
    taskId,
    ids: new Set(),
  });
  const { data } = query;
  useEffect(() => {
    if (page !== 0 || !data) {
      return;
    }
    const previous =
      activeRuns.current.taskId === taskId
        ? activeRuns.current.ids
        : new Set<string>();
    const finished = data.some(
      (run) => previous.has(run.id) && !isActiveRun(run),
    );
    activeRuns.current = {
      taskId,
      ids: new Set(data.filter(isActiveRun).map((run) => run.id)),
    };
    if (finished) {
      void client.invalidateQueries({
        queryKey: ["scheduled-tasks"],
        predicate: (q) => q.queryKey[1] !== "runs",
      });
    }
  }, [client, data, page, taskId]);

  return {
    ...query,
    data: query.data?.slice(0, RUN_HISTORY_PAGE_SIZE),
    page,
    hasOlder: (query.data?.length ?? 0) > RUN_HISTORY_PAGE_SIZE,
    older: () => setPosition({ taskId, page: page + 1 }),
    newer: () => setPosition({ taskId, page: Math.max(0, page - 1) }),
    latest: () => {
      setPosition({ taskId, page: 0 });
      void client.invalidateQueries({
        queryKey: ["scheduled-tasks", "runs", taskId, 0],
        exact: true,
      });
    },
  };
}
