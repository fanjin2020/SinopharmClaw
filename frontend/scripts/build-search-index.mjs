#!/usr/bin/env node

// 根据文档路由设置索引语言，避免根布局的默认语言影响中文搜索。

import { readdir, readFile, rm } from "node:fs/promises";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

import * as pagefind from "pagefind";

const SITE_DIR = ".next/server/app";
const OUTPUT_DIR = "public/_pagefind";
const LOCALE_BY_PREFIX = { en: "en-US", zh: "zh-CN" };

async function* htmlFiles(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      yield* htmlFiles(fullPath);
    } else if (entry.name.endsWith(".html")) {
      yield fullPath;
    }
  }
}

export function localeForPage(relativePath) {
  const prefix = relativePath.split(/[/\\.]/)[0];
  return LOCALE_BY_PREFIX[prefix];
}

export function withHtmlLang(html, locale) {
  return html.replace(
    /<html\b([^>]*?)\blang="[^"]*"/,
    `<html$1lang="${locale}"`,
  );
}

const words = new Intl.Segmenter("zh-CN", { granularity: "word" });

function indexChineseTitle(html) {
  // Pagefind 查询端使用浏览器的分词器。构建端可能把“轻量”合成一个词，
  // 使按“轻、量”搜索的用户漏掉整篇文档。只给索引副本的纯文本标题补充分词边界。
  return html.replace(/<h1\b([^>]*)>([^<]+)<\/h1>/i, (match, attrs, title) => {
    if (/data-pagefind-meta|data-doc-title/i.test(attrs)) return match;
    const segmented = title.replace(/\p{Script=Han}{2,}/gu, (text) =>
      Array.from(words.segment(text), (part) => part.segment).join("\u200b"),
    );
    if (segmented === title) return match;

    // 结果列表仍显示原始标题，复制标题时不会带入零宽分隔符。
    const label = title.replaceAll('"', "&quot;");
    return `<h1${attrs} data-pagefind-meta="title[data-doc-title]" data-doc-title="${label}">${segmented}</h1>`;
  });
}

export async function buildSearchIndex({
  siteDir = SITE_DIR,
  outputDir = OUTPUT_DIR,
} = {}) {
  try {
    const { index, errors } = await pagefind.createIndex();
    if (!index) throw new Error(errors.join("\n"));

    let pages = 0;
    for await (const file of htmlFiles(siteDir)) {
      const sourcePath = path.relative(siteDir, file);
      const html = await readFile(file, "utf8");
      const locale = localeForPage(sourcePath);
      const url = "/" + sourcePath.split(path.sep).join("/");
      const content = locale ? withHtmlLang(html, locale) : html;
      const result = await index.addHTMLFile({
        url,
        content: url.startsWith("/zh/docs/")
          ? indexChineseTitle(content)
          : content,
      });
      if (result.errors.length) throw new Error(result.errors.join("\n"));
      pages += 1;
    }

    // 所有页面索引成功后再清理旧分片，避免已删除的页面继续出现在搜索中。
    await rm(outputDir, { recursive: true, force: true });
    const written = await index.writeFiles({ outputPath: outputDir });
    if (written.errors.length) throw new Error(written.errors.join("\n"));
    console.log(`Pagefind: scanned ${pages} HTML files into ${outputDir}`);
  } finally {
    await pagefind.close();
  }
}

if (
  process.argv[1] &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  buildSearchIndex().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}
