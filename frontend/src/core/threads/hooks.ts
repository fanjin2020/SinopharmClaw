import type { AIMessage, Message, Run } from "@langchain/langgraph-sdk";
import type { ThreadsClient } from "@langchain/langgraph-sdk/client";
import { useStream } from "@langchain/langgraph-sdk/react";
import {
  type QueryClient,
  type InfiniteData,
  type QueryFilters,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import type { PromptInputMessage } from "@/components/ai-elements/prompt-input";

import { getAPIClient } from "../api";
import { fetch } from "../api/fetcher";
import { getBackendBaseURL } from "../config";
import { useI18n } from "../i18n/hooks";
import type { Locale } from "../i18n/locale";
import { getMessageRunId } from "../messages/run-duration";
import { isErrorToolMessage } from "../messages/tool-error";
import {
  extractContentFromMessage,
  hasToolCalls,
  isHiddenFromUIMessage,
} from "../messages/utils";
import type { FileInMessage } from "../messages/utils";
import { PROJECTS_QUERY_KEY } from "../projects/api";
import type { LocalSettings } from "../settings";
import { isSidecarThread, SIDECAR_METADATA_KEY } from "../sidecar/thread";
import { useSubtaskContext, useUpdateSubtask } from "../tasks/context";
import { taskEventToSubtaskUpdate } from "../tasks/lifecycle";
import { messageToStep } from "../tasks/steps";
import { promptInputFilePartToFile, uploadFiles } from "../uploads";
import { uuid } from "../utils/uuid";

import {
  branchThreadFromTurn,
  fetchThreadTokenUsage,
  moveThreadToProject,
  patchThreadMetadata,
  searchThreadsByArchive,
  type ThreadMetadataPatch,
} from "./api";
import {
  dedupeMessagesByIdentity,
  insertByTrustedSeq,
  isValidMessageSeq,
  MESSAGE_SEQ_KEY,
  mergeMessages,
  messageIdentity,
  trustedMessageSeq,
} from "./message-order";
import {
  hasRenderedThreadStateUpdate,
  reduceThreadStateUpdates,
} from "./stream-state";
import {
  buildThreadsSearchQueryOptions,
  DEFAULT_THREAD_SEARCH_PARAMS,
  filterThreadSearchResults,
  type ThreadSearchParams,
} from "./thread-search-query";
import {
  retainThreadTokenUsagePlaceholder,
  threadTokenUsageQueryKey,
} from "./token-usage";
import type {
  AgentThread,
  AgentThreadState,
  RunMessage,
  ThreadTokenUsageResponse,
} from "./types";
import {
  THREAD_PINNED_METADATA_KEY,
  THREAD_PROJECT_METADATA_KEY,
} from "./utils";

export type ThreadStreamOptions = {
  threadId?: string | null | undefined;
  displayThreadId?: string | null | undefined;
  /**
   * 助理身份被送至网关进行跑入和行刑。
   * 默认聊天和侧车服务呼叫者使用主机智能体。自定义代
   * 理页面通过它们的稳定智能体名称，因此服务器侧能
   * 力检查看到运行时从请求上下文中装入的同一位助手。
   */
  assistantId?: string;
  context: LocalSettings["context"];
  isMock?: boolean;
  onSend?: (threadId: string) => void;
  onStart?: (threadId: string, runId: string) => void;
  onFinish?: (state: AgentThreadState) => void;
};

type SendMessageOptions = {
  additionalKwargs?: Record<string, unknown>;
  additionalInputMessages?: Message[];
  /**
   * 用户为这次访问所附带的谈话身份会话，他们乘坐
   * `context.conversation_references`,网关在入境时使用;
   * 编号 LangGraph SDK 将未知的顶级实体字段
   * 放下， 因此顶级请求字段无法从这里到达。 显示元数据
   * 记录单单独输入 `additionalKwargs`.
   */
  conversationReferences?: string[];
  /**
   * 发送时被发射一次: 在飞行中守卫和任何附
   * 件上传后， 运行前即已发射。 它从不发射
   * 投放的发送或附件未准备或上传的发送， 因此
   * 呼叫者可以安全地进行一次性清理 e.g。
   * 清除引用的引用),而不丢失状态重试仍然需要。
   * 保证会以发件结束:一次失败后不拒绝
   * `thread.submit` SDK 通过流 `onError`
   * 报告),因此发件决心和作曲者整体被清除。
   */
  onSent?: () => void;
};

type ThreadDeleteClient = {
  threads: {
    delete: (threadId: string) => Promise<unknown>;
    search: (query: Record<string, unknown>) => Promise<AgentThread[]>;
  };
};

type ThreadSidecarSearchClient = {
  threads: {
    search: (query: Record<string, unknown>) => Promise<AgentThread[]>;
  };
};

type RegeneratePrepareResponse = {
  input: Partial<AgentThreadState>;
  checkpoint: {
    checkpoint_ns: string;
    checkpoint_id: string;
    checkpoint_map: Record<string, unknown> | null;
  };
  metadata: Record<string, unknown>;
  target_run_id: string;
};

type EditRegeneratePrepareResponse = RegeneratePrepareResponse & {
  replacement_human_message_id: string;
  source_message_ids: string[];
};

export type PendingPreparedReplayMask = {
  kind: "regenerate" | "edit";
  targetRunId: string;
  supersededMessageIds: string[];
  replacementHumanMessageId?: string;
};

export type ToolResultStatus = "pending" | "success" | "error";

export function getToolResultStatus(
  messages: Message[],
  toolName: string,
): ToolResultStatus {
  let latestToolCallId: string | undefined;
  for (const message of messages) {
    if (message.type !== "ai") {
      continue;
    }
    for (const toolCall of message.tool_calls ?? []) {
      if (toolCall.name === toolName && toolCall.id) {
        latestToolCallId = toolCall.id;
      }
    }
  }

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.type !== "tool") {
      continue;
    }
    const matches = latestToolCallId
      ? message.tool_call_id === latestToolCallId
      : message.name === toolName;
    if (matches) {
      return isErrorToolMessage(message) ? "error" : "success";
    }
  }

  return "pending";
}

export function hasToolResult(messages: Message[], toolName: string): boolean {
  return getToolResultStatus(messages, toolName) !== "pending";
}

/**
 * `additional_kwargs`
 * 显示副本(上传前后)和提交的信息都在
 * 这里建立，所以调用者元数据引用和谈话参考
 * 等内容通过上传在泡沫上保留。文件会排出
 * 带外(e.g所附项目文件会话并随身携带
 * ``additionalKwargs.files``
 * 骑行相伴 ``files`` 而不是被他们覆盖。
 */
export function buildHumanMessageAdditionalKwargs(
  additionalKwargs: Record<string, unknown> | undefined,
  files: FileInMessage[],
): Record<string, unknown> {
  const stagedFiles = Array.isArray(additionalKwargs?.files)
    ? (additionalKwargs.files as FileInMessage[])
    : [];
  const allFiles = [...stagedFiles, ...files];
  return {
    ...additionalKwargs,
    ...(allFiles.length > 0 ? { files: allFiles } : {}),
  };
}

export function buildThreadSubmitMessages({
  text,
  additionalKwargs,
  additionalInputMessages = [],
  filesForSubmit = [],
  humanMessageId,
}: {
  text: string;
  additionalKwargs?: Record<string, unknown>;
  additionalInputMessages?: Message[];
  filesForSubmit?: FileInMessage[];
  /**
   * 客户端为可见的人类消息生成了ID. 乐观显示副
   * 本和实际提交信息共享，因此服务器回声
   * `<id>__user` 确认了用户已经看到的确切消息。
   */
  humanMessageId?: string;
}): Message[] {
  return [
    ...additionalInputMessages,
    {
      type: "human",
      ...(humanMessageId ? { id: humanMessageId } : {}),
      content: [
        {
          type: "text",
          text,
        },
      ],
      additional_kwargs: buildHumanMessageAdditionalKwargs(
        additionalKwargs,
        filesForSubmit,
      ),
    } as Message,
  ];
}

/**
 * 运行以 `thread.submit` 发送的上下文。 两种提交路径(
 * 发送后， 以及再生成/ 编辑重放) 都在此构建它， 因此客户端将网关合
 * 同的一半留在一个地方: 对话引用只作为
 * `context.conversation_references` 下的平面 `string[]`,
 * 只有呼叫者附下它们时， 并且从不从本地设置。 设置中一个偏差的密钥是。
 * 放弃而不是转发，因此一个陈旧的值永远不能允许访问。
 * `client_timezone` 携带浏览器的区域(仅计划任务默认).
 * `locale` 携带活字 UI 语言并覆盖所保存的任何值。
 */
export function buildRunContext({
  settings,
  threadId,
  locale,
  extraContext,
  conversationReferences,
}: {
  settings: LocalSettings["context"];
  threadId: string;
  locale?: Locale;
  extraContext?: Record<string, unknown>;
  conversationReferences?: string[];
}): Record<string, unknown> {
  const ownedSettings = Object.fromEntries(
    Object.entries(settings).filter(
      ([key]) => key !== "conversation_references",
    ),
  );
  return {
    ...extraContext,
    ...ownedSettings,
    ...(typeof extraContext?.model_name === "string"
      ? { model_name: extraContext.model_name }
      : {}),
    ...(conversationReferences?.length
      ? { conversation_references: [...conversationReferences] }
      : {}),
    thinking_enabled: settings.mode !== "flash",
    is_plan_mode: settings.mode === "pro" || settings.mode === "ultra",
    subagent_enabled: settings.mode === "ultra",
    reasoning_effort:
      settings.reasoning_effort ??
      (settings.mode === "ultra"
        ? "high"
        : settings.mode === "pro"
          ? "medium"
          : settings.mode === "thinking"
            ? "low"
            : undefined),
    thread_id: threadId,
    ...(locale ? { locale } : {}),
    ...clientTimezoneContext(),
  };
}

/**
 * 浏览器的 IANA 区为 `context.client_timezone`.
 * 网关读取它时，只有在聊天时创建了预定任务时才会提供默认区。它从
 * 未到达模型的上下文。 Oincent when the 浏览器无法分辨。
 */
function clientTimezoneContext(): { client_timezone?: string } {
  try {
    const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return typeof timeZone === "string" && timeZone.length > 0
      ? { client_timezone: timeZone }
      : {};
  } catch {
    return {};
  }
}

// 稳定身份表示"没有乐观消息",所以下面的合并
// 消息备忘录不会被每个渲染上的新空阵列所失效。
const EMPTY_MESSAGES: Message[] = [];
const EMPTY_RUN_MESSAGES: RunMessage[] = [];
const EMPTY_MESSAGE_IDENTITIES: readonly string[] = [];
const EMPTY_MESSAGE_IDENTITIES_SET: ReadonlySet<string> = new Set<string>();
const ACTIVE_RUN_STATUSES = new Set(["pending", "running"]);
const ACTIVE_RUN_REJOIN_RETRY_DELAYS_MS = [1_000, 2_000] as const;
const MAX_ACTIVE_RUN_REJOIN_ATTEMPTS =
  ACTIVE_RUN_REJOIN_RETRY_DELAYS_MS.length + 1;

type ActiveRunRejoinState = {
  attempts: number;
  inFlight: boolean;
  retryTimer: ReturnType<typeof setTimeout> | null;
  runId: string | null;
  settled: boolean;
  threadId: string | null;
};

function createActiveRunRejoinState(
  threadId: string | null = null,
  runId: string | null = null,
): ActiveRunRejoinState {
  return {
    attempts: 0,
    inFlight: false,
    retryTimer: null,
    runId,
    settled: false,
    threadId,
  };
}

function readReconnectRun(threadId: string): string | null {
  try {
    return window.sessionStorage.getItem(`lg:stream:${threadId}`);
  } catch {
    return null;
  }
}

function rememberReconnectRun(threadId: string, runId: string): void {
  try {
    window.sessionStorage.setItem(`lg:stream:${threadId}`, runId);
  } catch {
    // 溪流仍然可以被加入，但是 SDK 停
    // 止不能取消它，没有标签本地运行指针。
  }
}

function clearReconnectRun(threadId: string, runId: string): void {
  try {
    const key = `lg:stream:${threadId}`;
    if (window.sessionStorage.getItem(key) === runId) {
      window.sessionStorage.removeItem(key);
    }
  } catch {
    // 存储访问是最佳的，决不能阻挡溪流清理。
  }
}
/**
 * 提交并记录在发送时间的这个客户端。 可见的人类输入获得一个
 * 客户端生成的身份， 由乐观的显示副本和提交的信息共享，
 * 因此该主机是一个* 已知* 身份， 而不是从提交前基线中得
 * 出的猜测。 `humanIdentity` 是该人类的正
 * 常身份 `message:<id>`, 或者当 null。
 * 转弯没有可见人(隐藏的人类输入回放，再生回放)
 * ——这种转弯决不能借用一个更年长的可见人来做锚。
 */
export type LocalTurnAnchor = {
  threadId: string;
  humanIdentity: string | null;
  baselineIdentities: ReadonlySet<string>;
  /** 冠名词 REST - 开始这个转弯时已经装入历史身份。 */
  preSubmitHistoryIdentities: ReadonlySet<string>;
  /** 转弯前已经建立了过渡桥身份 */
  preSubmitBridgeIdentities: ReadonlySet<string>;
  /**
   * 提交前已知的最高权威种子位置。 稍后到
   * 达的旧页可能仍然被确认为通过此边界提交前
   * 的历史。 后期外部转折的消息可能不会。
   */
  preSubmitMaxSeq?: number;
};

function isNonEmptyString(value: string | undefined): value is string {
  return typeof value === "string" && value.length > 0;
}

const EMPTY_THREAD_VALUES: AgentThreadState = {
  title: "",
  messages: [],
  artifacts: [],
  todos: [],
};

const SUMMARIZATION_MIDDLEWARE_UPDATE_KEYS = new Set([
  "SummarizationMiddleware.before_model",
  "DeerFlowSummarizationMiddleware.before_model",
]);

function maxMessageSeq(messages: Message[]): number | undefined {
  let maxSeq: number | undefined;
  for (const message of messages) {
    const seq = trustedMessageSeq(message);
    if (seq !== undefined && (maxSeq === undefined || seq > maxSeq)) {
      maxSeq = seq;
    }
  }
  return maxSeq;
}

function getConfirmedPreSubmitHistoryIdentities(
  visibleHistory: Message[],
  localTurnAnchor: LocalTurnAnchor | null,
): Set<string> {
  if (localTurnAnchor === null) {
    return new Set();
  }
  const confirmed = new Set([
    ...localTurnAnchor.preSubmitHistoryIdentities,
    ...localTurnAnchor.preSubmitBridgeIdentities,
  ]);
  const maxSeq = localTurnAnchor.preSubmitMaxSeq;
  if (maxSeq === undefined) {
    return confirmed;
  }
  for (const message of visibleHistory) {
    const identity = messageIdentity(message);
    const seq = trustedMessageSeq(message);
    if (identity !== undefined && seq !== undefined && seq <= maxSeq) {
      confirmed.add(identity);
    }
  }
  return confirmed;
}

function findMessageRunIdByIdentity(
  messages: Message[],
  identity: string,
): string | undefined {
  for (const message of messages) {
    if (messageIdentity(message) !== identity) {
      continue;
    }
    const runId = getMessageRunId(message);
    if (runId) {
      return runId;
    }
  }
  return undefined;
}

function dedupeRunMessagesByIdentity(messages: RunMessage[]): RunMessage[] {
  const lastIndexByIdentity = new Map<string, number>();
  messages.forEach((message, index) => {
    const identity = messageIdentity(message.content);
    if (identity) {
      lastIndexByIdentity.set(`${message.run_id}:${identity}`, index);
    }
  });

  return messages.filter((message, index) => {
    const identity = messageIdentity(message.content);
    if (!identity) {
      return true;
    }
    return lastIndexByIdentity.get(`${message.run_id}:${identity}`) === index;
  });
}

export function removeSetItems<T>(
  values: ReadonlySet<T>,
  itemsToRemove: Iterable<T>,
) {
  const next = new Set(values);
  for (const item of itemsToRemove) {
    next.delete(item);
  }
  return next;
}

export function buildVisibleHistoryMessages(
  messageRows: RunMessage[],
  supersededRunIds: ReadonlySet<string>,
) {
  const visibleRows = messageRows.filter(
    (message) => !supersededRunIds.has(message.run_id),
  );
  // 内容和位置分别汇合到重复身份:最新的可见行提供
  // 内容，但位置保留最早的可信赖的种子行——镜像
  // 后端 `get_message_seqs` 最
  // 先的seq-wins规则，因此再被复制更新无
  // 法将消息向后推。 隐藏控制副本从未贡献可见的。
  // 职位(仅作为回退当没有可见行带
  // identity).
  const earliestSeqByIdentity = new Map<string, number>();
  const earliestVisibleSeqByIdentity = new Map<string, number>();
  for (const row of visibleRows) {
    const identity = messageIdentity(row.content);
    if (!identity || !isValidMessageSeq(row.seq)) {
      continue;
    }
    const known = earliestSeqByIdentity.get(identity);
    if (known === undefined || row.seq < known) {
      earliestSeqByIdentity.set(identity, row.seq);
    }
    if (!isHiddenFromUIMessage(row.content)) {
      const knownVisible = earliestVisibleSeqByIdentity.get(identity);
      if (knownVisible === undefined || row.seq < knownVisible) {
        earliestVisibleSeqByIdentity.set(identity, row.seq);
      }
    }
  }
  const deduped = dedupeMessagesByIdentity([
    // 携带自有 run_id 写入内容信息，这样历史的子任务卡就
    // 可以在扩展时获取其坚持的步历史( )#3779). run_id
    // 生活状况 RunMessage 包装，否则就丢在这里
    // 之后的运行也出于同样的原因:这是这个种子所
    // 命令的线程-全局位置，合并后需要它来将一
    // 个检查点副本放入被装入的窗口外#4666.
    ...visibleRows.map((message) => ({
      ...message.content,
      run_id: message.run_id,
      additional_kwargs: {
        ...message.content.additional_kwargs,
        [MESSAGE_SEQ_KEY]: message.seq,
      },
    })),
  ]);
  return deduped.map((message) => {
    const identity = messageIdentity(message);
    if (!identity) {
      return message;
    }
    const earliestSeq =
      earliestVisibleSeqByIdentity.get(identity) ??
      earliestSeqByIdentity.get(identity);
    if (
      earliestSeq === undefined ||
      message.additional_kwargs?.[MESSAGE_SEQ_KEY] === earliestSeq
    ) {
      return message;
    }
    return {
      ...message,
      additional_kwargs: {
        ...message.additional_kwargs,
        [MESSAGE_SEQ_KEY]: earliestSeq,
      },
    } as Message;
  });
}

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
  const normalizedBaseUrl = baseUrl.replace(/\/$/, "");
  const path = `/api/threads/${encodeURIComponent(threadId)}/messages/page`;
  const url = new URL(
    `${normalizedBaseUrl}${path}`,
    typeof window !== "undefined" ? window.location.origin : "http://localhost",
  );
  if (beforeSeq !== undefined) {
    url.searchParams.set("before_seq", String(beforeSeq));
  }
  if (limit !== undefined) url.searchParams.set("limit", String(limit));
  return normalizedBaseUrl ? url.toString() : `${url.pathname}${url.search}`;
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
    const response = await fetch(
      buildThreadMessagesPageUrl(getBackendBaseURL(), threadId, beforeSeq, 200),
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

/**
 * 保留此客户端已经加载的行， 而最
 * 新的光标页则在长时期内向前移动。
 *
 * 背景重排会从已刷新的第一个页面中重新计算每个已装
 * 入的页面。 当旧页面尚未全部被装入时， 它可以
 * 取代刚才可见的行， 尽管它们仍然存在于服务器上。
 * 线条-global except是权威命
 * 令。刷新后复制取胜而无需移动其既定位置。
 */
export function reconcileThreadHistoryRows(
  previousRows: RunMessage[],
  currentRows: RunMessage[],
  isAuthoritativeComplete: boolean,
): RunMessage[] {
  const sourceRows = isAuthoritativeComplete
    ? currentRows
    : [...previousRows, ...currentRows];
  if (sourceRows.some((row) => !isValidMessageSeq(row.seq))) {
    console.error(
      "Thread history reconciliation received an invalid sequence value.",
    );
    // 切勿跳过无效行或输入到 Map/ Array.sort:
    // 任意选择都可能默默丢失或错误命令信件。 失败的刷新会保
    // 留最后已知的好快照。 无效的第一快照会降级到服务器命令。
    return previousRows.length > 0 ? previousRows : currentRows;
  }

  const rowsBySeq = new Map<number, RunMessage>();
  for (const row of sourceRows) {
    rowsBySeq.set(row.seq, row);
  }

  const sortedRows = [...rowsBySeq.values()].sort(
    (left, right) => left.seq - right.seq,
  );
  const reconciled = dedupeRunMessagesByIdentity(sortedRows);
  // 分出平平会崩溃一个被重置的身份来取回其最新的副本，但按后端
  // `get_message_seqs` 最先的seq-wins来统治消息保持它最初占
  // 据的位置(参见 buildVisibleHistoryMessages.
  // 将幸存的行重排到此窗口中的身份的后早期， 否
  // 则重排更新会将消息推向尾部。 优先选择可见行，
  // 以便隐藏的控制副本无法移动其可见的双胞胎。
  // 隐藏行仅在不存在可见副本时提供一个回退。
  const earliestSeqByRunIdentity = new Map<string, number>();
  const earliestVisibleSeqByRunIdentity = new Map<string, number>();
  for (const row of sortedRows) {
    const identity = messageIdentity(row.content);
    if (!identity || !isValidMessageSeq(row.seq)) {
      continue;
    }
    const key = `${row.run_id}:${identity}`;
    const known = earliestSeqByRunIdentity.get(key);
    if (known === undefined || row.seq < known) {
      earliestSeqByRunIdentity.set(key, row.seq);
    }
    if (!isHiddenFromUIMessage(row.content)) {
      const knownVisible = earliestVisibleSeqByRunIdentity.get(key);
      if (knownVisible === undefined || row.seq < knownVisible) {
        earliestVisibleSeqByRunIdentity.set(key, row.seq);
      }
    }
  }
  const anchored = reconciled.map((row) => {
    const identity = messageIdentity(row.content);
    if (!identity) {
      return row;
    }
    const key = `${row.run_id}:${identity}`;
    const earliestSeq =
      earliestVisibleSeqByRunIdentity.get(key) ??
      earliestSeqByRunIdentity.get(key);
    if (earliestSeq === undefined || row.seq === earliestSeq) {
      return row;
    }
    return { ...row, seq: earliestSeq };
  });
  // 重排可以更改行顺序。 在与保留快照进行比较之前
  // 排序， 这样不变的调和仍然可以重用以前的数组。
  anchored.sort((left, right) => left.seq - right.seq);
  if (
    anchored.length === previousRows.length &&
    anchored.every((row, index) => {
      const previous = previousRows[index];
      if (!previous) {
        return false;
      }
      // 重新安放每道道上所重建的行对象。 将一行
      // run_id, 后及内容参考的都对应不变，
      // 这样保留的历史状态可以保持优等的稳定。
      return (
        row === previous ||
        (row.run_id === previous.run_id &&
          row.seq === previous.seq &&
          row.content === previous.content)
      );
    })
  ) {
    return previousRows;
  }
  return anchored;
}

// mergeMessages 现在住在。
// /message-order (纯度，单位可测试订购模块);它从上面
// 进口，再出口到这里，因此这个模块的现有消费者工作不变。
export { mergeMessages };

/**
 * 收集未加入预投检查点的活跑身份。
 * 空出的结果是安全的，因为 restoreLocalTurnMessageOrder
 * 独立地将当前从待决人类的 run_id
 * 转弯从被中断/停止的状态中冲入了活台阶而入到犬科历史。
 */
export function getCurrentTurnRunIds(
  messages: Message[],
  baselineMessageIdentities: ReadonlySet<string> | null,
  confirmedHistoryIdentities: ReadonlySet<string> = EMPTY_MESSAGE_IDENTITIES_SET,
): Set<string> {
  const runIds = new Set<string>();
  if (baselineMessageIdentities === null) {
    return runIds;
  }

  for (const message of messages) {
    if (
      (message.type !== "ai" && message.type !== "tool") ||
      isHiddenFromUIMessage(message)
    ) {
      continue;
    }
    const identity = messageIdentity(message);
    const runId = getMessageRunId(message);
    if (
      runId &&
      (!identity ||
        (!baselineMessageIdentities.has(identity) &&
          !confirmedHistoryIdentities.has(identity)))
    ) {
      runIds.add(runId);
    }
  }
  return runIds;
}

/**
 * 保留本地提交的消息， 将转出到该转出用户输入的后方。
 * LangGraph `messages-tuple`
 * 事件可以发布第一个 AI /工具步骤，在犬科历史中包含
 * 用户信息。这些步骤不是提交前基线的一部分，因此只能将可
 * 见的待发部分移到最新的人类信息后面。 相反，一个基准或
 * 历史确认的由既定转弯发出的信息可以在人后编织到生命前。
 * 检查点尾。在输入前将已建立的消息移回。
 * 呼叫者在流完成后保留基线，因为 SDK
 * 可能保留其瞬态事件顺序直到下次提交。
 */
export function restoreLocalTurnMessageOrder(
  messages: Message[],
  baselineMessageIdentities: ReadonlySet<string>,
  confirmedHistoryIdentities: ReadonlySet<string> = EMPTY_MESSAGE_IDENTITIES_SET,
  currentTurnRunIds: ReadonlySet<string> = EMPTY_MESSAGE_IDENTITIES_SET,
  anchorHumanIdentity?: string | null,
  canonicalHistoryIdentities: ReadonlySet<string> = confirmedHistoryIdentities,
): Message[] {
  // 当呼叫者记录了这个提交 LocalTurnAnchor
  // 的准确的人身份时，只有信息可以锁定修
  // 复。 `null` 表示转弯根本没有可见的人(隐
  // 藏的人输入回复，再生回放): 历史中不能借取人。
  // 尚未到达渲染快照的身份意味着显示是一个框架。
  // 背后——保持既定的秩序，而不是重新纠
  // 缠一个历史悠久的人类(与检查点基线的
  // 缺失不能证明一个消息属于这一转折).
  if (anchorHumanIdentity === null) {
    return messages;
  }
  let pendingHumanIndex = -1;
  if (anchorHumanIdentity !== undefined) {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index]!;
      if (
        message.type === "human" &&
        !isHiddenFromUIMessage(message) &&
        messageIdentity(message) === anchorHumanIdentity
      ) {
        pendingHumanIndex = index;
        break;
      }
    }
  } else {
    // 将没有本地转弯主锚的呼叫者路径相配合。背景收缩可
    // 以省略一个老人在检查点中的位置，而 REST 历
    // 史页仍然提供它，因此，锚在 LATEST 基线中
    // 没有的可见人类上。那么一个仅由历史转弯的老去不能
    // 要求当前流。刚刚提交的人类可能还没有服务器ID,
    // 基线中必然没有无身份信息。
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index]!;
      const identity = messageIdentity(message);
      if (
        message.type === "human" &&
        !isHiddenFromUIMessage(message) &&
        (identity === undefined || !baselineMessageIdentities.has(identity))
      ) {
        pendingHumanIndex = index;
        break;
      }
    }
  }
  if (pendingHumanIndex < 0) {
    return messages;
  }

  // 固定确认的套件决定了哪些后缀消息可能移动回这个
  // 转折的人间。 更大的条形套件在前缀中有一个不同
  // 的工作: a REST - 历史信息不是猜测当
  // 前转折输出， 只是因为提交后最新页窗口提前了。
  const isConfirmedHistoryMessage = (identity: string | undefined) =>
    identity !== undefined && confirmedHistoryIdentities.has(identity);
  const isCanonicalHistoryMessage = (identity: string | undefined) =>
    identity !== undefined && canonicalHistoryIdentities.has(identity);
  // 绝对不能将 CURRENT 运行的步子视为被转移的历史:
  // 在中断/停止了当前已经执行的步子后，它们一直被持续地变
  // 成犬科历史，但它们仍然属于 AFTER 新的人类投入。
  // 等待的人类信息本身携带了电流 run_id,所
  // 以即使直播检查点不再掌握当前转弯的步子(截站
  // /中断可以将其冲入历史),它也是最可靠的锚地。
  const effectiveCurrentTurnRunIds = new Set(currentTurnRunIds);
  const pendingHumanRunId = getMessageRunId(messages[pendingHumanIndex]!);
  if (pendingHumanRunId) {
    effectiveCurrentTurnRunIds.add(pendingHumanRunId);
  }
  const isCurrentTurnStep = (message: Message) => {
    const runId = getMessageRunId(message);
    return runId !== undefined && effectiveCurrentTurnRunIds.has(runId);
  };

  const stablePrefix: Message[] = [];
  const earlyPendingSteps: Message[] = [];
  for (const message of messages.slice(0, pendingHumanIndex)) {
    const identity = messageIdentity(message);
    const isVisiblePendingStep =
      (message.type === "ai" || message.type === "tool") &&
      !isHiddenFromUIMessage(message) &&
      identity !== undefined &&
      !baselineMessageIdentities.has(identity) &&
      ((!isCanonicalHistoryMessage(identity) &&
        !isConfirmedHistoryMessage(identity)) ||
        isCurrentTurnStep(message));
    if (isVisiblePendingStep) {
      earlyPendingSteps.push(message);
    } else {
      stablePrefix.push(message);
    }
  }
  const displacedMessages: Message[] = [];
  const stableSuffix: Message[] = [];
  for (const message of messages.slice(pendingHumanIndex + 1)) {
    const identity = messageIdentity(message);
    const wasPresentBeforeSubmit =
      identity !== undefined && baselineMessageIdentities.has(identity);
    const wasConfirmedInPreviousHistory =
      (message.type === "ai" || message.type === "tool") &&
      !isHiddenFromUIMessage(message) &&
      isConfirmedHistoryMessage(identity) &&
      !isCurrentTurnStep(message);
    if (wasPresentBeforeSubmit || wasConfirmedInPreviousHistory) {
      displacedMessages.push(message);
    } else {
      stableSuffix.push(message);
    }
  }
  if (earlyPendingSteps.length === 0 && displacedMessages.length === 0) {
    return messages;
  }

  return [
    ...stablePrefix,
    ...displacedMessages,
    messages[pendingHumanIndex]!,
    ...earlyPendingSteps,
    ...stableSuffix,
  ];
}

/**
 * 重接/重装QQlink restoreLocalTurnMessageOrder }.
 *
 * 在中跑页重新装入了本地转折基线后，本地回旋基线是空的，
 * 因此本地回旋永远不运行——然而同样的顺序种族仍然适用:重
 * 放 `messages-tuple` 步骤可以在转折的
 * 人类信息(所保留的回旋缓冲器甚至可能已经丢掉)之前到达合
 * 并列表，然后将仅活的人类编织入下一个共享历史锚地之前,
 * 离开 SAME 的阶梯，运行在他们所属的用户消息上方。
 *
 * 坎尼克历史分出后几行，因此一个可见 AI /工具步坐
 * 落在上一个可见的人类上下而同跑的另一个消息("同跑的三
 * 明治")则被证明是错的。 Run_id -无走的台阶
 * 是活的(历史行总是携带 run_id ),只有在一
 * run_id -无走的台阶也跟随人类时才归于再接的跑。
 *
 * 片段中最后一个终端助理回答(可见内容，号为工
 * 具调用)后只有步骤是候选:这样的答案完成拥有
 * 它的转弯，所以它的所有直到它属于一个完成的转弯，
 * 即使 run_ids 没有或跨转弯统一(分
 * 支种子历史， 模拟的),也必须保持它的位置。
 * 它可以看起来像一个终端答案，在它工具调用到达#4304
 * 之前。然后它会停留在人类之上，直到犬科历史愈合命令
 * ——一个公认的短暂，远比在下一个用户信息下拉出一个
 * 完成的转弯的答案安全。 在运行中断和从更老转弯#4399
 * 中将孤儿放入坑里后，它就会转弯，但检查也失败了。
 * 当一个中断的转弯和下一个转弯共享一个合成
 * run_id 时，前一个人类锚加上缺失的终端答案
 * 使步号所有权变得模糊不清，因此布局也得以保留。
 */
export function restoreReconnectedTurnMessageOrder(
  messages: Message[],
): Message[] {
  let humanIndex = -1;
  for (let index = messages.length - 1; index >= 0; index--) {
    const message = messages[index];
    if (message?.type === "human" && !isHiddenFromUIMessage(message)) {
      humanIndex = index;
      break;
    }
  }
  if (humanIndex <= 0) {
    return messages;
  }

  // 只有自上一个可见的人类的分会属于活转。
  // 更古老的转会被他们自己的人类信息所固定。
  let segmentStart = 0;
  for (let index = humanIndex - 1; index >= 0; index--) {
    const message = messages[index];
    if (message?.type === "human" && !isHiddenFromUIMessage(message)) {
      segmentStart = index + 1;
      break;
    }
  }
  if (segmentStart >= humanIndex) {
    return messages;
  }

  // 终端助手的回答完成拥有它的转弯。只有最
  // 后一个这样的边界之后的步数才能属于活转。
  let candidateStart = segmentStart;
  for (let index = segmentStart; index < humanIndex; index++) {
    const message = messages[index]!;
    if (
      message.type === "ai" &&
      !isHiddenFromUIMessage(message) &&
      // 仅思考的块(Anthropic)不是完成的
      // 答案:需要可提取的文本/图像内容来关闭转弯。
      extractContentFromMessage(message).length > 0 &&
      !hasToolCalls(message)
    ) {
      candidateStart = index + 1;
    }
  }

  const previousHumanRunId =
    segmentStart > 0 ? getMessageRunId(messages[segmentStart - 1]!) : undefined;
  const hasUniformRunIdSincePreviousHuman =
    previousHumanRunId !== undefined &&
    messages
      .slice(segmentStart - 1)
      .every(
        (message) =>
          isHiddenFromUIMessage(message) ||
          getMessageRunId(message) === previousHumanRunId,
      );
  if (candidateStart === segmentStart && hasUniformRunIdSincePreviousHuman) {
    return messages;
  }

  const runIdsAfter = new Set<string>();
  let hasLiveOnlyStepAfter = false;
  for (const message of messages.slice(humanIndex + 1)) {
    const runId = getMessageRunId(message);
    if (runId) {
      runIdsAfter.add(runId);
    } else if (
      (message.type === "ai" || message.type === "tool") &&
      !isHiddenFromUIMessage(message)
    ) {
      hasLiveOnlyStepAfter = true;
    }
  }

  const misplacedSteps: Message[] = [];
  const stablePrefix = messages.slice(0, candidateStart);
  for (const message of messages.slice(candidateStart, humanIndex)) {
    const isVisibleStep =
      (message.type === "ai" || message.type === "tool") &&
      !isHiddenFromUIMessage(message);
    const runId = getMessageRunId(message);
    if (
      isVisibleStep &&
      ((runId !== undefined && runIdsAfter.has(runId)) ||
        (runId === undefined && hasLiveOnlyStepAfter))
    ) {
      misplacedSteps.push(message);
    } else {
      stablePrefix.push(message);
    }
  }
  if (misplacedSteps.length === 0) {
    return messages;
  }

  return [
    ...stablePrefix,
    messages[humanIndex]!,
    ...misplacedSteps,
    ...messages.slice(humanIndex + 1),
  ];
}

/**
 * 保存一个显示每个可见消息的运行范围分类账，这些消
 * 息达到了一个承诺 UI 框。 Live检查点窗口
 * 可以在两个归纳事件之间滚动。 仅用最新的窗口替换
 * 这个分类账， 将无法在下一个窗口中拯救干预步骤。
 * RemoveMessage(ALL).
 *
 * 最新的可见副本通过身份赢得，而不移动其
 * 既定位置。 明确被取代的信息被删除，所
 * 以再生无法恢复 UI 有意隐藏的答案。
 */
export function mergeRenderedMessageLedger(
  previouslyRenderedMessages: Message[],
  visibleMessages: Message[],
  supersededMessageIds: ReadonlySet<string> = new Set<string>(),
): Message[] {
  const isEligible = (message: Message) =>
    messageIdentity(message) !== undefined &&
    (!message.id || !supersededMessageIds.has(message.id));
  const retainedPrevious =
    supersededMessageIds.size === 0
      ? previouslyRenderedMessages.filter(
          (message) => messageIdentity(message) !== undefined,
        )
      : previouslyRenderedMessages.filter(isEligible);
  const eligibleVisibleMessages = visibleMessages.filter(isEligible);
  if (retainedPrevious.length === 0) {
    return eligibleVisibleMessages;
  }
  return mergeMessages(retainedPrevious, eligibleVisibleMessages, []);
}

/**
 * 由此产生一个活的转弯， 来总结背景， 即将下降，
 * 因此需要一个短寿命的视觉桥， 直到运行的历史赶上。
 *
 * 简表 `RemoveMessage(ALL)` +
 * 隐藏摘要+ 保留尾巴。 当前直播会话中所有未从保留可
 * 见窗口中删除的都正在被删除。 我们保留这些(减去已跟
 * 踪的简要控制消息), 因此 UI 仍然可以显示完整的
 * 对话#3825。 比较身份而不是在第一个保留时切换。
 * 信件还处理受保护的早期输入， 并随后处理最近的尾声。
 */
export function computeSummarizationTransientMessages(
  currentMessages: Message[],
  summarizationMessages: Message[],
  summarizedMessageIds: ReadonlySet<string>,
  previouslyRenderedMessages: Message[] = EMPTY_MESSAGES,
): Message[] {
  const retainedVisibleIdentities = new Set(
    summarizationMessages
      .filter((message) => message.type !== "remove")
      .filter((message) => !isHiddenFromUIMessage(message))
      .map(messageIdentity)
      .filter(isNonEmptyString),
  );

  // 更新可以超过 React, 而 SDK 则适用
  // RemoveMessage ALL。 在这种情况下 currentMessages
  // 可能已经是保留了的后协议窗口， 尽管先前承诺
  // UI 的框架仍然显示已删除的处理步骤。 使用这个框架作为时间基
  // 数， 然后覆盖更新鲜的活版。 这只拯救了用户实际看到的信息。
  // 保留了桥墩解析器中已卸下的历史-gap保护。
  const captureMessages =
    previouslyRenderedMessages.length > 0
      ? mergeMessages(previouslyRenderedMessages, currentMessages, [])
      : currentMessages;
  const moved: Message[] = [];
  for (const message of captureMessages) {
    const identity = messageIdentity(message);
    if (identity && retainedVisibleIdentities.has(identity)) {
      continue;
    }
    if (!summarizedMessageIds.has(message.id ?? "")) {
      moved.push(message);
    }
  }
  return moved;
}

/**
 * 从上下文的汇总中取出的信息重叠到可见历史的上方
 * (可能已经变质),所以合并的视图永远不会掉入。
 *
 * 背景 #3825:在汇总后，后端删除了每条活口信
 * `RemoveMessage(ALL)`,而canonial
 * 运行事件仍然可以等待日记冲出/回放生命周期。 读取从
 * 同步瞬变缓冲中捕获的转折，使合并在该间隔期间保持了正确。
 *
 * 光标历史是用光标从最新的到最古老的。 因此，
 * 被救出转弯可能比当前被收发的页面中的第一行要长，
 * 尽管两者来自相同的前压检查点。
 * ``bridgeOrder`` 保留了已经确认的被救出过的身
 * 份， 因此可以插入到重叠锚上， 而不是被救出。
 * 盲目地附加在最新一页之后， 经典的拷贝总是赢的。
 */
export function resolveTransientHistoryBridge(
  visibleHistory: Message[],
  transientMessages: Message[],
  bridgeOrder: readonly string[] = transientMessages
    .map(messageIdentity)
    .filter(isNonEmptyString),
  previouslyRenderedOrder: readonly string[] = EMPTY_MESSAGE_IDENTITIES,
): Message[] {
  if (transientMessages.length === 0) {
    return visibleHistory;
  }
  const presentIdentities = new Set(
    visibleHistory.map(messageIdentity).filter(isNonEmptyString),
  );
  const missing = transientMessages.filter((message) => {
    const identity = messageIdentity(message);
    // 身份不明的信息被故意跳过:如果没有稳定的
    // 特征，它们就不能与历史相匹配来排出或去除，
    // 所以叠加它们就有可能永久重复。 扫描历史
    // 会在运行日志被冲出并翻出页面后浮出水面。
    return identity !== undefined && !presentIdentities.has(identity);
  });
  if (missing.length === 0) {
    return visibleHistory;
  }

  // 信任的以下各行各业的定位主干线——相同位置的
  // 优先级 mergeMessages 被拯救的
  // 信息，其后继信息是已知的，确切地位于饲料所
  // 在的地方，即使没有桥面身份与装入的窗口相重叠。
  // 锚地下接接仍然回退用于没有可信位置的条目。
  const seqPositioned: Message[] = [];
  const unpositioned: Message[] = [];
  for (const message of missing) {
    if (trustedMessageSeq(message) !== undefined) {
      seqPositioned.push(message);
    } else {
      unpositioned.push(message);
    }
  }
  // 将救援的后行放在第一位这样编织就可以在不按顺
  // 序排列的邻居上锚时避免后期插入会改变他们的顺序
  const positionedHistory = insertByTrustedSeq(visibleHistory, seqPositioned);
  const anchorIdentities = new Set(
    positionedHistory.map(messageIdentity).filter(isNonEmptyString),
  );
  const missingByIdentity = new Map(
    unpositioned.flatMap((message) => {
      const identity = messageIdentity(message);
      return identity ? [[identity, message] as const] : [];
    }),
  );
  // 这种镜像 mergeMessages 的身份-
  // 指针编织形状，但瞬间信息从未取代过犬形复制件，
  // 并且为了避免永久重复，故意排除了无身份条目。
  const beforeAnchor = new Map<string, Message[]>();
  const emittedMissingIdentities = new Set<string>();
  const previouslyRenderedIndex = new Map(
    previouslyRenderedOrder.map((identity, index) => [identity, index]),
  );
  let pending: Message[] = [];
  let lastAnchorIdentity: string | undefined;

  for (const identity of bridgeOrder) {
    if (anchorIdentities.has(identity)) {
      if (pending.length > 0) {
        // 被救出的后继锚即使 React 尚未将其制
        // 取，仍保留了所俘取的前缀。 只有被装入历史的
        // 后继锚需要证明它没有跨越已卸载光标的空隙。
        if (
          lastAnchorIdentity !== undefined ||
          !presentIdentities.has(identity)
        ) {
          beforeAnchor.set(identity, [
            ...(beforeAnchor.get(identity) ?? []),
            ...pending,
          ]);
        } else {
          const anchorRenderIndex = previouslyRenderedIndex.get(identity);
          if (anchorRenderIndex !== undefined) {
            const safeRenderedPrefix = pending
              .filter((message) => {
                const pendingIdentity = messageIdentity(message);
                const renderIndex = pendingIdentity
                  ? previouslyRenderedIndex.get(pendingIdentity)
                  : undefined;
                return (
                  renderIndex !== undefined && renderIndex < anchorRenderIndex
                );
              })
              .sort((left, right) => {
                const leftIndex =
                  previouslyRenderedIndex.get(messageIdentity(left) ?? "") ??
                  Number.MAX_SAFE_INTEGER;
                const rightIndex =
                  previouslyRenderedIndex.get(messageIdentity(right) ?? "") ??
                  Number.MAX_SAFE_INTEGER;
                return leftIndex - rightIndex;
              });
            if (safeRenderedPrefix.length > 0) {
              beforeAnchor.set(identity, safeRenderedPrefix);
            }
          }
        }
      }
      pending = [];
      lastAnchorIdentity = identity;
      continue;
    }
    const message = missingByIdentity.get(identity);
    if (message && !emittedMissingIdentities.has(identity)) {
      pending.push(message);
      emittedMissingIdentities.add(identity);
    }
  }

  // 没有桥名与位置行相重叠。 这是初
  // 始的持久- 差距案: 载入历史更
  // 古老， 且被救活的活转在它之后。
  if (!lastAnchorIdentity) {
    return [...positionedHistory, ...unpositioned];
  }

  // 选手在订购快照(或带有该快照中缺失的
  // 身份)之前添加的快照无法被锁定。
  // 保留在被锁定的桥后边缘，而不是丢弃。
  for (const message of unpositioned) {
    const identity = messageIdentity(message);
    if (identity && !emittedMissingIdentities.has(identity)) {
      pending.push(message);
      emittedMissingIdentities.add(identity);
    }
  }

  const resolved: Message[] = [];
  for (const message of positionedHistory) {
    const identity = messageIdentity(message);
    if (identity) {
      resolved.push(...(beforeAnchor.get(identity) ?? []));
    }
    resolved.push(message);
    if (identity === lastAnchorIdentity) {
      resolved.push(...pending);
    }
  }
  return resolved;
}

export function mergeTransientHistoryBridge(
  currentBridge: Message[],
  capturedMessages: Message[],
): Message[] {
  const merged = dedupeMessagesByIdentity(currentBridge);
  const indexByIdentity = new Map<string, number>();
  merged.forEach((message, index) => {
    const identity = messageIdentity(message);
    if (identity) {
      indexByIdentity.set(identity, index);
    }
  });

  for (const captured of dedupeMessagesByIdentity(capturedMessages)) {
    const identity = messageIdentity(captured);
    const existingIndex = identity ? indexByIdentity.get(identity) : undefined;
    if (existingIndex === undefined) {
      if (identity) {
        indexByIdentity.set(identity, merged.length);
      }
      merged.push(captured);
      continue;
    }

    const existing = merged[existingIndex];
    if (
      existing &&
      (!isHiddenFromUIMessage(captured) || isHiddenFromUIMessage(existing))
    ) {
      // 刷新缓冲快照而不移动其已知的最早时间顺
      // 序位置 – 并且不丢弃先前所携带的复
      // 制件的可信位置。 重复压缩可以重取被保
      // 护的前缀消息， 然后再更新尾巴。 刷
      // 新后缀不能重置桥站解析器所依赖的位置。
      const existingSeq = trustedMessageSeq(existing);
      const capturedSeq = trustedMessageSeq(captured);
      const keptSeq =
        existingSeq !== undefined &&
        (capturedSeq === undefined || existingSeq < capturedSeq)
          ? existingSeq
          : capturedSeq;
      merged[existingIndex] =
        keptSeq !== undefined && capturedSeq !== keptSeq
          ? ({
              ...captured,
              additional_kwargs: {
                ...captured.additional_kwargs,
                [MESSAGE_SEQ_KEY]: keptSeq,
              },
            } as Message)
          : captured;
    }
  }
  return merged;
}

/**
 * 独立于桥接候选人保留完整的检查站-相对
 * 身份令。 被确认的候选人从缓冲处被拖走，
 * 但他们的身份作为不投降的标杆仍然有用。
 */
export function mergeTransientHistoryBridgeOrder(
  currentOrder: readonly string[],
  capturedMessages: Message[],
): readonly string[] {
  const capturedOrder = dedupeMessagesByIdentity(capturedMessages)
    .map(messageIdentity)
    .filter(isNonEmptyString);
  // 克隆懒散地返回输入， 当没有附加时: 桥在运行时，
  // 每个渲染器都会运行， 并且一个新阵列将使被连接的块
  // 失效， 使每个块#4409 的备忘( 第1阶段)。
  let merged: string[] | null = null;
  const seen = new Set(currentOrder);
  for (const identity of capturedOrder) {
    if (!seen.has(identity)) {
      seen.add(identity);
      (merged ??= [...currentOrder]).push(identity);
    }
  }
  return merged ?? currentOrder;
}

export function resolveThreadTransientHistoryBridge(
  visibleHistory: Message[],
  transientMessages: Message[],
  bridgeThreadId: string | null,
  currentThreadId: string | null | undefined,
  bridgeOrder?: readonly string[],
  previouslyRenderedOrder?: readonly string[],
): Message[] {
  if (!bridgeThreadId || bridgeThreadId !== currentThreadId) {
    return visibleHistory;
  }
  return resolveTransientHistoryBridge(
    visibleHistory,
    transientMessages,
    bridgeOrder,
    previouslyRenderedOrder,
  );
}

/**
 * 丢弃已吸收了的瞬间缓冲器条目。 这样缓冲
 * 器就能够成为跨越星际缝隙的瞬间桥， 而不
 * 是第二个长生的真理源 — 否则， 一份陈
 * 旧的复制件可以重现一段历史过滤出来的讯息
 * e.g。 这是一种被取代或重生的运行。
 */
export function pruneConfirmedTransientMessages(
  transientMessages: Message[],
  visibleHistory: Message[],
): Message[] {
  if (transientMessages.length === 0) {
    return transientMessages;
  }
  const confirmedIdentities = new Set(
    visibleHistory.map(messageIdentity).filter(isNonEmptyString),
  );
  return transientMessages.filter((message) => {
    const identity = messageIdentity(message);
    return !identity || !confirmedIdentities.has(identity);
  });
}

function getMessagesAfterBaseline(
  messages: Message[],
  baselineMessageIds: ReadonlySet<string>,
): Message[] {
  return messages.filter((message) => {
    const id = messageIdentity(message);
    return !id || !baselineMessageIds.has(id);
  });
}

/**
 * 准备的重播(再现/编辑)的人类信息基线。
 *
 * 重放它取代的转折， 因此这些信件会在应用了面
 * 具时留下活口信列表。 底线在任务前计数上表示
 * 替换只恢复了计数， 而不是超过计数， 而乐观
 * 的复制件从未被确认为确认。 这对 a 会话的
 * 第一个转折很重要， 此处运行时重键替换消息。
 * 所以身份比较也无法支持这个计算
 */
export function countHumanMessagesExcludingSuperseded(
  messages: Message[],
  supersededMessageIds: readonly string[],
): number {
  const superseded = new Set(supersededMessageIds);
  return messages.filter(
    (message) =>
      message.type === "human" && (!message.id || !superseded.has(message.id)),
  ).length;
}

export function getVisibleOptimisticMessages(
  optimisticMessages: Message[],
  previousHumanMessageCount: number,
  currentHumanMessageCount: number,
): Message[] {
  if (
    optimisticMessages.some((message) => message.type === "human") &&
    currentHumanMessageCount > previousHumanMessageCount
  ) {
    return [];
  }
  return optimisticMessages;
}

export function areOptimisticMessagesConfirmed(
  optimisticMessages: Message[],
  persistedMessages: Message[],
): boolean {
  const optimisticIdentities = optimisticMessages
    .map(messageIdentity)
    .filter(isNonEmptyString);
  if (optimisticIdentities.length === 0) {
    return false;
  }
  const persistedIdentities = new Set(
    persistedMessages.map(messageIdentity).filter(isNonEmptyString),
  );
  return optimisticIdentities.every((identity) =>
    persistedIdentities.has(identity),
  );
}

export function getSummarizationMiddlewareMessages(
  data: unknown,
): Message[] | undefined {
  if (typeof data !== "object" || data === null) {
    return undefined;
  }

  for (const [key, update] of Object.entries(data)) {
    if (!SUMMARIZATION_MIDDLEWARE_UPDATE_KEYS.has(key)) {
      continue;
    }
    if (typeof update !== "object" || update === null) {
      continue;
    }

    const messages = Reflect.get(update, "messages");
    if (Array.isArray(messages)) {
      return [...messages] as Message[];
    }
  }

  return undefined;
}

export const STREAM_RENDER_COALESCE_MS = 80;

export type CoalesceDecision =
  | { action: "flush-now" }
  | { action: "schedule"; delayMs: number }
  | { action: "wait" };

/**
 * 决定一个流的更新如何到达已显示的快照:
 * 一旦一个完整的间隔( 领先边缘) 结束，
 * 立即冲出， 否则会为剩余间隔排出一个精确
 * 的后冲。 与 a 防抖不同， 延迟永远不
 * 会延长间隔， 因此密流永远不会饿死渲染。
 */
export function decideCoalesce(
  nowMs: number,
  lastFlushMs: number,
  intervalMs: number,
  hasPendingTimer: boolean,
): CoalesceDecision {
  if (nowMs - lastFlushMs >= intervalMs) {
    return { action: "flush-now" };
  }
  if (hasPendingTimer) {
    return { action: "wait" };
  }
  return { action: "schedule", delayMs: intervalMs - (nowMs - lastFlushMs) };
}

/**
 * 当运行在流出时，将消息阵列暴露为一个快照，每段
 * 间隔最多更新一次，而不是每块 SSE 次)一次，
 * 因此合并/组/发管线会按帧预算运行，而不是按
 * 令牌运行#4409 阶段 1). 当流出闲置时，
 * 最新的阵列会直接通过，使非流出更新保持即时。
 */
function sameMessageArray(a: Message[], b: Message[]): boolean {
  return (
    a === b ||
    (a.length === b.length && a.every((message, index) => message === b[index]))
  );
}

export function useCoalescedStreamMessages(
  messages: Message[],
  isStreaming: boolean,
  intervalMs: number = STREAM_RENDER_COALESCE_MS,
): Message[] {
  // `null` 表示"没有快照属于当前流":活的
  // 阵列被还原到最前沿的冲出地，所以从更早流留下的
  // 快照永远无法被刷取。 这个悬钩活会话开关(聊天
  // 页故意避免再挂载，参见其 `onStart`
  // 评论),所以保留快照否则会是另一个会话的信息。
  const [snapshot, setSnapshot] = useState<Message[] | null>(null);
  const latestRef = useRef(messages);
  latestRef.current = messages;
  // 钟表:一时钟步(NTP, 睡眠/ 醒悟)
  // 之间， 否则会被添加到所剩的间隔中， 并拖
  // 住跳跃长度的冲出。 - 无穷表示"从未被冲
  // 出", 因此溪流的第一次更新总是取出前锋。
  const lastFlushRef = useRef(Number.NEGATIVE_INFINITY);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // 每一份出版物都经过浅平等卫士:其身份变化不改变(
  // 即 SDK 得到薄荷的新鲜数组)的输入不得再被触
  // 发，否则这种效果 setState -loop.
  const publish = useCallback(() => {
    setSnapshot((previous) =>
      previous !== null && sameMessageArray(previous, latestRef.current)
        ? previous
        : latestRef.current,
    );
  }, []);

  const clearPendingFlush = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!isStreaming) {
      clearPendingFlush();
      // 放下冲出基线， 使主边线是每条流而不
      // 是每条钩子实例: 在前一条线的间隔内
      // 开始的跑不能推迟。 丢出快照会花费每条
      // 流尾一个渲染， 如果快照被同步而无内
      // 容读取， 则每条闲置消息会改变一条。
      lastFlushRef.current = Number.NEGATIVE_INFINITY;
      setSnapshot((previous) => (previous === null ? previous : null));
      return;
    }
    const now = performance.now();
    const decision = decideCoalesce(
      now,
      lastFlushRef.current,
      intervalMs,
      timerRef.current !== null,
    );
    if (decision.action === "flush-now") {
      // 后面的计时器仍然可以在这里武装:计时器在主线负
      // 载下晚点起火，这正是一个块超过一个时起火。离开
      // 它就会发布第二次，然后向前滑走下一个间隔时间。
      clearPendingFlush();
      lastFlushRef.current = now;
      publish();
    } else if (decision.action === "schedule") {
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        // 重读时钟:计时器在负载下迟发火，
        // 下个间隔必须从真正的冲出开始。
        lastFlushRef.current = performance.now();
        publish();
      }, decision.delayMs);
    }
  }, [messages, isStreaming, intervalMs, publish, clearPendingFlush]);

  useEffect(
    () => () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
      }
    },
    [],
  );

  return isStreaming && snapshot !== null ? snapshot : messages;
}

export function upsertThreadInSearchCache(
  queryClient: QueryClient,
  thread: AgentThread,
) {
  queryClient.setQueriesData(
    {
      queryKey: ["threads", "search"],
      exact: false,
    },
    (oldData: Array<AgentThread> | undefined) => {
      if (!oldData) {
        return [thread];
      }

      const existingIndex = oldData.findIndex(
        (t) => t.thread_id === thread.thread_id,
      );
      if (existingIndex === -1) {
        return [thread, ...oldData];
      }

      return oldData.map((t, index) => {
        if (index !== existingIndex) {
          return t;
        }
        return {
          ...thread,
          ...t,
          metadata: {
            ...(thread.metadata ?? {}),
            ...(t.metadata ?? {}),
          },
          values: {
            ...thread.values,
            ...t.values,
          },
        };
      });
    },
  );
}

export function upsertThreadInInfiniteCache(
  queryClient: QueryClient,
  thread: AgentThread,
) {
  // 运行创建的快照不会携带存档元数据。 让服务器决
  // 定成员，而不是将运行中的聊天插入到两个视图中。
  const hasArchiveFilter = ({ queryKey }: { queryKey: readonly unknown[] }) =>
    typeof (queryKey[2] as InfiniteThreadsParams | undefined)?.archived ===
    "boolean";
  void queryClient.invalidateQueries({
    queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
    predicate: hasArchiveFilter,
  });
  queryClient.setQueriesData(
    {
      queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      exact: false,
      predicate: (query) => !hasArchiveFilter(query),
    },
    (oldData: InfiniteThreadsData | undefined) => {
      if (!oldData) {
        return oldData;
      }

      const merged = oldData.pages.map((page) => ({
        ...page,
        threads: page.threads.map((t) =>
          t.thread_id === thread.thread_id
            ? {
                ...thread,
                ...t,
                metadata: {
                  ...(thread.metadata ?? {}),
                  ...(t.metadata ?? {}),
                },
                values: {
                  ...thread.values,
                  ...t.values,
                },
              }
            : t,
        ),
      }));

      const exists = merged.some((page) =>
        page.threads.some((t) => t.thread_id === thread.thread_id),
      );
      if (exists) {
        return { ...oldData, pages: merged };
      }

      const firstPage = merged[0] ?? {
        threads: [],
        hiddenCount: 0,
        hasMore: false,
      };
      const restPages = merged.slice(1);
      return {
        ...oldData,
        pages: [
          { ...firstPage, threads: [thread, ...firstPage.threads] },
          ...restPages,
        ],
      };
    },
  );
}

export function invalidateStoppedThreadCaches(
  queryClient: QueryClient,
  threadId: string | null | undefined,
  isMock = false,
) {
  void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
  void queryClient.invalidateQueries({
    queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
  });
  // 完成运行更新了项目页面会话中显示的标题/频率(.
  // PROJECTS_QUERY_KEY、 " 会话 "、id、.)。
  void queryClient.invalidateQueries({
    queryKey: [...PROJECTS_QUERY_KEY, "threads"],
  });

  if (!threadId || isMock) {
    return;
  }

  void queryClient.invalidateQueries({ queryKey: ["thread", threadId] });
  void queryClient.invalidateQueries({
    queryKey: threadHistoryQueryKey(threadId),
  });
  void queryClient.invalidateQueries({
    queryKey: ["thread", "metadata", threadId, isMock],
  });
  void queryClient.invalidateQueries({
    queryKey: threadTokenUsageQueryKey(threadId),
  });
}

export const STOP_THREAD_FINALIZATION_REFETCH_DELAY_MS = 1500;

function scheduleStoppedThreadFinalizationRefetch(
  queryClient: QueryClient,
  threadId: string | null | undefined,
  isMock = false,
) {
  if (isMock) {
    return;
  }
  globalThis.setTimeout(() => {
    invalidateStoppedThreadCaches(queryClient, threadId, isMock);
  }, STOP_THREAD_FINALIZATION_REFETCH_DELAY_MS);
}

export async function stopThreadAndInvalidateCaches(
  queryClient: QueryClient,
  stop: () => Promise<void> | void,
  threadId: string | null | undefined,
  isMock = false,
) {
  try {
    await stop();
  } finally {
    invalidateStoppedThreadCaches(queryClient, threadId, isMock);
    scheduleStoppedThreadFinalizationRefetch(queryClient, threadId, isMock);
  }
}

function getStreamErrorMessage(error: unknown): string {
  if (typeof error === "string" && error.trim()) {
    return error;
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message;
  }
  if (typeof error === "object" && error !== null) {
    const message = Reflect.get(error, "message");
    if (typeof message === "string" && message.trim()) {
      return message;
    }
    const nestedError = Reflect.get(error, "error");
    if (nestedError instanceof Error && nestedError.message.trim()) {
      return nestedError.message;
    }
    if (typeof nestedError === "string" && nestedError.trim()) {
      return nestedError;
    }
  }
  return "Request failed.";
}

async function readResponseErrorMessage(
  response: Response,
  fallback = "Request failed.",
) {
  try {
    const data = await response.json();
    if (typeof data?.detail === "string" && data.detail.trim()) {
      return data.detail;
    }
  } catch {
    // 当反应体不是 JSON 时，使用下面的回退。
  }
  return response.statusText || fallback;
}

function getHttpStatus(error: unknown): number | undefined {
  if (typeof error !== "object" || error === null) {
    return undefined;
  }

  const status = Reflect.get(error, "status");
  if (typeof status === "number") {
    return status;
  }

  const response = Reflect.get(error, "response");
  if (typeof response === "object" && response !== null) {
    const responseStatus = Reflect.get(response, "status");
    if (typeof responseStatus === "number") {
      return responseStatus;
    }
  }

  return undefined;
}

function isThreadMissingError(error: unknown): boolean {
  const status = getHttpStatus(error);
  // 在这里处理403 类似 404, 以避免透露是否存在无法访问会话。
  // 呼叫者将 stale/ 无法访问的 URL 重定向为空白聊天。
  return status === 403 || status === 404;
}

export function useThreadStream({
  threadId,
  displayThreadId,
  assistantId = "lead_agent",
  context,
  isMock,
  onSend,
  onStart,
  onFinish,
}: ThreadStreamOptions) {
  const { t, locale } = useI18n();
  const currentViewThreadId = displayThreadId ?? threadId ?? null;
  const currentViewThreadIdRef = useRef(currentViewThreadId);
  currentViewThreadIdRef.current = currentViewThreadId;
  // 在服务器流响应前显示的优化消息。
  const [optimisticMessages, setOptimisticMessages] = useState<Message[]>([]);
  const [optimisticThreadId, setOptimisticThreadId] = useState<string | null>(
    null,
  );
  const [liveMessagesThreadId, setLiveMessagesThreadId] = useState<
    string | null
  >(null);
  const [pendingSupersededRunIds, setPendingSupersededRunIds] = useState<
    ReadonlySet<string>
  >(() => new Set());
  const [pendingSupersededMessageIds, setPendingSupersededMessageIds] =
    useState<ReadonlySet<string>>(() => new Set());
  const [isUploading, setIsUploading] = useState(false);
  // 跟踪会话 ID 正在流出处理会话流出时的变化
  const [onStreamThreadId, setOnStreamThreadId] = useState(() => threadId);
  // 参考跟踪电流会话 ID 跨音调回，而不会引起再调回，并
  // 允许访问电流会话 id in onUpdateEvent
  const threadIdRef = useRef<string | null>(threadId ?? null);
  const startedRef = useRef(false);
  const pendingUsageBaselineMessageIdsRef = useRef<Set<string>>(new Set());
  const pendingPreparedReplayRef = useRef<PendingPreparedReplayMask | null>(
    null,
  );
  const listeners = useRef({
    onSend,
    onStart,
    onFinish,
  });

  const {
    messages: history,
    hasMore: hasMoreHistory,
    loadMore: loadMoreHistory,
    loading: isHistoryLoading,
  } = useThreadHistory(onStreamThreadId ?? "", {
    enabled: !isMock,
    pendingSupersededRunIds,
  });
  const runsQuery = useThreadRuns(onStreamThreadId ?? undefined, {
    enabled: !isMock,
  });
  const activeRunId = useMemo(
    () =>
      runsQuery.data?.find((run) => ACTIVE_RUN_STATUSES.has(String(run.status)))
        ?.run_id,
    [runsQuery.data],
  );
  const activeRunRejoinRef = useRef<ActiveRunRejoinState>(
    createActiveRunRejoinState(),
  );
  const [activeRunRejoinRetry, setActiveRunRejoinRetry] = useState(0);
  // 运行读取可滞后 SDK 完成，包括初始读取。
  // 保存完成的ID 跨越恢复状态重置， 因此 stale "
  // running" 数据无法重新启动一个已提交或本土重联的流。
  const completedRunIdsRef = useRef(new Set<string>());
  // 仅针对此挂钩运行的 onCreated 起火。 失败的提
  // 交会停留在提交流量中。 只有 SDK 重新连接被移交回收。
  const submittedRunIdRef = useRef<string | null>(null);

  // 保持听众对最新回调更新
  useEffect(() => {
    listeners.current = { onSend, onStart, onFinish };
  }, [onSend, onStart, onFinish]);

  useEffect(() => {
    const normalizedThreadId = threadId ?? null;
    if (!normalizedThreadId) {
      // 重置后 UI 再回一款全新的未保存会话。
      startedRef.current = false;
      setOnStreamThreadId(normalizedThreadId);
    } else {
      setOnStreamThreadId(normalizedThreadId);
    }
    threadIdRef.current = normalizedThreadId;
  }, [threadId]);

  const handleStreamStart = useCallback((_threadId: string, _runId: string) => {
    threadIdRef.current = _threadId;
    setOptimisticThreadId((currentOptimisticThreadId) => {
      const currentView = currentViewThreadIdRef.current;
      if (
        currentOptimisticThreadId &&
        (currentOptimisticThreadId === currentView ||
          currentOptimisticThreadId === _threadId)
      ) {
        return _threadId;
      }
      return currentOptimisticThreadId;
    });
    setLiveMessagesThreadId((currentLiveMessagesThreadId) => {
      const currentView = currentViewThreadIdRef.current;
      if (
        currentLiveMessagesThreadId &&
        (currentLiveMessagesThreadId === currentView ||
          currentLiveMessagesThreadId === _threadId)
      ) {
        return _threadId;
      }
      return currentLiveMessagesThreadId;
    });
    if (!startedRef.current) {
      listeners.current.onStart?.(_threadId, _runId);
      startedRef.current = true;
    }
    setOnStreamThreadId(_threadId);
  }, []);

  const queryClient = useQueryClient();
  const { tasksRef, setTasks } = useSubtaskContext();
  const updateSubtask = useUpdateSubtask();

  const scheduleActiveRunRejoinRetry = useCallback(
    (run: Pick<Run, "thread_id" | "run_id"> | undefined) => {
      const rejoin = activeRunRejoinRef.current;
      // SDK 1.6.0 LGP joinStream 错误包括{ thread_id,
      // run_id };历史错误省略。升级时重新验证这个召回合同 SDK.
      if (
        run &&
        !rejoin.inFlight &&
        run.run_id !== submittedRunIdRef.current &&
        readReconnectRun(run.thread_id) === run.run_id
      ) {
        // 重接 SDK 的同位调重接尝试一次， 并保留
        // 其指向器的错误， 因此恢复效果会一直延后到一个
        // 已不存在的流。 释放指向器， 让恢复器接管。
        clearReconnectRun(run.thread_id, run.run_id);
        setActiveRunRejoinRetry((current) => current + 1);
        return;
      }
      if (
        !rejoin.inFlight ||
        !rejoin.threadId ||
        !rejoin.runId ||
        run?.thread_id !== rejoin.threadId ||
        run?.run_id !== rejoin.runId
      ) {
        return;
      }

      rejoin.inFlight = false;
      clearReconnectRun(rejoin.threadId, rejoin.runId);
      const retryDelay = ACTIVE_RUN_REJOIN_RETRY_DELAYS_MS[rejoin.attempts - 1];
      if (retryDelay === undefined) {
        return;
      }

      rejoin.retryTimer = setTimeout(() => {
        rejoin.retryTimer = null;
        setActiveRunRejoinRetry((current) => current + 1);
      }, retryDelay);
    },
    [],
  );

  const settleActiveRunRejoin = useCallback(() => {
    const rejoin = activeRunRejoinRef.current;
    if (!rejoin.inFlight) {
      return;
    }
    rejoin.inFlight = false;
    rejoin.settled = true;
    if (rejoin.retryTimer !== null) {
      clearTimeout(rejoin.retryTimer);
      rejoin.retryTimer = null;
    }
  }, []);

  const clearPreparedReplayMasks = useCallback(
    (replay: PendingPreparedReplayMask | null) => {
      if (!replay) {
        return;
      }
      setPendingSupersededRunIds((current) =>
        removeSetItems(current, [replay.targetRunId]),
      );
      setPendingSupersededMessageIds((current) =>
        removeSetItems(current, replay.supersededMessageIds),
      );
      if (pendingPreparedReplayRef.current === replay) {
        pendingPreparedReplayRef.current = null;
      }
    },
    [],
  );

  const thread = useStream<AgentThreadState>({
    client: getAPIClient(isMock),
    assistantId,
    threadId: onStreamThreadId,
    reconnectOnMount: true,
    fetchStateHistory: { limit: 1 },
    // 在同一宏任务中收到的批次流更新，没有添加一
    // 个固定防抖间隔，从而会延迟一个持续活动的流。
    // Coalesce 同调相通的流事件为1 React 通知。
    // 只有布尔级是安全的: SDK 的数值级是后继的防抖，
    // 它在更新时会饿死 UI, 而块的到达速度却比窗口快。
    // 明确: SDK 类型索赔@默认 true,但运行时使用限流? false
    throttle: true,
    onCreated(meta) {
      submittedRunIdRef.current = meta.run_id;
      handleStreamStart(meta.thread_id, meta.run_id);
      const now = new Date().toISOString();
      upsertThreadInSearchCache(queryClient, {
        thread_id: meta.thread_id,
        created_at: now,
        updated_at: now,
        metadata: context.agent_name ? { agent_name: context.agent_name } : {},
        status: "busy",
        values: {
          title: t.pages.newChat,
          messages: [],
          artifacts: [],
        },
        interrupts: {},
      });
      upsertThreadInInfiniteCache(queryClient, {
        thread_id: meta.thread_id,
        created_at: now,
        updated_at: now,
        metadata: context.agent_name ? { agent_name: context.agent_name } : {},
        status: "busy",
        values: {
          title: t.pages.newChat,
          messages: [],
          artifacts: [],
        },
        interrupts: {},
      });
      if (context.agent_name && !isMock) {
        void getAPIClient()
          .threads.update(meta.thread_id, {
            metadata: { agent_name: context.agent_name },
          })
          .catch(() => ({}));
      }
    },
    onUpdateEvent(data, { mutate }) {
      if (hasRenderedThreadStateUpdate(data)) {
        mutate((previous) => reduceThreadStateUpdates(previous, data) ?? {});
      }

      const _messages = getSummarizationMiddlewareMessages(data);
      if (_messages && _messages.length >= 2) {
        for (const m of _messages) {
          // 后相相接的shim: 预 --PR2 会话可能还携带着合成器
          // HumanMessage(名="摘要")出自"旧有的总结"路径。 New 会
          // 话保留摘要 ThreadState.summary_text 换成是
          if (m.name === "summary" && m.type === "human") {
            summarizedRef.current?.add(m.id ?? "");
          }
        }
        const transientMessages = computeSummarizationTransientMessages(
          messagesRef.current,
          _messages,
          summarizedRef.current ?? new Set<string>(),
          renderedMessageSnapshotRef.current.threadId === threadIdRef.current
            ? renderedMessageSnapshotRef.current.messages
            : EMPTY_MESSAGES,
        );
        transientHistoryOrderRef.current = mergeTransientHistoryBridgeOrder(
          transientHistoryOrderRef.current,
          transientMessages,
        );
        transientHistoryBridgeRef.current = mergeTransientHistoryBridge(
          transientHistoryBridgeRef.current,
          transientMessages,
        );
        transientHistoryThreadIdRef.current = threadIdRef.current;
        messagesRef.current = [];
      }

      const updates: Array<Partial<AgentThreadState> | null> = Object.values(
        data || {},
      );
      for (const update of updates) {
        if (update && "title" in update && update.title) {
          const currentThreadId = threadIdRef.current;
          if (currentThreadId) {
            setThreadTitleInCaches(queryClient, currentThreadId, update.title);
          }
        }
      }
    },
    onCustomEvent(event: unknown) {
      // 窄 `event.type` 一次。
      // taskEventToSubtaskUpdate 已经验证了任务QQ事件，所以下面的每
      // 个分支再缩入读取这个单一的真理源，而不是每次重新检查对象形状。
      const eventType =
        typeof event === "object" && event !== null && "type" in event
          ? (event as { type: unknown }).type
          : undefined;

      if (eventType === "stream_replay_gap") {
        setOptimisticMessages([]);
        setOptimisticThreadId(null);
        setLiveMessagesThreadId(null);
        setPendingSupersededRunIds(new Set());
        setPendingSupersededMessageIds(new Set());
        messagesRef.current = [];
        transientHistoryBridgeRef.current = [];
        transientHistoryOrderRef.current = [];
        transientHistoryThreadIdRef.current = null;
        summarizedRef.current = new Set<string>();
        pendingUsageBaselineMessageIdsRef.current = new Set();
        localTurnAnchorRef.current = null;
        tasksRef.current = {};
        setTasks({});
        invalidateStoppedThreadCaches(queryClient, threadIdRef.current, isMock);
        toast.warning(t.conversation.streamReplayGap);
        return;
      }

      const taskUpdate = taskEventToSubtaskUpdate(event);
      if (taskUpdate) {
        updateSubtask(taskUpdate);
      }

      if (eventType === "task_running") {
        const e = event as {
          type: "task_running";
          task_id: string;
          message: AIMessage;
          message_index?: number;
        };
        // 累积完整步骤历史而不是覆盖#3779:保留
        // latestMessage 倒塌头的工具呼叫提示，并将
        // 已规范步骤(协助转弯或工具输出)附加到时间表上。
        updateSubtask({
          id: e.task_id,
          latestMessage: e.message,
          steps: [messageToStep(e.message, e.message_index ?? 0)],
        });
        return;
      }

      if (eventType === "llm_retry") {
        const e = event as { type: "llm_retry"; message?: unknown };
        if (typeof e.message === "string" && e.message.trim()) {
          toast(e.message);
        }
      }
    },
    onError(error, run) {
      scheduleActiveRunRejoinRetry(run);
      setOptimisticMessages([]);
      setOptimisticThreadId(null);
      setLiveMessagesThreadId(null);
      pendingPreparedReplayRef.current = null;
      setPendingSupersededRunIds(new Set());
      setPendingSupersededMessageIds(new Set());
      toast.error(getStreamErrorMessage(error));
      pendingUsageBaselineMessageIdsRef.current = new Set(
        messagesRef.current
          .map(messageIdentity)
          .filter((id): id is string => Boolean(id)),
      );
      if (threadIdRef.current && !isMock) {
        void queryClient.invalidateQueries({
          queryKey: threadHistoryQueryKey(threadIdRef.current),
        });
        void queryClient.invalidateQueries({
          queryKey: threadTokenUsageQueryKey(threadIdRef.current),
        });
      }
    },
    onFinish(state, run) {
      if (run) {
        completedRunIdsRef.current.add(run.run_id);
      }
      settleActiveRunRejoin();
      listeners.current.onFinish?.(state.values);
      pendingPreparedReplayRef.current = null;
      pendingUsageBaselineMessageIdsRef.current = new Set(
        messagesRef.current
          .map(messageIdentity)
          .filter((id): id is string => Boolean(id)),
      );
      invalidateStoppedThreadCaches(queryClient, threadIdRef.current, isMock);
    },
  });
  const { isLoading: isThreadLoading, joinStream } = thread;

  // reconnectOnMount 只知道存储在本标签
  // sessionStorage 中的运行id. 重新打开的浏览器或新的标签没有
  // 指针，因此从服务器上恢复最新的活性运行并加入其可续作 SSE 流。
  useEffect(() => {
    const resolvedThreadId = onStreamThreadId ?? null;
    const resolvedRunId = activeRunId ?? null;
    let rejoin = activeRunRejoinRef.current;

    if (
      rejoin.threadId !== resolvedThreadId ||
      rejoin.runId !== resolvedRunId
    ) {
      if (rejoin.retryTimer !== null) {
        clearTimeout(rejoin.retryTimer);
      }
      if (rejoin.attempts > 0 && rejoin.threadId && rejoin.runId) {
        clearReconnectRun(rejoin.threadId, rejoin.runId);
      }
      rejoin = createActiveRunRejoinState(resolvedThreadId, resolvedRunId);
      activeRunRejoinRef.current = rejoin;
    }

    if (
      !resolvedThreadId ||
      !resolvedRunId ||
      completedRunIdsRef.current.has(resolvedRunId) ||
      rejoin.inFlight ||
      rejoin.retryTimer !== null ||
      rejoin.settled ||
      rejoin.attempts >= MAX_ACTIVE_RUN_REJOIN_ATTEMPTS ||
      isThreadLoading
    ) {
      return;
    }

    // 匹配指针是指 SDK 的本地同塔布重接拥有此运行。 不要
    // 创建秒 SSE 消费者。 如果重接失败，
    // scheduleActiveRunRejoinRetry 释放指针。
    if (readReconnectRun(resolvedThreadId) === resolvedRunId) {
      return;
    }

    rejoin.attempts += 1;
    rejoin.inFlight = true;
    rememberReconnectRun(resolvedThreadId, resolvedRunId);
    void joinStream(resolvedRunId);
  }, [
    activeRunId,
    activeRunRejoinRetry,
    isThreadLoading,
    joinStream,
    onStreamThreadId,
  ]);

  useEffect(
    () => () => {
      const rejoin = activeRunRejoinRef.current;
      if (rejoin.threadId !== (onStreamThreadId ?? null)) {
        return;
      }
      if (rejoin.retryTimer !== null) {
        clearTimeout(rejoin.retryTimer);
      }
      if (rejoin.attempts > 0 && rejoin.threadId && rejoin.runId) {
        clearReconnectRun(rejoin.threadId, rejoin.runId);
      }
      activeRunRejoinRef.current = createActiveRunRejoinState();
    },
    [onStreamThreadId],
  );

  const stopThread = useCallback(async () => {
    const stoppedThreadId =
      threadIdRef.current ?? displayThreadId ?? threadId ?? null;
    const pendingReplay = pendingPreparedReplayRef.current;
    await stopThreadAndInvalidateCaches(
      queryClient,
      () => thread.stop(),
      stoppedThreadId,
      isMock,
    );
    if (pendingReplay) {
      setOptimisticMessages([]);
      setOptimisticThreadId(null);
      clearPreparedReplayMasks(pendingReplay);
    }
  }, [
    clearPreparedReplayMasks,
    displayThreadId,
    isMock,
    queryClient,
    thread,
    threadId,
  ]);

  const hasVisibleStreamState =
    Boolean(threadId) || liveMessagesThreadId === currentViewThreadId;
  const persistedMessages = useMemo(() => {
    if (!hasVisibleStreamState) {
      return EMPTY_MESSAGES;
    }
    const filtered = thread.messages.filter(
      (message) => !message.id || !pendingSupersededMessageIds.has(message.id),
    );
    // 得到的 SDK 薄荷在每读一次时，当流没有值时，就会有新鲜
    // [; 恢复正常化为稳定的身份，因此下游键入到这个阵列上的效
    // 果不能再起火(和 setState -loop)于闲置出。
    return filtered.length === 0 ? EMPTY_MESSAGES : filtered;
  }, [hasVisibleStreamState, pendingSupersededMessageIds, thread.messages]);
  const visibleHistory = useMemo(
    () => (threadId ? history : []),
    [history, threadId],
  );
  // 显示显示的图像， 优化输入确认和转站 THIS
  // 即时反应——用户看到的相同框架——所以
  // 人回声在每圆柱内着陆 SDK 阵列 1 提
  // 前连接间隔， 无法在快照显示前撤回本地输入。
  // 参考文献、总和捕获和信使使用追踪持续消耗上面的每吨
  // `persistedMessages` 阵列，没有变化。
  const renderMessages = useCoalescedStreamMessages(
    persistedMessages,
    thread.isLoading,
  );
  const humanMessageCount = renderMessages.filter(
    (m) => m.type === "human",
  ).length;
  const latestMessageCountsRef = useRef({ humanMessageCount });
  const sendInFlightRef = useRef(false);
  const messagesRef = useRef<Message[]>([]);
  // 只有在挂载客户端提交转折后才能取消。 完成/ 停止
  // / 错误后保留它， 因为 SDK 可以在固定的框
  // 架中保留其瞬态事件顺序。 下一次本地提交将替换它，
  // 并重放会话切换或重放空隙来清除它。 空集对新会
  // 话有意义， 并且不能与没有本地转折锚的重联相混淆。
  const localTurnAnchorRef = useRef<LocalTurnAnchor | null>(null);
  // 用于从该平台删除信息的现有流生命周期桥检查点尾巴在犬科运
  // 行事件页面 retract 之前观察到日记冲出。 它从
  // 未被附加到 useThreadHistory坚持了几页。
  const transientHistoryBridgeRef = useRef<Message[]>([]);
  // 每一个被捕获检查点的完整身份顺序。 确认的桥
  // 口条目被从消息缓冲被刷出，但作为不降锚留在此
  // 处，这样可以将更古老的救援放在最新的第一页。
  const transientHistoryOrderRef = useRef<readonly string[]>([]);
  const transientHistoryThreadIdRef = useRef<string | null>(null);
  // 运行扫描的显示分类账在压缩器
  // React 或若干滚动检查点窗口之间
  // 通过时会提供消息对象。 合并的指
  // 令会根据犬科历史分别锁定这些对象。
  const renderedMessageSnapshotRef = useRef<{
    threadId: string | null;
    messages: Message[];
    order: readonly string[];
  }>({
    threadId: null,
    messages: EMPTY_MESSAGES,
    order: EMPTY_MESSAGE_IDENTITIES,
  });
  const summarizedRef = useRef<Set<string>>(null);
  // 追踪人类信息数在发送前，防止在服务器
  // 的人类信息到来前清除乐观信息 e.g.
  // 当"消息-tuple"事件的信息到
  // 来前 AI,"价值"事件输入人类信息。
  const prevHumanMsgCountRef = useRef(humanMessageCount);

  latestMessageCountsRef.current = { humanMessageCount };
  summarizedRef.current ??= new Set<string>();

  // 重置线程本地待处理 UI,在线程之间切换时会说明，
  // 因此乐观的信息和飞行中卫不会在聊天视图中泄露出。
  useEffect(() => {
    startedRef.current = false;
    sendInFlightRef.current = false;
    messagesRef.current = [];
    transientHistoryBridgeRef.current = [];
    transientHistoryOrderRef.current = [];
    transientHistoryThreadIdRef.current = null;
    renderedMessageSnapshotRef.current = {
      threadId: null,
      messages: EMPTY_MESSAGES,
      order: EMPTY_MESSAGE_IDENTITIES,
    };
    summarizedRef.current = new Set<string>();
    pendingUsageBaselineMessageIdsRef.current = new Set();
    pendingPreparedReplayRef.current = null;
    setPendingSupersededRunIds(new Set());
    setPendingSupersededMessageIds(new Set());
    prevHumanMsgCountRef.current =
      latestMessageCountsRef.current.humanMessageCount;
  }, [threadId]);

  // 确认新会话只指定了它的 SDK id;
  // 显示的谈话及其提交的人类主播没有改变。
  useEffect(() => {
    localTurnAnchorRef.current = null;
  }, [currentViewThreadId]);

  // 单个发布条目一旦犬科历史证实了它们的
  // 稳定身份。 在本页周期内保留未经证
  // 实的条目， 以隐藏暂时的持久性缺口。
  useEffect(() => {
    transientHistoryBridgeRef.current = pruneConfirmedTransientMessages(
      transientHistoryBridgeRef.current,
      visibleHistory,
    );
    if (transientHistoryBridgeRef.current.length === 0) {
      transientHistoryOrderRef.current = [];
      transientHistoryThreadIdRef.current = null;
    }
  }, [visibleHistory]);

  useEffect(() => {
    if (optimisticThreadId && optimisticThreadId !== currentViewThreadId) {
      setOptimisticMessages([]);
      setOptimisticThreadId(null);
    }
    if (liveMessagesThreadId && liveMessagesThreadId !== currentViewThreadId) {
      setLiveMessagesThreadId(null);
    }
  }, [currentViewThreadId, liveMessagesThreadId, optimisticThreadId]);

  // 当流出开始时没有基线 e.g. 重接，从另一个客
  // 户端开始运行，或者在中流重新装入页面时，快取当前消
  // 息，这样只有*新*消息才被视为"待发"表示使用。
  useEffect(() => {
    if (
      thread.isLoading &&
      pendingUsageBaselineMessageIdsRef.current.size === 0
    ) {
      pendingUsageBaselineMessageIdsRef.current = new Set(
        persistedMessages
          .map(messageIdentity)
          .filter((id): id is string => Boolean(id)),
      );
    }
  }, [persistedMessages, thread.isLoading]);

  // 服务器消息到时清晰乐观。
  // 对于带有人类乐观信息的信息，请等待服务器的人
  // 类信息到达 RENDER SNAPSHOT —
  // —身份匹配第一，给定帧的人数增长为回退运行时
  // 再按键先转动——从不在未按键的每平方阵列中，它
  // 会撤回本地输入的一连串间隔，然后用户才能看到
  // 其确认副本。
  const optimisticMessageCount = optimisticMessages.length;
  const hasHumanOptimistic = optimisticMessages.some((m) => m.type === "human");
  useEffect(() => {
    if (optimisticMessageCount === 0) return;

    const newHumanMsgArrived = humanMessageCount > prevHumanMsgCountRef.current;

    if (!hasHumanOptimistic || newHumanMsgArrived) {
      setOptimisticMessages([]);
      setOptimisticThreadId(null);
    }
  }, [hasHumanOptimistic, humanMessageCount, optimisticMessageCount]);

  useEffect(() => {
    if (
      optimisticMessageCount > 0 &&
      areOptimisticMessagesConfirmed(optimisticMessages, renderMessages)
    ) {
      setOptimisticMessages([]);
      setOptimisticThreadId(null);
    }
  }, [optimisticMessageCount, optimisticMessages, renderMessages]);

  const sendMessage = useCallback(
    async (
      threadId: string,
      message: PromptInputMessage,
      extraContext?: Record<string, unknown>,
      options?: SendMessageOptions,
    ) => {
      if (sendInFlightRef.current) {
        return;
      }
      sendInFlightRef.current = true;

      const text = message.text.trim();

      // 在显示乐观消息之前抓取当前人类消息数，
      // 这样我们就可以等待服务器的用户输入副本。
      prevHumanMsgCountRef.current = humanMessageCount;
      pendingUsageBaselineMessageIdsRef.current = new Set(
        persistedMessages
          .map(messageIdentity)
          .filter((id): id is string => Boolean(id)),
      );
      // 由客户端生成的用于此转弯的人工输入的ID:
      // 乐观显示副本和提交的信息共享，因此渲染
      // 快照证实了它已经显示的确切身份，而不是从
      // 基线(收缩-刻度检查点)中订购修复猜测，
      // 决不能将一个历史悠久的人类推向这个过程。
      // 转弯的锚。
      const hideFromUI = options?.additionalKwargs?.hide_from_ui === true;
      const humanMessageId = `local-human-${uuid()}`;
      localTurnAnchorRef.current = {
        threadId,
        humanIdentity: hideFromUI ? null : `message:${humanMessageId}`,
        baselineIdentities: new Set(pendingUsageBaselineMessageIdsRef.current),
        preSubmitHistoryIdentities: new Set(
          visibleHistory.map(messageIdentity).filter(isNonEmptyString),
        ),
        preSubmitBridgeIdentities: new Set(
          transientHistoryThreadIdRef.current === threadId
            ? transientHistoryBridgeRef.current
                .map(messageIdentity)
                .filter(isNonEmptyString)
            : EMPTY_MESSAGE_IDENTITIES,
        ),
        preSubmitMaxSeq: maxMessageSeq([
          ...visibleHistory,
          ...persistedMessages,
        ]),
      };

      // 建立带有上传状态的乐观文件列表
      const optimisticFiles: FileInMessage[] = (message.files ?? []).map(
        (f) => ({
          filename: f.filename ?? "",
          size: 0,
          status: "uploading" as const,
        }),
      );

      const newOptimistic: Message[] = [];
      if (!hideFromUI) {
        newOptimistic.push({
          type: "human",
          id: humanMessageId,
          content: text ? [{ type: "text", text }] : "",
          additional_kwargs: buildHumanMessageAdditionalKwargs(
            options?.additionalKwargs,
            optimisticFiles,
          ),
        });
      }

      if (optimisticFiles.length > 0 && !hideFromUI) {
        // 模拟 AI 文件上传时的消息
        newOptimistic.push({
          type: "ai",
          id: `opt-ai-${Date.now()}`,
          content: t.uploads.uploadingFiles,
          additional_kwargs: { element: "task" },
        });
      }
      setOptimisticThreadId(threadId);
      setLiveMessagesThreadId(threadId);
      setOptimisticMessages(newOptimistic);

      listeners.current.onSend?.(threadId);

      // 由乐观的泡沫和提交共享，因此用
      // 户所看到的文件正是发送的文件。
      let uploadedFiles: FileInMessage[] = [];

      try {
        // 如果有， 先上传文件
        if (message.files && message.files.length > 0) {
          setIsUploading(true);
          try {
            const filePromises = message.files.map((fileUIPart) =>
              promptInputFilePartToFile(fileUIPart),
            );

            const conversionResults = await Promise.all(filePromises);
            const files = conversionResults.filter(
              (file): file is File => file !== null,
            );
            const failedConversions = conversionResults.length - files.length;

            if (failedConversions > 0) {
              throw new Error(
                `Failed to prepare ${failedConversions} attachment(s) for upload. Please retry.`,
              );
            }

            if (!threadId) {
              throw new Error("Thread is not ready for file upload.");
            }

            if (files.length > 0) {
              const uploadResponse = await uploadFiles(threadId, files);
              uploadedFiles = uploadResponse.files.map((info) => ({
                filename: info.filename,
                size: info.size,
                path: info.virtual_path,
                status: "uploaded" as const,
              }));

              // 更新乐观的人类信息， 并上载状态+路径
              setOptimisticMessages((messages) => {
                if (messages.length > 1 && messages[0]) {
                  const humanMessage: Message = messages[0];
                  return [
                    {
                      ...humanMessage,
                      additional_kwargs: buildHumanMessageAdditionalKwargs(
                        options?.additionalKwargs,
                        uploadedFiles,
                      ),
                    },
                    ...messages.slice(1),
                  ];
                }
                return messages;
              });
            }
          } catch (error) {
            const errorMessage =
              error instanceof Error
                ? error.message
                : "Failed to upload files.";
            toast.error(errorMessage);
            setOptimisticMessages([]);
            setOptimisticThreadId(null);
            setLiveMessagesThreadId(null);
            throw error;
          } finally {
            setIsUploading(false);
          }
        }

        // 附件被上传， 因此发送是真实的， 呼叫
        // 者可以一次性退出状态。 上面拒绝的上传失
        // 败， 无法到达这里， 将状态留作重试。
        options?.onSent?.();
        await thread.submit(
          {
            messages: buildThreadSubmitMessages({
              text,
              additionalKwargs: options?.additionalKwargs,
              additionalInputMessages: options?.additionalInputMessages,
              filesForSubmit: uploadedFiles,
              humanMessageId,
            }),
          },
          {
            threadId: threadId,
            // 编号 streamSubgraphs:子任务进度
            // 通过根名空间自定义事件到达，而子图框会将一个被授
            // 权的子智能体值/消息泄露到会话视图#4399中。
            streamResumable: true,
            config: {
              recursion_limit: 1000,
            },
            context: buildRunContext({
              settings: context,
              threadId,
              locale,
              extraContext,
              conversationReferences: options?.conversationReferences,
            }),
          },
        );
        void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
        void queryClient.invalidateQueries({
          queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
        });
      } catch (error) {
        setOptimisticMessages([]);
        setOptimisticThreadId(null);
        setLiveMessagesThreadId(null);
        setIsUploading(false);
        localTurnAnchorRef.current = null;
        throw error;
      } finally {
        sendInFlightRef.current = false;
      }
    },
    [
      thread,
      t.uploads.uploadingFiles,
      locale,
      context,
      queryClient,
      humanMessageCount,
      persistedMessages,
      visibleHistory,
    ],
  );

  const submitPreparedReplay = useCallback(
    async <TPrepared extends RegeneratePrepareResponse>({
      threadId,
      prepare,
      getSupersededMessageIds,
      getOptimisticMessages,
    }: {
      threadId: string;
      prepare: () => Promise<TPrepared>;
      getSupersededMessageIds: (prepared: TPrepared) => string[];
      getOptimisticMessages?: (prepared: TPrepared) => Message[];
    }) => {
      if (sendInFlightRef.current || !threadId) {
        return false;
      }
      sendInFlightRef.current = true;
      prevHumanMsgCountRef.current = humanMessageCount;
      pendingUsageBaselineMessageIdsRef.current = new Set(
        persistedMessages
          .map(messageIdentity)
          .filter((id): id is string => Boolean(id)),
      );
      localTurnAnchorRef.current = {
        threadId,
        // 重放转弯不会提交新的可见人。一旦在下方
        // 降落，编辑回放会采用准备反应的替换身份。
        humanIdentity: null,
        baselineIdentities: new Set(pendingUsageBaselineMessageIdsRef.current),
        preSubmitHistoryIdentities: new Set(
          visibleHistory.map(messageIdentity).filter(isNonEmptyString),
        ),
        preSubmitBridgeIdentities: new Set(
          transientHistoryThreadIdRef.current === threadId
            ? transientHistoryBridgeRef.current
                .map(messageIdentity)
                .filter(isNonEmptyString)
            : EMPTY_MESSAGE_IDENTITIES,
        ),
        preSubmitMaxSeq: maxMessageSeq([
          ...visibleHistory,
          ...persistedMessages,
        ]),
      };
      setLiveMessagesThreadId(threadId);
      listeners.current.onSend?.(threadId);
      let preparedSupersededRunId: string | null = null;
      let preparedSupersededMessageIds: string[] = [];

      try {
        const prepared = await prepare();
        preparedSupersededRunId = prepared.target_run_id;
        preparedSupersededMessageIds = getSupersededMessageIds(prepared);
        prevHumanMsgCountRef.current = countHumanMessagesExcludingSuperseded(
          persistedMessages,
          preparedSupersededMessageIds,
        );
        const replacementHumanMessageId =
          "replacement_human_message_id" in prepared &&
          typeof prepared.replacement_human_message_id === "string"
            ? prepared.replacement_human_message_id
            : undefined;
        const replayAnchor = localTurnAnchorRef.current;
        if (replayAnchor?.threadId === threadId && replacementHumanMessageId) {
          // 编辑重放服务器准备的替换身份;
          // 替换语义保留在准备响应中。
          localTurnAnchorRef.current = {
            ...replayAnchor,
            humanIdentity: `message:${replacementHumanMessageId}`,
          };
        }
        const pendingReplay: PendingPreparedReplayMask = {
          kind: replacementHumanMessageId ? "edit" : "regenerate",
          targetRunId: prepared.target_run_id,
          supersededMessageIds: preparedSupersededMessageIds,
          replacementHumanMessageId,
        };
        pendingPreparedReplayRef.current = pendingReplay;
        setPendingSupersededRunIds((current) => {
          const next = new Set(current);
          next.add(prepared.target_run_id);
          return next;
        });
        setPendingSupersededMessageIds((current) => {
          const next = new Set(current);
          for (const id of preparedSupersededMessageIds) {
            next.add(id);
          }
          return next;
        });

        const nextOptimisticMessages = getOptimisticMessages?.(prepared) ?? [];
        if (nextOptimisticMessages.length > 0) {
          setOptimisticThreadId(threadId);
          setOptimisticMessages(nextOptimisticMessages);
        }

        await thread.submit(prepared.input, {
          threadId,
          checkpoint: prepared.checkpoint,
          metadata: prepared.metadata,
          // 编号 streamSubgraphs -与主提交路径#4399的合同相同。
          streamResumable: true,
          config: {
            recursion_limit: 1000,
          },
          // 重放转盘从不带对话引用:赠款是每
          // 个发送，所以一个再生成或编辑运
          // 行时没有它们，除非用户再次附赠。
          context: buildRunContext({ settings: context, threadId, locale }),
        });
        void queryClient.invalidateQueries({ queryKey: ["thread", threadId] });
        void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
        void queryClient.invalidateQueries({
          queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
        });
        void queryClient.invalidateQueries({
          queryKey: threadHistoryQueryKey(threadId),
        });
        void queryClient.invalidateQueries({
          queryKey: threadTokenUsageQueryKey(threadId),
        });
        return true;
      } catch (error) {
        setOptimisticMessages([]);
        setOptimisticThreadId(null);
        setLiveMessagesThreadId(null);
        localTurnAnchorRef.current = null;
        if (preparedSupersededRunId) {
          const supersededRunId = preparedSupersededRunId;
          pendingPreparedReplayRef.current = null;
          setPendingSupersededRunIds((current) =>
            removeSetItems(current, [supersededRunId]),
          );
          setPendingSupersededMessageIds((current) =>
            removeSetItems(current, preparedSupersededMessageIds),
          );
        }
        toast.error(getStreamErrorMessage(error));
        return false;
      } finally {
        sendInFlightRef.current = false;
      }
    },
    [
      context,
      locale,
      humanMessageCount,
      persistedMessages,
      queryClient,
      thread,
      visibleHistory,
    ],
  );

  const regenerateMessage = useCallback(
    async (
      threadId: string,
      messageId: string,
      supersededMessageIds: string[] = [messageId],
    ) => {
      if (!messageId) {
        return false;
      }
      return submitPreparedReplay({
        threadId,
        prepare: async () => {
          const response = await fetch(
            `${getBackendBaseURL()}/api/threads/${encodeURIComponent(
              threadId,
            )}/runs/regenerate/prepare`,
            {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
              },
              credentials: "include",
              body: JSON.stringify({ message_id: messageId }),
            },
          );
          if (!response.ok) {
            throw new Error(await readResponseErrorMessage(response));
          }
          return (await response.json()) as RegeneratePrepareResponse;
        },
        getSupersededMessageIds: () => supersededMessageIds,
      });
    },
    [submitPreparedReplay],
  );

  const editAndRegenerateMessage = useCallback(
    async (
      threadId: string,
      humanMessageId: string,
      replacementText: string,
      additionalKwargs?: Record<string, unknown>,
    ) => {
      if (!humanMessageId) {
        return false;
      }
      return submitPreparedReplay<EditRegeneratePrepareResponse>({
        threadId,
        prepare: async () => {
          const response = await fetch(
            `${getBackendBaseURL()}/api/threads/${encodeURIComponent(
              threadId,
            )}/runs/edit-regenerate/prepare`,
            {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
              },
              credentials: "include",
              body: JSON.stringify({
                human_message_id: humanMessageId,
                replacement_text: replacementText,
              }),
            },
          );
          if (!response.ok) {
            throw new Error(await readResponseErrorMessage(response));
          }
          const prepared =
            (await response.json()) as EditRegeneratePrepareResponse;
          if (!additionalKwargs || !Array.isArray(prepared.input.messages)) {
            return prepared;
          }
          const messages = [...prepared.input.messages];
          for (let index = messages.length - 1; index >= 0; index -= 1) {
            const message = messages[index];
            if (message?.type !== "human") continue;
            messages[index] = {
              ...message,
              additional_kwargs: {
                ...message.additional_kwargs,
                ...additionalKwargs,
              },
            };
            break;
          }
          return { ...prepared, input: { ...prepared.input, messages } };
        },
        getSupersededMessageIds: (prepared) => prepared.source_message_ids,
        getOptimisticMessages: (prepared) => prepared.input.messages ?? [],
      });
    },
    [submitPreparedReplay],
  );

  // 将最新消息会话缓存到一个回放中，以比较来往消息的去向，并允许在
  // onUpdateEvent 中访问完整消息列表而不会引起回放。
  if (persistedMessages.length >= messagesRef.current.length) {
    messagesRef.current = persistedMessages;
  }

  const rawVisibleOptimisticMessages = getVisibleOptimisticMessages(
    optimisticThreadId === currentViewThreadId ? optimisticMessages : [],
    prevHumanMsgCountRef.current,
    humanMessageCount,
  );
  const visibleOptimisticMessages =
    rawVisibleOptimisticMessages.length === 0
      ? EMPTY_MESSAGES
      : rawVisibleOptimisticMessages;

  const transientHistoryOrder =
    transientHistoryBridgeRef.current.length > 0 &&
    transientHistoryThreadIdRef.current === threadId
      ? mergeTransientHistoryBridgeOrder(
          transientHistoryOrderRef.current,
          persistedMessages,
        )
      : transientHistoryOrderRef.current;
  const previouslyRenderedOrder =
    renderedMessageSnapshotRef.current.threadId === threadId
      ? renderedMessageSnapshotRef.current.order
      : EMPTY_MESSAGE_IDENTITIES;

  // 执行此渲染后 React 提交扩展的
  // 不提交命令骨架。 上方值保持此渲染正确
  // 锁定， 且在渲染过程中不会变换参考。
  useEffect(() => {
    if (
      transientHistoryBridgeRef.current.length > 0 &&
      transientHistoryThreadIdRef.current === threadId
    ) {
      transientHistoryOrderRef.current = mergeTransientHistoryBridgeOrder(
        transientHistoryOrderRef.current,
        persistedMessages,
      );
    }
  }, [persistedMessages, threadId]);

  // 瞬间桥回想在锁起的路口中随这些道口已经捕捉到的溪
  // 流/历史更新而突变，
  // resolveTransientHistoryBridge 是幂等入道犬史所
  // 吸收，因此在相接快照上回忆不能把一通悬索桥钉住。
  const mergedMessages = useMemo(() => {
    const effectiveHistory = resolveThreadTransientHistoryBridge(
      visibleHistory,
      transientHistoryBridgeRef.current,
      transientHistoryThreadIdRef.current,
      threadId,
      transientHistoryOrder,
      previouslyRenderedOrder,
    );
    const merged = mergeMessages(
      effectiveHistory,
      renderMessages,
      visibleOptimisticMessages,
    );
    const localTurnAnchor =
      localTurnAnchorRef.current?.threadId === currentViewThreadId
        ? localTurnAnchorRef.current
        : null;
    const canonicalHistoryIdentities = new Set(
      visibleHistory.map(messageIdentity).filter(isNonEmptyString),
    );
    // 只有已知的本地提交之前的历史才能移动到它的人
    // 类锚地上。 固定身份快照覆盖了已经从 REST
    // 上载的信息和先前存在的瞬间桥救援。 权
    // 威的后继边界也允许在提交后完成装入的更旧的页
    // 面。 提交后救援和后来的外部转弯会留在外侧。
    const confirmedHistoryIdentities = getConfirmedPreSubmitHistoryIdentities(
      visibleHistory,
      localTurnAnchor,
    );
    // 当前转弯的跑步:在直播检查点中出现但既不
    // 是前报基线的一部分，也不是已经是条子
    // REST 历史的可见的活动/工具步数，这些都
    // 是飞行中报到的输出，绝不能在人类之前移动。
    const currentTurnRunIds = getCurrentTurnRunIds(
      renderMessages,
      localTurnAnchor ? localTurnAnchor.baselineIdentities : null,
      canonicalHistoryIdentities,
    );
    if (localTurnAnchor?.humanIdentity) {
      // 幸存下来的人类的合并副本可以是 run_id
      // -不乐观的。从任何被渲染出或虚构的复制中取回跑
      // 道，因此中断流传的步子仍然被确认为我们的走道。
      const anchorRunId =
        findMessageRunIdByIdentity(
          renderMessages,
          localTurnAnchor.humanIdentity,
        ) ??
        findMessageRunIdByIdentity(
          effectiveHistory,
          localTurnAnchor.humanIdentity,
        );
      if (anchorRunId) {
        currentTurnRunIds.add(anchorRunId);
      }
    }
    return localTurnAnchor === null
      ? restoreReconnectedTurnMessageOrder(merged)
      : restoreLocalTurnMessageOrder(
          merged,
          localTurnAnchor.baselineIdentities,
          confirmedHistoryIdentities,
          currentTurnRunIds,
          localTurnAnchor.humanIdentity,
          canonicalHistoryIdentities,
        );
  }, [
    currentViewThreadId,
    previouslyRenderedOrder,
    renderMessages,
    threadId,
    transientHistoryOrder,
    visibleHistory,
    visibleOptimisticMessages,
  ]);
  useEffect(() => {
    // 承诺的渲染分类账不包括隐藏的控制副本和仍未确
    // 认的乐观副本(按身份键，因为当地输入现在与提交
    // 件共享其ID,而不是 `opt-` 前缀):
    // 失败的发送必须永远不给服务器从未看到的信息插上针头。
    const pendingOptimisticIdentities = new Set(
      (optimisticThreadId === currentViewThreadId
        ? optimisticMessages
        : EMPTY_MESSAGES
      )
        .map(messageIdentity)
        .filter(isNonEmptyString),
    );
    const visibleMergedMessages = mergedMessages.filter((message) => {
      if (isHiddenFromUIMessage(message)) {
        return false;
      }
      const identity = messageIdentity(message);
      return (
        identity === undefined || !pendingOptimisticIdentities.has(identity)
      );
    });
    const previousLedger =
      thread.isLoading &&
      renderedMessageSnapshotRef.current.threadId === threadId
        ? renderedMessageSnapshotRef.current.messages
        : EMPTY_MESSAGES;
    const renderedMessageLedger = mergeRenderedMessageLedger(
      previousLedger,
      visibleMergedMessages,
      pendingSupersededMessageIds,
    );
    renderedMessageSnapshotRef.current = {
      threadId: threadId ?? null,
      messages: renderedMessageLedger,
      order: renderedMessageLedger
        .map(messageIdentity)
        .filter(isNonEmptyString),
    };
  }, [
    mergedMessages,
    optimisticMessages,
    optimisticThreadId,
    currentViewThreadId,
    pendingSupersededMessageIds,
    thread.isLoading,
    threadId,
  ]);
  const pendingUsageMessages = thread.isLoading
    ? getMessagesAfterBaseline(
        persistedMessages,
        pendingUsageBaselineMessageIdsRef.current,
      )
    : [];

  // 合并历史、活流和显示的乐观信息可能与 thread.messages
  // 历史信息相重叠。 thread.messages 优先
  const mergedThread = {
    ...thread,
    stop: stopThread,
    values: hasVisibleStreamState ? thread.values : EMPTY_THREAD_VALUES,
    messages: mergedMessages,
  } as typeof thread;

  return {
    thread: mergedThread,
    pendingUsageMessages,
    sendMessage,
    regenerateMessage,
    editAndRegenerateMessage,
    isUploading,
    isHistoryLoading,
    hasMoreHistory,
    loadMoreHistory,
  } as const;
}

type ThreadHistoryOptions = {
  enabled?: boolean;
  pendingSupersededRunIds?: ReadonlySet<string>;
};

export const THREAD_HISTORY_QUERY_POLICY = {
  refetchOnWindowFocus: false,
  staleTime: 5 * 60 * 1_000,
} as const;

export function useThreadHistory(
  threadId: string,
  { enabled = true, pendingSupersededRunIds }: ThreadHistoryOptions = {},
) {
  const historyQuery = useInfiniteQuery<
    ThreadMessagesPageResponse,
    Error,
    InfiniteData<ThreadMessagesPageResponse>,
    ReturnType<typeof threadHistoryQueryKey>,
    number | null
  >({
    ...THREAD_HISTORY_QUERY_POLICY,
    queryKey: threadHistoryQueryKey(threadId),
    enabled: enabled && Boolean(threadId),
    initialPageParam: null,
    queryFn: async ({ pageParam, signal }) => {
      const url = buildThreadMessagesPageUrl(
        getBackendBaseURL(),
        threadId,
        pageParam ?? undefined,
      );
      const response = await fetch(url, {
        method: "GET",
        headers: {
          "Content-Type": "application/json",
        },
        credentials: "include",
        signal,
      });
      if (!response.ok) {
        throw new Error(
          await readResponseErrorMessage(
            response,
            "Failed to load thread history.",
          ),
        );
      }
      return parseThreadMessagesPageResponse(await response.json());
    },
    getNextPageParam: getThreadHistoryNextPageParam,
  });

  const currentMessageRows = useMemo(
    () => flattenThreadHistoryPages(historyQuery.data?.pages ?? []),
    [historyQuery.data?.pages],
  );
  const [retainedHistory, setRetainedHistory] = useState<{
    threadId: string;
    rows: RunMessage[];
  }>({ threadId, rows: EMPTY_RUN_MESSAGES });
  const previousRows =
    retainedHistory.threadId === threadId
      ? retainedHistory.rows
      : EMPTY_RUN_MESSAGES;
  const pages = historyQuery.data?.pages ?? [];
  const isAuthoritativeComplete =
    historyQuery.isSuccess &&
    !historyQuery.isFetching &&
    pages.length > 0 &&
    pages.at(-1)?.has_more === false;
  const messageRows = useMemo(
    () =>
      reconcileThreadHistoryRows(
        previousRows,
        currentMessageRows,
        isAuthoritativeComplete,
      ),
    [currentMessageRows, isAuthoritativeComplete, previousRows],
  );

  useEffect(() => {
    setRetainedHistory((current) => {
      if (current.threadId === threadId && current.rows === messageRows) {
        return current;
      }
      return { threadId, rows: messageRows };
    });
  }, [messageRows, threadId]);

  const messages = useMemo(() => {
    return buildVisibleHistoryMessages(
      messageRows,
      pendingSupersededRunIds ?? new Set<string>(),
    );
  }, [messageRows, pendingSupersededRunIds]);

  useEffect(() => {
    if (historyQuery.error) {
      console.error(historyQuery.error);
      toast.error("Failed to load thread history.");
    }
  }, [historyQuery.error]);

  return {
    messages,
    loading: historyQuery.isLoading || historyQuery.isFetchingNextPage,
    hasMore: Boolean(historyQuery.hasNextPage),
    loadMore: historyQuery.fetchNextPage,
  };
}

export function useThreads(
  params: ThreadSearchParams = DEFAULT_THREAD_SEARCH_PARAMS,
) {
  const apiClient = getAPIClient();
  return useQuery<AgentThread[]>({
    ...buildThreadsSearchQueryOptions(apiClient, params),
  });
}

export const INFINITE_THREADS_PAGE_SIZE = 50;

export const INFINITE_THREADS_QUERY_KEY_PREFIX = [
  "threads",
  "searchInfinite",
] as const;

type InfiniteThreadsParams = Omit<
  NonNullable<Parameters<ThreadsClient["search"]>[0]>,
  "limit" | "offset"
> & { archived?: boolean };

type InfiniteThreadsSearchClient = {
  threads: {
    search: ThreadsClient["search"];
  };
};

/**
 * 无限会话列表中一个已装入的页面。 `threads` 持有
 * 列表显示的行。 `hiddenCount` 计算服务器所消
 * 耗的页面行， 但客户端过滤出侧车服务会话。 两者都生活在页
 * 面数据本身中，所以缓存写和结构共享， 重建页面，保存它们。
 */
export type InfiniteThreadsPage = {
  threads: AgentThread[];
  hiddenCount: number;
  /** False,一旦服务器返回的行数少于请求。 */
  hasMore: boolean;
};

export type InfiniteThreadsData = InfiniteData<InfiniteThreadsPage, number>;

export async function fetchInfiniteThreadsPage(
  apiClient: InfiniteThreadsSearchClient,
  params: InfiniteThreadsParams,
  pageParam: number,
  pageSize: number = INFINITE_THREADS_PAGE_SIZE,
): Promise<InfiniteThreadsPage> {
  const threads: AgentThread[] = [];
  let offset = pageParam;
  let hasMore = true;

  while (threads.length < pageSize) {
    const currentLimit = pageSize - threads.length;
    const response =
      params.archived === undefined
        ? ((await apiClient.threads.search<AgentThreadState>({
            ...params,
            limit: currentLimit,
            offset,
          })) as AgentThread[])
        : await searchThreadsByArchive({
            ...params,
            archived: params.archived,
            metadata: params.metadata ?? undefined,
            limit: currentLimit,
            offset,
          });

    threads.push(...filterThreadSearchResults(response, params));
    offset += response.length;

    if (response.length < currentLimit) {
      hasMore = false;
      break;
    }
  }

  return {
    threads,
    hiddenCount: offset - pageParam - threads.length,
    hasMore,
  };
}

export function getInfiniteThreadsNextPageParam(
  lastPage: InfiniteThreadsPage,
  allPages: InfiniteThreadsPage[],
): number | undefined {
  if (!lastPage.hasMore) {
    return undefined;
  }
  // 从缓存中计出可见行，而不是冻结取取时间的
  // 偏移:本地删除或插入同样修改服务器列表。
  return allPages.reduce(
    (offset, page) => offset + page.threads.length + page.hiddenCount,
    0,
  );
}

/** 列出组件读取平原会话页。页形状态保留缓存。 */
function selectInfiniteThreads(
  data: InfiniteThreadsData,
): InfiniteData<AgentThread[], number> {
  return {
    pages: data.pages.map((page) => page.threads),
    pageParams: data.pageParams,
  };
}

function updateInfiniteThreadsPages(
  oldData: InfiniteThreadsData | undefined,
  update: (threads: AgentThread[]) => AgentThread[],
): InfiniteThreadsData | undefined {
  if (!oldData) {
    return oldData;
  }
  return {
    ...oldData,
    pages: oldData.pages.map((page) => ({
      ...page,
      threads: update(page.threads),
    })),
  };
}

export function mapInfiniteThreadsCache(
  oldData: InfiniteThreadsData | undefined,
  mapper: (thread: AgentThread) => AgentThread,
): InfiniteThreadsData | undefined {
  return updateInfiniteThreadsPages(oldData, (threads) => threads.map(mapper));
}

export function filterInfiniteThreadsCache(
  oldData: InfiniteThreadsData | undefined,
  predicate: (thread: AgentThread) => boolean,
): InfiniteThreadsData | undefined {
  return updateInfiniteThreadsPages(oldData, (threads) =>
    threads.filter(predicate),
  );
}

function mergeThreadMetadata(
  thread: AgentThread,
  metadata: ThreadMetadataPatch,
): AgentThread {
  return {
    ...thread,
    metadata: {
      ...(thread.metadata ?? {}),
      ...metadata,
    },
  };
}

function mergeThreadTitle(thread: AgentThread, title: string): AgentThread {
  return {
    ...thread,
    values: {
      ...thread.values,
      title,
    },
  };
}

function getThreadSnapshotCacheFilters(threadId: string) {
  return {
    search: {
      queryKey: ["threads", "search"],
      exact: false,
    },
    infiniteSearch: {
      queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      exact: false,
    },
    metadata: {
      queryKey: ["thread", "metadata", threadId],
      exact: false,
    },
  } as const;
}

function setThreadInCaches(
  queryClient: QueryClient,
  threadId: string,
  mapper: (thread: AgentThread) => AgentThread,
): void {
  const filters = getThreadSnapshotCacheFilters(threadId);

  queryClient.setQueriesData(
    filters.search,
    (oldData: Array<AgentThread> | undefined) => {
      if (!oldData) {
        return oldData;
      }
      return oldData.map((thread) =>
        thread.thread_id === threadId ? mapper(thread) : thread,
      );
    },
  );
  queryClient.setQueriesData(
    filters.infiniteSearch,
    (oldData: InfiniteThreadsData | undefined) =>
      mapInfiniteThreadsCache(oldData, (thread) =>
        thread.thread_id === threadId ? mapper(thread) : thread,
      ),
  );
  queryClient.setQueriesData(
    filters.metadata,
    (oldData: AgentThread | null | undefined) =>
      oldData ? mapper(oldData) : oldData,
  );
}

export function setThreadMetadataInCaches(
  queryClient: QueryClient,
  threadId: string,
  metadata: ThreadMetadataPatch,
) {
  setThreadInCaches(queryClient, threadId, (thread) =>
    mergeThreadMetadata(thread, metadata),
  );
}

export function setThreadTitleInCaches(
  queryClient: QueryClient,
  threadId: string,
  title: string,
): void {
  setThreadInCaches(queryClient, threadId, (thread) =>
    mergeThreadTitle(thread, title),
  );
}

export function useInfiniteThreads(
  params: InfiniteThreadsParams = {
    sortBy: "updated_at",
    sortOrder: "desc",
    select: ["thread_id", "updated_at", "values", "metadata"],
  },
  { enabled = true }: { enabled?: boolean } = {},
) {
  const apiClient = getAPIClient();
  return useInfiniteQuery<
    InfiniteThreadsPage,
    Error,
    InfiniteData<AgentThread[], number>,
    readonly unknown[],
    number
  >({
    queryKey: [...INFINITE_THREADS_QUERY_KEY_PREFIX, params],
    initialPageParam: 0,
    queryFn: async ({ pageParam }) =>
      fetchInfiniteThreadsPage(
        apiClient,
        params,
        pageParam,
        INFINITE_THREADS_PAGE_SIZE,
      ),
    getNextPageParam: (lastPage, allPages) =>
      getInfiniteThreadsNextPageParam(lastPage, allPages),
    select: selectInfiniteThreads,
    refetchOnWindowFocus: false,
    enabled,
  });
}

export function useThreadRuns(
  threadId?: string,
  { enabled = true }: { enabled?: boolean } = {},
) {
  const apiClient = getAPIClient();
  return useQuery<Run[]>({
    queryKey: ["thread", threadId],
    queryFn: async () => {
      if (!threadId) {
        return [];
      }
      const response = await apiClient.runs.list(threadId);
      return response;
    },
    enabled: enabled && Boolean(threadId),
    refetchOnWindowFocus: false,
    retry: false,
  });
}

export function useThreadMetadata(
  threadId?: string | null,
  {
    enabled = true,
    isMock = false,
  }: { enabled?: boolean; isMock?: boolean } = {},
) {
  const apiClient = getAPIClient(isMock);
  return useQuery<AgentThread | null>({
    queryKey: ["thread", "metadata", threadId, isMock],
    queryFn: async () => {
      if (!threadId) {
        return null;
      }
      try {
        const response = await apiClient.threads.get(threadId);
        return response as AgentThread;
      } catch (error) {
        if (isThreadMissingError(error)) {
          return null;
        }
        throw error;
      }
    },
    enabled: enabled && Boolean(threadId),
    retry: false,
    refetchOnWindowFocus: false,
  });
}

export function useThreadTokenUsage(
  threadId?: string | null,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery<ThreadTokenUsageResponse | null>({
    queryKey: threadTokenUsageQueryKey(threadId),
    queryFn: async () => {
      if (!threadId) {
        return null;
      }
      return fetchThreadTokenUsage(threadId);
    },
    enabled: enabled && Boolean(threadId),
    retry: false,
    refetchOnWindowFocus: false,
    // 在反射时保持同一线段数据可见，而不
    // 将上一条路由的用法带入新选择的会话。
    placeholderData: (previous) =>
      retainThreadTokenUsagePlaceholder(previous, threadId),
  });
}

export function useBranchThread() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      messageId,
      messageIds,
      title,
    }: {
      threadId: string;
      messageId: string;
      messageIds?: string[];
      title?: string;
    }) => branchThreadFromTurn(threadId, { messageId, messageIds, title }),
    onSuccess(response, { threadId }) {
      void queryClient.invalidateQueries({
        queryKey: ["thread", "metadata", response.thread_id],
      });
      void queryClient.invalidateQueries({
        queryKey: ["thread", "metadata", threadId],
      });
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
    },
  });
}

export function usePinThread() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      pinned,
    }: {
      threadId: string;
      pinned: boolean;
    }) =>
      patchThreadMetadata(threadId, {
        [THREAD_PINNED_METADATA_KEY]: pinned,
      }),
    onSuccess(_response, { threadId, pinned }) {
      setThreadMetadataInCaches(queryClient, threadId, {
        [THREAD_PINNED_METADATA_KEY]: pinned,
      });
    },
    onSettled() {
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
      // Pin 更改工程的顺序页会话列表显示([.
      // PROJECTS_QUERY_KEY, " 会
      // 话", id,.]);没有此选项，缓存的页会保
      // 留旧的顺序并页码可以复制或跳过再切边界的条目。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}

export function useMoveThreadToProject(options?: {
  onError?: (
    error: Error,
    variables: { threadId: string; projectId: string | null },
  ) => void;
}) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      projectId,
    }: {
      threadId: string;
      projectId: string | null;
    }) => moveThreadToProject(threadId, projectId),
    // Hook-level 错误处理器:在呼叫者倒挂后幸存，
    // 不同于从关闭菜单内传出的一个自平移 `onError`.
    onError: options?.onError,
    async onSuccess(_response, { threadId, projectId }) {
      // 年龄较大的 GET 不能覆盖确认的隶属关系。匹
      // 配所有元数据变体，包括初始读取时没有缓存快照。
      await queryClient.cancelQueries({
        queryKey: ["thread", "metadata", threadId],
      });
      setThreadMetadataInCaches(queryClient, threadId, {
        [THREAD_PROJECT_METADATA_KEY]: projectId,
      });
      await queryClient.invalidateQueries({
        queryKey: ["thread", "metadata", threadId],
      });
    },
    onSettled() {
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
      // 移动 a会话改变项目会话名单的成员(.
      // PROJECTS_QUERY_KEY, " 会话 ",id,.)。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}

export function useRunDetail(threadId: string, runId: string) {
  const apiClient = getAPIClient();
  return useQuery<Run>({
    queryKey: ["thread", threadId, "run", runId],
    queryFn: async () => {
      const response = await apiClient.runs.get(threadId, runId);
      return response;
    },
    refetchOnWindowFocus: false,
  });
}

async function deleteLocalThreadData(threadId: string) {
  const response = await fetch(
    `${getBackendBaseURL()}/api/threads/${encodeURIComponent(threadId)}`,
    {
      method: "DELETE",
    },
  );

  // 404表示已经去掉了会话-理想的结束状态。 前作
  // `apiClient.threads.delete` 的调用击中了相同的网关处理器(
  // nginx重写 /api/langgraph/threads/ *至
  // /api/threads/ *)并去掉 thread_meta 行，因
  // 此这第二处删除了所有权的守护器404s. 把它当作成功保留删除幂等。
  if (!response.ok && response.status !== 404) {
    const error = await response
      .json()
      .catch(() => ({ detail: "Failed to delete local thread data." }));
    throw new Error(error.detail ?? "Failed to delete local thread data.");
  }
}

async function deleteThreadEverywhere(
  apiClient: ThreadDeleteClient,
  threadId: string,
) {
  try {
    await apiClient.threads.delete(threadId);
  } catch (error) {
    // 本地清理失败前， 以前尝试可能删除了远程会
    // 话。 这里只有 404 成功。 授权失败。
    if (getHttpStatus(error) !== 404) throw error;
  }
  await deleteLocalThreadData(threadId);
}

export async function findSidecarThreadIdsForParent(
  apiClient: ThreadSidecarSearchClient,
  parentThreadId: string,
) {
  const threadIds: string[] = [];
  const limit = 100;
  let offset = 0;

  while (true) {
    const response = await apiClient.threads.search({
      metadata: {
        [SIDECAR_METADATA_KEY]: true,
        parent_thread_id: parentThreadId,
      },
      limit,
      offset,
      sortBy: "updated_at",
      sortOrder: "desc",
      select: ["thread_id", "metadata"],
    });

    for (const thread of response) {
      if (
        isSidecarThread(thread) &&
        thread.metadata?.parent_thread_id === parentThreadId
      ) {
        threadIds.push(thread.thread_id);
      }
    }

    if (response.length < limit) {
      break;
    }
    offset += response.length;
  }

  return threadIds;
}

async function deleteSidecarThreadsForParent(
  apiClient: ThreadDeleteClient,
  parentThreadId: string,
) {
  let sidecarThreadIds: string[];
  try {
    sidecarThreadIds = await findSidecarThreadIdsForParent(
      apiClient,
      parentThreadId,
    );
  } catch (err) {
    console.warn(
      `Failed to look up sidecar threads for parent ${parentThreadId}; skipping cascade cleanup. Orphaned sidecar threads may remain.`,
      err,
    );
    return [];
  }

  const results = await Promise.allSettled(
    sidecarThreadIds.map((threadId) =>
      deleteThreadEverywhere(apiClient, threadId),
    ),
  );

  const failedDeletions = results
    .map((result, index) =>
      result.status === "rejected"
        ? { threadId: sidecarThreadIds[index], reason: result.reason }
        : null,
    )
    .filter((entry): entry is { threadId: string; reason: unknown } =>
      Boolean(entry),
    );

  if (failedDeletions.length > 0) {
    console.warn(
      `Failed to delete ${failedDeletions.length} sidecar thread(s) for parent ${parentThreadId}; orphaned sidecar threads may remain.`,
      failedDeletions,
    );
  }

  return sidecarThreadIds.filter((_, index) => {
    return results[index]?.status === "fulfilled";
  });
}

export function useDeleteThread() {
  const queryClient = useQueryClient();
  const apiClient = getAPIClient() as ThreadDeleteClient;
  return useMutation({
    mutationFn: async ({
      threadId,
      onDeleted,
    }: {
      threadId: string;
      onDeleted?: () => void;
    }) => {
      const deletedSidecarThreadIds = await deleteSidecarThreadsForParent(
        apiClient,
        threadId,
      );
      await deleteThreadEverywhere(apiClient, threadId);
      onDeleted?.();
      return deletedSidecarThreadIds;
    },
    onSuccess(deletedSidecarThreadIds, { threadId }) {
      const deletedThreadIds = new Set([threadId, ...deletedSidecarThreadIds]);
      queryClient.setQueriesData(
        {
          queryKey: ["threads", "search"],
          exact: false,
        },
        (oldData: Array<AgentThread> | undefined) => {
          if (oldData == null) {
            return oldData;
          }
          return oldData.filter((t) => !deletedThreadIds.has(t.thread_id));
        },
      );
      queryClient.setQueriesData(
        {
          queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
          exact: false,
        },
        (oldData: InfiniteThreadsData | undefined) =>
          filterInfiniteThreadsCache(
            oldData,
            (t) => !deletedThreadIds.has(t.thread_id),
          ),
      );
    },

    onSettled() {
      void queryClient.invalidateQueries({ queryKey: ["threads", "search"] });
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
      // 删除 a会话更改项目名单会话的成员(.
      // PROJECTS_QUERY_KEY, " 会话 ", id,.])。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}

export function useRenameThread() {
  const queryClient = useQueryClient();
  const apiClient = getAPIClient();
  return useMutation({
    mutationFn: async ({
      threadId,
      title,
    }: {
      threadId: string;
      title: string;
    }) => {
      await apiClient.threads.updateState(threadId, {
        values: { title },
      });
    },
    async onSuccess(_, { threadId, title }) {
      const filters: QueryFilters[] = Object.values(
        getThreadSnapshotCacheFilters(threadId),
      );

      // 防止重命名前的快照请求恢复已过时的标题。
      await Promise.all(
        filters.map((filter) => queryClient.cancelQueries(filter)),
      );
      setThreadTitleInCaches(queryClient, threadId, title);
      for (const filter of filters) {
        void queryClient.invalidateQueries(filter);
      }
      // 项目页会话列表为 REST -形状，不包含在
      // setThreadTitleInCaches;其被如此更名为标题的无效更新。
      void queryClient.invalidateQueries({
        queryKey: [...PROJECTS_QUERY_KEY, "threads"],
      });
    },
  });
}
