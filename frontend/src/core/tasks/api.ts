import { fetch } from "../api/fetcher";
import { getBackendBaseURL } from "../config";

import { eventsToSteps, type SubtaskStep } from "./steps";

/** 每请求页大小默认。匹配事件端点的默认值。 */
const SUBTASK_STEPS_PAGE_SIZE = 500;
/** 安全绑在了平板电脑上所以一个不端的光标不能永远循环 */
const SUBTASK_STEPS_MAX_PAGES = 100;

type FetchedEvent = Parameters<typeof eventsToSteps>[0][number] & {
  seq?: number;
};

/**
 * 获取一个子任务的持续步骤历史的历史历史历史#3779.
 *
 * 扩展服务器侧 `taskId` (和 `subagent.step`
 * 事件),并用一个 `after_seq` 光标向前页，
 * 直到一个短页或一个页未能推进光标，因此，全跑事件限制永远不能截
 * 断一个子智能体的步态时间表——即使是长跑或有数个子智能体的跑。
 * 由子任务卡使用到回填活口 SSE 步被取消
 * 后 e.g 的扩展步(再重新装入一页后).
 */
export async function fetchSubtaskSteps(
  threadId: string,
  runId: string,
  taskId: string,
  pageSize: number = SUBTASK_STEPS_PAGE_SIZE,
): Promise<SubtaskStep[]> {
  const base = `${getBackendBaseURL()}/api/threads/${encodeURIComponent(
    threadId,
  )}/runs/${encodeURIComponent(runId)}/events`;

  const events: FetchedEvent[] = [];
  let afterSeq: number | undefined;

  for (let page = 0; page < SUBTASK_STEPS_MAX_PAGES; page++) {
    const params = new URLSearchParams({
      event_types: "subagent.step",
      task_id: taskId,
      limit: String(pageSize),
    });
    if (afterSeq !== undefined) {
      params.set("after_seq", String(afterSeq));
    }

    const res = await fetch(`${base}?${params.toString()}`);
    if (!res.ok) {
      throw new Error(`Failed to fetch subtask steps: ${res.status}`);
    }
    const batch = (await res.json()) as FetchedEvent[];

    if (batch.length < pageSize) {
      events.push(...batch);
      break;
    }
    const lastSeq = batch[batch.length - 1]?.seq;
    if (lastSeq === undefined) {
      events.push(...batch);
      break; // 无法向光标前推进。 停止而非永久翻转页 0
    }
    if (afterSeq !== undefined && lastSeq <= afterSeq) {
      // 商店合同是 `seq > after_seq`,所
      // 以一个完整页，其最后的后遗症未能推进光标是 Stale
      // 或错误的。 放下该页并返回已经积累的页， 匹配
      // 上面的缺失 `seq` 回退: 扩展回填呼叫器会吞下
      // 一个拒绝并重置其一发后卫， 因此在这里扔出一个空卡
      // 并在每次扩展时重放同样的徒劳请求。 `mergeSteps`
      // 由 `message_index` 重放，所以保留前缀仍然正确。
      break;
    }

    events.push(...batch);
    afterSeq = lastSeq;
  }

  return eventsToSteps(events, taskId);
}
