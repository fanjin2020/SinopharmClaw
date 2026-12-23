"use client";

import Link from "next/link";
import { useEffect, type ComponentProps } from "react";
import rehypeSlug from "rehype-slug";
import { Streamdown } from "streamdown";

import {
  rehypeClobberFragments,
  streamdownPluginsWithoutRawHtml,
} from "@/core/streamdown";

import { scrollToHandbookAnchor } from "./handbook-sidebar";

// 手册 Markdown 只按文档排版，禁用原始 HTML；同时移除 rehypeClobberFragments，
// 确保 rehypeSlug 生成的标题 id 与左侧三级目录、本章目录和页内锚点完全一致。
const rehypePlugins = [
  ...(streamdownPluginsWithoutRawHtml.rehypePlugins ?? []).filter(
    (plugin) => plugin !== rehypeClobberFragments,
  ),
  rehypeSlug,
];

function HandbookLink({
  href,
  children,
  ...props
}: ComponentProps<"a">) {
  if (!href) {
    return <a {...props}>{children}</a>;
  }
  if (href.startsWith("#")) {
    const rawId = href.slice(1);
    return (
      <a
        {...props}
        href={href}
        onClick={(event) => {
          event.preventDefault();
          window.history.replaceState(null, "", href);
          scrollToHandbookAnchor(rawId);
        }}
      >
        {children}
      </a>
    );
  }
  if (href.startsWith("/")) {
    return (
      <Link href={href} prefetch={false} className={props.className}>
        {children}
      </Link>
    );
  }
  return (
    <a
      {...props}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
    >
      {children}
    </a>
  );
}

const handbookComponents = {
  a: HandbookLink,
};

export function HandbookArticle({ markdown }: { markdown: string }) {
  useEffect(() => {
    const scrollFromHash = () => {
      const hash = window.location.hash;
      if (!hash || hash.length <= 1) return;
      const rawId = hash.slice(1);
      if (!scrollToHandbookAnchor(rawId)) {
        requestAnimationFrame(() => {
          scrollToHandbookAnchor(rawId);
        });
      }
    };

    scrollFromHash();
    const timer = window.setTimeout(scrollFromHash, 120);
    window.addEventListener("hashchange", scrollFromHash);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("hashchange", scrollFromHash);
    };
  }, [markdown]);

  return (
    <Streamdown
      className="max-w-none text-sm leading-7 sm:text-base [&_h1]:scroll-mt-6 [&_h1]:text-2xl [&_h2]:mt-9 [&_h2]:scroll-mt-6 [&_h2]:border-b [&_h2]:pb-2 [&_h3]:scroll-mt-6 [&_img]:my-4 [&_img]:max-w-full [&_img]:rounded-xl [&_img]:border [&_img]:shadow-sm [&_li]:my-1 [&_td]:min-w-24"
      components={handbookComponents}
      controls={false}
      linkSafety={{ enabled: false }}
      mode="static"
      rehypePlugins={rehypePlugins}
      remarkPlugins={streamdownPluginsWithoutRawHtml.remarkPlugins}
    >
      {markdown}
    </Streamdown>
  );
}
