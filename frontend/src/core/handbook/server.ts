import { readFile } from "node:fs/promises";
import path from "node:path";

import {
  HANDBOOK_PATH,
  handbookChapters,
  type HandbookChapter,
} from "./catalog";
import { parseHandbook, searchHandbook } from "./text";

export async function readHandbookChapter(chapter: HandbookChapter) {
  const markdown = await readFile(
    path.join(process.cwd(), "src", "handbook", `${chapter.slug}.md`),
    "utf8",
  );
  return { chapter, markdown, ...parseHandbook(markdown) };
}

export async function readAllHandbookOutlines() {
  const entries = await Promise.all(
    handbookChapters.map(async (chapter) => {
      const { outline } = await readHandbookChapter(chapter);
      return [chapter.slug, outline] as const;
    }),
  );
  return Object.fromEntries(entries) as Record<
    HandbookChapter["slug"],
    ReturnType<typeof parseHandbook>["outline"]
  >;
}

export async function findHandbookSections(query: string) {
  return searchHandbook(
    query,
    await Promise.all(handbookChapters.map(readHandbookChapter)),
  );
}

export function handbookReturnPath(slug: string | undefined, query: string) {
  const base = slug
    ? `${HANDBOOK_PATH}/${encodeURIComponent(slug)}`
    : HANDBOOK_PATH;
  return query ? `${base}?${new URLSearchParams({ q: query })}` : base;
}
