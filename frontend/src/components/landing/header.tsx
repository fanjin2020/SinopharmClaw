import { ArrowUpRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { DEFAULT_LOCALE, type Locale } from "@/core/i18n/locale";
import { getI18n } from "@/core/i18n/server";
import { cn } from "@/lib/utils";

export type HeaderProps = {
  className?: string;
  homeURL?: string;
  locale?: Locale;
  search?: ReactNode;
};
export async function Header({
  className,
  homeURL,
  locale,
  search,
}: HeaderProps) {
  const { locale: language, t } = await getI18n(locale ?? DEFAULT_LOCALE);
  return (
    <header
      className={cn(
        "relative z-20 mx-auto flex min-h-20 w-full max-w-7xl items-center justify-between gap-4 border-b border-current/10 px-5 md:px-10",
        className,
      )}
    >
      <Link
        href={homeURL ?? "/"}
        className="flex shrink-0 items-center gap-3 font-semibold tracking-tight"
      >
        <span className="grid size-9 place-items-center rounded-xl bg-teal-300 text-sm font-bold tracking-tight text-slate-950">
          SC
        </span>
        <span className="hidden text-xl sm:inline">SinopharmClaw</span>
      </Link>
      <nav className="ml-auto flex items-center gap-4 text-sm sm:gap-7">
        <Link
          className="hover:underline"
          href={language.startsWith("en") ? "/en/docs" : "/zh/docs"}
        >
          {t.home.docs}
        </Link>
        {search && <div className="hidden w-48 md:block">{search}</div>}
        <Link
          href="/login"
          className="inline-flex h-9 items-center gap-1 rounded-full border border-current/30 px-4 hover:bg-current/10"
        >
          {language.startsWith("en") ? "Sign in" : "登录"}
          <ArrowUpRight className="size-4" />
        </Link>
      </nav>
    </header>
  );
}
