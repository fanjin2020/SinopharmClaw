export const CONVERSATION_REFERENCES_KWARG = "conversation_references";

/** 连接到下一封信的用户的对话。 只显示数据。 */
export type ConversationReference = {
  threadId: string;
  title: string;
  /** 自定义智能体拥有源对话。为默认智能体而省略。 */
  agentName?: string;
};

type ConversationReferenceMetadata = {
  thread_id: string;
  title: string;
  agent_name?: string;
};

export type ConversationReferencesMetadata = {
  [CONVERSATION_REFERENCES_KWARG]: ConversationReferenceMetadata[];
};

function isObjectRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/**
 * 仅显示元数据存储在可见的人类信息上，这样记录可以显示哪
 * 些对话被附加。它没有给出任何内容:读取权限只来自运行请求
 * 语境 `conversation_references`,
 * 而网关在录取时会消耗这些内容，在聊天史上从未持续过。
 */
export function buildConversationReferenceMetadata(
  references: ConversationReference[],
): ConversationReferencesMetadata {
  return {
    [CONVERSATION_REFERENCES_KWARG]: references.map((reference) => ({
      thread_id: reference.threadId,
      title: reference.title,
      ...(reference.agentName ? { agent_name: reference.agentName } : {}),
    })),
  };
}

export function readConversationReferences(
  additionalKwargs: unknown,
): ConversationReference[] {
  if (!isObjectRecord(additionalKwargs)) {
    return [];
  }
  const raw = additionalKwargs[CONVERSATION_REFERENCES_KWARG];
  if (!Array.isArray(raw)) {
    return [];
  }
  const seen = new Set<string>();
  const references: ConversationReference[] = [];
  for (const entry of raw) {
    if (
      !isObjectRecord(entry) ||
      typeof entry.thread_id !== "string" ||
      entry.thread_id.length === 0 ||
      seen.has(entry.thread_id)
    ) {
      continue;
    }
    seen.add(entry.thread_id);
    const reference: ConversationReference = {
      threadId: entry.thread_id,
      title: typeof entry.title === "string" ? entry.title : "",
    };
    if (typeof entry.agent_name === "string" && entry.agent_name.length > 0) {
      reference.agentName = entry.agent_name;
    }
    references.push(reference);
  }
  return references;
}
