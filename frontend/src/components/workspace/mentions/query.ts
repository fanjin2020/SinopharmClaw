import { inlineReferences } from "./inline-references";

export type MentionQuery = { start: number; end: number; query: string };

/** 只有独立 @ 在护身符打开取取器， 从来没有电子邮件或 URL. */
export function getMentionQuery(
  text: string,
  caret: number,
): MentionQuery | null {
  if (caret < 0 || caret > text.length) return null;
  const before = text.slice(0, caret);
  const match = /(?:^|[\s（(，,。:：])@([^\s@/\\]*)$/u.exec(before);
  if (!match) return null;
  const query = match[1] ?? "";
  const start = caret - query.length - 1;
  if (
    inlineReferences(text).some((ref) => start >= ref.start && start < ref.end)
  )
    return null;
  return { start, end: caret, query };
}
