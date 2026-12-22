import GithubSlugger from "github-slugger";

import type { HandbookChapter } from "./catalog";

function plainText(markdown: string) {
  return markdown
    .replace(/!?(?:\[([^\]]+)\])\([^)]*\)/g, "$1")
    .replace(/`+|\*\*|~~/g, "")
    .replace(/\s*\|\s*/g, " · ")
    .trim();
}

export function parseHandbook(markdown: string) {
  const slugger = new GithubSlugger();
  const outline: { depth: number; id: string; title: string }[] = [];
  const rows: { text: string; heading: string; anchor: string }[] = [];
  let fence: string | undefined;
  let heading = "";
  let anchor = "";

  for (const line of markdown.split(/\r?\n/)) {
    const delimiter = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
    if (delimiter && !fence) {
      fence = delimiter;
      continue;
    }
    if (fence) {
      if (delimiter?.startsWith(fence)) fence = undefined;
      continue;
    }
    const match = /^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/.exec(line);
    if (match) {
      const depth = match[1]!.length;
      heading = plainText(match[2]!);
      anchor = slugger.slug(heading);
      if (depth === 2 || depth === 3) {
        outline.push({ depth, id: anchor, title: heading });
      }
    }
    if (!line.trim() || /^\s*[|\s:-]+$/.test(line)) continue;
    const text = match ? heading : plainText(line).replace(/^ · | · $/g, "");
    if (text) rows.push({ text, heading, anchor });
  }
  return { outline, rows };
}

type IndexedChapter = {
  chapter: HandbookChapter;
  rows: ReturnType<typeof parseHandbook>["rows"];
};

function normalize(text: string) {
  return text.normalize("NFKC").toLowerCase();
}

export function searchHandbook(query: string, chapters: IndexedChapter[]) {
  const terms = [...new Set(normalize(query).trim().split(/\s+/))]
    .filter(Boolean)
    .slice(0, 8);
  if (!terms.length) return [];

  return chapters
    .flatMap(({ chapter, rows }) => {
      const chapterTitle = normalize(chapter.title);
      const candidates = rows.flatMap((row) => {
        const title = normalize(row.heading);
        const text = normalize(row.text);
        const score = terms.reduce((sum, term) => {
          if (title.includes(term)) return sum + 4;
          if (text.includes(term)) return sum + 3;
          return sum + (chapterTitle.includes(term) ? 2 : 0);
        }, 0);
        if (
          !terms.every((term) =>
            `${chapterTitle} ${title} ${text}`.includes(term),
          )
        )
          return [];
        return [{ score, row }];
      });
      const best = candidates.sort((a, b) => b.score - a.score)[0];
      if (!best) return [];
      const { text, ...row } = best.row;
      const position = Math.min(
        ...terms
          .map((term) => normalize(text).indexOf(term))
          .filter((value) => value >= 0),
        text.length,
      );
      const start = position === text.length ? 0 : Math.max(0, position - 36);
      const end = start + 150;
      const snippet = `${start ? "…" : ""}${text.slice(start, end)}${end < text.length ? "…" : ""}`;
      return [{ chapter, score: best.score, ...row, snippet }];
    })
    .sort((a, b) => b.score - a.score);
}
