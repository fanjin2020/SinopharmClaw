import { type StreamdownComponentOverrides } from "@/core/streamdown/components";

import {
  createMarkdownLinkComponent,
  isSafeHref,
} from "../messages/markdown-link";

const MarkdownLink = createMarkdownLinkComponent();

// 仅抓取 SKILL.md. 包相相關連結和相片在此快照中
// 没有资源支持，所以永远不要以当前聊天 URL 为对象解决。
export const snapshotMarkdownComponents: StreamdownComponentOverrides = {
  a: ({ href, children, className, title }) => {
    if (href && /^(https?:\/\/|mailto:|tel:)/i.test(href) && isSafeHref(href)) {
      return (
        <MarkdownLink href={href} className={className} title={title}>
          {children}
        </MarkdownLink>
      );
    }
    return (
      <span
        className="text-muted-foreground decoration-muted-foreground/50 underline decoration-dotted underline-offset-2"
        title={href}
      >
        {children}
      </span>
    );
  },
  img: ({ src, alt, title }) => {
    if (
      typeof src === "string" &&
      /^https?:\/\//i.test(src) &&
      isSafeHref(src)
    ) {
      // 保护共享渲染器的远程图像行为，而不获取未解
      // 决的软件包路径或需要一个新的技能资源端点。
      return (
        <img
          src={src}
          alt={alt ?? ""}
          title={title}
          loading="lazy"
          className="max-w-full"
        />
      );
    }
    return (
      <span
        className="text-muted-foreground text-sm"
        title={typeof src === "string" ? src : undefined}
      >
        {alt?.trim() ? alt : typeof src === "string" ? src : ""}
      </span>
    );
  },
};
