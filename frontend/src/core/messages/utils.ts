import type { AIMessage, Message } from "@langchain/langgraph-sdk";

import {
  parseScheduleToolResult,
  SCHEDULE_TASK_TOOL_NAME,
  type ScheduleToolResult,
} from "@/core/scheduled-tasks/tool-result";
import type { ScheduledOrigin } from "@/core/scheduled-tasks/types";
import {
  FENCE_MARKER_RE,
  INDENTED_CODE_RE,
  isClosingFence,
} from "@/core/streamdown/fences";

import { modelControlDisplayText } from "./model-control";

interface GenericMessageGroup<T = string> {
  type: T;
  id: string | undefined;
  messages: Message[];
}

interface HumanMessageGroup extends GenericMessageGroup<"human"> {
  /**
   * 设定当人类消息是预定的发布时:主机所写的提示
   * 被这些用户语言部分所取代，消息是不可编辑的。
   */
  scheduledOrigin?: ScheduledOrigin;
}

interface AssistantProcessingGroup extends GenericMessageGroup<"assistant:processing"> {}

interface AssistantMessageGroup extends GenericMessageGroup<"assistant"> {}

interface AssistantPresentFilesGroup extends GenericMessageGroup<"assistant:present-files"> {}

interface AssistantClarificationGroup extends GenericMessageGroup<"assistant:clarification"> {}

interface AssistantSubagentGroup extends GenericMessageGroup<"assistant:subagent"> {}

/**
 * A `schedule_task` 结果显示为活卡。它
 * 像澄清一样是一份工具信息的独立副本，也留在其处理组中;
 * 与澄清不同，它不是转弯边界。
 */
interface AssistantScheduledTaskGroup extends GenericMessageGroup<"assistant:scheduled-task"> {
  scheduleResult: ScheduleToolResult;
}

export type MessageGroup =
  | HumanMessageGroup
  | AssistantProcessingGroup
  | AssistantMessageGroup
  | AssistantPresentFilesGroup
  | AssistantClarificationGroup
  | AssistantSubagentGroup
  | AssistantScheduledTaskGroup;

/**
 * `additional_kwargs` 预定发射人信息的关键。 Pinned as
 * `scheduled_origin_key` in `contracts/scheduled_goal_notes_contract.json`
 * (后端 `SCHEDULED_ORIGIN_KEY`.
 */
export const SCHEDULED_ORIGIN_KEY = "deerflow_scheduled_origin";

function stringOr<T>(value: unknown, fallback: T): string | T {
  return typeof value === "string" ? value : fallback;
}

/** 人类信息预定发射源，或 null 用于普通输入。 */
export function scheduledOriginOf(message: Message): ScheduledOrigin | null {
  if (message.type !== "human") {
    return null;
  }
  const raw: unknown = message.additional_kwargs?.[SCHEDULED_ORIGIN_KEY];
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return null;
  }
  const origin = raw as Record<string, unknown>;
  if (typeof origin.task_id !== "string" || !origin.task_id) {
    return null;
  }
  return {
    task_id: origin.task_id,
    task_run_id: stringOr(origin.task_run_id, ""),
    trigger: origin.trigger === "manual" ? "manual" : "scheduled",
    run_number:
      typeof origin.run_number === "number" ? origin.run_number : null,
    scheduled_for: stringOr(origin.scheduled_for, ""),
    timezone: stringOr(origin.timezone, ""),
    schedule_type:
      origin.schedule_type === "once" ||
      origin.schedule_type === "cron" ||
      origin.schedule_type === "interval"
        ? origin.schedule_type
        : null,
    task_title: stringOr(origin.task_title, ""),
    instructions: stringOr(origin.instructions, ""),
    stop_condition: stringOr(origin.stop_condition, null),
    standing_notes: Array.isArray(origin.standing_notes)
      ? origin.standing_notes.filter(
          (note): note is string => typeof note === "string",
        )
      : [],
  };
}

/** 以卡片形式产生结果的 A `schedule_task` 工具信息。 */
export function scheduleCardResultOf(
  message: Message,
): ScheduleToolResult | null {
  if (message.type !== "tool" || message.name !== SCHEDULE_TASK_TOOL_NAME) {
    return null;
  }
  return parseScheduleToolResult(message.content);
}

const HIDDEN_CONTROL_MESSAGE_NAMES = new Set([
  "summary",
  "loop_warning",
  "todo_reminder",
  "todo_completion_reminder",
]);

export function getMessageGroups(
  messages: Message[],
  { isCurrentTurnLoading = false }: { isCurrentTurnLoading?: boolean } = {},
): MessageGroup[] {
  if (messages.length === 0) {
    return [];
  }

  const groups: MessageGroup[] = [];
  const currentTurnStartIndex = isCurrentTurnLoading
    ? findCurrentTurnStartIndex(messages)
    : -1;

  // 如果仍然可以接受工具消息 i.e,返回最后一个组。
  // 这是一个飞行中处理组，而不是终端人/助理组。
  // 排行卡在它的处理组后坐落而同 AI 消息的
  // 同道工具结果可能仍然会到来，所以请看过去。
  function lastOpenGroup() {
    let index = groups.length - 1;
    while (groups[index]?.type === "assistant:scheduled-task") {
      index -= 1;
    }
    const last = groups[index];
    if (
      last &&
      last.type !== "human" &&
      last.type !== "assistant" &&
      last.type !== "assistant:clarification"
    ) {
      return last;
    }
    return null;
  }

  for (const [messageIndex, message] of messages.entries()) {
    if (isHiddenFromUIMessage(message)) {
      continue;
    }

    if (message.type === "human") {
      const scheduledOrigin = scheduledOriginOf(message);
      groups.push(
        scheduledOrigin
          ? {
              id: message.id,
              type: "human",
              messages: [message],
              scheduledOrigin,
            }
          : { id: message.id, type: "human", messages: [message] },
      );
      continue;
    }

    if (message.type === "tool") {
      const scheduleResult = scheduleCardResultOf(message);
      if (isClarificationToolMessage(message)) {
        // 添加到前面的处理组中，以保留工具调用关联，
        // 然后也打开一个单独的澄清组，用于突出显示。
        lastOpenGroup()?.messages.push(message);
        groups.push({
          id: message.id,
          type: "assistant:clarification",
          messages: [message],
        });
      } else if (scheduleResult) {
        // 与澄清相同的关联规则: 该步骤会留
        // 在其处理组中，卡片是之后的独立组。
        const open = lastOpenGroup();
        if (open) {
          open.messages.push(message);
        }
        // 助手转内每任务一张牌:最新结果取胜。
        for (let index = groups.length - 1; index >= 0; index -= 1) {
          const group = groups[index]!;
          if (group.type === "human") break;
          if (
            group.type === "assistant:scheduled-task" &&
            group.scheduleResult.task.id === scheduleResult.task.id
          ) {
            groups.splice(index, 1);
          }
        }
        groups.push({
          id: message.id,
          type: "assistant:scheduled-task",
          messages: [message],
          scheduleResult,
        });
      } else {
        const open = lastOpenGroup();
        if (open) {
          open.messages.push(message);
        } else {
          // 回退用于孤儿工具信息—— LangGraph `messages-tuple`
          // 可能将工具结果事件排出异常状态，或从子智能体状态( N)e.g击掌子智能
          // 体下级 LocalSandboxProvider 与 allow_host_bash。
          // 当发生这种情况时，工具信息会在一个终端组之后到达， lastOpenGroup
          // () 返回(A/C.5/56/L. null. . . 前情提要
          // 将信件以 console.error 丢弃，
          // 默默地隐藏工具结果从 UI。 附加到最近
          // 组中， 以便用户仍然能看到智能体做了什么。
          const lastGroup = groups[groups.length - 1];
          if (lastGroup) {
            lastGroup.messages.push(message);
          } else {
            // 领头孤儿: `groups` 当工具消息到达时是
            // 空的。 这里有两条路径:(1) 历史页标切切分事
            // 件， 而不是转弯边界， 因此第一个被载入的页面
            // 开始于中转工具结果， AI 工具调用坐在已卸载的
            // 旧页面上 #4399; (2) 工具消息在前面。
            // 打开一个处理组，使其保持
            // 可见，而不是被丢弃，并
            // 带有每个发送控制台错误。
            //
            // 唯一例(1) 自愈:装入旧页后，工具在真实转弯下重新
            // 组合。例(2),以及任何真正的孤本工具，如果没有 AI
            // 前缀，则没有可装入的页: 组持续并制成空壳
            // ChainOfThought convertToSteps
            // 出出只为 `type === "ai"` 的步子。
            // 被接受的退化——仍然是净胜于降下结果和发射
            // console.error,每一次渲染。
            groups.push({
              id: message.id,
              type: "assistant:processing",
              messages: [message],
            });
          }
        }
      }
      continue;
    }

    if (message.type === "ai") {
      // 包含答案内容且编号工具调用的信息成为下面的自家助手气泡，
      // 这已经使得该信息在气泡"Reasoning"中
      // reasoning_content 相撞。这样的信息也必
      // 须 NOT 为加工组提供食物，或者 ChainOfThought
      // 气泡上方的面板将相同的推理再次描绘出来。
      // #3868. 中间推理(无内容)
      // 和取用工具步骤仍然属于处理组。
      // 仅包含内容的信息不一定是最后的答案， 而其
      // 转弯仍在流出:提供方可以在稍后将工具调用
      // 块附加到同一个消息中。 将未解决的信息保留
      // 在处理组中， 以便其可见的文本不会从助手
      // 泡跳入到工具调用到达时的步板 #4304。
      // 包含推理的答案被作为终端处理，直到工具
      // 调用实际到达。如果它们真的收到同一消
      // 息，则被刻意重新归类为处理，这样，其工
      // 具活动与引入该信息的文本一样仍然可见。
      // 非空内容阵列只能包含Anthropic思维块。
      // 需要内容解答渲染器可以实际显示。
      const hasAnswerContent = extractContentFromMessage(message).length > 0;
      const isUnresolvedAssistantText =
        currentTurnStartIndex >= 0 &&
        messageIndex > currentTurnStartIndex &&
        hasAnswerContent &&
        !hasToolCalls(message) &&
        // 已经提供了答案文本的推理的A提供方正在完成
        // 一个答案，而不仅仅是流出一个前工具的描述。
        // 在转弯活动时，不要将其披露到处理中。
        !hasReasoning(message);
      const becomesAssistantBubble =
        hasAnswerContent &&
        !hasToolCalls(message) &&
        !isUnresolvedAssistantText;

      if (hasPresentFiles(message)) {
        groups.push({
          id: message.id,
          type: "assistant:present-files",
          messages: [message],
        });
      } else if (hasSubagent(message)) {
        groups.push({
          id: message.id,
          type: "assistant:subagent",
          messages: [message],
        });
      } else if (
        !becomesAssistantBubble &&
        (hasReasoning(message) ||
          hasToolCalls(message) ||
          isUnresolvedAssistantText)
      ) {
        const lastGroup = groups[groups.length - 1];
        // 将相继的中间件 AI 积分成一个处理组。
        if (lastGroup?.type !== "assistant:processing") {
          groups.push({
            id: message.id,
            type: "assistant:processing",
            messages: [message],
          });
        } else {
          lastGroup.messages.push(message);
        }
      }

      if (becomesAssistantBubble) {
        groups.push({ id: message.id, type: "assistant", messages: [message] });
      }
    }
  }

  return groups;
}

export function getBranchableAssistantGroupIds(
  groups: MessageGroup[],
  isCurrentTurnLoading: boolean,
): Set<string> {
  // 隐藏信件已被 getMessageGroups
  // 删除， 匹配后端的分支检查点可见规则。
  // 在每一个可见的人类转弯中， 分支仅在最终
  // AI 包含的组是终端助理文本组时才会被曝光。
  // 处理、 现文件以及子智能体组不提供助理动作。
  const branchableGroupIds = new Set<string>();
  let lastAIGroup: MessageGroup | null = null;

  const completeTurn = () => {
    if (lastAIGroup?.type === "assistant" && lastAIGroup.id) {
      branchableGroupIds.add(lastAIGroup.id);
    }
    lastAIGroup = null;
  };

  for (const group of groups) {
    if (group.type === "human") {
      completeTurn();
      continue;
    }

    if (group.messages.some((message) => message.type === "ai")) {
      lastAIGroup = group;
    }
  }

  if (!isCurrentTurnLoading) {
    completeTurn();
  }

  return branchableGroupIds;
}

export type EditableTurn = {
  humanMessage: Message;
};

function isTerminalAssistantTextMessage(message: Message | undefined): boolean {
  return (
    message?.type === "ai" &&
    Boolean(extractTextFromMessage(message).trim()) &&
    !hasToolCalls(message)
  );
}

export function getLatestEditableTurn(
  groups: MessageGroup[],
  isCurrentTurnLoading: boolean,
): EditableTurn | null {
  if (isCurrentTurnLoading) {
    return null;
  }

  let candidate: EditableTurn | null = null;
  let currentHumanGroup: MessageGroup | null = null;
  let currentTurnGroups: MessageGroup[] = [];
  let lastAIGroup: MessageGroup | null = null;

  const completeTurn = () => {
    if (!currentHumanGroup) {
      currentTurnGroups = [];
      lastAIGroup = null;
      return;
    }

    const humanMessage = currentHumanGroup?.messages.find(
      (message) => message.type === "human" && message.id,
    );
    let assistantMessage: Message | undefined;
    for (let i = (lastAIGroup?.messages.length ?? 0) - 1; i >= 0; i -= 1) {
      const message = lastAIGroup?.messages[i];
      if (message?.type === "ai" && message.id) {
        assistantMessage = message;
        break;
      }
    }

    if (
      currentHumanGroup &&
      // 预定发射的快件属于任务，而不是用户。
      !(
        currentHumanGroup.type === "human" && currentHumanGroup.scheduledOrigin
      ) &&
      lastAIGroup?.type === "assistant" &&
      humanMessage &&
      isTerminalAssistantTextMessage(assistantMessage)
    ) {
      candidate = {
        humanMessage,
      };
    } else {
      candidate = null;
    }

    currentHumanGroup = null;
    currentTurnGroups = [];
    lastAIGroup = null;
  };

  for (const group of groups) {
    if (group.type === "human") {
      completeTurn();
      currentHumanGroup = group;
      currentTurnGroups = [group];
      continue;
    }

    if (currentHumanGroup) {
      currentTurnGroups.push(group);
    }

    if (group.messages.some((message) => message.type === "ai")) {
      lastAIGroup = group;
    }
  }

  completeTurn();
  return candidate;
}

export function groupMessages<T>(
  messages: Message[],
  mapper: (group: MessageGroup) => T,
): T[] {
  return getMessageGroups(messages)
    .map(mapper)
    .filter((result) => result !== undefined && result !== null) as T[];
}

export function getAssistantTurnUsageMessages(groups: MessageGroup[]) {
  const usageMessagesByGroupIndex: Array<Message[] | null> = Array.from(
    { length: groups.length },
    () => null,
  );

  let turnStartIndex: number | null = null;

  for (const [index, group] of groups.entries()) {
    if (group.type === "human") {
      turnStartIndex = null;
      continue;
    }

    turnStartIndex ??= index;

    const nextGroup = groups[index + 1];
    const isTurnEnd = !nextGroup || nextGroup.type === "human";

    if (!isTurnEnd) {
      continue;
    }

    usageMessagesByGroupIndex[index] = groups
      .slice(turnStartIndex, index + 1)
      .flatMap((currentGroup) => currentGroup.messages)
      .filter((message) => message.type === "ai");

    turnStartIndex = null;
  }

  return usageMessagesByGroupIndex;
}

type MessageMetadataLookup = (
  message: Message,
  index: number,
) => { streamMetadata?: Record<string, unknown> } | undefined;

export type StreamMetadataSnapshot = {
  ids: ReadonlyMap<string, Record<string, unknown>>;
  messages: ReadonlyMap<Message, Record<string, unknown>>;
};

export type StreamingMessageLookup = {
  ids: ReadonlySet<string>;
  messages: ReadonlySet<Message>;
};

export function areStreamMetadataSnapshotsEqual(
  left: StreamMetadataSnapshot,
  right: StreamMetadataSnapshot,
) {
  if (
    left.ids.size !== right.ids.size ||
    left.messages.size !== right.messages.size
  ) {
    return false;
  }

  for (const [id, metadata] of left.ids) {
    if (right.ids.get(id) !== metadata) {
      return false;
    }
  }
  for (const [message, metadata] of left.messages) {
    if (right.messages.get(message) !== metadata) {
      return false;
    }
  }
  return true;
}

export function getStreamMetadataSnapshot(
  messages: Message[],
  getMessagesMetadata?: MessageMetadataLookup,
): StreamMetadataSnapshot {
  const metadataById = new Map<string, Record<string, unknown>>();
  const metadataByMessage = new Map<Message, Record<string, unknown>>();

  messages.forEach((message, index) => {
    const streamMetadata = getMessagesMetadata?.(
      message,
      index,
    )?.streamMetadata;
    if (!streamMetadata) {
      return;
    }

    if (typeof message.id === "string" && message.id.length > 0) {
      metadataById.set(message.id, streamMetadata);
    } else {
      metadataByMessage.set(message, streamMetadata);
    }
  });

  return {
    ids: metadataById,
    messages: metadataByMessage,
  };
}

export function getStreamingMessageLookup(
  messages: Message[],
  isStreaming: boolean,
  getMessagesMetadata?: MessageMetadataLookup,
  settledMetadata?: StreamMetadataSnapshot,
): StreamingMessageLookup {
  const streamingMessageIds = new Set<string>();
  const streamingMessages = new Set<Message>();

  if (!isStreaming) {
    return {
      ids: streamingMessageIds,
      messages: streamingMessages,
    };
  }

  messages.forEach((message, index) => {
    const streamMetadata = getMessagesMetadata?.(
      message,
      index,
    )?.streamMetadata;
    if (!streamMetadata) {
      return;
    }

    if (typeof message.id === "string" && message.id.length > 0) {
      // MessageTupleManager 保留了元数据，
      // 直到整个流实例被清除为止，因此，后一跑再次暴露了完成的
      // 转弯元数据。 只有一个不变的元数据对象被 stale:一
      // 个用于同一消息id的新对象意味着消息收到另一个流事件。
      if (settledMetadata?.ids.get(message.id) === streamMetadata) {
        return;
      }
      streamingMessageIds.add(message.id);
    } else if (settledMetadata?.messages.get(message) === streamMetadata) {
      return;
    }
    streamingMessages.add(message);
  });

  return {
    ids: streamingMessageIds,
    messages: streamingMessages,
  };
}

export function isAssistantMessageGroupStreaming(
  groupMessages: Message[],
  streamingMessages: StreamingMessageLookup,
) {
  return groupMessages.some((message) => {
    if (message.type !== "ai") {
      return false;
    }

    return (
      (typeof message.id === "string" &&
        message.id.length > 0 &&
        streamingMessages.ids.has(message.id)) ||
      streamingMessages.messages.has(message)
    );
  });
}

// `deriveStableMessageGroups` 保留
// 了一个已结算组 `messages` 阵列跨流块的特性，因
// 此在该阵列上缓冲让消息列表在不重运行每个已结算转折的出值的情
// 况下，每块重排#5094. 对于字符串-内容转折，所保存的
// 工作是倒转/过滤/映射转和分配——Regex/trim分出。
// 本身已经以 `inlineReasoningCache` 为每个
// 信件缓存。 对于数组内容转折 `extractContentFromMessage`
// 没有更低级缓存， 因此它也跳过它的 O(字
// 节) 映射/ join/ trim 重运行。 已解决的组数组被处
// 理为在其它任何地方都不可变， 所以同样的引用总是产生相同的结果。
const assistantTurnCopyDataCache = new WeakMap<Message[], string>();

export function getAssistantTurnCopyData(
  messages: Message[],
  { isStreaming = false }: { isStreaming?: boolean } = {},
) {
  if (isStreaming) {
    return null;
  }

  const cached = assistantTurnCopyDataCache.get(messages);
  if (cached !== undefined) {
    return cached;
  }

  const copyData =
    [...messages]
      .reverse()
      .filter((message) => message.type === "ai")
      .map((message) => {
        // extractContentFromMessage 永远不返回
        // null,所以回到空文本的推理上(规则与 getMessageCopyData
        // 相同)——否则只有推理的转折会完全失去其复制按钮。
        const content = extractContentFromMessage(message);
        return content.length > 0
          ? content
          : (extractReasoningContentFromMessage(message) ?? "");
      })
      .find((content) => content.length > 0) ?? null;
  if (copyData !== null) {
    assistantTurnCopyDataCache.set(messages, copyData);
  }
  return copyData;
}

export function getMessageCopyData(message: Message) {
  const content = extractContentFromMessage(message);
  if (message.type === "human") {
    return stripUploadedFilesTag(content);
  }
  if (content.length > 0) {
    return content;
  }
  return extractReasoningContentFromMessage(message) ?? "";
}

export function extractTextFromMessage(message: Message) {
  const selectedModelText = modelControlDisplayText(message);
  if (selectedModelText !== null) return selectedModelText;
  if (typeof message.content === "string") {
    return (
      splitInlineReasoningFromAIMessage(message)?.content ??
      message.content.trim()
    );
  }
  if (Array.isArray(message.content)) {
    return message.content
      .map((content) =>
        typeof content === "string"
          ? content
          : content.type === "text"
            ? content.text
            : "",
      )
      .join("\n")
      .trim();
  }
  return "";
}

const THINK_OPEN_TAG = "<think>";
const THINK_CLOSE_TAG = "</think>";

interface InlineReasoningSplit {
  content: string;
  reasoning: string | null;
}

function markdownColumns(prefix: string): number {
  let column = 0;
  for (const char of prefix) {
    column += char === "\t" ? 4 - (column % 4) : 1;
  }
  return column;
}

function skipListFence(
  content: string,
  start: number,
  marker: string,
  listIndent: number,
): number {
  let lineStart = start;
  while (lineStart < content.length) {
    const newline = content.indexOf("\n", lineStart);
    const lineEnd = newline === -1 ? content.length : newline;
    const line = content.slice(lineStart, lineEnd);
    const whitespace = /^[ \t]*/.exec(line)![0];
    const indent = markdownColumns(whitespace);
    if (line.trim() !== "") {
      // 栅栏状的块无法活过其包含的清单
      // 项，即使模型尚未提供关闭的栅栏。
      if (indent < listIndent) return lineStart;
      const closer = /^(`{3,}|~{3,})[ \t]*\r?$/.exec(
        line.slice(whitespace.length),
      )?.[1];
      if (
        indent <= listIndent + 3 &&
        closer?.startsWith(marker[0]!) &&
        closer.length >= marker.length
      ) {
        return lineEnd;
      }
    }
    lineStart = lineEnd + 1;
  }
  return content.length;
}

function splitInlineReasoning(content: string): InlineReasoningSplit {
  if (!content.includes(THINK_OPEN_TAG)) {
    return { content: content.trim(), reasoning: null };
  }
  const reasoningParts: string[] = [];
  const contentParts: string[] = [];
  // 扫描代码分隔符和推理打开符的源序。一旦在真实
  // 推理中， 直接跳转到其关闭标记: 逻辑中的
  // Markdown 绝不能改变以下答案的解析方式。
  // 主题断开重复已经消耗了后端的白空间。 在它们之后
  // 不要添加后端的白空间重复: 近比对然后倒转四轨。
  const tokens =
    /^ {0,3}(`{3,}|~{3,})|^( {4}|\t)|(\r?\n[ \t]*\r?\n)|^ {0,3}(#{1,6})(?=[ \t]|\r?$)|^ {0,3}((?:(?:=+|-+)[ \t]*|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|(?:-[ \t]*){3,})\r?$)|^ {0,3}((?:[-+*]|\d{1,9}[.)])[ \t]+)(?=\S)|`+|<think>/gm;
  let fence: string | null = null;
  let inlineDelimiter: string | null = null;
  let headingEnd: number | null = null;
  let indentedCodeEnd: number | null = null;
  let contentStart = 0;
  let match: RegExpExecArray | null;
  while ((match = tokens.exec(content)) !== null) {
    if (headingEnd !== null && match.index >= headingEnd) {
      inlineDelimiter = null;
      headingEnd = null;
    }
    if (match[4] || match[5] || match[6]) {
      // 标题、主题断开和不空列表在无空行的情况下划定
      // 内行间距。有序列表必须从 1 开始才能中断。
      if (fence === null) {
        if (match[6] && !/^(?:[-+*]|1[.)])/.test(match[6])) {
          const previousLineStart =
            content.lastIndexOf("\n", match.index - 2) + 1;
          if (content.slice(previousLineStart, match.index).trim() !== "") {
            continue;
          }
        }
        inlineDelimiter = null;
        if (match[4]) {
          const newline = content.indexOf("\n", tokens.lastIndex);
          headingEnd = newline === -1 ? content.length : newline;
        }
        if (match[6]) {
          const newline = content.indexOf("\n", tokens.lastIndex);
          const lineEnd = newline === -1 ? content.length : newline;
          const line = content.slice(match.index, lineEnd);
          const listFence =
            /^ {0,3}(?:(?:[-+*]|\d{1,9}[.)])[ \t]{1,4})+(`{3,}|~{3,})/.exec(
              line,
            );
          const marker = listFence?.[1];
          if (
            listFence &&
            marker &&
            (marker.startsWith("~") ||
              !line.slice(listFence[0].length).includes("`"))
          ) {
            const prefix = listFence[0].slice(0, -marker.length);
            tokens.lastIndex = skipListFence(
              content,
              lineEnd + 1,
              marker,
              markdownColumns(prefix),
            );
          }
        }
      }
      continue;
    }
    if (match[3]) {
      // 与被栅栏所设置的代码不同，内嵌跨度不能跨越段落边界。
      if (fence === null) inlineDelimiter = null;
      continue;
    }
    if (match[2]) {
      // 缩进后继续仍可关闭开口内线码段。
      // 缩进代码也不能中断已有的段落。
      const previousLineStart = content.lastIndexOf("\n", match.index - 2) + 1;
      const startsBlock =
        content.slice(previousLineStart, match.index).trim() === "";
      const continuesBlock =
        indentedCodeEnd !== null &&
        content.slice(indentedCodeEnd, match.index).trim() === "";
      if (inlineDelimiter === null && (startsBlock || continuesBlock)) {
        const newline = content.indexOf("\n", tokens.lastIndex);
        tokens.lastIndex = newline === -1 ? content.length : newline;
        indentedCodeEnd = tokens.lastIndex;
      } else {
        indentedCodeEnd = null;
      }
      continue;
    }
    const marker = match[1];
    if (marker) {
      const newline = content.indexOf("\n", tokens.lastIndex);
      const lineEnd = newline === -1 ? content.length : newline;
      const lineTail = content.slice(tokens.lastIndex, lineEnd);
      if (fence !== null) {
        if (
          marker.startsWith(fence.charAt(0)) &&
          marker.length >= fence.length &&
          lineTail.trim() === ""
        ) {
          fence = null;
        }
        tokens.lastIndex = lineEnd;
        continue;
      }
      // 回击栏信息字符串不能包含回击。 这样运
      // 行可能会打开或关闭此行的内置代码跨度。
      if (marker.startsWith("~") || !lineTail.includes("`")) {
        // 栅栏块还打断了段落，包括未完成的跨度。
        inlineDelimiter = null;
        fence = marker;
        tokens.lastIndex = lineEnd;
        continue;
      }
    }
    if (fence !== null) {
      continue;
    }
    let delimiter = marker ?? match[0];
    if (delimiter.startsWith("`")) {
      // 后斜拉出局在代码跨度之外适用，不在代码跨度之内。
      let escapeStart = match.index;
      while (escapeStart > 0 && content[escapeStart - 1] === "\\") {
        escapeStart--;
      }
      if (inlineDelimiter === null && (match.index - escapeStart) % 2 === 1) {
        // 逃脱会消耗一个字符，而不是整个分界线运行。
        delimiter = delimiter.slice(1);
        if (!delimiter) continue;
      }
      if (inlineDelimiter === null) {
        inlineDelimiter = delimiter;
      } else if (inlineDelimiter === delimiter) {
        inlineDelimiter = null;
      }
      continue;
    }
    if (inlineDelimiter !== null || match[0] !== THINK_OPEN_TAG) {
      continue;
    }
    contentParts.push(content.slice(contentStart, match.index));
    const reasoningStart = tokens.lastIndex;
    const close = content.indexOf(THINK_CLOSE_TAG, reasoningStart);
    const reasoning = content
      .slice(reasoningStart, close === -1 ? undefined : close)
      .trim();
    if (reasoning) {
      reasoningParts.push(reasoning);
    }
    contentStart =
      close === -1 ? content.length : close + THINK_CLOSE_TAG.length;
    tokens.lastIndex = contentStart;
  }
  contentParts.push(content.slice(contentStart));

  return {
    content: contentParts.join("").trim(),
    reasoning: reasoningParts.length > 0 ? reasoningParts.join("\n\n") : null,
  };
}

// 每一分数都重现: `hasContent`, `hasReasoning`,
// `extractContentFromMessage` 财务报告和已审计财务报表
// `extractReasoningContentFromMessage` 全部运行在
// 每条流块上的全部信件列表上， 所以一个未计数的扫描成本为 O( 总内容) 每块 —
// — 四进制， 跨长程。 每个信件对象缓存， 按它从这样一条消息中得出的确切内容串键
// 他们的 `content` 被重新分配，而不是服务于一个僵硬的分期。
const inlineReasoningCache = new WeakMap<
  object,
  { content: string; split: InlineReasoningSplit }
>();

function splitInlineReasoningFromAIMessage(message: Message) {
  if (message.type !== "ai" || typeof message.content !== "string") {
    return null;
  }
  const content = message.content;
  const cached = inlineReasoningCache.get(message);
  if (cached?.content === content) {
    return cached.split;
  }
  const split = splitInlineReasoning(content);
  inlineReasoningCache.set(message, { content, split });
  return split;
}

export function extractContentFromMessage(message: Message) {
  const selectedModelText = modelControlDisplayText(message);
  if (selectedModelText !== null) return selectedModelText;
  if (typeof message.content === "string") {
    return (
      splitInlineReasoningFromAIMessage(message)?.content ??
      message.content.trim()
    );
  }
  if (Array.isArray(message.content)) {
    return message.content
      .map((content) => {
        if (typeof content === "string") {
          return content;
        }
        switch (content.type) {
          case "text":
            return content.text;
          case "image_url":
            const imageURL = extractURLFromImageURLContent(content.image_url);
            return `![image](${imageURL})`;
          default:
            return "";
        }
      })
      .join("\n")
      .trim();
  }
  return "";
}

export function extractReasoningContentFromMessage(message: Message) {
  if (message.type !== "ai") {
    return null;
  }
  if (
    message.additional_kwargs &&
    "reasoning_content" in message.additional_kwargs
  ) {
    return message.additional_kwargs.reasoning_content as string | null;
  }
  if (Array.isArray(message.content)) {
    const part = message.content[0];
    if (part && typeof part === "object" && "thinking" in part) {
      return part.thinking as string;
    }
  }
  if (typeof message.content === "string") {
    return splitInlineReasoningFromAIMessage(message)?.reasoning ?? null;
  }
  return null;
}

export function removeReasoningContentFromMessage(message: Message) {
  if (message.type !== "ai" || !message.additional_kwargs) {
    return;
  }
  delete message.additional_kwargs.reasoning_content;
}

export function extractURLFromImageURLContent(
  content:
    | string
    | {
        url: string;
      },
) {
  if (typeof content === "string") {
    return content;
  }
  return content.url;
}

export function hasContent(message: Message) {
  if (typeof message.content === "string") {
    return (
      (
        splitInlineReasoningFromAIMessage(message)?.content ??
        message.content.trim()
      ).length > 0
    );
  }
  if (Array.isArray(message.content)) {
    return message.content.length > 0;
  }
  return false;
}

export function hasReasoning(message: Message) {
  if (message.type !== "ai") {
    return false;
  }
  if (typeof message.additional_kwargs?.reasoning_content === "string") {
    return message.additional_kwargs.reasoning_content.trim().length > 0;
  }
  if (Array.isArray(message.content)) {
    const part = message.content[0];
    // 与Anthropic相兼容网关
    return (part as unknown as { type: "thinking" })?.type === "thinking";
  }
  if (typeof message.content === "string") {
    return (
      (splitInlineReasoningFromAIMessage(message)?.reasoning ?? null) !== null
    );
  }
  return false;
}

export function hasToolCalls(message: Message) {
  return (
    message.type === "ai" && message.tool_calls && message.tool_calls.length > 0
  );
}

export function hasPresentFiles(message: Message) {
  return (
    message.type === "ai" &&
    message.tool_calls?.some((toolCall) => toolCall.name === "present_files")
  );
}

/** 最新的可见用户输入或澄清结果可以限定运行。 */
export function findCurrentTurnStartIndex(
  messages: readonly Message[],
): number {
  for (let index = messages.length - 1; index >= 0; index--) {
    const message = messages[index];
    // 澄清答复被隐藏:结果而不是最后的可
    // 见人，将已完成的回答与其延续分开。
    if (
      message &&
      !isHiddenFromUIMessage(message) &&
      (message.type === "human" || isClarificationToolMessage(message))
    ) {
      return index;
    }
  }
  return -1;
}

export function isClarificationToolMessage(message: Message) {
  return message.type === "tool" && message.name === "ask_clarification";
}

export function extractPresentFilesFromMessage(message: Message) {
  if (message.type !== "ai" || !hasPresentFiles(message)) {
    return [];
  }
  const files: string[] = [];
  for (const toolCall of message.tool_calls ?? []) {
    if (
      toolCall.name === "present_files" &&
      Array.isArray(toolCall.args.filepaths)
    ) {
      files.push(...(toolCall.args.filepaths as string[]));
    }
  }
  return files;
}

export function hasSubagent(message: AIMessage) {
  for (const toolCall of message.tool_calls ?? []) {
    if (toolCall.name === "task") {
      return true;
    }
  }
  return false;
}

export function findToolCallResult(toolCallId: string, messages: Message[]) {
  for (const message of messages) {
    if (message.type === "tool" && message.tool_call_id === toolCallId) {
      const content = extractTextFromMessage(message);
      if (content) {
        return content;
      }
    }
  }
  return undefined;
}

export function isHiddenFromUIMessage(message: Message) {
  if (message.additional_kwargs?.hide_from_ui === true) {
    return true;
  }
  if (
    typeof message.name === "string" &&
    HIDDEN_CONTROL_MESSAGE_NAMES.has(message.name)
  ) {
    return true;
  }
  // 只有人类分支会查阅文本。 提取它前方让每个呼叫
  // 者支付所有内容扫描， 以检查它即将丢弃的每条消
  // 息 AI, 而这个上游部分会覆盖每个流块( 分
  // 组、 解调、 人输入状态) 上的全部信息列表。
  if (message.type !== "human") {
    return false;
  }
  const content = extractTextFromMessage(message);
  return (
    content.includes("<slash_skill_activation>") &&
    stripUploadedFilesTag(content).length === 0
  );
}

/**
 * 代表一个存储在信件 additional_kwargs. files 中的文件。
 * 用于乐观 UI (上载状态)和结构化文件元数据。
 */
export interface FileInMessage {
  filename: string;
  size: number; // bytes
  path?: string; // 虚拟路径， 上传时可能无法设置
  status?: "uploading" | "uploaded";
}

/**
 * 从消息内容中去掉后端被注入的人类上下文标记。
 * 以它的历史名号来保存，因为呼叫者
 * 使用它来进行上传-文件显示清理。
 *
 * 仅显示后置兼容性#4212:
 * ``<uploaded_files>`` 不再由后端排放，而是
 * 被内存/卫生管道视为平面内容，但会话在#4174
 * 之前仍会保留其历史遗留的块。 此显示/出口层一
 * 直把它剥去如此老旧会话，而不是显示生 XML.
 * 带有服务器侧上传路径。
 *
 * 接受权衡(review):一个输入遗留拼写的
 * 活用户可以隐藏自己的消息文本/编织文件芯片—
 * —只显示并自发地被删除，没有后端语义。 年龄
 * 分解遗留拼写是可能的后继，如果这有关系的话。
 */
export function stripUploadedFilesTag(content: string): string {
  return content
    .replace(
      /<(current_uploads|uploaded_files|slash_skill_activation)>[\s\S]*?<\/\1>/g,
      "",
    )
    .trim();
}

/**
 * 后端中间器件在允许其沿内载 LangGraph 信息
 * ``content`` 行走之前，先将内部有效载荷包裹在后端的标记名称。
 *
 * 这些标记是*不是*用户副本——来自:
 *
 * - ``UploadsMiddleware`` → ``<current_uploads>``
 *   (``<uploaded_files>`` 预#4174 拼写， 此处仍然
 *   剥去仅用于显示/导出， 这样历史不会泄露原始块或服务器路径 —— 见 #4212)
 * - ``SkillActivationMiddleware`` → ``<slash_skill_activation>``
 * - ``DynamicContextMiddleware`` → ``<system-reminder>``
 *   (载运) ``<memory>`` / ``<current_date>``,
 *   加上第二阶段项目上下文块: ``<project name="…">`` (指示身份)
 *   和请求范围d ``<documents count=… shown=…>`` 架式索引。
 *
 * 主导出过滤器是 QQlink isHiddenFromUIMessage
 * }。 此列表是任何消息的防御- 深入
 * 条， 由中件错误， 提供方突起， 或合并- 冲突回归，
 * 没有设置它的 ``hide_from_ui`` 旗帜。
 */
export const INTERNAL_MARKER_TAGS = [
  "current_uploads",
  "uploaded_files",
  "slash_skill_activation",
  "system-reminder",
  "memory",
  "current_date",
  "project",
  "documents",
] as const;

// 项目上下文块会携带属性 ``<project name="…">``,
// ``<documents count=… shown=…>``
// 等，因此开口者会容忍一个属性跨度——形状与下行进程预处理正版相同。
const INTERNAL_MARKER_RE = new RegExp(
  `<(${INTERNAL_MARKER_TAGS.join("|")})(?:\\s[^>]*)?>[\\s\\S]*?</\\1>`,
  "g",
);

/**
 * 必须在标记剥取后幸存的字符范围:栅栏式代码块(标记-意识，所
 * 以一个街区内一个较短或不同的栅栏不会关闭，而一个带信息串的栅
 * 栏线永远不会关闭一个)和4个空间缩放的代码行——与渲染道
 * ``stripLeakedSystemTags`` 一样的保
 * 护。 ``project`` 和 ``documents``
 * 标记名称是通用的，因此，一个被栅栏所贴的Maven
 * ``pom.xml`` 或被粘贴的 XML 在出口时不得失
 * 去其期限。保护范围内的长度 STARTS 被单独地放出，
 * 而注射的块(从未被栅栏)即使其内容含有栅栏，仍被取出。
 */
function protectedCodeRanges(content: string): Array<[number, number]> {
  const ranges: Array<[number, number]> = [];
  let fenceMarker: string | null = null;
  let fenceStart = 0;
  let offset = 0;
  for (const line of content.split("\n")) {
    const fenceMatch = FENCE_MARKER_RE.exec(line);
    if (fenceMatch) {
      const marker = fenceMatch[1]!;
      if (fenceMarker === null) {
        fenceMarker = marker;
        fenceStart = offset;
      } else if (isClosingFence(line, fenceMarker)) {
        ranges.push([fenceStart, offset + line.length]);
        fenceMarker = null;
      }
    } else if (fenceMarker !== null) {
      // 被围成的地块内:被开阔的地段所覆盖。
    } else if (INDENTED_CODE_RE.test(line)) {
      ranges.push([offset, offset + line.length]);
    }
    offset += line.length + 1;
  }
  if (fenceMarker !== null) {
    // 被关闭的栅栏:打开器后的一切都是代码。
    ranges.push([fenceStart, content.length]);
  }
  return ranges;
}

/**
 * 从信件内容中去除所有已知的后端注入标记。
 *
 * 用于聊天导出路径，其中一个标记被泄露是隐私回归。 UI
 * 使路径应该继续使用QQlink
 * stripUploadedFilesTag } —— 它们通过单独的过滤器
 * 接收消息 ``hide_from_ui``, 并且更窄
 * 的功能避免将用户可能合法输入元讨论的内容剥去 e.g。
 * 模型关于它自己的 ``<memory>`` 系统。
 *
 * 代码意识像渲染器:被栅栏或缩入的代码块内的标记被保留，因此一
 * 个被粘贴 ``<project>`` / ``<documents>``
 * 代码块中的片段不会默地从输出的标记下被删除。
 */
export function stripInternalMarkers(content: string): string {
  const protectedRanges = protectedCodeRanges(content);
  if (protectedRanges.length === 0) {
    return content.replace(INTERNAL_MARKER_RE, "").trim();
  }
  return content
    .replace(INTERNAL_MARKER_RE, (match: string, ...args: unknown[]) => {
      const offset = args[args.length - 2] as number;
      const isProtected = protectedRanges.some(
        ([start, end]) => offset >= start && offset < end,
      );
      return isProtected ? match : "";
    })
    .trim();
}

// 上传上下文使用易读大小，例如 “<n> KB” 或 “<n
// > MB”。uploads_middleware.py::_format_file_entry
// 与 formatBytes
// 使用同一格式。解析后转回字节，以符合
// FileInMessage.size 的单位要求，保留标签的正确显示。
function parseHumanReadableSize(raw: string): number {
  const match = /([\d.]+)\s*(B|KB|MB|GB|TB)?/i.exec(raw.trim());
  if (!match) return 0;
  const value = parseFloat(match[1] ?? "");
  if (!Number.isFinite(value)) return 0;
  const multipliers: Record<string, number> = {
    B: 1,
    KB: 1024,
    MB: 1024 ** 2,
    GB: 1024 ** 3,
    TB: 1024 ** 4,
  };
  const unit = (match[2] ?? "B").toUpperCase();
  return Math.round(value * (multipliers[unit] ?? 1));
}

export function parseUploadedFiles(content: string): FileInMessage[] {
  // 匹配上传上下文块。 < current_uploads > 是哪些内容
  // UploadsMiddleware 发送 #4174; < uploaded_files
  // > 保存在只显示后与前- #4174 历史#4212相容的上传上。
  const uploadedFilesRegex =
    /<(current_uploads|uploaded_files)>([\s\S]*?)<\/\1>/;
  // eslint-disable-next-line @typescript-eslint/prefer-regexp-exec
  const match = content.match(uploadedFilesRegex);

  if (!match) {
    return [];
  }

  const uploadedFilesContent = match[2];

  // 检查是否为"还没有上传文件".
  if (uploadedFilesContent?.includes("No files have been uploaded yet.")) {
    return [];
  }

  // 检查后端是否报告此信件中没有上传新文件
  if (uploadedFilesContent?.includes("(empty)")) {
    return [];
  }

  // 解析文件列表格式: - 文件名( 大小)\n 路
  // 径: /path/to/file 文件名本身可能
  // 包含括号 e.g. “ pg”, 因此大小组以后
  // 端的“ ( < 数字 > <unit>)” 来定
  // 位， 而不是在第一个“ () ” 时停止文件名。
  const fileRegex =
    /- (.+)\s*\(([\d.]+\s*(?:B|KB|MB|GB|TB))\)\s*\n\s*Path:\s*([^\n]+)/gi;
  const files: FileInMessage[] = [];
  let fileMatch;

  while ((fileMatch = fileRegex.exec(uploadedFilesContent ?? "")) !== null) {
    files.push({
      filename: fileMatch[1].trim(),
      size: parseHumanReadableSize(fileMatch[2]),
      path: fileMatch[3].trim(),
    });
  }

  return files;
}
