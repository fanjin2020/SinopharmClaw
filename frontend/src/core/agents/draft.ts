export interface AgentDraft {
  display_name: string;
  description: string;
  soul: string;
}

function parseAgentDraft(payload: string): AgentDraft | null {
  try {
    // 兼容模型输出的字符串内换行和对象尾逗号，再按 JSON 和字段规则校验。
    const normalized = payload.replace(
      /"(?:[^"\\]|\\[\s\S])*"|,(?=\s*})/g,
      (token) =>
        token === ","
          ? ""
          : token.replace(/[\r\n\t]/g, (character) =>
              JSON.stringify(character).slice(1, -1),
            ),
    );
    const value: unknown = JSON.parse(normalized);
    if (
      !value ||
      typeof value !== "object" ||
      Object.keys(value).length !== 3
    ) {
      return null;
    }
    const { display_name, description, soul } = value as Record<
      string,
      unknown
    >;
    if (
      typeof display_name !== "string" ||
      typeof description !== "string" ||
      typeof soul !== "string"
    ) {
      return null;
    }
    const name = display_name.trim();
    // 与网关保持同样的名称长度和可见字符要求，支持中文和其他文字。
    if (
      [...name].length > 100 ||
      /[\p{Cc}\u00ad\u061c\u200b\u200e-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/u.test(
        name,
      ) ||
      !/[^\p{C}\p{M}\p{Z}]/u.test(name) ||
      !description.trim() ||
      !soul.trim()
    ) {
      return null;
    }
    return {
      display_name: name,
      description: description.trim(),
      soul: soul.trim(),
    };
  } catch {
    return null;
  }
}

export function readAgentDraftMessage(message: string): {
  text: string;
  draft: AgentDraft | null;
  hasDraftBlock: boolean;
} {
  if (message.trimStart().startsWith("{")) {
    const plainDraft = parseAgentDraft(message);
    if (plainDraft) return { text: "", draft: plainDraft, hasDraftBlock: true };
  }

  let draft: AgentDraft | null = null;
  let hasDraftBlock = false;

  // 流式输出尚未闭合的草稿只用于隐藏传输格式，不能确认创建。
  const text = message.replace(
    /^[ \t]{0,3}```(agent-draft|json)[ \t]*\r?\n([\s\S]*?)(^[ \t]{0,3}```[ \t]*(?:\r?\n|$)|(?![\s\S]))/gim,
    (block: string, language: string, payload: string, closing: string) => {
      const parsed = closing ? parseAgentDraft(payload) : null;
      if (language.toLowerCase() === "json" && !parsed) {
        return block;
      }
      hasDraftBlock = true;
      draft = parsed;
      return "";
    },
  );
  return { text: text.trim(), draft, hasDraftBlock };
}
