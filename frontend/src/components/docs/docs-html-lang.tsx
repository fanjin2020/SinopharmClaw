"use client";

import { useEffect } from "react";

import { getLocaleByLang } from "@/core/i18n/locale";

type PagefindWindow = Window & {
  pagefind?: { destroy?: () => Promise<void> };
};

// Pagefind 从 <html lang> 中选择其每个语言索引，
// 当它首次初始化时， Nextra 将模块保留在 `window`
// 上。 放弃它就可以使下一次搜索重新导入并重新初始化当前语言。
function resetPagefind() {
  const win = window as PagefindWindow;
  const pagefind = win.pagefind;
  delete win.pagefind;
  void pagefind?.destroy?.();
}

/**
 * 根版式使一个固定的 `<html lang>`. Docs的页面同步到他们的
 * 地块，这样屏幕阅读器和Pagefind语言专用索引(由
 * `scripts/build-search-index.mjs` 所建)就可以看到正确的语言。
 */
export function DocsHtmlLang({ lang }: { lang: string }) {
  useEffect(() => {
    const root = document.documentElement;
    const previous = root.lang;
    const locale = getLocaleByLang(lang);
    if (previous === locale) return;
    root.lang = locale;
    resetPagefind();
    return () => {
      root.lang = previous;
      resetPagefind();
    };
  }, [lang]);
  return null;
}
