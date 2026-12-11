export const TOOL_PREVIEW_LIMIT = 12_000;
const MAX_NODES = TOOL_PREVIEW_LIMIT;
const MAX_DEPTH = 6;

// UTF -16限制不得将半个代对留在可见前缀。
function textPrefix(text: string, length: number): string {
  let end = Math.min(text.length, Math.max(0, length));
  if (
    end > 0 &&
    end < text.length &&
    text.charCodeAt(end - 1) >= 0xd800 &&
    text.charCodeAt(end - 1) <= 0xdbff &&
    text.charCodeAt(end) >= 0xdc00 &&
    text.charCodeAt(end) <= 0xdfff
  )
    end--;
  return text.slice(0, end);
}

/** 将有完整空间 JSON 个)的已绑定预览进行序列化。 */
export function formatToolDetail(value: unknown): {
  text: string;
  truncated: boolean;
} {
  let truncated = false;
  let nodes = 0;
  let budgetCollapses = 0;
  let generatedMarkers = 0;
  const seen = new WeakSet<object>();
  const marker = (budgetCollapsed = false) => {
    truncated = true;
    generatedMarkers++;
    if (budgetCollapsed) budgetCollapses++;
    return JSON.stringify("…");
  };
  const quote = (text: string, budget: number): string => {
    // 出逃前先绑定输入。出逃可以扩展出每个字符。
    const candidate = JSON.stringify(textPrefix(text, budget));
    if (text.length <= budget && candidate.length <= budget) return candidate;
    truncated = true;
    let low = 0;
    let high = Math.min(text.length, budget);
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      if (JSON.stringify(textPrefix(text, middle) + "…").length <= budget)
        low = middle;
      else high = middle - 1;
    }
    const prefix = textPrefix(text, low);
    if (prefix === "") return marker(true);
    return JSON.stringify(prefix + "…");
  };
  const visit = (item: unknown, depth: number, budget: number): string => {
    if (++nodes > MAX_NODES || depth > MAX_DEPTH) return marker();
    if (typeof item === "string") return quote(item, budget);
    if (
      item === null ||
      typeof item === "boolean" ||
      typeof item === "number"
    ) {
      const token = JSON.stringify(item);
      return token.length <= budget ? token : marker(true);
    }
    if (typeof item === "bigint") return quote(item.toString(), budget);
    if (typeof item !== "object") return quote(typeof item, budget);
    if (seen.has(item)) return marker();
    const array = Array.isArray(item);
    const indent = "  ".repeat(depth + 1);
    const closing = "\n" + "  ".repeat(depth) + (array ? "]" : "}");
    const notice = array ? '"…"' : '"…": "…"';
    // 保留关闭分界线和可能的最后一分分界线。
    const reserve = closing.length + 2 + indent.length + notice.length;
    if (budget < 1 + reserve) return marker(true);
    seen.add(item);
    let output = array ? "[" : "{";
    let count = 0;
    let hasEllipsis = false;
    let tailMarkerEnd: number | undefined;
    const append = (entry: string, generated: boolean) => {
      output += entry;
      // 记住一个完整的入门边界， 绝不是字符预算的切入。
      // 真正的后期值可以澄清它，所以中间数组指数保持不变。
      if (array && generated) tailMarkerEnd ??= output.length;
      else tailMarkerEnd = undefined;
    };
    for (const key in item) {
      if (!Object.prototype.hasOwnProperty.call(item, key)) continue;
      const prefix = (count ? ",\n" : "\n") + indent;
      const available = budget - output.length - prefix.length - reserve;
      // 永远不要缩短一个属性名称，包括其 JSON 出逃序列。
      const encodedKey = array
        ? ""
        : key.length <= available
          ? JSON.stringify(key) + ": "
          : null;
      if (
        nodes >= MAX_NODES ||
        encodedKey === null ||
        available - encodedKey.length < 3
      ) {
        truncated = true;
        if (array || !hasEllipsis) append(prefix + notice, true);
        break;
      }
      const descriptor = Object.getOwnPropertyDescriptor(item, key);
      const previousBudgetCollapses = budgetCollapses;
      const previousGeneratedMarkers = generatedMarkers;
      const child =
        descriptor && "value" in descriptor
          ? visit(descriptor.value, depth + 1, available - encodedKey.length)
          : marker();
      // 只有耗尽的空间结束阵列。循环/ 存取器/ 深度限
      // 制不能隐藏后继的兄弟姐妹， 字面椭圆是普通数据。
      if (
        array &&
        budgetCollapses > previousBudgetCollapses &&
        child === notice
      ) {
        append(prefix + notice, true);
        break;
      }
      append(
        prefix + encodedKey + child,
        generatedMarkers > previousGeneratedMarkers && child === notice,
      );
      count++;
      if (key === "…") hasEllipsis = true;
    }
    seen.delete(item);
    if (tailMarkerEnd !== undefined) output = output.slice(0, tailMarkerEnd);
    return output + (output.length === 1 ? (array ? "]" : "}") : closing);
  };
  // 保存工具文本 palive: JSON.parse 能够绕行 ID,
  // 丢出重复的密钥并更改引用的字符串。 结构化的值已经被 SDK 解码。
  if (typeof value === "string") {
    truncated = value.length > TOOL_PREVIEW_LIMIT;
    return {
      text: truncated ? textPrefix(value, TOOL_PREVIEW_LIMIT - 1) + "…" : value,
      truncated,
    };
  }
  const text = visit(value, 0, TOOL_PREVIEW_LIMIT);
  return { text, truncated };
}
