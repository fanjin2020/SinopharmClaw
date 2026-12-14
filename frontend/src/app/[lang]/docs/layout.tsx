import "katex/dist/katex.min.css";

import { Search } from "nextra/components";
import { getPageMap } from "nextra/page-map";
import { LastUpdated, Layout } from "nextra-theme-docs";

import { DocsHtmlLang } from "@/components/docs/docs-html-lang";
import { DocsLanguageProvider } from "@/components/docs/docs-language-context";
import { buildLocalizedDocsPageMap } from "@/components/docs/docs-page-map";
import { Footer } from "@/components/landing/footer";
import { Header } from "@/components/landing/header";
import { getLocaleByLang } from "@/core/i18n/locale";
import { getI18n } from "@/core/i18n/server";
import "nextra-theme-docs/style.css";
import "./docs.css";

const i18n = [
  { locale: "en", name: "English" },
  { locale: "zh", name: "中文" },
];

export default async function DocLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ lang: string }>;
}) {
  const { lang } = await params;
  const locale = getLocaleByLang(lang);
  const pages = await getPageMap(`/${lang}`);
  const pageMap = buildLocalizedDocsPageMap(`/${lang}/docs`, pages);
  const { t } = await getI18n(locale);
  const { dark, light, system } = t.settings.appearance;
  // 按路由语言限定搜索范围，切换语言时无需等待页面属性同步。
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
        // 桌面与移动菜单共用页头搜索，避免主题重复注册快捷键。
        search={null}
        // 主题要求绝对 HTTPS 地址。关闭仓库功能时指向本机，避免注入主题的默认外部仓库。
        docsRepositoryBase="https://localhost"
        editLink={null}
        feedback={{ content: null }}
        copyPageButton={lang !== "zh"}
        toc={{ title: t.home.onThisPage, backToTop: t.home.backToTop }}
        themeSwitch={{ dark, light, system }}
        lastUpdated={
          <LastUpdated locale={locale}>{t.home.lastUpdated}</LastUpdated>
        }
        footer={<Footer locale={locale} className="mt-0" />}
        i18n={i18n}
      >
        <DocsHtmlLang lang={lang} />
        <span hidden data-pagefind-filter={`lang:${lang}`} />
        {children}
      </Layout>
    </DocsLanguageProvider>
  );
}
