import type { AnchorHTMLAttributes } from "react";

import { knowledgeSourceId } from "@/core/knowledge/sources";
import { cn } from "@/lib/utils";

import { isSafeHref, UnsafeLink } from "../messages/markdown-link";

import { CitationLink, extractReactNodeText } from "./citation-link";

function isExternalUrl(href: string | undefined): boolean {
  return !!href && /^https?:\/\//.test(href);
}

/** 知识目的地和引用前缀链接使用源渲染器。 */
export function ArtifactLink(props: AnchorHTMLAttributes<HTMLAnchorElement>) {
  // 拒绝在. md 的产物预览中如此快速地注入 [label] (
  // javascript:...) 的不安全方案，无法在主文档中执行， 匹配其中的守护符
  // createMarkdownLinkComponent (markdown-link.tsx).
  if (props.href !== undefined && !isSafeHref(props.href)) {
    // 故意不 {.props} 分布: 仅锚属性(href,
    // target, rel) 在"span"上无效， 并且会将不安全的
    // URL 泄露到 DOM / 触发 React DOM 警告中。
    const { className, children } = props;
    return (
      <UnsafeLink href={props.href} className={className}>
        {children}
      </UnsafeLink>
    );
  }
  if (knowledgeSourceId(props.href)) {
    return <CitationLink {...props} />;
  }
  const childrenText = extractReactNodeText(props.children);
  if (childrenText !== null) {
    const match = /^citation:(.+)$/.exec(childrenText);
    if (match) {
      const [, text] = match;
      return <CitationLink {...props}>{text}</CitationLink>;
    }
  }
  const { className, target, rel, ...rest } = props;
  const external = isExternalUrl(props.href);
  return (
    <a
      {...rest}
      className={cn(
        "text-primary decoration-primary/30 hover:decoration-primary/60 underline underline-offset-2 transition-colors",
        className,
      )}
      target={target ?? (external ? "_blank" : undefined)}
      rel={rel ?? (external ? "noopener noreferrer" : undefined)}
    />
  );
}
