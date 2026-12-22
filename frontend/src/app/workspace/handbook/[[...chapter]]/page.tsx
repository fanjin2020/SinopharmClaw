import { ArrowLeft, ArrowRight, BookOpen, Search } from "lucide-react";
import Link from "next/link";
import { notFound, redirect } from "next/navigation";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { HandbookArticle } from "@/components/workspace/handbook-article";
import { WorkspaceSidebarTrigger } from "@/components/workspace/workspace-sidebar-trigger";
import { getServerSideUser } from "@/core/auth/server";
import { ACCOUNT_DISABLED_LOGIN_URL, buildLoginUrl } from "@/core/auth/types";
import {
  canReadHandbook,
  getHandbookChapter,
  HANDBOOK_PATH,
  handbookChapters,
  handbookGroups,
  handbookHref,
  type HandbookChapter,
} from "@/core/handbook/catalog";
import {
  findHandbookSections,
  handbookReturnPath,
  readHandbookChapter,
} from "@/core/handbook/server";
import { cn } from "@/lib/utils";

export const metadata = {
  title: "中文操作手册 · 国药云智",
  robots: { index: false, follow: false },
};

function ChapterLinks({ active }: { active?: HandbookChapter }) {
  return (
    <nav aria-label="手册章节" className="space-y-4">
      {handbookGroups.map((group) => (
        <section key={group.title}>
          <h2 className="text-muted-foreground px-2 pb-1 text-xs font-medium">
            {group.title}
          </h2>
          <ul className="space-y-0.5">
            {group.chapters.map((chapter) => {
              const current = active?.slug === chapter.slug;
              return (
                <li key={chapter.slug}>
                  <Link
                    aria-current={current ? "page" : undefined}
                    href={handbookHref(chapter.slug)}
                    prefetch={false}
                    className={cn(
                      "block rounded-md px-2 py-2 text-sm leading-snug",
                      current
                        ? "bg-accent text-accent-foreground font-medium"
                        : "hover:bg-muted",
                    )}
                  >
                    {chapter.title}
                  </Link>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </nav>
  );
}

async function ChapterSearch({ query }: { query: string }) {
  const results = await findHandbookSections(query);
  return (
    <section className="space-y-4" aria-labelledby="manual-search-title">
      <h1 id="manual-search-title" className="text-2xl font-semibold">
        搜索手册
      </h1>
      <p className="text-muted-foreground text-sm" role="status">
        “{query}”匹配 {results.length} 个章节
      </p>
      {results.length ? (
        <ul className="divide-y rounded-xl border">
          {results.map((result) => (
            <li key={result.chapter.slug}>
              <Link
                prefetch={false}
                href={`${handbookHref(result.chapter.slug)}${result.anchor ? `#${result.anchor}` : ""}`}
                className="hover:bg-muted/60 block space-y-1 px-4 py-3"
              >
                <span className="block text-sm font-semibold">
                  {result.chapter.title}
                  {result.heading &&
                    result.heading !== result.chapter.title && (
                      <span className="text-muted-foreground ml-2 font-normal">
                        {result.heading}
                      </span>
                    )}
                </span>
                <span className="text-muted-foreground block text-sm">
                  {result.snippet}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="rounded-xl border p-4 text-sm">
          可以换用页面名称、字段名或更短的关键词。
        </p>
      )}
    </section>
  );
}

async function ChapterContent({ chapter }: { chapter: HandbookChapter }) {
  const { markdown, outline } = await readHandbookChapter(chapter);
  const index = handbookChapters.indexOf(chapter);
  const previous = handbookChapters[index - 1];
  const next = handbookChapters[index + 1];
  return (
    <article aria-label={chapter.title} className="space-y-6">
      {outline.length > 0 && (
        <details className="bg-muted/40 rounded-lg border px-4 py-3 text-sm">
          <summary className="cursor-pointer font-medium">本章目录</summary>
          <ul className="mt-3 space-y-1.5">
            {outline.map(({ id, title, depth }) => (
              <li key={id} className={depth === 3 ? "ml-4" : undefined}>
                <a
                  href={`#${id}`}
                  className="text-muted-foreground hover:text-foreground hover:underline"
                >
                  {title}
                </a>
              </li>
            ))}
          </ul>
        </details>
      )}
      <HandbookArticle markdown={markdown} />
      <nav
        aria-label="相邻章节"
        className="flex flex-wrap justify-between gap-3 border-t pt-5"
      >
        {previous && (
          <Button variant="outline" asChild>
            <Link href={handbookHref(previous.slug)} prefetch={false}>
              <ArrowLeft aria-hidden />
              {previous.title}
            </Link>
          </Button>
        )}
        {next && (
          <Button variant="outline" asChild className="ml-auto">
            <Link href={handbookHref(next.slug)} prefetch={false}>
              {next.title}
              <ArrowRight aria-hidden />
            </Link>
          </Button>
        )}
      </nav>
    </article>
  );
}

export default async function HandbookPage({
  params,
  searchParams,
}: {
  params: Promise<{ chapter?: string[] }>;
  searchParams: Promise<{ q?: string | string[] }>;
}) {
  const [{ chapter: path }, { q }, access] = await Promise.all([
    params,
    searchParams,
    getServerSideUser(),
  ]);
  const query = typeof q === "string" ? q.trim().slice(0, 100) : "";
  if (access.tag === "unauthenticated") {
    redirect(buildLoginUrl(handbookReturnPath(path?.[0], query)));
  }
  if (access.tag === "needs_setup" || access.tag === "system_setup_required")
    redirect("/setup");
  if (access.tag === "account_disabled") redirect(ACCOUNT_DISABLED_LOGIN_URL);
  if (access.tag === "gateway_unavailable") {
    return (
      <p role="status" className="p-6">
        暂时无法核验登录状态。请在网关恢复后重新打开手册。
      </p>
    );
  }
  if (access.tag !== "authenticated" || !canReadHandbook(access.user))
    notFound();

  const chapter = getHandbookChapter(path);
  if (!chapter) notFound();

  return (
    <section
      lang="zh-CN"
      aria-label="国药云智中文操作手册"
      className="flex min-h-0 flex-1 flex-col"
    >
      <header className="bg-background flex shrink-0 flex-wrap items-center gap-3 border-b px-3 py-3 sm:px-6">
        <WorkspaceSidebarTrigger aria-label="切换工作台菜单" />
        <Link
          href={HANDBOOK_PATH}
          prefetch={false}
          className="inline-flex items-center gap-2 font-semibold"
        >
          <BookOpen className="text-primary size-5" aria-hidden />
          中文操作手册
        </Link>
        <form
          role="search"
          action={HANDBOOK_PATH}
          method="get"
          className="flex w-full gap-2 sm:ml-auto sm:w-auto"
        >
          <label htmlFor="handbook-query" className="sr-only">
            搜索章节、字段或操作
          </label>
          <Input
            id="handbook-query"
            name="q"
            type="search"
            lang="zh-CN"
            maxLength={100}
            defaultValue={query}
            placeholder="搜索字段、功能或错误提示"
            className="sm:w-60"
          />
          <Button type="submit" variant="outline">
            <Search aria-hidden />
            搜索
          </Button>
        </form>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto grid max-w-7xl gap-6 px-4 py-5 sm:px-6 lg:grid-cols-[13rem_minmax(0,1fr)] lg:gap-8 lg:py-7">
          <aside className="lg:sticky lg:top-5 lg:max-h-[calc(100dvh-7rem)] lg:self-start lg:overflow-auto">
            <div className="hidden rounded-xl border p-3 lg:block">
              <ChapterLinks active={query ? undefined : chapter} />
            </div>
            <details className="rounded-xl border p-3 lg:hidden">
              <summary className="cursor-pointer text-sm font-medium">
                全部章节
              </summary>
              <div className="mt-3">
                <ChapterLinks active={query ? undefined : chapter} />
              </div>
            </details>
          </aside>
          <div className="min-w-0 pb-10">
            {query ? (
              <ChapterSearch query={query} />
            ) : (
              <ChapterContent chapter={chapter} />
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
