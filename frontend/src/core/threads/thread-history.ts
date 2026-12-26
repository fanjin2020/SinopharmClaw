// 读取分页历史和完整导出。

import { gatewayPath } from "../api/gateway-path";
import { gatewayFetch } from "../api/gateway-request";

import { isValidMessageSeq, mergeMessages } from "./message-order";
import {
  buildVisibleHistoryMessages,
  dedupeRunMessagesByIdentity,
} from "./stream-message-history";
import type { RunMessage } from "./types";

export type ThreadMessagesPageResponse = {
  data: RunMessage[];
  has_more: boolean;
  next_before_seq: number | null;
};

/**
 * 验证历史调和和 pagination 使用的序列字段为
 * 运行时身份。 静态 RunMessage 类型无法保
 * 护此 JSON 边界免受版本 skew 或错误的响应。
 */
export function parseThreadMessagesPageResponse(
  value: unknown,
): ThreadMessagesPageResponse {
  if (typeof value !== "object" || value === null) {
    throw new Error("Thread history returned an invalid response.");
  }

  const data = Reflect.get(value, "data");
  const hasMore = Reflect.get(value, "has_more");
  const nextBeforeSeq = Reflect.get(value, "next_before_seq");
  if (!Array.isArray(data) || typeof hasMore !== "boolean") {
    throw new Error("Thread history returned an invalid response.");
  }

  const seenSeqs = new Set<number>();
  for (const row of data) {
    const seq =
      typeof row === "object" && row !== null
        ? Reflect.get(row, "seq")
        : undefined;
    if (!isValidMessageSeq(seq)) {
      throw new Error("Thread history returned a row with an invalid seq.");
    }
    if (seenSeqs.has(seq)) {
      throw new Error("Thread history returned duplicate seq values.");
    }
    seenSeqs.add(seq);
  }

  if (
    (hasMore && !isValidMessageSeq(nextBeforeSeq)) ||
    (!hasMore && nextBeforeSeq !== null)
  ) {
    throw new Error(
      "Thread history returned an invalid next_before_seq cursor.",
    );
  }

  return value as ThreadMessagesPageResponse;
}

export function getThreadHistoryNextPageParam(
  lastPage: ThreadMessagesPageResponse,
): number | undefined {
  if (!lastPage.has_more) {
    return undefined;
  }
  if (lastPage.next_before_seq === null) {
    console.warn(
      "Thread history returned has_more without next_before_seq; pagination cannot continue.",
    );
    return undefined;
  }
  return lastPage.next_before_seq;
}

export const threadHistoryQueryKey = (threadId: string) =>
  ["thread-messages", threadId] as const;

export function buildThreadMessagesPageUrl(
  baseUrl: string,
  threadId: string,
  beforeSeq?: number,
  limit?: number,
) {
  return (
    baseUrl.replace(/\/$/, "") +
    gatewayPath(
      "/api/threads/{thread_id}/messages/page",
      { thread_id: threadId },
      threadMessagesPageParams(beforeSeq, limit),
    )
  );
}

export function threadMessagesPageParams(beforeSeq?: number, limit?: number) {
  const query = new URLSearchParams();
  if (beforeSeq !== undefined) query.set("before_seq", String(beforeSeq));
  if (limit !== undefined) query.set("limit", String(limit));
  return query;
}

export function flattenThreadHistoryPages(
  pages: ThreadMessagesPageResponse[],
): RunMessage[] {
  return dedupeRunMessagesByIdentity(
    pages
      .slice()
      .reverse()
      .flatMap((page) => page.data),
  );
}

/** 阅读历史独立于装入 UI 和收缩状态。 */
export async function fetchThreadExportMessages(threadId: string) {
  const pages: ThreadMessagesPageResponse[] = [];
  let beforeSeq: number | undefined;
  do {
    const response = await gatewayFetch(
      "/api/threads/{thread_id}/messages/page",
      undefined,
      { thread_id: threadId },
      threadMessagesPageParams(beforeSeq, 200),
    );
    if (!response.ok) {
      throw new Error("Failed to load conversation for export.");
    }
    const page = parseThreadMessagesPageResponse(await response.json());
    const next = getThreadHistoryNextPageParam(page);
    if (
      next !== undefined &&
      (page.data.length === 0 ||
        next !== page.data[0]?.seq ||
        (beforeSeq !== undefined && next >= beforeSeq))
    ) {
      throw new Error("Thread export history cursor did not advance.");
    }
    pages.push(page);
    beforeSeq = next;
  } while (beforeSeq !== undefined);
  return mergeMessages(
    buildVisibleHistoryMessages(
      flattenThreadHistoryPages(pages),
      new Set<string>(),
    ),
    [],
    [],
  );
}
