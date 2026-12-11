import {
  type AnchorHTMLAttributes,
  type ComponentProps,
  createContext,
  useContext,
} from "react";

import {
  isPotentialRelativeArtifactReference,
  resolveMarkdownArtifactURL,
  resolveRelativeArtifactURL,
} from "@/core/artifacts/utils";
import {
  retrievalSourceId,
  type RetrievalSource,
} from "@/core/citations/sources";
import { knowledgeSourceId } from "@/core/knowledge/sources";
import { cn } from "@/lib/utils";

import { CitationLink, extractReactNodeText } from "../citations/citation-link";
import { KnowledgeCitation } from "../citations/knowledge-citation";

/**
 * 我们愿意实施的一种可航行计划 ``<a href=...>``。
 *
 * 其它一切( 将``javascript:``, ``data:text/html``,
 * ``vbscript:``, ``file:``,.)被封禁，因
 * 为一旦它降落在真正的锚地上，浏览器就快乐地执行请求数据聊天时的表面
 * sessionStorage / CSRF 饼干可以拿，我们接受 ``http(s)``
 * 加上未执行 ``mailto:`` / ``tel:`` 计划。 同源
 * 绝对路径 ``/…``,无计划相对参考 ``report.md``,
 * ``./…``, ``../…`` ),和文件主播
 * ``#…`` 也获准——它们都以当前 HTTP 起源解决。
 */
const SAFE_HREF_PROTOCOLS = ["http:", "https:", "mailto:", "tel:"] as const;

export function isSafeHref(href: string | undefined): boolean {
  if (typeof href !== "string" || href.length === 0) {
    return false;
  }
  // 同文主播 e.g. "#分节".
  if (href.startsWith("#")) {
    return true;
  }
  // 协议相对的URL //evil.com/path 将继
  // 承当前页面的计划并导航到未知的主机。 同时拒绝回击-正
  // 态变体(\\ evil.com → //evil.com
  // ), 因为浏览器将回击作为URL中路径分隔符处理。
  if (/^(\/\/|\\\\)/.test(href)) {
    return false;
  }
  // 分析其方案。没有明确协议的项目 report.md, /report.md,
  // /assets/chart.png, /workspace/foo,
  // 相对于假人 HTTPS 的溶液，生成一个https: URL.
  // 明确设计的URL https://…, mailto:, javascript:,
  // 数据:,.)保留他们的本土计划，然后我们对照许可列表检查。
  try {
    const parsed = new URL(href, "https://dummy.example/");
    return (SAFE_HREF_PROTOCOLS as ReadonlyArray<string>).includes(
      parsed.protocol,
    );
  } catch {
    return false;
  }
}

/**
 * 惰性站立，用于一个href失败 `isSafeHref` 的
 * 链接。它保留了可见的标签，并在悬浮时标记了遗漏，也用于辅助技术，
 * 因此每个应用许可列表的表面都会以同样的方式降解。额外的道具
 * 通过，用于像Radix `asChild` 等包装器的触发器。
 */
export function UnsafeLink({
  href,
  className,
  ...props
}: ComponentProps<"span"> & { href: string }) {
  return (
    <span
      {...props}
      className={cn(
        "text-muted-foreground cursor-not-allowed underline decoration-dotted underline-offset-2",
        className,
      )}
      aria-label="Unsafe link omitted"
      title={`Unsafe link scheme in ${href}`}
    />
  );
}

function isExternalUrl(href: string | undefined): boolean {
  if (typeof href !== "string") {
    return false;
  }
  return /^https?:\/\//.test(href);
}

/**
 * 电文列表提供的当前会话的产物路径。其中，与 `threadId`
 * a的链接可以解决它们所命名的产物的相对目的地
 * `report.md` 和 `./out/a.md`。
 *
 * 之所以如此， 是因为Stranstown在不比
 * 较 `components` 的情况下将它的
 * 根记起: 在产物清单到达之前创建的链接渲染器会
 * 保留被扭曲的清单， 而背景的变化仍然会到达它。
 */
export const MessageArtifactPathsContext = createContext<
  readonly string[] | null
>(null);

/**
 * 构建消息内容和通用标记下所共享的 `a` 渲染器。
 * 传递 a `threadId` 也解决了 `/mnt/` 产物链接，
 * 加上 a `MessageArtifactPathsContext`
 * 内部的相对产物链接。没有它，这些链接就属于默认的外接处理。
 */
export function createMarkdownLinkComponent(
  threadId?: string,
  knowledgeSources: readonly RetrievalSource[] = [],
) {
  return function MarkdownLink({
    href,
    ...props
  }: AnchorHTMLAttributes<HTMLAnchorElement>) {
    const artifactPaths = useContext(MessageArtifactPathsContext);
    if (/^#(?:user-content-)?knowledge-source-/.test(href ?? "")) {
      const id = retrievalSourceId(href);
      const source = knowledgeSources.find((item) => item.id === id);
      return source ? (
        <KnowledgeCitation source={source} />
      ) : (
        <span>{props.children}</span>
      );
    }
    // 先拒绝危险 URL 协议，再进入引
    // 用块。引用分支会直接生成 <a
    // href={href}>，因此也要拒绝
    // 不安全的 citation: 链接。
    // 保留可读标签，方便用户查看引用。
    // 链接声称指向。
    if (href !== undefined && !isSafeHref(href)) {
      // 故意不{.props}散:反应-标记道具如
      // `node` (以及目标/鼠等只锚属性)在"span
      // "上无效，会触发 React DOM 警告。
      const { className, children } = props;
      return (
        <UnsafeLink href={href} className={className}>
          {children}
        </UnsafeLink>
      );
    }
    // 知识目的地也作为普通[Title] URL source sinks.
    if (knowledgeSourceId(href)) {
      return <CitationLink {...props} href={href} />;
    }
    // 安全网检查通过——引文链接现在通过 CitationLink.
    const childrenText = extractReactNodeText(props.children);
    if (childrenText !== null) {
      const match = /^citation:(.+)$/.exec(childrenText);
      if (match) {
        const [, text] = match;
        return (
          <CitationLink {...props} href={href}>
            {text}
          </CitationLink>
        );
      }
    }
    // 艺术链接 `/mnt/…`,或消息列表中的相对)在新的
    // 标签上打开，其样式与其他链接一样，所以它们读作可点击。
    let resolvedHref = href;
    let opensArtifact = false;
    if (threadId && href?.startsWith("/mnt/")) {
      resolvedHref = resolveMarkdownArtifactURL(href, threadId);
      opensArtifact = true;
    } else if (
      threadId &&
      artifactPaths &&
      href &&
      isPotentialRelativeArtifactReference(href)
    ) {
      const artifactURL = resolveRelativeArtifactURL(
        href,
        threadId,
        artifactPaths,
      );
      if (!artifactURL) {
        // 左起而上，浏览器会按聊天路线 /workspace/chats/
        // 解决href问题并打开一个断开的 " 会话 "。
        const { className, children } = props;
        return (
          <span
            className={cn(
              "text-muted-foreground underline decoration-dotted underline-offset-2",
              className,
            )}
            title={`No single artifact in this conversation matches ${href}`}
          >
            {children}
          </span>
        );
      }
      resolvedHref = artifactURL;
      opensArtifact = true;
    }
    const { className, target, rel, ...rest } = props;
    const opensNewTab = opensArtifact || isExternalUrl(href);
    return (
      <a
        {...rest}
        href={resolvedHref}
        className={cn(
          "text-primary decoration-primary/30 hover:decoration-primary/60 underline underline-offset-2 transition-colors",
          className,
        )}
        target={target ?? (opensNewTab ? "_blank" : undefined)}
        rel={rel ?? (opensNewTab ? "noopener noreferrer" : undefined)}
      />
    );
  };
}
