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
 * 重音- 卫生化步骤的外观图示， 下方每个自定义重音链
 * re-applies.
 *
 * 为什么需要明确的消毒步骤: 流下@2.5 将整个默认回声链
 * `[rehype-raw, rehype-sanitize, rehype-harden]`
 * 换成呼叫器的阵列， 只要一个 `rehypePlugins`
 * 道克一被通过， 任何自定义链都会默默地失去消毒， 除非它重新添加一个。
 *
 * 计划从rehype-sanitize's GitHub 起步——风格
 * `defaultSchema` (同为由下流而来的内部消毒步骤用途):它保持了 LLM
 * /授权的标记下文件可能嵌入的合法 HTML ——表， `<details>`,
 * 图像，对齐/大小属性,.——同时下降 `<script>`,
 * `<iframe>`, `<style>`, `on*` 事件处理者和不列列位的状态。
 * URL 计划，如 `javascript:` `href`
 * 仅限于http(s) /mailto/tel 和相对参考。
 *
 * 扩展到平面默认方案:
 * - `tel:` hrefs——镜像下流的内置图案和 `isSafeHref`
 *   markdown-link.tsx 中方案允许列表。
 * - `math-inline` / `math-display` 数值
 *   `className` 打开 `code` ——评论-标记数学跨度为:
 *   `<code class="language-math math-inline|math-display">`
 *   和回旋-卡特克(在] 后的消毒步骤，看 `rehypeSanitizeStep`)
 *   通过这些课程检测数学。没有此条目，则会剥去标记和数学的分数。
 *   停止渲染。 hast-util-sanitize 只
 *   尊重每个属性名的第一个定义， 因此默认
 *   `^language-.` 允许列表被加宽到位置而不是附加到。
 * - `metastring` `code` 上——与下行的内置计划对等。
 *
 * 故意 NOT,以 `style` 属性/立方 `iframe` 或
 * 任意 `className` 的数值延伸: CSS 注射使能 UI
 * 打出并 GitHub 允许清单已经涵盖作者合法地打出标记的内容。
 * needs.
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
 * 消毒条目重新插入到每个自定义的回旋插件链中。
 *
 * 订购限制(自下而上默认链的形状相同:
 * 生 → 消毒， 其数学重排插件在消毒后附加:
 * - AFTER `rehypeRaw`:生地 HTML 必须先被分解为快节点;
 *   在此之前，它是惰性的文本，不能被消毒。
 * - BEFORE `rehypeKatex`: KaTeX 出类/风
 *   格-重力所信任的标注，分解出分解的分解计划会剥去，打破了数学渲染。
 * - 在产物链中， `rehypeScopedSlug` 也在此步骤
 *   后运行，这样生成的正向标识保持了 sanitize
 *   `user-content-` 的斑点前缀(并被翻译为相匹配的片段链接).
 */
export const rehypeSanitizeStep = [
  rehypeSanitize,
  sanitizeSchema,
] as RehypePlugin;

/** id前缀 rehype-sanitize适用于防 DOM 出血。 */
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
 * 运行链条 AFTER 的正向-锁定插件 `rehypeSanitizeStep`.
 *
 * 重置- sanitize 前缀 `id` 属性(默认 `user-content-`
 * ),所以像 `## current` 这样的敌对标题不能被薄荷未
 * 被固定 `id="current"` —— 精确 DOM —— 被分解成分
 * 解器的守护者对面的形状。 因此，在分解后运行的弹道插件必须保留前缀:生成了标
 * 题 ids 得到 `CLOBBER_PREFIX + slug`, 并页内
 * 片段链接由 `rehypeClobberFragments` 翻译(它刚
 * 经过消毒，在此插件之前运行)。 标题的 id sanitize 已经前缀
 * ( raw HTML `<h2 id="x">` ) ) 保存了 id。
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
 * 使碎片导航与再修饰后弹出前缀保持一致。 紧接其后
 * `rehypeSanitizeStep` 的每个链条:
 *
 * - 备注-rehype已经发出 GFM 脚注锚地 PRE -被前缀
 *   `id="user-content-fn-1"`, `href="#user-content-fn-1"`
 *   ),并再次将前缀为id-被后缀-被后缀为出
 *   `user-content-user-content-fn-1` 而href仍被单前缀，打破了每个脚注。
 *   最终被双前缀的ID被恢复正常化回一个前缀。
 * - 所写没有前缀 `#foo` 的断层链接只能与前缀的
 *   ID相抗衡，所以它们被翻译为 `#user-content-foo`.
 *   已经被前缀的refs和外置URL是
 *   untouched.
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

// 相同的链减 rehypeRaw,所以生 HTML 保持
// 惰性文本。分出步骤活过过滤器并仍然清除自動連接URL等。
export const streamdownPluginsWithoutRawHtml = {
  plugins: streamdownPlugins.plugins,
  remarkPlugins: streamdownPlugins.remarkPlugins,
  rehypePlugins: streamdownPlugins.rehypePlugins?.filter(
    (p) => p !== rehypeRaw,
  ) as StreamdownProps["rehypePlugins"],
};

// 推理/思考内容插件——取自: streamdownPlugins 但无 rehypeRaw,预防
// LLM- 卤化物 HTML 标记( 3)e.g. < simd>) 以下列方式提供 DOM 元素。
export const reasoningPlugins = streamdownPluginsWithoutRawHtml;
