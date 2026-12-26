// 协调已确认历史、流式事件与本地消息的显示顺序。

import type { Message } from "@langchain/langgraph-sdk";
import { useCallback, useEffect, useRef } from "react";

import { useCommittedRef } from "@/core/use-committed-value";
import { useScopedState } from "@/core/use-scoped-state";

import { getMessageRunId } from "../messages/run-duration";
import {
  extractContentFromMessage,
  hasToolCalls,
  isHiddenFromUIMessage,
} from "../messages/utils";

import {
  dedupeMessagesByIdentity,
  insertByTrustedSeq,
  isValidMessageSeq,
  MESSAGE_SEQ_KEY,
  mergeMessages,
  messageIdentity,
  trustedMessageSeq,
} from "./message-order";
import type { RunMessage } from "./types";

// 稳定身份表示"没有乐观消息",所以下面的合并
// 消息备忘录不会被每个渲染上的新空阵列所失效。
export const EMPTY_MESSAGES: Message[] = [];
export const EMPTY_MESSAGE_IDENTITIES: readonly string[] = [];
const EMPTY_MESSAGE_IDENTITIES_SET: ReadonlySet<string> = new Set<string>();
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

export function isNonEmptyString(value: string | undefined): value is string {
  return typeof value === "string" && value.length > 0;
}

const SUMMARIZATION_MIDDLEWARE_UPDATE_KEYS = new Set([
  "SummarizationMiddleware.before_model",
  "DeerFlowSummarizationMiddleware.before_model",
  "SinopharmSummarizationMiddleware.before_model",
]);

export function maxMessageSeq(messages: Message[]): number | undefined {
  let maxSeq: number | undefined;
  for (const message of messages) {
    const seq = trustedMessageSeq(message);
    if (seq !== undefined && (maxSeq === undefined || seq > maxSeq)) {
      maxSeq = seq;
    }
  }
  return maxSeq;
}

export function getConfirmedPreSubmitHistoryIdentities(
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

export function findMessageRunIdByIdentity(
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

export function dedupeRunMessagesByIdentity(
  messages: RunMessage[],
): RunMessage[] {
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
  // 提交时已记录本轮用户消息的精确标识，恢复回复时只以该消息为起点，避免串到相邻轮次。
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
    // 兼容未保存本轮消息标识的旧调用方，结合上下文查找回复起点。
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
    // 身份不明的信息被故意跳过:如果没有稳定的特征，它们就不能与历史相匹配来排出或去除， 所以叠加它们就有可能永久重复。 扫描历史会在运行日志被写回并翻出页面后浮出水面。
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
 * 独立于桥接候选人保留完整的检查点-相对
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

export function getMessagesAfterBaseline(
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
 * 立即写回， 否则会为剩余间隔排出一个精确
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
  // `null` 表示"没有快照属于当前流":活的阵列被还原到最前沿的写回地，所以从更早流留下的快照永远无法被刷取。 这个悬钩活会话开关(聊天页故意避免再挂载，参见其 `onStart`
  // 评论),所以保留快照否则会是另一个会话的信息。
  const [snapshot, setSnapshot] = useScopedState<Message[] | null>(
    isStreaming,
    isStreaming ? messages : null,
  );
  const latestRef = useCommittedRef(messages);
  // 钟表:一时钟步(NTP, 睡眠/ 醒悟) 之间， 否则会被添加到所剩的间隔中， 并拖住跳跃长度的写回。 - 无穷表示"从未被写回", 因此溪流的第一次更新总是取出前锋。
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
  }, [latestRef, setSnapshot]);

  const clearPendingFlush = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!isStreaming) {
      clearPendingFlush();
      // 放下写回基线， 使主边线是每条流而不是每条钩子实例: 在前一条线的间隔内开始的跑不能推迟。 丢出快照会花费每条流尾一个渲染， 如果快照被同步而无内容读取， 则每条闲置消息会改变一条。
      lastFlushRef.current = Number.NEGATIVE_INFINITY;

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
        // 重读时钟:计时器在负载下迟发火， 下个间隔必须从真正的写回开始。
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
