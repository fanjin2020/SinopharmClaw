import Papa from "papaparse";

import {
  DELIMITED_COLUMN_LIMIT,
  DELIMITED_RECORD_LIMIT,
  type DelimitedPreviewInput,
  type DelimitedPreviewResult,
} from "./delimited-preview-types";

export type { DelimitedPreviewResult } from "./delimited-preview-types";

/** 在引用字段外找到第一个记录分隔符，甚至可以在前缀中找到。 */
function detectRecordNewline(content: string, delimiter: string) {
  let quoted = false;
  let fieldStart = true;
  for (let index = 0; index < content.length; index++) {
    const char = content[index];
    if (quoted) {
      if (char === '"') {
        if (content[index + 1] === '"') index++;
        else quoted = false;
      }
      continue;
    }
    if (char === '"' && fieldStart) quoted = true;
    else if (char === "\r") return content[index + 1] === "\n" ? "\r\n" : "\r";
    else if (char === "\n") return "\n";
    fieldStart = char === delimiter;
  }
  // 没有完整的记录分隔符:爸爸仍然验证引文，在输
  // 入被截断时，呼叫符会丢掉一个未完成的终端记录。
  return "\n";
}

/** 仅分析已装入的有界样本。 运行在工作人中。 */
export function parseDelimitedPreview({
  content,
  delimiter,
  truncated,
}: DelimitedPreviewInput): DelimitedPreviewResult {
  // 帕帕条 BOM 也一样。 条在这里划出，光标和长度使用相同的坐标。
  let input = content.startsWith("\uFEFF") ? content.slice(1) : content;
  // 爸爸的自动探测器可以计算一个未完成被引用字段内的CR.
  const newline = detectRecordNewline(input, delimiter);
  // 范围可能结束一半 CRLF。没有 LF爸爸会照
  // 顾我 CR 在关闭引号后作为错误的语法。 保
  // 存终端记录不全， 因此通常的前缀处理会丢弃它。
  if (truncated && newline !== "\r" && input.endsWith("\r")) {
    input = input.slice(0, -1);
  }
  const result: DelimitedPreviewResult = {
    rows: [],
    columnCount: 0,
    limited: truncated,
    unevenRows: false,
  };
  let cursor = 0;
  let firstWidth: number | undefined;
  Papa.parse<string[]>(input, {
    delimiter,
    newline,
    header: false,
    dynamicTyping: false,
    skipEmptyLines: false,
    worker: false,
    download: false,
    step(record, parser) {
      const nextCursor = record.meta.cursor;
      const terminal = nextCursor === input.length;
      const incompleteQuotes =
        record.errors.length > 0 &&
        record.errors.every((error) => error.code === "MissingQuotes");
      if (record.errors.length > 0) {
        if (truncated && terminal && incompleteQuotes) {
          parser.abort();
          return;
        }
        throw new Error("Invalid delimited file syntax");
      }
      // 爸爸在跟踪记录分隔符后发出一行 EOF 空行。它
      // 的光标不会前进。实际空白记录会消耗它们的分隔符。
      if (nextCursor === cursor) return;
      cursor = nextCursor;
      if (truncated && terminal && !input.endsWith(record.meta.linebreak))
        return;
      const width = record.data.length;
      firstWidth ??= width;
      result.unevenRows ||= width !== firstWidth;
      result.columnCount = Math.max(result.columnCount, width);
      result.rows.push(record.data.slice(0, DELIMITED_COLUMN_LIMIT));
      if (result.rows.length === DELIMITED_RECORD_LIMIT) {
        result.limited ||= cursor < input.length;
        parser.abort();
      }
    },
  });
  return result;
}
