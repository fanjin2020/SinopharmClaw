import { describe, expect, it } from "@rstest/core";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  createMarkdownLinkComponent,
  isSafeHref,
  MessageArtifactPathsContext,
} from "@/components/workspace/messages/markdown-link";

describe("isSafeHref", () => {
  it("allows web URLs and same-origin paths", () => {
    expect(isSafeHref("https://example.com/path")).toBe(true);
    expect(isSafeHref("http://example.com/path")).toBe(true);
    expect(isSafeHref("/workspace/chats/1")).toBe(true);
    expect(isSafeHref("#section")).toBe(true);
  });

  it("allows scheme-less relative references", () => {
    expect(isSafeHref("report.md")).toBe(true);
    expect(isSafeHref("./report.md")).toBe(true);
    expect(isSafeHref("../assets/chart.png")).toBe(true);
  });

  it("allows non-executing contact schemes", () => {
    expect(isSafeHref("mailto:someone@example.com")).toBe(true);
    expect(isSafeHref("tel:+15551234567")).toBe(true);
  });

  it("rejects executable, local, and protocol-relative URLs", () => {
    expect(isSafeHref("javascript:alert(1)")).toBe(false);
    expect(isSafeHref("java\tscript:alert(1)")).toBe(false);
    expect(isSafeHref("data:text/html,<script>alert(1)</script>")).toBe(false);
    expect(isSafeHref("file:///etc/passwd")).toBe(false);
    expect(isSafeHref("//example.com/path")).toBe(false);
    expect(isSafeHref("\\\\evil.com")).toBe(false);
    expect(isSafeHref(undefined)).toBe(false);
  });
});

// 分层覆盖:这些测试会锻炼组件本身，因此，将内部 MarkdownLink
// 的 isSafeHref 警卫(或倒置)移走(或
// 倒置),即使 isSafeHref 没有被触及，它们也会失效。
describe("MarkdownLink rendering", () => {
  const MarkdownLink = createMarkdownLinkComponent();

  it("renders an unsafe href as a disabled span, never an anchor", () => {
    const html = renderToStaticMarkup(
      createElement(MarkdownLink, { href: "javascript:alert(1)" }, "click me"),
    );
    expect(html).not.toContain("<a");
    expect(html).toContain("<span");
    expect(html).toContain("click me");
    expect(html).not.toContain("href=");
    expect(html).toContain('aria-label="Unsafe link omitted"');
  });

  it("blocks unsafe hrefs before the citation branch", () => {
    const html = renderToStaticMarkup(
      createElement(
        MarkdownLink,
        { href: "javascript:alert(1)" },
        "citation:evil",
      ),
    );
    expect(html).not.toContain("<a");
    expect(html).not.toContain("href=");
  });

  it("renders a safe https href as a hardened anchor", () => {
    const html = renderToStaticMarkup(
      createElement(
        MarkdownLink,
        { href: "https://example.com/report" },
        "report",
      ),
    );
    expect(html).toContain("<a");
    expect(html).toContain('href="https://example.com/report"');
    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noopener noreferrer"');
  });

  it("renders citation labels when children are React element arrays", () => {
    const html = renderToStaticMarkup(
      createElement(
        MarkdownLink,
        { href: "https://example.com/report" },
        createElement("span", { key: "prefix" }, "citation:"),
        createElement("span", { key: "title" }, "Test Source"),
      ),
    );
    expect(html).not.toContain("citation:");
    expect(html).toContain("Test Source");
  });

  it("renders a scheme-less relative href as a navigable anchor", () => {
    const tests = ["report.md", "./report.md", "../assets/chart.png"];
    for (const href of tests) {
      const html = renderToStaticMarkup(
        createElement(MarkdownLink, { href }, "doc"),
      );
      expect(html).toContain("<a");
      expect(html).toContain(`href="${href}"`);
    }
  });
});

// 在信件列表中， 相对链接必须打开它命名的会话产物。 左起相对的
// href, 浏览器会根据聊天路径 /workspace/chats/
// < file> 解决它， 然后将文件名称加载为 a 会话。
describe("MarkdownLink relative artifact links", () => {
  const artifacts = [
    "/mnt/user-data/outputs/final report.md",
    "/mnt/user-data/outputs/first/shared.md",
    "/mnt/user-data/outputs/second/shared.md",
    "/mnt/user-data/outputs/notes.md",
  ];
  const MessageLink = createMarkdownLinkComponent("thread-1");
  const reportURL =
    "/api/threads/thread-1/artifacts/mnt/user-data/outputs/final%20report.md";
  const notesURL =
    "/api/threads/thread-1/artifacts/mnt/user-data/outputs/notes.md";

  function render(href: string, paths: readonly string[] | null = artifacts) {
    const link = createElement(MessageLink, { href }, "doc");
    return renderToStaticMarkup(
      paths === null
        ? link
        : createElement(
            MessageArtifactPathsContext.Provider,
            { value: paths },
            link,
          ),
    );
  }

  it("rewrites a uniquely matching relative link to the artifact URL", () => {
    // 标记目的地到达了成像器%-编码。
    const html = render("final%20report.md");
    expect(html).toContain(`href="${reportURL}"`);
    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noopener noreferrer"');
    expect(html).toContain("text-primary");
    expect(render("./final report.md")).toContain(`href="${reportURL}"`);
    expect(render("././outputs/notes.md")).toContain(`href="${notesURL}"`);
  });

  it("keeps ?query and #fragment suffixes on the rewritten URL", () => {
    expect(render("notes.md?v=2#part-1")).toContain(
      `href="${notesURL}?v=2#part-1"`,
    );
  });

  it("renders ambiguous or unmatched links as text, never a relative href", () => {
    for (const href of ["shared.md", "missing.md", "./missing.md"]) {
      const html = render(href);
      expect(html).not.toContain("<a");
      expect(html).not.toContain("href=");
      expect(html).toContain("<span");
      expect(html).toContain("doc");
    }
    // 产物列表为空，直到会话状态负载。
    expect(render("notes.md", [])).not.toContain("href=");
  });

  it("renders traversal paths inert and preserves non-artifact links", () => {
    for (const href of ["../notes.md", "..%2fnotes.md"]) {
      const html = render(href);
      expect(html).not.toContain("<a");
      expect(html).not.toContain("href=");
      expect(html).not.toContain("/api/threads/");
    }
    const external = render("https://example.com/notes.md");
    expect(external).toContain('href="https://example.com/notes.md"');
    expect(external).toContain('target="_blank"');
    expect(render("#notes.md")).toContain('href="#notes.md"');
    expect(render("mailto:a@example.com")).toContain(
      'href="mailto:a@example.com"',
    );
    expect(render("/workspace/chats/new")).toContain(
      'href="/workspace/chats/new"',
    );
  });

  it("styles /mnt/ artifact links like other links", () => {
    const html = render("/mnt/user-data/outputs/chart.png?v=2#detail");
    expect(html).toContain(
      'href="/api/threads/thread-1/artifacts/mnt/user-data/outputs/chart.png?v=2#detail"',
    );
    expect(html).toContain('target="_blank"');
    expect(html).toContain("text-primary");
  });

  it("leaves relative links alone outside the message list", () => {
    expect(render("missing.md", null)).toContain('href="missing.md"');
    const GenericLink = createMarkdownLinkComponent();
    expect(
      renderToStaticMarkup(
        createElement(
          MessageArtifactPathsContext.Provider,
          { value: artifacts },
          createElement(GenericLink, { href: "notes.md" }, "doc"),
        ),
      ),
    ).toContain('href="notes.md"');
  });
});
