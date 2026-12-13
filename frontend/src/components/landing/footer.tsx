import Link from "next/link";

import type { Locale } from "@/core/i18n/locale";
import { cn } from "@/lib/utils";

export type FooterProps = { className?: string; locale?: Locale };
export function Footer({ className, locale }: FooterProps) {
  return (
    <footer
      className={cn(
        "mx-auto flex w-full items-center justify-between border-t px-6 py-7 text-sm",
        className,
      )}
    >
      <Link href="/">国药云智</Link>
      <Link href="/workspace">
        {locale === "en-US" ? "Workspace" : "进入工作台"}
      </Link>
    </footer>
  );
}
