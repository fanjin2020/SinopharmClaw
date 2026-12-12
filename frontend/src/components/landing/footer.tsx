import { DEFAULT_LOCALE, type Locale } from "@/core/i18n/locale";
import { getI18n } from "@/core/i18n/server";
import { cn } from "@/lib/utils";

export type FooterProps = {
  className?: string;
  locale?: Locale;
};

export async function Footer({
  className,
  locale = DEFAULT_LOCALE,
}: FooterProps) {
  const { t } = await getI18n(locale);
  const year = new Date().getFullYear();
  return (
    <footer
      className={cn(
        "container-md mx-auto mt-32 flex flex-col items-center justify-center",
        className,
      )}
    >
      <hr className="from-border/0 to-border/0 m-0 h-px w-full border-none bg-linear-to-r via-white/20" />
      <div className="text-muted-foreground container flex h-20 flex-col items-center justify-center text-sm">
        <p className="text-center font-serif text-lg md:text-xl">
          {t.home.openSource}
        </p>
      </div>
      <div className="text-muted-foreground container mb-8 flex flex-col items-center justify-center text-xs">
        <p>{t.home.license}</p>
        <p>&copy; {year} SinopharmClaw</p>
      </div>
    </footer>
  );
}
