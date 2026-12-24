/**
 * 信任合并聊天消息视图的命令。
 *
 * 身份正常化后，有两个独立的事实，分别追踪:
 *
 * - 最新的可见内容: 现场副本刷新历史副本，
 *   但隐藏的检查点控制消息从未覆盖可见用户转折;
 * - 信任位置: 由当前会话的种子 REST 或服务器所标记的状
 *   态/ 活框所盖的无效 `deerflow_seq`。 只
 *   有正安全整数才符合条件。 缺失或无效值从未覆盖已知的值，
 *   和一个身份的几个可信值会与最早的种子位置( mirroring
 *   后端 `get_message_seqs` ) 相汇
 *   最早的世相胜则。
 *
 * 排序使用每个身份的骨架，其中包含一个可信任的后
 * 继，按位置排序，并且将片段编织，而不与前作完全
 * 相同: 内部片段顺序保留下来，一个片段在下个锚之
 * 前。 仅使用 Live 定位的条目在已装入的窗
 * 口中也会被锁定后继部分。 在该窗口前保存的前缀
 * 将新的步骤放入尾部。 冲突投机性的限制输给骨架。
 * `deerflow_seq` 是服务器拥有
 * 的显示元数据 —— 它从未被客户端写成检查点。
 *
 * 此模块纯度: no React, 无缓存，
 * 没有每行状态。 调用者范围输入当前会话，
 * 因此切换会话， 分支， 或重放不能继承位置。
 */
import type { Message } from "@langchain/langgraph-sdk";

import { getMessageRunId } from "../messages/run-duration";
import { isHiddenFromUIMessage } from "../messages/utils";
import { SKILL_USAGES_KEY } from "../skills/usage";

// 串-全局种子位置， 由后端连接到历史行和 `values` 框信
// 息中， 它已经坚持了。 镜像 MESSAGE_SEQ_KEY in
// `sinopharm/runtime/events/message_identity.py`.
export const MESSAGE_SEQ_KEY = "deerflow_seq";

const INJECTED_USER_MESSAGE_ID_SUFFIX = "__user";

export function messageIdentity(message: Message): string | undefined {
  if (
    "tool_call_id" in message &&
    typeof message.tool_call_id === "string" &&
    message.tool_call_id.length > 0
  ) {
    return `tool:${message.tool_call_id}`;
  }
  if (typeof message.id === "string" && message.id.length > 0) {
    // DynamicContextMiddleware 替换已提交的 HumanMessage隐藏着的 SystemMessage
    // (id=X) and the real HumanMessage(id=(单位:千美元))X__user).
    // 将这些人类复制件当作一个 UI 信息，因此，承诺的成品分类账
    // 不能保留X,而后一份检查点则不能保留X X__user 副本。
    const messageId =
      message.type === "human" &&
      message.id.endsWith(INJECTED_USER_MESSAGE_ID_SUFFIX)
        ? message.id.slice(0, -INJECTED_USER_MESSAGE_ID_SUFFIX.length) ||
          message.id
        : message.id;
    return `message:${messageId}`;
  }
  return undefined;
}

/** 下述只是可信赖的正安全整数。 */
export function isValidMessageSeq(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

/** 当消息带有一个值得信赖的线索时， 线条- 全球种子位置。 */
export function trustedMessageSeq(message: Message): number | undefined {
  const seq = message.additional_kwargs?.[MESSAGE_SEQ_KEY];
  return isValidMessageSeq(seq) ? seq : undefined;
}

export function dedupeMessagesByIdentity(messages: Message[]): Message[] {
  const lastIndexByIdentity = new Map<string, number>();
  const lastVisibleIndexByIdentity = new Map<string, number>();

  // 这是 UI - display dedupe 规则，而
  // 不是一般 LangChain 消息流合同。 与可见消息
  // 共享身份的隐藏消息会被作为此合并视图的控制消息。 携带
  // 独立追踪/任务语义的隐藏消息应当使用一个单独的id或自
  // 定义流/状态通道，而不要依赖消息 dedupe 保存。
  const preservedTurnDurations = new Map<string, number>();
  messages.forEach((message, index) => {
    const identity = messageIdentity(message);
    if (identity) {
      lastIndexByIdentity.set(identity, index);
      if (!isHiddenFromUIMessage(message)) {
        lastVisibleIndexByIdentity.set(identity, index);
      }
      if (message.additional_kwargs?.turn_duration !== undefined) {
        preservedTurnDurations.set(
          identity,
          message.additional_kwargs.turn_duration as number,
        );
      }
    }
  });

  return messages
    .filter((message, index) => {
      const identity = messageIdentity(message);
      if (!identity) {
        return true;
      }
      const visibleIndex = lastVisibleIndexByIdentity.get(identity);
      if (visibleIndex !== undefined) {
        return visibleIndex === index;
      }
      return lastIndexByIdentity.get(identity) === index;
    })
    .map((message) => {
      const identity = messageIdentity(message);
      if (
        identity &&
        preservedTurnDurations.has(identity) &&
        message.additional_kwargs?.turn_duration === undefined
      ) {
        return {
          ...message,
          additional_kwargs: {
            ...message.additional_kwargs,
            turn_duration: preservedTurnDurations.get(identity),
          },
        } as Message;
      }
      return message;
    });
}

/**
 * 将包含一个可信后继的信息插入到位置上已排列的列表中。
 * 没有可信后继的信息永远不会被移动到一个插入位置，
 * 以及一个* 插入后继位置超过每个已知位置的保留已建立尾
 * 巴的信息。 共享者 mergeMessages 的呼
 * 叫者将已保存的信息覆盖到犬科历史， 因此， 下继信息
 * 骨架总是比主播猜想高
 */
export function insertByTrustedSeq(
  base: Message[],
  positioned: Message[],
): Message[] {
  if (positioned.length === 0) {
    return base;
  }
  const sorted = [...positioned].sort(
    (left, right) =>
      (trustedMessageSeq(left) ?? Number.POSITIVE_INFINITY) -
      (trustedMessageSeq(right) ?? Number.POSITIVE_INFINITY),
  );
  const result: Message[] = [];
  let next = 0;
  for (const message of base) {
    const seq = trustedMessageSeq(message);
    if (seq !== undefined) {
      while (
        next < sorted.length &&
        (trustedMessageSeq(sorted[next]!) ?? Number.POSITIVE_INFINITY) < seq
      ) {
        result.push(sorted[next]!);
        next += 1;
      }
    }
    result.push(message);
  }
  while (next < sorted.length) {
    result.push(sorted[next]!);
    next += 1;
  }
  return result;
}

type PositionedMessage = {
  message: Message;
  // Tuple 排序键。 seq 位置的条目坐 [seq,
  // 0]; 其他所有锚定到位置相邻的( 见
  // mergeMessages )。 等键通过稳定键返回插入顺序， 它保
  // 持一个无seq 段的内部顺序， 而不需要额外的键间距。
  major: number;
  minor: number;
};

/**
 * 合并了克恩克历史，活检查点尾巴，
 * 以及乐观的信息，将一个显示列表。
 *
 * 步骤(设计第4.2节):
 * 1. 内容和位置按身份合并:最新的可见副本供
 *    应内容，最早的有效后续提供所信任的位置。
 * 2. 每个有可信任的后继身份都加入一个升起的骨架——覆盖了
 *    被装入窗口之前的行，其中的漏洞，后面的行，以及无共享
 *    身份大小写(这取代了旧的 canonicalMinSeq
 *    本地规则，无法放置出窗口-内部的漏洞: R4.
 * 3. 仅限直播的信息没有后续信息， 保留现有的主播编织:
 *    等待的片段会在其下一个共享或定位的锚之前进行。
 *    跟踪的片段会跟踪其最后一个仅限直播的定位锚， 除
 *    非该锚在已装入的窗口之前进行。 否则它会保留尾巴。
 *    其内相秩序未有动。
 * 4. 当一个投机锚和骨架有分歧时，骨架就获胜;
 *    固定的后继顺序永远不会被颠倒，以适应一个无主部分。
 *
 * 内容替换保持了可信任的订单元数据 R3:没有后缀
 * 的活版更新了文本，但继承了已知位置 run_id,
 * 并 turn_duration 而不是重置。
 *
 * 每个结构变化以 O(n log n) 运行: 身份查看是 Map/
 * Set, 而单个类型发生于每个合并快照， 而不是每个符号。
 */
export function mergeMessages(
  historyMessages: Message[],
  threadMessages: Message[],
  optimisticMessages: Message[],
): Message[] {
  // 1: 每一个身份信任的位置和值得保存的历史元数
  // 据。 最早的有效副本的后继版本获胜。 当没有
  // 可见副本时， 隐藏的控制副本只贡献一个位置，
  // 因此重键提醒永远无法拖曳可见用户转向自己的行。
  const visibleSeqByIdentity = new Map<string, number>();
  const anySeqByIdentity = new Map<string, number>();
  const savedTurnDurations = new Map<string, number>();
  const savedRunIds = new Map<string, string>();
  const savedSkillUsages = new Map<string, unknown[]>();
  const collectTrustedSeq = (message: Message) => {
    const identity = messageIdentity(message);
    if (!identity) {
      return;
    }
    const seq = trustedMessageSeq(message);
    if (seq === undefined) {
      return;
    }
    const known = anySeqByIdentity.get(identity);
    if (known === undefined || seq < known) {
      anySeqByIdentity.set(identity, seq);
    }
    if (!isHiddenFromUIMessage(message)) {
      const knownVisible = visibleSeqByIdentity.get(identity);
      if (knownVisible === undefined || seq < knownVisible) {
        visibleSeqByIdentity.set(identity, seq);
      }
    }
  };
  const trustedSeqOf = (identity: string | undefined) =>
    identity === undefined
      ? undefined
      : (visibleSeqByIdentity.get(identity) ?? anySeqByIdentity.get(identity));
  for (const message of historyMessages) {
    collectTrustedSeq(message);
    const identity = messageIdentity(message);
    const runId = getMessageRunId(message);
    if (identity && runId) {
      savedRunIds.set(identity, runId);
    }
    if (
      identity &&
      Array.isArray(message.additional_kwargs?.[SKILL_USAGES_KEY])
    ) {
      savedSkillUsages.set(
        identity,
        message.additional_kwargs[SKILL_USAGES_KEY],
      );
    }
    if (identity && message.additional_kwargs?.turn_duration !== undefined) {
      savedTurnDurations.set(
        identity,
        message.additional_kwargs.turn_duration as number,
      );
    }
  }
  for (const message of threadMessages) {
    collectTrustedSeq(message);
  }

  const canonical = dedupeMessagesByIdentity(historyMessages);
  const live = dedupeMessagesByIdentity(threadMessages);
  const canonicalByIdentity = new Map(
    canonical.flatMap((message) => {
      const identity = messageIdentity(message);
      return identity ? [[identity, message] as const] : [];
    }),
  );

  // 传出2:走活尾。 共享身份正在订购锚
  // 并可能取代犬科内容。 仅使用可信任的
  // 后缀的活后缀信息会加入骨架。 其余部分
  // 会累积为在下个共享锚之前编织的无块。
  const replacementByIdentity = new Map<string, Message>();
  const beforeAnchor = new Map<string, Message[]>();
  const skeletonLive: Message[] = [];
  let pending: Message[] = [];
  let trailingAnchorSeq: number | undefined;
  for (const message of live) {
    const identity = messageIdentity(message);
    const canonicalMessage = identity
      ? canonicalByIdentity.get(identity)
      : undefined;
    if (identity && canonicalMessage) {
      if (pending.length > 0) {
        beforeAnchor.set(identity, [
          ...(beforeAnchor.get(identity) ?? []),
          ...pending,
        ]);
      }
      pending = [];
      trailingAnchorSeq = undefined;
      // 隐藏检查点控制消息不能取代一个醒目的
      // 犬形用户转弯，而这种转弯恰好会重新使用
      // 其身份。在其他情况下，活的检查点副本
      // 会更新鲜，并且可以不移动它而替换历史。
      if (
        !isHiddenFromUIMessage(message) ||
        isHiddenFromUIMessage(canonicalMessage)
      ) {
        replacementByIdentity.set(identity, message);
      }
      continue;
    }
    if (identity && trustedSeqOf(identity) !== undefined) {
      // 定位的活性结果也支撑着其先前的步骤。
      beforeAnchor.set(identity, pending);
      pending = [];
      skeletonLive.push(message);
      trailingAnchorSeq = trustedSeqOf(identity);
      continue;
    }
    pending.push(message);
  }
  // 只有现场定位锚才能拉出后台阶入出缺口。
  // 在共享锚后，在尾巴前保留犬形源顺序。
  const trailingPending = pending;

  // 3: 位置犬目条目。 没有可信后继条
  // 目的犬目条目相对于先前的后继条目(或当
  // 还没有前继条目),仍保留在既定位置。
  const entries: PositionedMessage[] = [];
  let minorCounter = 0;
  let previousCanonicalSeq = 0;
  let firstCanonicalSeq = Number.POSITIVE_INFINITY;
  for (const message of canonical) {
    const identity = messageIdentity(message);
    const seq = trustedSeqOf(identity);
    let major: number;
    let minor: number;
    if (seq !== undefined) {
      major = seq;
      minor = 0;
      previousCanonicalSeq = seq;
      firstCanonicalSeq = Math.min(firstCanonicalSeq, seq);
    } else {
      major = previousCanonicalSeq;
      minor = ++minorCounter;
    }
    if (identity) {
      // 一种无色段已知在它之前的这种锚类。
      // 稳定分型保持了该分段的内部秩序。
      const segment = beforeAnchor.get(identity);
      if (segment) {
        for (const segmentMessage of segment) {
          entries.push({
            message: segmentMessage,
            major,
            minor: minor - 0.5,
          });
        }
      }
    }
    const replacement = identity
      ? replacementByIdentity.get(identity)
      : undefined;
    entries.push({ message: replacement ?? message, major, minor });
  }
  for (const message of skeletonLive) {
    const seq = trustedSeqOf(messageIdentity(message));
    if (seq !== undefined) {
      for (const segmentMessage of beforeAnchor.get(
        messageIdentity(message)!,
      ) ?? []) {
        entries.push({ message: segmentMessage, major: seq, minor: -0.5 });
      }
      entries.push({ message, major: seq, minor: 0 });
    }
  }
  // 被拯救的早期输入可能先于卸下的历史空白，而其
  // 追随者则属于新运行#4666。 将追随者放在尾
  // 部。在被装载的窗口内，在结果旁保持跟踪步骤。
  const trailingMajor =
    trailingAnchorSeq !== undefined && trailingAnchorSeq >= firstCanonicalSeq
      ? trailingAnchorSeq
      : Number.POSITIVE_INFINITY;
  for (const message of trailingPending) {
    entries.push({ message, major: trailingMajor, minor: 0.5 });
  }
  for (const message of optimisticMessages) {
    entries.push({
      message,
      major: Number.POSITIVE_INFINITY,
      minor: ++minorCounter,
    });
  }

  const ordered = entries
    .slice()
    .sort((left, right) => left.major - right.major || left.minor - right.minor)
    .map((entry) => entry.message);

  const merged = dedupeMessagesByIdentity(ordered);

  // 4: 重新接听信任的订单元数据，内容替换
  // 已放弃。缺失或无效的后缀绝不覆盖已知位置;
  // 其他项目 additional_kwargs, run_id,
  // 以及 turn_duration 中标内容的复制件，未加修改。
  return merged.map((message) => {
    const identity = messageIdentity(message);
    if (!identity) {
      return message;
    }
    const trustedSeq = trustedSeqOf(identity);
    const shouldRestoreSeq =
      trustedSeq !== undefined && trustedMessageSeq(message) !== trustedSeq;
    const shouldRestoreRunId =
      savedRunIds.has(identity) && !getMessageRunId(message);
    const shouldRestoreTurnDuration =
      savedTurnDurations.has(identity) &&
      message.additional_kwargs?.turn_duration === undefined;
    const shouldRestoreSkillUsages =
      savedSkillUsages.has(identity) &&
      message.additional_kwargs?.[SKILL_USAGES_KEY] === undefined;
    if (
      !shouldRestoreSeq &&
      !shouldRestoreRunId &&
      !shouldRestoreTurnDuration &&
      !shouldRestoreSkillUsages
    ) {
      return message;
    }
    return {
      ...message,
      ...(shouldRestoreRunId ? { run_id: savedRunIds.get(identity) } : {}),
      additional_kwargs: {
        ...message.additional_kwargs,
        ...(shouldRestoreSeq ? { [MESSAGE_SEQ_KEY]: trustedSeq } : {}),
        ...(shouldRestoreTurnDuration
          ? { turn_duration: savedTurnDurations.get(identity) }
          : {}),
        ...(shouldRestoreSkillUsages
          ? { [SKILL_USAGES_KEY]: savedSkillUsages.get(identity) }
          : {}),
      },
    } as Message;
  });
}
