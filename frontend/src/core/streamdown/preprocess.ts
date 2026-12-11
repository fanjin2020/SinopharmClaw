import { INTERNAL_MARKER_TAGS } from "@/core/messages/utils";
import {
  FENCE_MARKER_RE,
  INDENTED_CODE_RE,
  isClosingFence,
} from "@/core/streamdown/fences";

import { normalizeMermaidMarkdown } from "./mermaid";

const MERMAID_BLOCK_HINT_RE = /mermaid/i;

// 标记的块引号符(被Stream down
// 用来将内容分解为可记忆的块)每嵌入层一次
// 重现，并溢出约2000个层的调用堆栈，以错
// 误页取代整个聊天路径。 100个层远超任
// 何合法内容，同时将宽差保持在相撞阈值下。
const MAX_BLOCKQUOTE_DEPTH = 100;
const DEEP_BLOCKQUOTE_HINT_RE = new RegExp(
  `^(?:[ \\t]*>){${MAX_BLOCKQUOTE_DEPTH + 1}}`,
  "m",
);
// 只有最多3个领先的空格才能启动块引出;4+(或标
// 签)是一个缩入的代码块，其中">"运行为文字内容。
const BLOCKQUOTE_PREFIX_RE = /^ {0,3}(?:[ \t]*>)+/;
const CODE_FENCE_RE = /^ {0,3}(?:```|~~~)/;

// 标记列表的符号符也重复一次每个嵌入层(列表 - >
// blockTokens - > 列表 - >...). 在更紧的浏览器堆
// 栈中，一个深嵌入层的列表在渲染过程中会溢出并从Streatown
// 的法程 useMemo 中抛出"最大调用堆栈大小"(见问题#
// 3393);在更大的堆栈上，相同的输入会四分五等地，并排出堆栈。
// 需要至少~2一列缩入，所以将正白空间封入
// 200列，将有效巢穴绑入100等高度——远远
// 超出任何合法内容，同时保持标记的安全。任何
// 缩入此段的都是病态巢穴，而不是道具或密码。
const MAX_LIST_INDENT = 200;
const DEEP_INDENT_HINT_RE = new RegExp(`^[ \\t]{${MAX_LIST_INDENT + 1},}`, "m");

export function capBlockquoteNesting(markdown: string): string {
  if (!DEEP_BLOCKQUOTE_HINT_RE.test(markdown)) {
    return markdown;
  }

  let insideFence = false;
  return markdown
    .split("\n")
    .map((line) => {
      if (CODE_FENCE_RE.test(line)) {
        insideFence = !insideFence;
        return line;
      }
      // ">"在被围或缩的代码块内运行是文字文字，
      // 而不是筑巢——重写会无声地腐蚀代码内容。
      if (insideFence || INDENTED_CODE_RE.test(line)) {
        return line;
      }
      const match = BLOCKQUOTE_PREFIX_RE.exec(line);
      if (!match) {
        return line;
      }
      const prefix = match[0];
      let depth = 0;
      for (let i = 0; i < prefix.length; i++) {
        if (prefix[i] === ">") {
          depth += 1;
          if (depth > MAX_BLOCKQUOTE_DEPTH) {
            return line.slice(0, i) + line.slice(prefix.length);
          }
        }
      }
      return line;
    })
    .join("\n");
}

export function capListNesting(markdown: string): string {
  if (!DEEP_INDENT_HINT_RE.test(markdown)) {
    return markdown;
  }

  let insideFence = false;
  return markdown
    .split("\n")
    .map((line) => {
      if (CODE_FENCE_RE.test(line)) {
        insideFence = !insideFence;
        return line;
      }
      // 栅栏编码内的缩进是文字布局 ASCII
      // 艺术，被粘贴的源。崩溃会腐蚀已提供的块。
      if (insideFence) {
        return line;
      }
      const whitespace = /^[ \t]*/.exec(line)![0];
      if (whitespace.length <= MAX_LIST_INDENT) {
        return line;
      }
      return " ".repeat(MAX_LIST_INDENT) + line.slice(whitespace.length);
    })
    .join("\n");
}

// 覆盖每个能删除消息渲染的跑去的巢
// 穴构造， 然后再被标记看到内容。
export function capMarkdownNesting(markdown: string): string {
  return capListNesting(capBlockquoteNesting(markdown));
}

type MathDelimiter = {
  close: "\\)" | "\\]";
  replacement: "$" | "$$";
};

type DelimiterState = {
  openBlock: MathDelimiter | null;
  inlineCodeDelimiterLength: number | null;
};

function consumeBacktickRun(line: string, index: number): number {
  let runLength = 0;
  while (line[index + runLength] === "`") {
    runLength += 1;
  }
  return runLength;
}

function convertLatexDelimitersInLine(
  line: string,
  state: DelimiterState,
): { line: string; state: DelimiterState } {
  let result = "";
  let i = 0;
  let inlineCodeDelimiterLength = state.inlineCodeDelimiterLength;
  let currentBlock = state.openBlock;

  while (i < line.length) {
    if (line[i] === "`") {
      const runLength = consumeBacktickRun(line, i);
      result += line.slice(i, i + runLength);
      if (!currentBlock) {
        if (inlineCodeDelimiterLength === null) {
          inlineCodeDelimiterLength = runLength;
        } else if (runLength === inlineCodeDelimiterLength) {
          inlineCodeDelimiterLength = null;
        }
      }
      i += runLength;
      continue;
    }

    const two = line.slice(i, i + 2);
    const inInlineCode = inlineCodeDelimiterLength !== null;

    // 康苏梅作为一个单位逃脱了反弹—— `\\` 从未是
    // 数学分隔符的一部分，所以跳过两个字符以避免第二个
    // `\` 被错误地配置以下 `(` 或减减 `[`.
    if (two === "\\\\" && !inInlineCode) {
      result += two;
      i += 2;
      continue;
    }

    // 关闭打开的数学块
    if (!inInlineCode && currentBlock?.close === two) {
      result += currentBlock.replacement;
      currentBlock = null;
      i += 2;
      continue;
    }

    // 打开新的数学块
    if (!inInlineCode && !currentBlock && (two === "\\(" || two === "\\[")) {
      const isDisplay = two === "\\[";
      currentBlock = {
        close: isDisplay ? "\\]" : "\\)",
        replacement: isDisplay ? "$$" : "$",
      };
      result += currentBlock.replacement;
      i += 2;
      continue;
    }

    result += line[i];
    i += 1;
  }

  return {
    line: result,
    state: { openBlock: currentBlock, inlineCodeDelimiterLength },
  };
}

/**
 * 使常用的 LLM LaTeX 标注符号规范化。
 *
 * 注释-math 识别 `$...$` 和 `$$...$$`,
 * 但许多模型输出 `\(...\)` 和
 * `\[...\]`. 转换这些被栅栏/缩放代码之外的分界
 * 线，这样 KaTeX 就可以在不腐蚀代码块的情况下使等
 * 式变出。转换是跨行状态的，因为显示数学通常跨越多行:
 *
 *   \[
 *   ...
 *   \]
 */
export function normalizeLatexMathDelimiters(markdown: string): string {
  if (!/[\\][([\])]/.test(markdown)) {
    return markdown;
  }

  let insideFence = false;
  let mathState: DelimiterState = {
    openBlock: null,
    inlineCodeDelimiterLength: null,
  };

  return markdown
    .split("\n")
    .map((line) => {
      if (CODE_FENCE_RE.test(line) && !mathState.openBlock) {
        insideFence = !insideFence;
        return line;
      }
      if (
        insideFence ||
        (INDENTED_CODE_RE.test(line) && !mathState.openBlock)
      ) {
        return line;
      }
      const converted = convertLatexDelimitersInLine(line, mathState);
      mathState = converted.state;
      return converted.line;
    })
    .join("\n");
}

function hasUnescapedTexComment(line: string): boolean {
  for (let i = 0; i < line.length; i++) {
    if (line[i] !== "%") {
      continue;
    }

    let backslashCount = 0;
    for (let j = i - 1; j >= 0 && line[j] === "\\"; j--) {
      backslashCount += 1;
    }

    if (backslashCount % 2 === 0) {
      return true;
    }
  }

  return false;
}

function flattenDisplayMathBody(lines: string[]): string[] {
  if (lines.some(hasUnescapedTexComment)) {
    return lines;
  }

  return [lines.map((line) => line.trim()).join(" ")];
}

/**
 * 保持完整的显示- math块原子化用于 Straw down。
 *
 * 向下冲出先将Markdown拆分成有标记的成像块，然后在每
 * 个块上运行反应-markdown. 多行 `$$... $$`
 * 可以在评论-math看到相匹配的分界线之前被分解，特
 * 别是在长号回放中。 将内容在开口和收尾之间收缩 `$$`
 * 保留了 LaTeX 语义(视线分解仍然来自 `\\` ),
 * `aligned`, `matrix`, `cases` 等)
 * 同时为Streamdown分机保留了显示-math块原子。
 */
export function compactDisplayMathBlocks(markdown: string): string {
  if (!markdown.includes("$$")) {
    return markdown;
  }

  const output: string[] = [];
  let insideFence = false;
  let mathLines: string[] | null = null;

  for (const line of markdown.split("\n")) {
    if (CODE_FENCE_RE.test(line) && mathLines === null) {
      insideFence = !insideFence;
      output.push(line);
      continue;
    }

    if (insideFence || (INDENTED_CODE_RE.test(line) && mathLines === null)) {
      output.push(line);
      continue;
    }

    if (line.trim() === "$$") {
      if (mathLines === null) {
        mathLines = [];
      } else {
        const flattenedMathLines = flattenDisplayMathBody(mathLines);
        output.push("$$", ...flattenedMathLines, "$$");
        mathLines = null;
      }
      continue;
    }

    if (mathLines !== null) {
      mathLines.push(line);
      continue;
    }

    output.push(line);
  }

  if (mathLines !== null) {
    output.push("$$", ...mathLines);
  }

  return output.join("\n");
}

export function normalizeStreamdownMathMarkdown(markdown: string): string {
  return compactDisplayMathBlocks(normalizeLatexMathDelimiters(markdown));
}

// 匹配任何开口，关闭，或自闭的内部标记标记的正则。
// e.g. < 记忆 >, /memory >, < 记忆atr="x", "memory/"
const _INTERNAL_TAG_RE = new RegExp(
  `</?(?:${INTERNAL_MARKER_TAGS.join("|")})(?:\\s[^>]*)?/?>`,
  "g",
);

// 匹配被栅栏设置的代码块(3+后接或平板)的起/终起的正则ex.
// 抓取标记字符串，这样我们就可以比较字符和长度。

/**
 * 脱去从被标记下的内容中泄露出系统内部 HTML 标记。
 *
 * 后端插入的标记， 如 ``<memory>…</memory>`` 偶尔
 * 可以到达 UI 出纳器(e.g时 ``hide_from_ui`` 提醒
 * 通过过滤器泄露). React's DOM 渲染器日志“ 未知标签” 控
 * 制台错误， 未知 HTML 元素。 此函数在保留内在内容的同时会去除标记。
 * 与 QQlink 不同。 stripInternalMarkers进
 * ``utils.ts``,它去除整个块。
 *
 * 代码意识:被围的代码块 ````` ````` 和
 * 缩入的代码块(4-空格缩入)内部的标记未被触及，
 * 因此用户所写的关于记忆系统的元讨论没有默默地剥离。
 *
 * 栅栏跟踪是标记-意识(跟踪开口字符并跑长),这样包含较
 * 短回转跑的被打出栅栏的平板块，或者包含3回转跑的4回转
 * 栅栏块不会过早地关闭栅栏。 带信息串的栅栏线也永远不会关
 * 闭，所以一个 `` ``` 蟒蛇
 * `` line inside a plain ``` 栅栏会保留样本代码。
 */
export function stripLeakedSystemTags(markdown: string): string {
  const lines = markdown.split("\n");
  let fenceMarker: string | null = null;

  return lines
    .map((line) => {
      const fenceMatch = FENCE_MARKER_RE.exec(line);
      if (fenceMatch) {
        const marker = fenceMatch[1]!;
        if (fenceMarker === null) {
          // 打开一个有栅栏的代码块
          fenceMarker = marker;
        } else if (isClosingFence(line, fenceMarker)) {
          // 关闭栅栏: 相同的字符， 至少要长， 没有信息字符串
          fenceMarker = null;
        }
        // 否则:不同围栏类型或较短的围栏内跑 e.g.
        // ``` inside ~~~~, or `` )——留在围栏内。
        return line;
      }
      if (fenceMarker !== null || INDENTED_CODE_RE.test(line)) {
        return line;
      }
      return line.replace(_INTERNAL_TAG_RE, "");
    })
    .join("\n");
}

export function preprocessStreamdownMarkdown(markdown: string): string {
  if (!MERMAID_BLOCK_HINT_RE.test(markdown) || !markdown.includes("-.->")) {
    return markdown;
  }

  return normalizeMermaidMarkdown(markdown);
}
