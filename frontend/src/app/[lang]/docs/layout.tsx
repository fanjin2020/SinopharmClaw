import "katex/dist/katex.min.css";

import { Search } from "nextra/components";
import { getPageMap } from "nextra/page-map";
import { Layout } from "nextra-theme-docs";

import { DocsHtmlLang } from "@/components/docs/docs-html-lang";
import { DocsLanguageProvider } from "@/components/docs/docs-language-context";
import { buildLocalizedDocsPageMap } from "@/components/docs/docs-page-map";
import { Footer } from "@/components/landing/footer";
import { Header } from "@/components/landing/header";
import { getLocaleByLang } from "@/core/i18n/locale";
import { getI18n } from "@/core/i18n/server";
import "nextra-theme-docs/style.css";

const i18n = [
  { locale: "en", name: "English" },
  { locale: "zh", name: "中文" },
];

export default async function DocLayout({ children, params }) {
  const { lang } = await params;
  const locale = getLocaleByLang(lang);
  const pages = await getPageMap(`/${lang}`);
  const pageMap = buildLocalizedDocsPageMap(`/${lang}/docs`, pages);
  const { t } = await getI18n(locale);
  // 页面查找每个语言都保留一个索引(见脚本/ build-search-index.mjs );
  // lang 过滤器还显示如果 <html lang> 尚未同步的查询。
  const search = (
    <Search
      className="[&_input]:border-border [&_input]:bg-secondary/60 [&_input]:border"
      placeholder={t.home.searchDocs}
      aria-label={t.home.searchDocsLabel}
      emptyResult={t.home.searchNoResults}
      errorText={t.home.searchLoadFailed}
      loading={t.home.searchLoading}
      searchOptions={{ filters: { lang } }}
    />
  );

  return (
    <DocsLanguageProvider lang={lang}>
      <Layout
        navbar={
          <Header
            className="sticky max-w-full px-10"
            homeURL="/"
            locale={locale}
            search={search}
          />
        }
        pageMap={pageMap}
        // 搜索自定义头条中的活。 Nextra 自己的移动菜单
        // 从未显示， 二例会盗取 Cmd/Ctrl+K 快捷键。
        search={null}
        docsRepositoryBase="https://github.com/bytedance/deer-flow/tree/main/frontend"
        footer={<Footer className="mt-0" />}
        i18n={i18n}
        // ... 您的额外布局选项
      >
        <DocsHtmlLang lang={lang} />
        <span hidden data-pagefind-filter={`lang:${lang}`} />
        {children}
      </Layout>
    </DocsLanguageProvider>
  );
}
