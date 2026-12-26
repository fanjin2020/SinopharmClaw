// 管理当前会话的运行流、重连和提交生命周期。

import type { AIMessage, Message, Run } from "@langchain/langgraph-sdk";
import { useStream } from "@langchain/langgraph-sdk/react";
import { useQueryClient } from "@tanstack/react-query";
import {
  useLayoutEffect,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { toast } from "sonner";

import type { PromptInputMessage } from "@/components/ai-elements/prompt-input";
import { gatewayFetch } from "@/core/api/gateway-request";
import { useCommittedRef } from "@/core/use-committed-value";
import { useScopedState } from "@/core/use-scoped-state";

import { getAPIClient } from "../api";
import { useI18n } from "../i18n/hooks";
import { isHiddenFromUIMessage } from "../messages/utils";
import type { FileInMessage } from "../messages/utils";
import type { LocalSettings } from "../settings";
import { useSubtaskContext, useUpdateSubtask } from "../tasks/context";
import { taskEventToSubtaskUpdate } from "../tasks/lifecycle";
import { messageToStep } from "../tasks/steps";
import { promptInputFilePartToFile, uploadFiles } from "../uploads";
import { uuid } from "../utils/uuid";

import { mergeMessages, messageIdentity } from "./message-order";
import {
  EMPTY_MESSAGES,
  EMPTY_MESSAGE_IDENTITIES,
  areOptimisticMessagesConfirmed,
  computeSummarizationTransientMessages,
  countHumanMessagesExcludingSuperseded,
  findMessageRunIdByIdentity,
  getConfirmedPreSubmitHistoryIdentities,
  getCurrentTurnRunIds,
  getMessagesAfterBaseline,
  getSummarizationMiddlewareMessages,
  getVisibleOptimisticMessages,
  isNonEmptyString,
  maxMessageSeq,
  mergeRenderedMessageLedger,
  mergeTransientHistoryBridge,
  mergeTransientHistoryBridgeOrder,
  pruneConfirmedTransientMessages,
  removeSetItems,
  resolveThreadTransientHistoryBridge,
  restoreLocalTurnMessageOrder,
  restoreReconnectedTurnMessageOrder,
  type LocalTurnAnchor,
  useCoalescedStreamMessages,
} from "./stream-message-history";
import {
  hasRenderedThreadStateUpdate,
  reduceThreadStateUpdates,
} from "./stream-state";
import { threadHistoryQueryKey } from "./thread-history";
import {
  INFINITE_THREADS_QUERY_KEY_PREFIX,
  invalidateStoppedThreadCaches,
  setThreadTitleInCaches,
  stopThreadAndInvalidateCaches,
  upsertThreadInInfiniteCache,
  upsertThreadInSearchCache,
  useThreadHistory,
  useThreadRuns,
} from "./thread-queries";
import {
  getStreamErrorMessage,
  readResponseErrorMessage,
} from "./thread-request-errors";
import {
  buildHumanMessageAdditionalKwargs,
  buildRunContext,
  buildThreadSubmitMessages,
} from "./thread-submit";
import { threadTokenUsageQueryKey } from "./token-usage";
import type { AgentThreadState } from "./types";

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

const EMPTY_THREAD_VALUES: AgentThreadState = {
  title: "",
  messages: [],
  artifacts: [],
  todos: [],
};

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
  const currentViewThreadIdRef = useCommittedRef(currentViewThreadId);
  // 在服务器流响应前显示的优化消息。
  const [optimisticMessages, setOptimisticMessages] = useState<Message[]>([]);
  const [optimisticThreadId, setOptimisticThreadId] = useState<string | null>(
    null,
  );
  const [liveMessagesThreadId, setLiveMessagesThreadId] = useState<
    string | null
  >(null);
  const [pendingSupersededRunIds, setPendingSupersededRunIds] = useScopedState<
    ReadonlySet<string>
  >(threadId, () => new Set());
  const [pendingSupersededMessageIds, setPendingSupersededMessageIds] =
    useScopedState<ReadonlySet<string>>(threadId, () => new Set());
  const [isUploading, setIsUploading] = useState(false);
  // 跟踪会话 ID 正在流出处理会话流出时的变化
  const [onStreamThreadId, setOnStreamThreadId] = useScopedState<
    string | null | undefined
  >(threadId, threadId);
  // 参考跟踪电流会话 ID 跨音调回，而不会引起再调回，并
  // 允许访问电流会话 id in onUpdateEvent
  const threadIdRef = useRef<string | null>(threadId ?? null);
  const startedRef = useRef(false);
  const [usageBaseline, setUsageBaseline] = useScopedState<Set<string>>(
    threadId,
    () => new Set(),
  );
  // 路由首次拿到正式编号时，显示会话不变，保留当前提交的消息锚点。
  const [anchor, setAnchor] = useScopedState<LocalTurnAnchor | null>(
    currentViewThreadId,
    null,
  );
  const [bridge, setBridge] = useScopedState<{
    threadId: string | null;
    previous: readonly string[];
    order: readonly string[];
    messages: Message[];
  } | null>(threadId, null);
  const bridgeRef = useCommittedRef(bridge);
  const pendingPreparedReplayRef = useRef<PendingPreparedReplayMask | null>(
    null,
  );
  const messagesRef = useRef<Message[]>([]);
  // 事件回调使用最近一次已提交的快照。渲染只读取不可变的状态。

  const renderedMessageSnapshotRef = useRef<{
    threadId: string | null;
    messages: Message[];
    order: readonly string[];
  }>({
    threadId: null,
    messages: EMPTY_MESSAGES,
    order: EMPTY_MESSAGE_IDENTITIES,
  });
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

  useLayoutEffect(() => {
    if (!threadId) startedRef.current = false;
    threadIdRef.current = threadId ?? null;
  }, [threadId]);

  const handleStreamStart = useCallback(
    (_threadId: string, _runId: string) => {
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
    },
    [currentViewThreadIdRef, setOnStreamThreadId],
  );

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
    [setPendingSupersededMessageIds, setPendingSupersededRunIds],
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
            summarizedRef.current.add(m.id ?? "");
          }
        }
        const transientMessages = computeSummarizationTransientMessages(
          messagesRef.current,
          _messages,
          summarizedRef.current,
          renderedMessageSnapshotRef.current.threadId === threadIdRef.current
            ? renderedMessageSnapshotRef.current.messages
            : EMPTY_MESSAGES,
        );
        const id = threadIdRef.current;
        const snapshot = renderedMessageSnapshotRef.current;
        const previous =
          id === snapshot.threadId ? snapshot.order : EMPTY_MESSAGE_IDENTITIES;
        setBridge((current) => ({
          threadId: id,
          previous,
          order: mergeTransientHistoryBridgeOrder(
            current?.order ?? EMPTY_MESSAGE_IDENTITIES,
            transientMessages,
          ),
          messages: mergeTransientHistoryBridge(
            current?.messages ?? EMPTY_MESSAGES,
            transientMessages,
          ),
        }));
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
      // 任务事件已在转换函数中校验，这里只需对事件类型做一次类型收窄。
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
        setBridge(null);
        summarizedRef.current = new Set<string>();
        setUsageBaseline(new Set());
        setAnchor(null);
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
        // 累积完整步骤历史而不是覆盖#3779:保留 latestMessage 倒塌头的工具调用提示，并将已规范步骤(协助转弯或工具输出)附加到时间表上。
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
      setUsageBaseline(
        new Set(
          messagesRef.current.map(messageIdentity).filter(isNonEmptyString),
        ),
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
      setUsageBaseline(
        new Set(
          messagesRef.current.map(messageIdentity).filter(isNonEmptyString),
        ),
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

    // SDK 已经在当前标签页恢复同一条流，不能再开第二条连接。
    // 若恢复失败，重试逻辑会先清除占用标记。
    if (readReconnectRun(resolvedThreadId) === resolvedRunId) {
      return;
    }

    activeRunRejoinRef.current = {
      ...rejoin,
      attempts: rejoin.attempts + 1,
      inFlight: true,
    };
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
  const sendInFlightRef = useRef(false);
  const summarizedRef = useRef(new Set<string>());

  // 切换会话时同步清空临时消息、去重记录和提交状态。
  useEffect(() => {
    startedRef.current = false;
    sendInFlightRef.current = false;
    summarizedRef.current = new Set<string>();
    pendingPreparedReplayRef.current = null;
  }, [threadId]);

  // 服务器确认的消息从过渡列表移除。只在列表确实变化时替换快照。
  if (bridge) {
    const messages = pruneConfirmedTransientMessages(
      bridge.messages,
      visibleHistory,
    );
    const order = mergeTransientHistoryBridgeOrder(
      bridge.order,
      persistedMessages,
    );
    if (messages.length === 0) setBridge(null);
    else if (
      messages.length !== bridge.messages.length ||
      order.length !== bridge.order.length ||
      order.some((id, index) => id !== bridge.order[index])
    )
      setBridge({ ...bridge, messages, order });
  }
  if (liveMessagesThreadId && liveMessagesThreadId !== currentViewThreadId) {
    setLiveMessagesThreadId(null);
  }
  // 断线重连时将已经显示的消息排除在本轮新增用量之外。
  if (
    thread.isLoading &&
    usageBaseline.size === 0 &&
    persistedMessages.length
  ) {
    const baseline = new Set(
      persistedMessages.map(messageIdentity).filter(isNonEmptyString),
    );
    if (baseline.size) setUsageBaseline(baseline);
  }
  const [humanBaseline, setHumanBaseline] = useScopedState(
    threadId,
    humanMessageCount,
  );
  if (
    (optimisticThreadId && optimisticThreadId !== currentViewThreadId) ||
    (optimisticMessages.length > 0 &&
      (!optimisticMessages.some((message) => message.type === "human") ||
        humanMessageCount > humanBaseline ||
        areOptimisticMessagesConfirmed(optimisticMessages, renderMessages)))
  ) {
    setOptimisticMessages([]);
    setOptimisticThreadId(null);
  }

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
      setHumanBaseline(humanMessageCount);
      const baseline = new Set(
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
      setUsageBaseline(baseline);
      setAnchor({
        threadId,
        humanIdentity: hideFromUI ? null : `message:${humanMessageId}`,
        baselineIdentities: baseline,
        preSubmitHistoryIdentities: new Set(
          visibleHistory.map(messageIdentity).filter(isNonEmptyString),
        ),
        preSubmitBridgeIdentities: new Set(
          bridgeRef.current?.threadId === threadId
            ? bridgeRef.current.messages
                .map(messageIdentity)
                .filter(isNonEmptyString)
            : EMPTY_MESSAGE_IDENTITIES,
        ),
        preSubmitMaxSeq: maxMessageSeq([
          ...visibleHistory,
          ...persistedMessages,
        ]),
      });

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

        // 附件被上传， 因此发送是真实的， 调用方可以一次性退出状态。 上面拒绝的上传失败， 无法到达这里， 将状态留作重试。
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
        setAnchor(null);
        throw error;
      } finally {
        sendInFlightRef.current = false;
      }
    },
    [
      setHumanBaseline,
      humanMessageCount,
      persistedMessages,
      setUsageBaseline,
      setAnchor,
      visibleHistory,
      bridgeRef,
      t.uploads.uploadingFiles,
      thread,
      context,
      locale,
      queryClient,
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
      setHumanBaseline(humanMessageCount);
      const baseline = new Set(
        persistedMessages
          .map(messageIdentity)
          .filter((id): id is string => Boolean(id)),
      );
      setUsageBaseline(baseline);
      setAnchor({
        threadId,
        // 重放转弯不会提交新的可见人。一旦在下方
        // 降落，编辑回放会采用准备反应的替换身份。
        humanIdentity: null,
        baselineIdentities: baseline,
        preSubmitHistoryIdentities: new Set(
          visibleHistory.map(messageIdentity).filter(isNonEmptyString),
        ),
        preSubmitBridgeIdentities: new Set(
          bridgeRef.current?.threadId === threadId
            ? bridgeRef.current.messages
                .map(messageIdentity)
                .filter(isNonEmptyString)
            : EMPTY_MESSAGE_IDENTITIES,
        ),
        preSubmitMaxSeq: maxMessageSeq([
          ...visibleHistory,
          ...persistedMessages,
        ]),
      });
      setLiveMessagesThreadId(threadId);
      listeners.current.onSend?.(threadId);
      let preparedSupersededRunId: string | null = null;
      let preparedSupersededMessageIds: string[] = [];

      try {
        const prepared = await prepare();
        preparedSupersededRunId = prepared.target_run_id;
        preparedSupersededMessageIds = getSupersededMessageIds(prepared);
        setHumanBaseline(
          countHumanMessagesExcludingSuperseded(
            persistedMessages,
            preparedSupersededMessageIds,
          ),
        );
        const replacementHumanMessageId =
          "replacement_human_message_id" in prepared &&
          typeof prepared.replacement_human_message_id === "string"
            ? prepared.replacement_human_message_id
            : undefined;
        if (replacementHumanMessageId) {
          setAnchor((current) =>
            current?.threadId === threadId
              ? {
                  ...current,
                  humanIdentity: `message:${replacementHumanMessageId}`,
                }
              : current,
          );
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
        setAnchor(null);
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
      setHumanBaseline,
      humanMessageCount,
      persistedMessages,
      setUsageBaseline,
      setAnchor,
      visibleHistory,
      bridgeRef,
      setPendingSupersededRunIds,
      setPendingSupersededMessageIds,
      thread,
      context,
      locale,
      queryClient,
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
          const response = await gatewayFetch(
            "/api/threads/{thread_id}/runs/regenerate/prepare",
            {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
              },
              credentials: "include",
              body: JSON.stringify({ message_id: messageId }),
            },
            { thread_id: threadId },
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
          const response = await gatewayFetch(
            "/api/threads/{thread_id}/runs/edit-regenerate/prepare",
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
            { thread_id: threadId },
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

  // 只缓存已经提交的界面。历史回填不完整时，事件处理器仍可读取上次完整的消息列表。
  const snapshotThread = useRef(threadId);
  useLayoutEffect(() => {
    if (
      snapshotThread.current !== threadId ||
      persistedMessages.length >= messagesRef.current.length
    ) {
      snapshotThread.current = threadId;
      messagesRef.current = persistedMessages;
    }
  }, [persistedMessages, threadId]);

  const rawVisibleOptimisticMessages = getVisibleOptimisticMessages(
    optimisticThreadId === currentViewThreadId ? optimisticMessages : [],
    humanBaseline,
    humanMessageCount,
  );
  const visibleOptimisticMessages =
    rawVisibleOptimisticMessages.length === 0
      ? EMPTY_MESSAGES
      : rawVisibleOptimisticMessages;

  const transientHistoryOrder = bridge
    ? bridge.order
    : EMPTY_MESSAGE_IDENTITIES;
  const previouslyRenderedOrder = bridge
    ? bridge.previous
    : EMPTY_MESSAGE_IDENTITIES;
  const mergedMessages = useMemo(() => {
    const effectiveHistory = resolveThreadTransientHistoryBridge(
      visibleHistory,
      bridge?.messages ?? EMPTY_MESSAGES,
      bridge?.threadId ?? null,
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
      anchor?.threadId === currentViewThreadId ? anchor : null;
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
    anchor,
    bridge,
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
    ? getMessagesAfterBaseline(persistedMessages, usageBaseline)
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
