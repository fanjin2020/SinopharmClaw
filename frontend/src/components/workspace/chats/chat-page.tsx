"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Folder } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { type PromptInputMessage } from "@/components/ai-elements/prompt-input";
import { ArtifactTrigger } from "@/components/workspace/artifacts";
import { AssistantSwitcher } from "@/components/workspace/assistant-switcher";
import { BrowserTrigger } from "@/components/workspace/browser-view";
import { ContextUsageBadge } from "@/components/workspace/context-usage-badge";
import { ExportTrigger } from "@/components/workspace/export-trigger";
import { GoalStatus } from "@/components/workspace/goal-status";
import {
  InputBox,
  type InputBoxSubmitOptions,
} from "@/components/workspace/input-box";
import { KnowledgeScopeSelector } from "@/components/workspace/knowledge-scope-selector";
import {
  MessageList,
  MESSAGE_LIST_DEFAULT_PADDING_BOTTOM,
} from "@/components/workspace/messages";
import { ThreadContext } from "@/components/workspace/messages/context";
import { HumanInputCard } from "@/components/workspace/messages/human-input-card";
import {
  SidecarProvider,
  SidecarTrigger,
} from "@/components/workspace/sidecar";
import { ThreadArchiveStatus } from "@/components/workspace/thread-archive-status";
import { ThreadBackgroundTasks } from "@/components/workspace/thread-background-tasks";
import { ThreadExtensionActions } from "@/components/workspace/thread-extension-actions";
import { ThreadScheduledTasksButton } from "@/components/workspace/thread-scheduled-tasks-button";
import { ThreadSubagentBatches } from "@/components/workspace/thread-subagent-batches";
import { ThreadTitle } from "@/components/workspace/thread-title";
import { TodoList } from "@/components/workspace/todo-list";
import { TokenUsageIndicator } from "@/components/workspace/token-usage-indicator";
import { useActiveGoal } from "@/components/workspace/use-active-goal";
import { Welcome } from "@/components/workspace/welcome";
import { WorkspaceSidebarTrigger } from "@/components/workspace/workspace-sidebar-trigger";
import { reportFormats } from "@/core/agents/types";
import { useAuth } from "@/core/auth/AuthProvider";
import { hasPermission, PERMISSIONS } from "@/core/auth/permissions";
import {
  useBrowserControlEnabled,
  useKnowledgeBaseEnabled,
} from "@/core/features";
import { useI18n } from "@/core/i18n/hooks";
import {
  ALL_KNOWLEDGE_SCOPE,
  buildKnowledgeScopeSnapshot,
  KNOWLEDGE_SCOPE_KEY,
  type KnowledgeScopeSelection,
} from "@/core/knowledge";
import {
  buildHumanInputResponseText,
  hasOpenHumanInputRequest,
  type HumanInputRequest,
  type HumanInputResponse,
} from "@/core/messages/human-input";
import { canInspectToolDetails } from "@/core/messages/usage-model";
import { isHiddenFromUIMessage } from "@/core/messages/utils";
import { modelTaskInput } from "@/core/models/control";
import { useModels } from "@/core/models/hooks";
import { useModelControl } from "@/core/models/use-model-control";
import { notificationBody } from "@/core/notification/body";
import { useNotification } from "@/core/notification/hooks";
import { useProject } from "@/core/projects";
import { useThreadScheduledTaskEvents } from "@/core/scheduled-tasks/events";
import { useScheduleToolResultRefresh } from "@/core/scheduled-tasks/hooks";
import { useLocalSettings, useThreadSettings } from "@/core/settings";
import { resolveThreadContext, selectThreadModel } from "@/core/settings/store";
import { createThread } from "@/core/threads/api";
import {
  useBranchThread,
  INFINITE_THREADS_QUERY_KEY_PREFIX,
  useThreadMetadata,
  useThreadStream,
  useThreadTokenUsage,
} from "@/core/threads/hooks";
import {
  selectContextUsage,
  threadTokenUsageToTokenUsage,
} from "@/core/threads/token-usage";
import { projectIdOfThread, textOfMessage } from "@/core/threads/utils";
import { useHydrated } from "@/core/use-committed-value";
import { useScopedState } from "@/core/use-scoped-state";
import { env } from "@/env";
import { cn } from "@/lib/utils";

import { ChatBox } from "./chat-box";
import { useSpecificChatMode } from "./use-chat-mode";
import { useMarkOpenThreadRead } from "./use-mark-open-thread-read";
import { useThreadChat } from "./use-thread-chat";

export default function ChatPage() {
  const { t, locale } = useI18n();
  const { user } = useAuth();
  const canStopStreaming = hasPermission(user, PERMISSIONS.RUNS_CANCEL);
  const canCreateRuns = hasPermission(user, PERMISSIONS.RUNS_CREATE);
  const router = useRouter();
  const searchParams = useSearchParams();
  const { threadId, setThreadId, isNewThread, setIsNewThread, isMock } =
    useThreadChat();
  // 项目范围的新聊天: `/workspace/chats/new?project={id}`
  // 在 FIRST 提交上指定会话项目——主要通
  // 过一个明确 `POST /api/threads` 预创，与
  // `project_id`,以跑-求元数据种子为回退通道 SDK 自有
  // threads.create 剥取了保留键，因此只由种子单独出赛侧杠。
  // 具有意义，而会话仍然懒惰 `isNewThread`
  // );一旦实现 URL,则被会话路线所取代，
  // 并失去参数。无效的ID通过后端的录入而放弃。
  const projectParam = isNewThread ? searchParams.get("project") : null;
  // 提交时立即收起欢迎页，只有后端确认创建会话后才加载历史。
  const [isWelcomeMode, setIsWelcomeMode] = useScopedState(
    isNewThread,
    isNewThread,
  );
  // 首次插入项目文件时，新会话已由服务端创建。读取空历史期间允许继续键入。
  const [fileHandoff, setFileHandoff] = useScopedState(threadId, false);
  const queryClient = useQueryClient();
  const [settings, setSettings] = useThreadSettings(threadId);
  const modelControl = useModelControl(
    `${user?.id ?? "anonymous"}:${threadId}`,
    locale,
  );
  const prepareModelControl = modelControl.prepare;
  const [modelChoiceSummary, setModelChoiceSummary] = useScopedState(
    JSON.stringify([user?.id, threadId]),
    "",
  );
  const [localSettings, setLocalSettings] = useLocalSettings();
  const { enabled: browserControlEnabled } = useBrowserControlEnabled();
  const { tokenUsageEnabled } = useModels();
  // 暂停用户侧用量展示，保留原组件与偏好设置。重新启用时改回下行开关，后台计量独立运行。
  // const showTokenUsage = true;
  const showTokenUsage = false;
  const threadTokenUsage = useThreadTokenUsage(
    isNewThread || isMock ? undefined : threadId,
    { enabled: showTokenUsage && !isMock },
  );
  const threadMetadata = useThreadMetadata(threadId, {
    enabled: !isNewThread && !isMock,
    isMock,
  });
  // 服务器上存在的已保存的会话正在读取，同时打开:
  // 清除每个设备上的未读点(侧栏和聊天列表)。
  const markThreadRead = useMarkOpenThreadRead(threadId, {
    enabled: !isNewThread && !isMock && threadMetadata.data != null,
  });
  // 在此聊天中创建的生命周期行时间表( “ Paused by 智能
  // 体 ”, “ Finished ” ); 它们会留在任务被删除后。
  const scheduledTaskEvents = useThreadScheduledTaskEvents(threadId, {
    isNewThread,
    enabled: !isMock,
  });
  const branchThread = useBranchThread();
  const backendTokenUsage = threadTokenUsageToTokenUsage(threadTokenUsage.data);
  const contextUsage = selectContextUsage(threadTokenUsage.data);
  const mounted = useHydrated();
  useSpecificChatMode();

  const { showNotification } = useNotification();
  const { scopeSelectionEnabled } = useKnowledgeBaseEnabled();
  const selectorVisible =
    scopeSelectionEnabled && env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true";
  // 新会话首次得到正式编号时保留选择，切换到另一段对话时恢复默认范围。
  const [conversation, setConversation] = useState({
    threadId,
    isNewThread,
    selectorVisible,
  });
  const [knowledgeScope, setKnowledgeScope] =
    useState<KnowledgeScopeSelection | null>(
      selectorVisible ? ALL_KNOWLEDGE_SCOPE : null,
    );
  if (
    conversation.threadId !== threadId ||
    conversation.isNewThread !== isNewThread ||
    conversation.selectorVisible !== selectorVisible
  ) {
    setConversation({ threadId, isNewThread, selectorVisible });
    if (
      conversation.selectorVisible !== selectorVisible ||
      !(conversation.isNewThread && !isNewThread)
    ) {
      setKnowledgeScope(selectorVisible ? ALL_KNOWLEDGE_SCOPE : null);
    }
  }

  const currentKnowledgeScopeSnapshot = useMemo(
    () =>
      selectorVisible && knowledgeScope
        ? buildKnowledgeScopeSnapshot(knowledgeScope)
        : null,
    [knowledgeScope, selectorVisible],
  );

  const {
    thread,
    pendingUsageMessages,
    sendMessage,
    regenerateMessage,
    editAndRegenerateMessage,
    isUploading,
    isHistoryLoading,
    hasMoreHistory,
    loadMoreHistory,
  } = useThreadStream({
    threadId: isNewThread ? undefined : threadId,
    displayThreadId: threadId,
    context: settings.context,
    isMock,
    // onSend 仅是动画 UI; 执行 NOT 翻转 `isNewThread`
    // 这儿... LangGraph SDK 急切地取来 /history
    // 即是它收到一个会话编号和假设会话存在于后端( 问题) #2746).
    onSend: () => {
      setIsWelcomeMode(false);
    },
    onStart: (createdThreadId) => {
      // ! Important: Never use next.js router for navigation in this case, otherwise it will cause the thread to re-mount and lose all states. Use native history API instead.
      history.replaceState(null, "", `/workspace/chats/${createdThreadId}`);
      setThreadId(createdThreadId);
      setIsNewThread(false);
    },
    onFinish: (state) => {
      // 此会话中的运行结束( 发送， 或联合
      // 的预定运行), 其打开时: 已读取。
      markThreadRead();
      if (document.hidden || !document.hasFocus()) {
        const lastMessage = state.messages.at(-1);
        showNotification(state.title, {
          body: notificationBody(
            lastMessage ? textOfMessage(lastMessage) : null,
          ),
        });
      }
    },
  });

  const hasThreadMessages = thread.messages.length > 0;
  // A schedule_task 结果同时刷新了头键和牌。
  useScheduleToolResultRefresh(isMock ? null : threadId, thread.messages);

  if (fileHandoff && !isNewThread && !isHistoryLoading) setFileHandoff(false);

  useEffect(() => {
    if (
      !isNewThread &&
      !isMock &&
      threadMetadata.data === null &&
      !threadMetadata.isLoading &&
      !threadMetadata.isFetching &&
      !isHistoryLoading &&
      !hasMoreHistory &&
      !hasThreadMessages
    ) {
      router.replace("/workspace/chats/new");
    }
  }, [
    hasMoreHistory,
    hasThreadMessages,
    isHistoryLoading,
    isMock,
    isNewThread,
    router,
    threadMetadata.data,
    threadMetadata.isFetching,
    threadMetadata.isLoading,
  ]);

  // 生来分配: 预创建会话行及其项目， 所以侧边栏立即将其列在项目下。 幂等服务器侧上 `thread_id`, 所以重试相同的第一个消息(同为 `threadId` 而
  // `isNewThread` 重用现有的行而不是双创建。 这是唯一的会员通道—— 运行请求从不携带项目。
  // key.
  //
  // 也跑出 InputBox 发行a
  // `/goal <condition>` PUT (通过
  // `onPrepareThread` ): 入球终点实现一行缺失
  // 会话，未经指定行会让这行在后期幂等产生会员不开放。
  const ensureProjectThread = useCallback(async () => {
    if (!projectParam) {
      return;
    }
    try {
      const created = await createThread(threadId, projectParam);
      // 保留确认的会员资格，而第一个元数据正在读取
      // 中或是在作曲者实现这一新项目会话之后失败。
      queryClient.setQueryData(
        ["thread", "metadata", threadId, false],
        created,
      );
      void queryClient.invalidateQueries({
        queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
      });
    } catch (error) {
      // 任何失败 e.g. 项目在页面载重和提交之间被删除/
      // 存档: do NOT 提交未指定。 拒绝如此
      // PromptInput 保留作曲者的文本进行回试。 发送入
      // 飞警卫从未在此路径上进行接战，所以立即进行回试工作。
      toast.error(t.projects.projectUnavailable);
      throw error;
    }
  }, [threadId, projectParam, queryClient, t]);

  // 提交栏。 当 `threadId` 更改(在坚持的页面
  // 上进行交换——侧边栏导航保留此组件挂载),当新聊天项目
  // 范围改变(侧边栏"新聊天"链接可以不改变路径名而下降
  // `?project=` ),或者在未挂载时
  // handleSubmit,清理将运行在项目发送前的预创建中，以及
  // 等待期间的导航不能让被遗忘的
  // 对话继续进行:它 onStart
  // 将改写新选定的对话 URL,
  // 完成后将清除新的作曲家。
  const submissionEpochRef = useRef(0);
  useEffect(() => {
    return () => {
      submissionEpochRef.current += 1;
    };
  }, [threadId, projectParam]);

  const handleSubmit = useCallback(
    async (message: PromptInputMessage, options?: InputBoxSubmitOptions) => {
      const submissionEpoch = submissionEpochRef.current;
      setModelChoiceSummary("");
      const choice = await prepareModelControl(message.text);
      const modelInput = modelTaskInput(message.text, choice);
      if (submissionEpochRef.current !== submissionEpoch)
        throw new Error("thread-submission-stale");
      const runModelContext: Record<string, unknown> = {};
      if (choice?.model_name) {
        if (choice.scope === "task") {
          if (settings.context.mode !== "ultra") {
            toast.error(
              locale.startsWith("zh")
                ? "当前未启用子任务，请先启用 Ultra 模式。"
                : "Subtasks are disabled. Enable Ultra mode first.",
            );
            throw new Error("subtasks-disabled");
          }
          runModelContext.subagent_model_name = choice.model_name;
        } else {
          runModelContext.model_name = choice.model_name;
          runModelContext.model_selection_requested = choice.model_name;
        }
      }
      await ensureProjectThread();
      // 工程预创建时对话切换(或已挂载的页面):
      // 放弃提交。 拒绝默默地拒绝。 用户已经
      // 前进， 因此敬酒会降落在新对话上 ——
      // PromptInput 保留当前作曲文本。
      if (submissionEpochRef.current !== submissionEpoch) {
        throw new Error("thread-submission-stale");
      }
      if (
        choice?.scope === "conversation" &&
        !modelInput.text &&
        message.files.length === 0 &&
        isNewThread &&
        !projectParam
      ) {
        await createThread(threadId);
        if (submissionEpochRef.current !== submissionEpoch)
          throw new Error("thread-submission-stale");
      }
      if (choice?.model_name) {
        if (choice.scope === "conversation")
          try {
            selectThreadModel(threadId, choice.model_name);
          } catch (error) {
            toast.error(
              locale.startsWith("zh")
                ? "无法在浏览器保存本对话的默认模型，请检查存储权限。"
                : "Unable to save this conversation's default model. Check browser storage permissions.",
            );
            throw error;
          }
        const label =
          choice.candidates.find((item) => item.name === choice.model_name)
            ?.label ?? choice.model_name;
        const scopeLabel = locale.startsWith("zh")
          ? ({
              task: "本次子任务",
              turn: "仅本次主任务",
              conversation: "本对话默认模型",
            } as const)
          : ({
              task: "This subtask",
              turn: "This turn only",
              conversation: "Conversation default",
            } as const);
        setModelChoiceSummary(`${scopeLabel[choice.scope!]} · ${label}`);
      } else setModelChoiceSummary("");
      const scopedOptions = currentKnowledgeScopeSnapshot
        ? {
            ...options,
            additionalKwargs: {
              ...options?.additionalKwargs,
              [KNOWLEDGE_SCOPE_KEY]: currentKnowledgeScopeSnapshot,
            },
          }
        : options;
      if (
        choice?.scope === "turn" &&
        !modelInput.text &&
        message.files.length === 0
      ) {
        toast.info(
          locale.startsWith("zh")
            ? "请补充这次需要处理的任务。"
            : "Please include the task to run with this model.",
        );
        throw new Error("model-task-missing");
      }
      if (
        choice?.scope === "conversation" &&
        !modelInput.text &&
        message.files.length === 0
      ) {
        if (isNewThread) {
          history.replaceState(null, "", `/workspace/chats/${threadId}`);
          setThreadId(threadId);
          setIsNewThread(false);
        }
        options?.onSent?.();
        toast.success(
          locale.startsWith("zh")
            ? "已设置本对话的默认模型。"
            : "Conversation default model saved.",
        );
        return;
      }
      const executionOptions = {
        ...scopedOptions,
        additionalKwargs: {
          ...scopedOptions?.additionalKwargs,
          ...modelInput.additionalKwargs,
        },
      };
      const sendPromise = sendMessage(
        threadId,
        { ...message, text: modelInput.text },
        runModelContext,
        executionOptions,
      );
      if (message.files.length > 0) {
        return sendPromise;
      }
      void sendPromise;
    },
    [
      setModelChoiceSummary,
      prepareModelControl,
      ensureProjectThread,
      isNewThread,
      projectParam,
      currentKnowledgeScopeSnapshot,
      sendMessage,
      threadId,
      settings.context.mode,
      locale,
      setThreadId,
      setIsNewThread,
    ],
  );
  const handleSubmitHumanInput = useCallback(
    async (request: HumanInputRequest, response: HumanInputResponse) => {
      let sent = false;
      await sendMessage(
        threadId,
        {
          text: buildHumanInputResponseText(request, response),
          files: [],
        },
        undefined,
        {
          additionalKwargs: {
            hide_from_ui: true,
            human_input_response: response,
            ...(currentKnowledgeScopeSnapshot
              ? { [KNOWLEDGE_SCOPE_KEY]: currentKnowledgeScopeSnapshot }
              : {}),
          },
          onSent: () => {
            sent = true;
          },
        },
      );
      return sent;
    },
    [currentKnowledgeScopeSnapshot, sendMessage, threadId],
  );
  const handleStop = useCallback(async () => {
    await thread.stop();
  }, [thread]);
  const handleRegenerate = useCallback(
    (messageId: string, supersededMessageIds: string[]) =>
      regenerateMessage(threadId, messageId, supersededMessageIds),
    [regenerateMessage, threadId],
  );
  const handleEditAndRegenerate = useCallback(
    (messageId: string, replacementText: string) =>
      editAndRegenerateMessage(
        threadId,
        messageId,
        replacementText,
        currentKnowledgeScopeSnapshot
          ? { [KNOWLEDGE_SCOPE_KEY]: currentKnowledgeScopeSnapshot }
          : undefined,
      ),
    [currentKnowledgeScopeSnapshot, editAndRegenerateMessage, threadId],
  );
  const handleBranchTurn = useCallback(
    async (messageId: string, messageIds: string[]) => {
      if (
        isNewThread ||
        isMock ||
        env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true"
      ) {
        return;
      }

      try {
        const response = await branchThread.mutateAsync({
          threadId,
          messageId,
          messageIds,
        });
        toast.success(t.conversation.branchCreated);
        router.push(`/workspace/chats/${response.thread_id}`);
      } catch (error) {
        toast.error(
          error instanceof Error ? error.message : t.conversation.branchFailed,
        );
      }
    },
    [branchThread, isMock, isNewThread, router, t, threadId],
  );

  const tokenUsageInlineMode =
    showTokenUsage && tokenUsageEnabled
      ? localSettings.tokenUsage.inlineMode
      : "off";
  const hasTodos = (thread.values.todos?.length ?? 0) > 0;
  const browserEnabled = !isNewThread && !isMock && browserControlEnabled;
  const { activeGoal, hasGoal, goalOutcome, setLocalGoal } = useActiveGoal(
    threadId,
    thread.values.goal,
    thread.values.goal_outcome,
    thread.messages,
  );
  const hasOpenHumanInputCard = useMemo(
    () =>
      hasOpenHumanInputRequest(
        thread.messages,
        (message) => !isHiddenFromUIMessage(message),
      ),
    [thread.messages],
  );

  // 项目配属芯片:一旦实现会话的元数据携带
  // `deerflow_project_id`
  // (由创建/移动端点所写，并在此被曝光只读。
  const affiliatedProjectId =
    !isNewThread && !isMock && threadMetadata.data
      ? projectIdOfThread(threadMetadata.data)
      : null;
  // 目标块编辑和重运行服务器侧。 显示已锁定的铅笔。
  const editBase =
    !isNewThread &&
    !isMock &&
    env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" &&
    !isUploading &&
    !thread.isLoading &&
    !branchThread.isPending &&
    !hasOpenHumanInputCard;

  return (
    <ThreadContext.Provider value={{ thread, isMock }}>
      <SidecarProvider
        parentThreadId={threadId}
        context={settings.context}
        isMock={isMock}
      >
        <ChatBox threadId={threadId} browserEnabled={browserEnabled}>
          <div className="relative flex size-full min-h-0 justify-between">
            <header
              className={cn(
                "absolute top-0 right-0 left-0 flex h-12 shrink-0 items-center gap-2 px-2 sm:px-4",
                isWelcomeMode
                  ? "bg-background/0 z-40 backdrop-blur-none"
                  : "bg-background/80 z-30 shadow-xs backdrop-blur",
              )}
            >
              {!isMock && <WorkspaceSidebarTrigger className="md:hidden" />}
              <AssistantSwitcher
                key={JSON.stringify([user?.id, threadId])}
                navigate={(path) => router.push(path)}
                english={locale === "en-US"}
                disabled={
                  isMock || env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true"
                }
              />
              <div className="flex min-w-0 flex-1 items-center gap-2 text-sm font-medium">
                <ThreadTitle
                  threadId={threadId}
                  thread={thread}
                  canonicalTitle={threadMetadata.data?.values?.title}
                />
                {!isNewThread &&
                  !isMock &&
                  env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
                    <ThreadArchiveStatus
                      threadId={threadId}
                      metadata={threadMetadata.data?.metadata}
                    />
                  )}
                {affiliatedProjectId && (
                  <ProjectAffiliationBadge projectId={affiliatedProjectId} />
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {!isNewThread &&
                  !isMock &&
                  env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
                    <ThreadBackgroundTasks threadId={threadId} />
                  )}
                {!isNewThread &&
                  !isMock &&
                  env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" && (
                    <ThreadSubagentBatches threadId={threadId} />
                  )}
                {!isNewThread && !isMock && (
                  <ThreadScheduledTasksButton threadId={threadId} />
                )}
                {showTokenUsage &&
                  (tokenUsageEnabled ? (
                    <TokenUsageIndicator
                      threadId={isNewThread ? undefined : threadId}
                      backendUsage={backendTokenUsage}
                      contextUsage={contextUsage}
                      enabled={tokenUsageEnabled}
                      messages={thread.messages}
                      pendingMessages={pendingUsageMessages}
                      preferences={localSettings.tokenUsage}
                      onPreferencesChange={(preferences) =>
                        setLocalSettings("tokenUsage", preferences)
                      }
                    />
                  ) : (
                    <ContextUsageBadge contextUsage={contextUsage} />
                  ))}
                <SidecarTrigger />
                {browserEnabled && <BrowserTrigger />}
                <ExportTrigger threadId={threadId} />
                <ThreadExtensionActions threadId={threadId} />
                <ArtifactTrigger />
              </div>
            </header>
            <main className="flex min-h-0 max-w-full grow flex-col">
              <div className="flex min-h-0 flex-1 justify-center">
                <MessageList
                  answerExportFormats={
                    isMock || env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true"
                      ? undefined
                      : reportFormats
                  }
                  archiveDownloadsEnabled={
                    isNewThread || isMock || threadMetadata.data != null
                  }
                  className={cn("size-full", !isWelcomeMode && "pt-10")}
                  testId="main-message-list"
                  threadId={threadId}
                  thread={thread}
                  scheduledTaskEvents={scheduledTaskEvents.data}
                  enableConversationOutline
                  paddingBottom={MESSAGE_LIST_DEFAULT_PADDING_BOTTOM}
                  hasMoreHistory={hasMoreHistory}
                  loadMoreHistory={loadMoreHistory}
                  isHistoryLoading={isHistoryLoading}
                  tokenUsageInlineMode={tokenUsageInlineMode}
                  showToolDetails={canInspectToolDetails(
                    user?.system_role,
                    tokenUsageEnabled,
                    localSettings.tokenUsage.inlineMode,
                  )}
                  canRegenerate={
                    !isNewThread &&
                    !isMock &&
                    env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" &&
                    !isUploading &&
                    !thread.isLoading
                  }
                  onRegenerateMessage={handleRegenerate}
                  canEdit={editBase && !hasGoal}
                  editLockedByGoal={editBase && hasGoal}
                  onEditAndRegenerateMessage={handleEditAndRegenerate}
                  onSubmitHumanInput={
                    isMock || env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true"
                      ? undefined
                      : handleSubmitHumanInput
                  }
                  canBranch={
                    !isNewThread &&
                    !isMock &&
                    env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY !== "true" &&
                    !isUploading &&
                    !thread.isLoading &&
                    !branchThread.isPending
                  }
                  onBranchTurn={handleBranchTurn}
                />
              </div>
              <div
                className={cn(
                  "right-0 bottom-0 left-0 z-30 flex justify-center px-3 sm:px-4",
                  isWelcomeMode ? "absolute" : "relative shrink-0 pb-4",
                )}
              >
                <div
                  className={cn(
                    "relative w-full",
                    isWelcomeMode &&
                      "-translate-y-[calc(50vh-48px)] sm:-translate-y-[calc(50vh-96px)]",
                    isWelcomeMode
                      ? "max-w-(--container-width-sm)"
                      : "max-w-(--container-width-md)",
                  )}
                >
                  {(hasGoal || goalOutcome !== null || hasTodos) && (
                    <div
                      className={cn(
                        "right-0 left-0 z-0",
                        isWelcomeMode ? "absolute -top-4" : "relative",
                      )}
                    >
                      <div
                        className={cn(
                          "right-0 bottom-0 left-0 flex flex-col",
                          isWelcomeMode ? "absolute" : "relative",
                        )}
                      >
                        <GoalStatus
                          goal={activeGoal}
                          outcome={goalOutcome}
                          isRunning={thread.isLoading}
                          hasOpenHumanInputCard={hasOpenHumanInputCard}
                        />
                        {hasTodos && (
                          <TodoList
                            className="bg-background/5"
                            todos={thread.values.todos ?? []}
                            hidden={false}
                          />
                        )}
                      </div>
                    </div>
                  )}
                  {modelControl.request && (
                    <div className="mb-3" data-testid="model-selection-card">
                      <HumanInputCard
                        request={modelControl.request}
                        onSubmit={(response) => modelControl.choose(response)}
                      />
                    </div>
                  )}
                  {modelChoiceSummary && (
                    <p
                      className="text-muted-foreground mb-2 text-sm"
                      data-testid="model-selection-applied"
                    >
                      {modelChoiceSummary}
                    </p>
                  )}
                  {mounted ? (
                    <InputBox
                      className={cn(
                        "bg-background/5 w-full",
                        isWelcomeMode && "-translate-y-2 sm:-translate-y-4",
                      )}
                      isWelcomeMode={isWelcomeMode}
                      threadId={threadId}
                      projectId={projectParam ?? affiliatedProjectId}
                      draftThreadId={isNewThread ? "new" : threadId}
                      knowledgeScopeControl={
                        selectorVisible && knowledgeScope ? (
                          <KnowledgeScopeSelector
                            agentName="lead_agent"
                            disabled={thread.isLoading || isUploading}
                            selection={knowledgeScope}
                            onChange={setKnowledgeScope}
                          />
                        ) : undefined
                      }
                      autoFocus={isWelcomeMode}
                      status={
                        thread.error
                          ? "error"
                          : thread.isLoading
                            ? "streaming"
                            : "ready"
                      }
                      context={settings.context}
                      extraHeader={
                        isWelcomeMode &&
                        !hasGoal &&
                        !hasTodos && <Welcome mode={settings.context.mode} />
                      }
                      disabled={
                        isMock ||
                        env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true" ||
                        isUploading ||
                        modelControl.busy ||
                        (!isNewThread && isHistoryLoading && !fileHandoff)
                      }
                      onContextChange={(context, options) => {
                        if (options?.automatic)
                          resolveThreadContext(threadId, context);
                        else setSettings("context", context);
                      }}
                      onGoalChange={setLocalGoal}
                      onPrepareThread={ensureProjectThread}
                      onReferenceFileAttached={() => {
                        if (!isNewThread) return;
                        setFileHandoff(true);
                        history.replaceState(
                          null,
                          "",
                          `/workspace/chats/${threadId}`,
                        );
                        setThreadId(threadId);
                        setIsNewThread(false);
                      }}
                      onSubmit={handleSubmit}
                      onStop={handleStop}
                      canStopStreaming={canStopStreaming}
                      canCreateRuns={canCreateRuns}
                    />
                  ) : (
                    <div
                      aria-hidden="true"
                      className={cn(
                        "bg-background/5 h-32 w-full rounded-2xl",
                        isWelcomeMode && "-translate-y-2 sm:-translate-y-4",
                      )}
                    />
                  )}
                  {env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY === "true" && (
                    <div className="text-muted-foreground/67 w-full translate-y-12 text-center text-xs">
                      {t.common.notAvailableInDemoMode}
                    </div>
                  )}
                </div>
              </div>
            </main>
          </div>
        </ChatBox>
      </SidecarProvider>
    </ThreadContext.Provider>
  );
}

/**
 * 连接到会话项目的聊天头的小芯片。 当项目检
 * 查尚未完成或失败时隐藏 e.g。 项目被删除。
 * —— 一个无法解决的归属会悄悄地退化。
 */
function ProjectAffiliationBadge({ projectId }: { projectId: string }) {
  const { data: project } = useProject(projectId);
  if (!project) {
    return null;
  }
  return (
    <Link
      href={`/workspace/projects/${encodeURIComponent(project.id)}`}
      className="text-muted-foreground hover:text-foreground inline-flex max-w-40 shrink-0 items-center gap-1 truncate rounded-full border px-2 py-0.5 text-xs font-normal transition-colors"
    >
      <Folder className="size-3 shrink-0" />
      <span className="truncate">{project.name}</span>
    </Link>
  );
}
