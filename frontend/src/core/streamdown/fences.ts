/**
 * 栅栏和缩进码检测由渲染道 `streamdown/preprocess.ts`
 * 和导出洗涤道
 * `messages/utils.ts::stripInternalMarkers`
 * 共同使用。 保持无依赖性:两个消费者已经依靠对方的模块图，
 * 因此regexs生活在一个没有循环就可以导入的叶模块中。
 */
export const INDENTED_CODE_RE = /^(?: {4}|\t)/;

// 标记-意识:跟踪开口字符并跑出长度，因此
// 包含更短回转跑(或包含3回转运行的4回
// 转行区块)的平板围栏不会过早地关闭栅栏。
export const FENCE_MARKER_RE = /^ {0,3}(`{3,}|~{3,})/;

/**
 * 是否 `line` 关闭了由 `fence` 所打开的栅栏区块。
 *
 * 严格于赤裸的标记匹配:关闭的栅栏可能不会搭载信息串，因此
 * ``` ``` 蟒蛇 ``` is content of an outer ```
 * 栅栏而非其端。 每个栅栏消费者必须应用这个方法，否则
 * 块会提早结束，不管接下来是什么——在渲染道上漏出 ``<project>``
 * 块，出口道上真实的用户内容——都被当作出品人处理。
 */
export function isClosingFence(line: string, fence: string): boolean {
  const trimmedLine = line.trimEnd();
  const indentationLength = trimmedLine.length - trimmedLine.trimStart().length;
  const fenceMarker = trimmedLine.slice(indentationLength);
  const fenceChar = fence.charAt(0);

  if (indentationLength > 3 || !fenceMarker.startsWith(fenceChar)) {
    return false;
  }

  return (
    fenceMarker.length >= fence.length &&
    [...fenceMarker].every((char) => char === fenceChar)
  );
}
