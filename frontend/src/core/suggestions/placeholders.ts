/**
 * 匹配已知建议模板占位符的正则x。
 *
 * 这些是i18n locale文件 e.g 所定义的建议即时模板
 * 中所使用的精确占位符符。 zh-CN.ts, en-US.ts.
 *
 * 当模板中添加了新的占位符时， 更新此模式。
 */
export const SUGGESTION_TEMPLATE_PLACEHOLDER_PATTERN =
  /\[(?:主题|来源|topic|source)\]/i;

/**
 * 在给定文本中找到一个未替换的建议模板占位符。
 *
 * 如果找到占位符，返回其起始/结束字符索引，如果
 * 文本中没有已知占位符符号，则返回 `null`。
 */
export function findSuggestionTemplatePlaceholder(
  text: string,
): { start: number; end: number } | null {
  const match = SUGGESTION_TEMPLATE_PLACEHOLDER_PATTERN.exec(text);
  if (!match) {
    return null;
  }

  return {
    start: match.index,
    end: match.index + match[0].length,
  };
}
