"use client";

import rehypeSlug from "rehype-slug";
import { Streamdown } from "streamdown";

import { streamdownPluginsWithoutRawHtml } from "@/core/streamdown";

// 手册 Markdown 只按文档排版，禁用原始 HTML。
const rehypePlugins = [
  ...(streamdownPluginsWithoutRawHtml.rehypePlugins ?? []),
  rehypeSlug,
];

export function HandbookArticle({ markdown }: { markdown: string }) {
  return (
    <Streamdown
      className="max-w-none text-sm leading-7 sm:text-base [&_h1]:scroll-mt-6 [&_h1]:text-2xl [&_h2]:mt-9 [&_h2]:scroll-mt-6 [&_h2]:border-b [&_h2]:pb-2 [&_h3]:scroll-mt-6 [&_img]:my-4 [&_img]:max-w-full [&_img]:rounded-xl [&_img]:border [&_img]:shadow-sm [&_li]:my-1 [&_td]:min-w-24"
      controls={false}
      mode="static"
      rehypePlugins={rehypePlugins}
      remarkPlugins={streamdownPluginsWithoutRawHtml.remarkPlugins}
    >
      {markdown}
    </Streamdown>
  );
}
