import { readFileSync, readdirSync } from "node:fs";
import { join, relative, sep } from "node:path";

import { describe, expect, it } from "@rstest/core";

const CONTENT_ROOT = join(process.cwd(), "src/content");
const DOC_LANGUAGES = ["en", "zh"] as const;
const DOCS_ORIGIN = "https://docs.example";
const LINK_PATTERN =
  /(?<!!)\[[^\]]*\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+["'][^"']*["'])?\s*\)|\bhref\s*=\s*(?:\{\s*)?["']([^"']+)["'](?:\s*\})?/g;
const UNLOCALIZED_DOCS_PATH = /^\/docs(?=\/|[?#]|$)/;

function findMdxFiles(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    return entry.isDirectory()
      ? findMdxFiles(path)
      : entry.name.endsWith(".mdx")
        ? [path]
        : [];
  });
}

function routeForMdx(path: string, lang: string): string {
  const localeRoot = join(CONTENT_ROOT, lang);
  const relativePath = relative(localeRoot, path).split(sep).join("/");
  const pagePath = relativePath
    .replace(/\.mdx$/, "")
    .replace(/(?:^|\/)index$/, "");
  return `/${lang}/docs${pagePath ? `/${pagePath}` : ""}`;
}

function extractLinks(source: string): Array<{ href: string; line: number }> {
  return [...source.matchAll(LINK_PATTERN)].map((match) => ({
    href: match[1] ?? match[2] ?? match[3] ?? "",
    line: source.slice(0, match.index).split("\n").length,
  }));
}

function resolveDocsPath(
  href: string,
  lang: string,
  sourceRoute: string,
): string | undefined {
  const localizedHref = UNLOCALIZED_DOCS_PATH.test(href)
    ? `/${lang}${href}`
    : href;
  const url = new URL(localizedHref, `${DOCS_ORIGIN}${sourceRoute}`);
  if (
    url.origin !== DOCS_ORIGIN ||
    !/^\/(?:en|zh)\/docs(?:\/|$)/.test(url.pathname)
  ) {
    return undefined;
  }
  return url.pathname.replace(/\/$/, "");
}

describe("documentation content links", () => {
  it("中文手册首页覆盖全部产品章节，图和下载文件可随站点发布", () => {
    const directory = join(CONTENT_ROOT, "zh", "application");
    const home = readFileSync(join(CONTENT_ROOT, "zh", "index.mdx"), "utf8");
    const links = extractLinks(home).map(({ href }) => href);
    expect(links).toContain("/handbook/SinopharmClaw-zh.docx");
    const pages = findMdxFiles(directory);
    expect(pages.length).toBeGreaterThan(0);
    for (const path of pages) {
      const route = routeForMdx(path, "zh").replace(/^\/zh/, "");
      expect(links).toContain(route);
    }
    const content = [home, ...pages.map((path) => readFileSync(path, "utf8"))];
    const files = new Set(content.join("\n").match(/\/handbook\/[\w.-]+/g));
    expect(files.has("/handbook/SinopharmClaw-learning-review-zh.md")).toBe(
      true,
    );
    for (const path of files) {
      const file = readFileSync(join(process.cwd(), "public", path));
      // Markdown 手册应能按 UTF-8 解码，并包含标题和正文，避免把下载错误页当成有效文件。
      if (path.endsWith(".md")) {
        const text = new TextDecoder("utf-8", { fatal: true }).decode(file);
        expect(text, path).toMatch(/^# [^\r\n]+\r?\n\s*\S/);
        continue;
      }
      expect(path, path).toMatch(/\.(docx|png)$/);
      const signature = path.endsWith(".docx") ? "504b0304" : "89504e47";
      expect(file.subarray(0, 4).toString("hex"), path).toBe(signature);
    }
  });

  it("调度、数据知识和部署章节可从中文手册直接找到", () => {
    const directory = join(CONTENT_ROOT, "zh", "application");
    const read = (name: string) => readFileSync(join(directory, name), "utf8");
    const menu = read("_meta.ts");
    const home = read("../index.mdx");
    for (const name of [
      "intelligent-dispatch",
      "business-metrics",
      "skill-studio",
    ]) {
      expect(menu).toContain('"' + name + '"');
      expect(home).toContain("/docs/application/" + name);
      expect(read("index.mdx")).toContain("/docs/application/" + name);
    }
    const routing = read("intelligent-dispatch.mdx");
    for (const title of [
      "调度测试",
      "能力目录",
      "训练样本",
      "模型版本",
      "调度记录",
      "策略设置",
    ]) {
      expect(routing).toContain(title);
    }
    expect(routing).toContain("/handbook/dispatch.png");
    expect(read("deployment-guide.mdx")).toContain("/api/v1/admin/dispatch");
    const usage = read("agents-and-threads.mdx");
    expect(usage).toContain("500 轮");
    expect(usage).not.toContain("最多回看同一会话六轮");
  });

  it("中文手册的章节锚点与正文标题一致", () => {
    const directory = join(CONTENT_ROOT, "zh", "application");
    const pages = findMdxFiles(directory);
    const sources = new Map(
      pages.map((path) => [
        routeForMdx(path, "zh").replace(/^\/zh/, ""),
        readFileSync(path, "utf8"),
      ]),
    );
    for (const source of sources.values()) {
      for (const { href } of extractLinks(source)) {
        const [route, title] = href.split("#");
        if (!route?.startsWith("/docs/application") || !title) continue;
        expect(sources.get(route)?.split(/\r?\n/), href).toContain(
          "## " + title,
        );
      }
    }
    expect(
      sources.get("/docs/application/operations-and-troubleshooting"),
    ).toContain("/docs/application/configuration#人员快照和期间变动怎样计算");
  });

  it("only links to documentation routes backed by MDX pages", () => {
    const mdxFiles = DOC_LANGUAGES.flatMap((lang) =>
      findMdxFiles(join(CONTENT_ROOT, lang)),
    );
    const routes = new Set(
      DOC_LANGUAGES.flatMap((lang) =>
        mdxFiles
          .filter((path) => path.startsWith(join(CONTENT_ROOT, lang)))
          .map((path) => routeForMdx(path, lang)),
      ),
    );

    const brokenLinks = DOC_LANGUAGES.flatMap((lang) =>
      findMdxFiles(join(CONTENT_ROOT, lang)).flatMap((path) => {
        const source = readFileSync(path, "utf8");
        const sourceRoute = routeForMdx(path, lang);
        return extractLinks(source).flatMap(({ href, line }) => {
          const targetRoute = resolveDocsPath(href, lang, sourceRoute);
          if (!targetRoute || routes.has(targetRoute)) {
            return [];
          }
          return [
            `${relative(CONTENT_ROOT, path).split(sep).join("/")}:${line} -> ${href} (${targetRoute})`,
          ];
        });
      }),
    );

    expect(brokenLinks).toEqual([]);
  });

  it("documents the custom-agent create request naming contract", () => {
    const customAgentApiDocs = DOC_LANGUAGES.map((lang) =>
      readFileSync(
        join(CONTENT_ROOT, lang, "application/agents-and-threads.mdx"),
        "utf8",
      ),
    );
    const customAgentDocs = [
      ...customAgentApiDocs,
      ...DOC_LANGUAGES.map((lang) =>
        readFileSync(
          join(CONTENT_ROOT, lang, "harness/lead-agent.mdx"),
          "utf8",
        ),
      ),
    ];

    for (const source of customAgentDocs) {
      expect(source).toContain("agents_api.enabled");
      expect(source).toContain("agent_storage.backend: file");
      expect(source).toContain("agent_storage.backend: db");
      expect(source).toContain("database.backend: sqlite");
      expect(source).toContain("database.backend: postgres");
      expect(source).toContain("backend/scripts/migrate_agents_to_db.py");
      expect(source).toContain("users/{user_id}/agents/{name}/config.yaml");
      expect(source).not.toContain("display_name");
    }

    for (const source of customAgentApiDocs) {
      expect(source).toContain("^[A-Za-z0-9-]+$");
      expect(source).toContain("backend/scripts/migrate_user_isolation.py");
    }

    const chineseApiGuide = readFileSync(
      join(CONTENT_ROOT, "zh/application/agents-and-threads.mdx"),
      "utf8",
    );
    expect(chineseApiGuide).toContain('"name": "data-analyst"');
    expect(chineseApiGuide).toContain("下一次 Agent 调用时自动加载，无需重启");

    const englishApiGuide = readFileSync(
      join(CONTENT_ROOT, "en/application/agents-and-threads.mdx"),
      "utf8",
    );
    expect(englishApiGuide).toContain(
      "changes are picked up on the agent's next invocation",
    );
  });
});
