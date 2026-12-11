// 转换器输出可以从空白行开始， CommonMark 在
// ATX 标题前最多允许三字空格。 不要将代码缩进标题中。
export function extractTitleFromMarkdown(markdown: string) {
  const firstLine = markdown.split("\n").find((line) => line.trim() !== "");
  if (firstLine === undefined) {
    return undefined;
  }
  const headingPrefix = /^ {0,3}#[ \t]/.exec(firstLine);
  if (!headingPrefix) {
    return undefined;
  }
  const title = firstLine.slice(headingPrefix[0].length);
  // 倒扫描一次: 白空搜索 regex 可以四向返回长取标题
  // 的四向。 只有 ASCII 空格/ 拖网可以跟随收尾散列。
  let end = title.endsWith("\r") ? title.length - 1 : title.length;
  while (end > 0 && (title[end - 1] === " " || title[end - 1] === "\t")) {
    end--;
  }
  let hashStart = end;
  while (hashStart > 0 && title[hashStart - 1] === "#") {
    hashStart--;
  }
  if (
    hashStart < end &&
    (hashStart === 0 ||
      title[hashStart - 1] === " " ||
      title[hashStart - 1] === "\t")
  ) {
    return title.slice(0, hashStart).trim() || undefined;
  }
  return title.trim() || undefined;
}
