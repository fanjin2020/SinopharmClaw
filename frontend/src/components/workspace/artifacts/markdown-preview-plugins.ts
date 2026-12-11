import { type ClipboardSafeStreamdownProps } from "@/components/ai-elements/streamdown";
import {
  rehypeClobberFragments,
  rehypeSanitizeStep,
  rehypeScopedSlug,
  streamdownPlugins,
} from "@/core/streamdown";

const baseRehypePlugins = streamdownPlugins.rehypePlugins ?? [];

// 立即在 sanitize 步骤后插入范围化 sattle 插件: 它在故意
// sanitize 后运行( 因此它也将标题写入为原始) HTML 一次
// rehypeRaw 已经解析), PRESERVING 消毒剂 `user-content-`
// id pubber 前缀在其生成的锚上——见
// rehypeScopedSlug. rehypeKatex 都待在这里，这样就把计划消毒了
// 永远不要过滤 KaTeX 的可信输出。 如果未进
// 行消毒， 附加弹出插件会保持正常( 如果不太严格)
// chain.
const slugInsertionIndex = (() => {
  const sanitizeIndex = baseRehypePlugins.indexOf(rehypeSanitizeStep);
  const fragmentsIndex = baseRehypePlugins.indexOf(rehypeClobberFragments);
  const after = Math.max(sanitizeIndex, fragmentsIndex);
  return after === -1 ? baseRehypePlugins.length : after + 1;
})();

export const artifactMarkdownPlugins = {
  ...streamdownPlugins,
  rehypePlugins: [
    ...baseRehypePlugins.slice(0, slugInsertionIndex),
    rehypeScopedSlug,
    ...baseRehypePlugins.slice(slugInsertionIndex),
  ] as ClipboardSafeStreamdownProps["rehypePlugins"],
};
