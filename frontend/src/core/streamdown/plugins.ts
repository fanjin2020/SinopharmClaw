import { code } from "@streamdown/code";
import { mermaid } from "@streamdown/mermaid";
import GithubSlugger from "github-slugger";
import type { Element, Nodes, Root } from "hast";
import rehypeKatex from "rehype-katex";
import rehypeRaw from "rehype-raw";
import rehypeSanitize, {
  defaultSchema,
  type Options as SanitizeOptions,
} from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import type { StreamdownProps } from "streamdown";
import { visit } from "unist-util-visit";

const katexOptions = {
  output: "html",
  throwOnError: false,
  strict: false,
} as const;

type RehypePlugin = NonNullable<StreamdownProps["rehypePlugins"]>[number];

/**
 * 下方所有自定义 rehype 插件链共用的 HTML 消毒白名单策略（基于 GitHub 风格 `defaultSchema`）。
 *
 * 为什么要显式声明消毒步骤：`streamdown@2.5` 一旦收到非空的 `rehypePlugins` 数组，
 * 就会用调用方传入的数组整体替换默认的 `[rehype-raw, rehype-sanitize, rehype-harden]` 链。
 * 若不在自定义插件链中显式补回 `rehype-sanitize`，HTML 消毒将静默失效。
 *
 * 白名单在 `defaultSchema` 基础上仅做三项安全扩展：
 * - 允许 `tel:` 协议链接，与内置策略和 `markdown-link.tsx` 的 `isSafeHref` 保持一致；
 * - 允许 `<code>` 上的 `math-inline` / `math-display` 类名（供后续 `rehypeKatex` 识别公式节点）；
 * - 允许 `<code>` 上的 `metastring` 属性。
 *
 * 严禁放开 `style` 属性、`<iframe>` 或任意 `className`，防止通过 CSS 注入伪造界面元素。
 */
const sanitizeSchema: SanitizeOptions = {
  ...defaultSchema,
  protocols: {
    ...defaultSchema.protocols,
    href: [...(defaultSchema.protocols?.href ?? []), "tel"],
  },
  attributes: {
    ...defaultSchema.attributes,
    code: [
      ["className", /^language-./, "math-inline", "math-display"],
      "metastring",
    ],
  },
};

/**
 * 插入到每条自定义 rehype 插件链中的 HTML 消毒步骤。
 *
 * 顺序约束：
 * - 必须位于 `rehypeRaw` 之后：原始 HTML 字符串需先解析为 HAST 节点才能执行白名单过滤；
 * - 必须位于 `rehypeKatex` 之前：KaTeX 生成的公式排版节点带有大量受信任类名与内联样式，后置消毒会破坏公式渲染；
 * - 产物与手册链中的 `rehypeScopedSlug` 也在此步骤之后运行，确保生成的标题锚点保留 `user-content-` 防冲突前缀。
 */
export const rehypeSanitizeStep = [
  rehypeSanitize,
  sanitizeSchema,
] as RehypePlugin;

/** `rehype-sanitize` 为防止 DOM Clobbering 自动添加的 `id` 前缀。 */
const CLOBBER_PREFIX = defaultSchema.clobberPrefix ?? "user-content-";

function nodeText(node: Nodes): string {
  if (node.type === "text") {
    return node.value;
  }
  if ("children" in node) {
    return node.children.map(nodeText).join("");
  }
  return "";
}

/**
 * 在 `rehypeSanitizeStep` 之后运行的标题锚点生成插件。
 *
 * `rehype-sanitize` 会为所有元素 `id` 添加前缀（默认 `user-content-`），防止恶意标题（如 `## current`）
 * 生成裸 `id="current"` 造成 DOM Clobbering。因此后置的标题锚点插件也必须统一加上 `CLOBBER_PREFIX`，
 * 并与 `rehypeClobberFragments` 改写后的页内 `#user-content-...` 跳转链接严格对齐。
 */
export function rehypeScopedSlug() {
  const slugger = new GithubSlugger();
  return (tree: Root) => {
    // Streamdown 按插件名缓存 unified 处理
    // 器，因此插件中的 slugger 实例会跨解析复用。重复
    // 渲染同一标题时应重置它，以免标识从 heading 变为
    // heading-1。rehype-slug 同样会重置。
    slugger.reset();
    visit(tree, "element", (node: Element) => {
      if (!/^h[1-6]$/.test(node.tagName)) {
        return;
      }
      if (node.properties?.id) {
        return;
      }
      node.properties = {
        ...node.properties,
        id: CLOBBER_PREFIX + slugger.slug(nodeText(node)),
      };
    });
  };
}

/**
 * 将页内锚点跳转（`#foo`）与 `rehype-sanitize` 的 `user-content-` 前缀对齐：
 * - 修正 GFM 脚注被重复叠加的双重前缀 `user-content-user-content-fn-1`；
 * - 将未带前缀的页内链接 `#foo` 转换为 `#user-content-foo`，保持外部 URL 与已带前缀链接不变。
 */
export function rehypeClobberFragments() {
  return (tree: Root) => {
    const doublePrefix = `${CLOBBER_PREFIX}${CLOBBER_PREFIX}`;
    visit(tree, "element", (node: Element) => {
      const id = node.properties?.id;
      if (typeof id === "string" && id.startsWith(doublePrefix)) {
        node.properties.id = id.slice(CLOBBER_PREFIX.length);
      }
    });
    visit(tree, "element", (node: Element) => {
      if (node.tagName !== "a") {
        return;
      }
      const href = node.properties?.href;
      if (
        typeof href === "string" &&
        href.length > 1 &&
        href.startsWith("#") &&
        !href.startsWith(`#${CLOBBER_PREFIX}`)
      ) {
        node.properties.href = `#${CLOBBER_PREFIX}${href.slice(1)}`;
      }
    });
  };
}

const sharedRemarkPlugins = [
  [remarkGfm, { singleTilde: false }],
  [remarkMath, { singleDollarTextMath: true }],
] as StreamdownProps["remarkPlugins"];

export const streamdownRenderingPlugins = {
  code,
  mermaid,
} satisfies NonNullable<StreamdownProps["plugins"]>;

export const streamdownPlugins = {
  plugins: streamdownRenderingPlugins,
  remarkPlugins: sharedRemarkPlugins,
  // 传入 rehypePlugins 来减少默认的消毒链，所以从这个预设的
  // 载体中构建的每个链 rehypeSanitizeStep 之后
  // rehypeRaw 和之前 rehypeKatex (见A/C.5/61/L.48,
  // 第16段) rehypeSanitizeStep 命令为何重要).
  rehypePlugins: [
    rehypeRaw,
    rehypeSanitizeStep,
    rehypeClobberFragments,
    [rehypeKatex, katexOptions],
  ] as StreamdownProps["rehypePlugins"],
};

export const streamdownWordAnimation = {
  animation: "fadeIn",
  duration: 200,
  sep: "word",
} as const satisfies Exclude<StreamdownProps["animated"], boolean | undefined>;

export const streamdownSmoothStreamingAnimation = {
  ...streamdownWordAnimation,
  // 将默认值简化为每个新单词40ms。 因此， 当
  // 本地标记已经可见时， 大型块可以延迟数秒后列表
  // 项文本。 平滑的内容会显示这里的节奏， 因此，
  // 开始每个新单词的淡出时， 并加上周围的标记。
  stagger: 0,
} as const satisfies Exclude<StreamdownProps["animated"], boolean | undefined>;

/**
 * 保持本土列表标记与"流出"字的显示同步。
 *
 * 跟踪 `2.` 或 `-` 在内容流出时被解析为空列
 * 表项。 隐藏该瞬态项目， 然后在它的第一个孩子到达时立
 * 即标记它以进行匹配的标记动画。 在框树中保留列表中空
 * 项目， 这样命令列表计数器就永远不会重新编号后期项目。
 */
export function rehypeStreamingListItems() {
  return (tree: Root) => {
    visit(tree, "element", (node, index, parent) => {
      if (node.tagName !== "li") {
        return;
      }

      if (node.children.length === 0) {
        const isTrailingListItem =
          index !== undefined &&
          parent?.type === "element" &&
          (parent.tagName === "ol" || parent.tagName === "ul") &&
          !parent.children
            .slice(index + 1)
            .some(
              (sibling) =>
                sibling.type === "element" && sibling.tagName === "li",
            );
        if (isTrailingListItem) {
          node.properties.hidden = true;
        }
        return;
      }

      node.properties["data-streaming-list-item"] = "true";
    });
  };
}

// 去除 rehypeRaw 的同构插件链：原始 HTML 保持纯文本转义展示，同时保留自动链接等 URL 消毒保护。
export const streamdownPluginsWithoutRawHtml = {
  plugins: streamdownPlugins.plugins,
  remarkPlugins: streamdownPlugins.remarkPlugins,
  rehypePlugins: streamdownPlugins.rehypePlugins?.filter(
    (p) => p !== rehypeRaw,
  ) as StreamdownProps["rehypePlugins"],
};

// 推理/思考过程渲染插件链：禁用 rehypeRaw，防止模型思维链中出现的伪标签（如 `<simd>`）被解析为真实 DOM 节点。
export const reasoningPlugins = streamdownPluginsWithoutRawHtml;
