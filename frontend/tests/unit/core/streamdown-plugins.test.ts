import { expect, test } from "@rstest/core";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { artifactMarkdownPlugins } from "@/components/workspace/artifacts/markdown-preview-plugins";
import { ArtifactLink } from "@/components/workspace/citations/artifact-link";
import { createMarkdownLinkComponent } from "@/components/workspace/messages/markdown-link";
import {
  SafeStreamdown,
  streamdownPlugins,
  toStreamdownComponents,
} from "@/core/streamdown";

function renderArtifactMarkdown(content: string) {
  return renderToStaticMarkup(
    createElement(
      SafeStreamdown,
      {
        ...artifactMarkdownPlugins,
        components: toStreamdownComponents({ a: ArtifactLink }),
      },
      content,
    ),
  );
}

function renderSharedMarkdown(content: string) {
  return renderToStaticMarkup(
    createElement(SafeStreamdown, streamdownPlugins, content),
  );
}

// 镜像记忆设置页面:共享预设外加它通过的安全链
// 接组件被存储/ LLM - 生成的概要内容。
function renderMemorySummaryMarkdown(content: string) {
  return renderToStaticMarkup(
    createElement(
      SafeStreamdown,
      {
        ...streamdownPlugins,
        components: toStreamdownComponents({
          a: createMarkdownLinkComponent(),
        }),
      },
      content,
    ),
  );
}

test("adds GitHub-style heading anchors to artifact markdown previews", () => {
  const html = renderArtifactMarkdown(
    ["[概述](#概述)", "", "## 概述"].join("\n"),
  );

  // 锁定器保持了 sanize 的用户-内容-块块前缀。
  // 碎片链接被翻译为前缀的id,这样它们仍然能解析。
  expect(html).toContain('href="#user-content-%E6%A6%82%E8%BF%B0"');
  expect(html).toContain('id="user-content-概述"');
  expect(html).not.toContain('id="概述"');
  expect(html).not.toContain("target=");
});

test("scoped heading anchors cannot mint clobberable ids", () => {
  const html = renderArtifactMarkdown(
    ["## current", "", "[go](#current)", "", "## forms"].join("\n"),
  );

  // `id="current"` 标题是 DOM- 被打
  // 穿的外形重置安全防护。 瞄准弹必须保持用户内容的前缀。
  expect(html).toContain('id="user-content-current"');
  expect(html).not.toContain('id="current"');
  // 页面中分出出链接翻译为前缀锚。
  expect(html).toContain('href="#user-content-current"');
  expect(html).not.toContain('href="#current"');
});

test("identical artifact markdown renders stable anchors across renders", () => {
  // 由插件名称来流出统一处理器，所以被瞄准的弹簧弹
  // 能活过parses——它必须每棵树重置，或者同
  // 一标题的第二个渲染得到一个-1后缀，不断增长。
  const content = ["## Stable heading", "", "## Stable heading"].join("\n");
  const first = renderArtifactMarkdown(content);
  const second = renderArtifactMarkdown(content);

  // 向下流分解块，所以两个标题都得到底弹。后卫是
  // 重复 RENDERS,不会长出-1/-2后缀。
  expect(first).toContain('id="user-content-stable-heading"');
  expect(second).toContain('id="user-content-stable-heading"');
  expect(first).not.toContain("user-content-stable-heading-1");
  expect(second).not.toContain("user-content-stable-heading-1");
  expect(second).not.toContain("user-content-stable-heading-2");
});

test("footnote references survive the sanitize clobber prefix", () => {
  // 注释- 重音发出前置的脚注锚( 用户- 内容- fn-1) ;
  // 进行消毒会同时给ID双前缀而留下hrefs单前缀。
  // rehypeClobberFragments 将ids 调回一
  // 个前缀并翻译出未被固定的片段hrefs,所以前后引用会不断解。
  const html = renderSharedMarkdown(
    [
      "Body with a note[^1] and a second[^2].",
      "",
      "[^1]: First note.",
      "[^2]: Second note.",
    ].join("\n"),
  );

  // 倒流让脚注 refs/backrefs作为其链接组件(按钮)
  // ,所以 DOM 合同是id一面:在脚注/list ids上
  // 单块前缀，从不重复，匹配链接组件收到的参考hrefs(在
  // React 映射之前#user-content-fn-1).
  expect(html).not.toContain("user-content-user-content-");
  expect(html).toContain('id="user-content-fn-1"');
  expect(html).toContain('id="user-content-fn-2"');
  expect(html).toContain('id="user-content-footnote-label"');
});

test("does not add heading anchors to the shared streamdown plugin config", () => {
  const html = [
    renderSharedMarkdown("## Summary"),
    renderSharedMarkdown("## Summary"),
  ].join("");

  expect(html).not.toContain('id="summary"');
});

// 存储- XSS 请求数据:敌对的标记下行，在任何变速道上都不得降解为可执
// 行/可点击 DOM. Streamd@2.5将其默认的[rehype-raw,
// rehype-sanitize,rehype-harden]链替换为
// 任何调用器通过 rehypePlugins,因此被测试的自定义链必须携带自
// 己的消毒步骤(core/stream down/ plugins.ts.
const XSS_PAYLOAD = [
  '<a href="javascript:alert(1)">click-me</a>',
  '<img src="x" onerror="alert(2)" />',
  "<script>alert(3)</script>",
  '<iframe src="https://evil.example"></iframe>',
  '<details style="position:fixed" ontoggle="alert(4)">',
  "  <summary>spoofed</summary>body",
  "</details>",
  "<style>body { background: red }</style>",
].join("\n");

test("sanitizes hostile HTML in artifact markdown previews", () => {
  const html = renderArtifactMarkdown(XSS_PAYLOAD);

  // 无法执行或点击等效的参数存在。
  expect(html).not.toContain("javascript:");
  expect(html).not.toContain("onerror");
  expect(html).not.toContain("ontoggle");
  expect(html).not.toContain("<script");
  expect(html).not.toContain("<iframe");
  expect(html).not.toContain("<style");
  // `script` 与孩子一起剥去;iframe/type被解开。
  expect(html).not.toContain("alert(3)");
  // 投放 UI 的 CSS 打入(属性和标签)
  expect(html).not.toContain("position:fixed");
  // 合法作者 HTML,可见链接标签活下来。
  expect(html).toContain("<details");
  expect(html).toContain("<summary");
  expect(html).toContain("click-me");
});

test("sanitizes hostile HTML in memory summary markdown", () => {
  const html = renderMemorySummaryMarkdown(XSS_PAYLOAD);

  expect(html).not.toContain("javascript:");
  expect(html).not.toContain("onerror");
  expect(html).not.toContain("ontoggle");
  expect(html).not.toContain("<script");
  expect(html).not.toContain("<iframe");
  expect(html).not.toContain("<style");
  expect(html).not.toContain("alert(3)");
  expect(html).not.toContain("position:fixed");
  // 链接标签保持可见但永远不会成为javascript:
  // socket(流下图像组件合法地出出href="x"预装).
  expect(html).toContain("click-me");
  expect(html).not.toContain('href="javascript');
});

test("sanitize step preserves legitimate artifact HTML", () => {
  const html = renderArtifactMarkdown(
    [
      '<div align="center">centered</div>',
      "",
      "<table><thead><tr><th>H1</th></tr></thead><tbody><tr><td>D1</td></tr></tbody></table>",
      "",
      '<img src="https://example.com/chart.png" alt="chart" width="100" />',
    ].join("\n"),
  );

  expect(html).toContain('align="center"');
  expect(html).toContain("<table");
  expect(html).toContain("<th");
  expect(html).toContain("<td");
  expect(html).toContain('src="https://example.com/chart.png"');
  expect(html).toContain('width="100"');
});

test("sanitize step does not break KaTeX math rendering", () => {
  const html = renderArtifactMarkdown(
    ["Inline $x^2$ math", "", "$$", "E=mc^2", "$$"].join("\n"),
  );

  // Rehype-katex在消毒步骤后运行。它的输出
  // 仍然必须产生(既能内线又能显示数学标记能活过消毒).
  expect(html.match(/class="katex"/g)?.length).toBeGreaterThanOrEqual(2);
});
