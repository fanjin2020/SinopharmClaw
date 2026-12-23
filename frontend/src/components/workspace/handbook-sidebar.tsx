"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import {
  handbookGroups,
  handbookHref,
  type HandbookChapter,
} from "@/core/handbook/catalog";
import { cn } from "@/lib/utils";

export type HandbookOutlineItem = {
  depth: number;
  id: string;
  title: string;
};

export function scrollToHandbookAnchor(id: string): boolean {
  if (typeof document === "undefined") return false;
  const decoded = (() => {
    try {
      return decodeURIComponent(id);
    } catch {
      return id;
    }
  })();
  const target =
    document.getElementById(decoded) ?? document.getElementById(id);
  if (!target) return false;
  target.scrollIntoView({ behavior: "smooth", block: "start" });
  return true;
}

export function HandbookSidebar({
  activeSlug,
  outlines,
}: {
  activeSlug?: HandbookChapter["slug"];
  outlines: Record<string, HandbookOutlineItem[]>;
}) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>(() =>
    activeSlug ? { [activeSlug]: true } : {},
  );

  function toggleChapter(slug: string) {
    setExpanded((prev) => ({ ...prev, [slug]: !prev[slug] }));
  }

  return (
    <nav aria-label="手册三级目录" className="space-y-4">
      {handbookGroups.map((group) => (
        <section key={group.title}>
          <h2 className="text-muted-foreground px-2 pb-1 text-xs font-semibold tracking-wide">
            {group.title}
          </h2>
          <ul className="space-y-0.5">
            {group.chapters.map((chapter) => {
              const current = activeSlug === chapter.slug;
              const items = outlines[chapter.slug] ?? [];
              const isOpen = Boolean(expanded[chapter.slug] ?? current);
              return (
                <li key={chapter.slug}>
                  <div
                    className={cn(
                      "flex items-center gap-1 rounded-md px-1.5 py-1.5 text-sm leading-snug",
                      current
                        ? "bg-accent text-accent-foreground font-medium"
                        : "hover:bg-muted",
                    )}
                  >
                    {items.length > 0 ? (
                      <button
                        type="button"
                        aria-label={isOpen ? "收起子目录" : "展开子目录"}
                        aria-expanded={isOpen}
                        onClick={() => toggleChapter(chapter.slug)}
                        className="text-muted-foreground hover:text-foreground shrink-0 rounded p-0.5"
                      >
                        {isOpen ? (
                          <ChevronDown className="size-3.5" aria-hidden />
                        ) : (
                          <ChevronRight className="size-3.5" aria-hidden />
                        )}
                      </button>
                    ) : (
                      <span className="size-4.5 shrink-0" aria-hidden />
                    )}
                    <Link
                      aria-current={current ? "page" : undefined}
                      href={handbookHref(chapter.slug)}
                      prefetch={false}
                      className="min-w-0 flex-1 truncate"
                    >
                      {chapter.title}
                    </Link>
                  </div>
                  {isOpen && items.length > 0 && (
                    <ul className="border-border/70 mt-0.5 ml-3.5 space-y-0.5 border-l pl-2">
                      {items.map((item) => {
                        const encodedId = encodeURIComponent(item.id);
                        const href = `${handbookHref(chapter.slug)}#${encodedId}`;
                        return (
                          <li
                            key={`${chapter.slug}-${item.id}`}
                            className={item.depth >= 3 ? "pl-2.5" : undefined}
                          >
                            {current ? (
                              <a
                                href={`#${encodedId}`}
                                onClick={(event) => {
                                  event.preventDefault();
                                  window.history.replaceState(
                                    null,
                                    "",
                                    `#${encodedId}`,
                                  );
                                  scrollToHandbookAnchor(item.id);
                                }}
                                className={cn(
                                  "text-muted-foreground hover:text-foreground hover:bg-muted/70 block rounded px-2 py-1 leading-snug transition-colors",
                                  item.depth >= 3 ? "text-xs" : "text-[13px]",
                                )}
                              >
                                {item.title}
                              </a>
                            ) : (
                              <Link
                                href={href}
                                prefetch={false}
                                className={cn(
                                  "text-muted-foreground hover:text-foreground hover:bg-muted/70 block rounded px-2 py-1 leading-snug transition-colors",
                                  item.depth >= 3 ? "text-xs" : "text-[13px]",
                                )}
                              >
                                {item.title}
                              </Link>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </nav>
  );
}
