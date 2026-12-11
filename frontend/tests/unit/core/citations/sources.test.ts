import { describe, expect, it } from "@rstest/core";

import {
  extractCitationSources,
  formatCitationMarkdownReference,
} from "@/core/citations/sources";

describe("extractCitationSources", () => {
  it("extracts citation markdown links in first-seen order", () => {
    const markdown = [
      "Deep research needs evidence [citation:Paper A](https://example.com/a).",
      "A second claim cites [citation:Report B](https://news.example.org/report?x=1).",
    ].join("\n");
    const firstIndex = markdown.indexOf("[citation:Paper A]");
    const secondIndex = markdown.indexOf("[citation:Report B]");

    expect(extractCitationSources(markdown)).toEqual([
      {
        id: "https://example.com/a",
        title: "Paper A",
        url: "https://example.com/a",
        domain: "example.com",
        count: 1,
        occurrences: [{ index: firstIndex, title: "Paper A" }],
      },
      {
        id: "https://news.example.org/report?x=1",
        title: "Report B",
        url: "https://news.example.org/report?x=1",
        domain: "news.example.org",
        count: 1,
        occurrences: [{ index: secondIndex, title: "Report B" }],
      },
    ]);
  });

  it("deduplicates repeated citation URLs and preserves occurrence titles", () => {
    const markdown = [
      "First [citation:Original Title](https://example.com/research).",
      "Later [citation:Updated Title](https://example.com/research).",
    ].join("\n");
    const firstIndex = markdown.indexOf("[citation:Original Title]");
    const secondIndex = markdown.indexOf("[citation:Updated Title]");

    expect(extractCitationSources(markdown)).toEqual([
      {
        id: "https://example.com/research",
        title: "Original Title",
        url: "https://example.com/research",
        domain: "example.com",
        count: 2,
        occurrences: [
          { index: firstIndex, title: "Original Title" },
          { index: secondIndex, title: "Updated Title" },
        ],
      },
    ]);
  });

  it("ignores normal links, image links, and citations inside fenced code", () => {
    const markdown = [
      "[Normal](https://example.com/normal)",
      "![citation:Image](https://example.com/image.png)",
      "```md",
      "[citation:Example](https://example.com/example)",
      "```",
      "Real source [citation:Real](https://example.com/real).",
    ].join("\n");
    const realIndex = markdown.indexOf("[citation:Real]");

    expect(extractCitationSources(markdown)).toEqual([
      {
        id: "https://example.com/real",
        title: "Real",
        url: "https://example.com/real",
        domain: "example.com",
        count: 1,
        occurrences: [{ index: realIndex, title: "Real" }],
      },
    ]);
  });

  it("keeps every source when citations are directly adjacent", () => {
    const markdown =
      "[citation:A](https://example.com/a)[citation:B](https://example.com/b)[citation:C](https://example.com/c)";

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/a",
      "https://example.com/b",
      "https://example.com/c",
    ]);
  });

  it("keeps URLs that contain multiple balanced parenthetical groups", () => {
    const markdown = "[citation:W](https://en.wikipedia.org/wiki/Foo_(a)_(b))";

    expect(extractCitationSources(markdown)[0]).toMatchObject({
      url: "https://en.wikipedia.org/wiki/Foo_(a)_(b)",
      domain: "en.wikipedia.org",
    });
  });

  it("ignores citations inside inline code spans", () => {
    const markdown =
      "Example: `[citation:X](https://x.com/inline)` then real [citation:Real](https://example.com/real).";

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps a citation whose paragraph sits between two unclosed backtick runs", () => {
    // 内线跨度不能跨出一行空白，所以这里既不会出现偏差回回
    // 击打开一个跨度，引文是已渲染的链接，而不是样本代码。
    const markdown = [
      "Install it with `npm i",
      "",
      "The upstream guide is [citation:Docs](https://example.com/docs).",
      "",
      "Then run `npm start` to serve it.",
    ].join("\n");

    const sources = extractCitationSources(markdown);

    expect(sources.map((source) => source.url)).toEqual([
      "https://example.com/docs",
    ]);
    expect(sources[0]?.occurrences[0]?.index).toBe(
      markdown.indexOf("[citation:Docs]"),
    );
  });

  it("still masks a code span that closes inside its own paragraph", () => {
    const markdown = [
      "Install it with `npm i",
      "",
      "Example: `[citation:Fake](https://example.com/fake)` then real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("ends a paragraph on a CRLF blank line, as the inline scanner does", () => {
    const markdown =
      "Install it with `npm i\r\n\r\nThe upstream guide is [citation:Docs](https://example.com/docs).\r\n\r\nThen run `npm start` to serve it.";

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/docs",
    ]);
  });

  it("ignores citations inside an unclosed fenced code block", () => {
    const markdown = [
      "Streaming output:",
      "```md",
      "[citation:Streaming](https://example.com/streaming)",
    ].join("\n");

    expect(extractCitationSources(markdown)).toEqual([]);
  });

  it("ends an inline span at a heading, thematic break or list marker", () => {
    // CommonMark 段落也结束于这些块边界上，所以"使用
    // `npm" cannot steal the opener of ` npm
    // start"两行后，两行之间的引文是已渲染出的一个链接，而不是样本代码。
    for (const boundary of ["## Title", "---", "- item"]) {
      const markdown = [
        "Use `npm",
        boundary,
        "See [citation:X](https://example.com/x) and `npm start`.",
      ].join("\n");

      expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
        "https://example.com/x",
      ]);
    }
  });

  it("ends an inline span at a blank line inside a blockquote", () => {
    const markdown = [
      "> Install it with `npm i",
      ">",
      "> The guide is [citation:Docs](https://example.com/docs) and `npm start`.",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/docs",
    ]);
  });

  it("masks citations inside a fenced block nested in a list item", () => {
    // 栅栏被缩入列表标记上，因此承认它需要容
    // 器前缀。内部的空白线保持横跨段落的开口。
    const markdown = [
      "- run:",
      "    ```md",
      "    [citation:Fake1](https://example.com/fake1)",
      "",
      "    [citation:Fake2](https://example.com/fake2)",
      "    ```",
      "",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("masks a blockquoted fence, and stops at the line that ends the quote", () => {
    // 假1就在围栏内。空白线没有 `>` 标记，因此它关闭
    // 了块状方块——并用它关闭了围栏——这使假2再次成为
    // 了已成事实的链接。 验证了对正反的语句而不是用眼睛。
    const markdown = [
      "> ```md",
      "> [citation:Fake1](https://example.com/fake1)",
      "",
      "> [citation:Fake2](https://example.com/fake2)",
      "> ```",
      "",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake2",
      "https://example.com/real",
    ]);
  });

  it("masks a dedented citation that lands in an indented code block", () => {
    // 丢失 `>` 关闭了块引出和其中的栅栏， 但逃出行并不
    // 是免费的: 顶层的四列缩进是缩入的代码块， 因此假的
    // 仍然是编为代码。 校验了 moment-parse,
    // 其树为引出 > 代码， 代码， 引出> 代码， 第段。
    const markdown = [
      "> ```md",
      "    [citation:Fake](https://example.com/fake)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("counts a tab-indented escaping line as the same four-column run", () => {
    // 标签到达下一个标签站，所以 `\t` 是4个列和 `\t\t` )8个;
    // 两者都是缩进代码，打开器上所贴的标记无关紧要。
    const markdown = [
      ">\t```md",
      "\t[citation:Fake](https://example.com/fake)",
      ">\t```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps an indented run across a blank line inside it", () => {
    // CRLF 变体将空白分级:在"\n"
    // 上分出后，空白行仍会带有"\r",
    // 读作内容清除了跑道并让"假2"通过。
    for (const eol of ["\n", "\r\n"]) {
      const markdown = [
        "> ```md",
        "    [citation:Fake1](https://example.com/fake1)",
        "",
        "    [citation:Fake2](https://example.com/fake2)",
        "> ```",
        "Real [citation:Real](https://example.com/real).",
      ].join(eol);

      expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
        "https://example.com/real",
      ]);
    }
  });

  it("masks the indented code block that follows the blank line ending a quoted fence", () => {
    // 空白行会结束块引出，而后四相行是顶级缩进的
    // 代码块，因此假相保留了代码而不是以"幽灵"
    // 来表面来源。 校验了针对语句-parse.
    const markdown = [
      "> ```md",
      "",
      "    [citation:Fake](https://example.com/fake)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("renders the paragraph that follows the blank line ending a quoted fence", () => {
    // 两列是段落地，所以待取引
    // 出不得遮掩其分类的行:这
    // 把边界与上面的四列相接。
    const markdown = [
      "> ```md",
      "",
      "  [citation:Para](https://example.com/para)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/para",
      "https://example.com/real",
    ]);
  });

  it("measures a quote escape against the list item the quote sat in", () => {
    // 引文是列表项的一个孩子，项目比它
    // 活用多，所以四列缩进仅超过项目内
    // 容栏:引文是段落内容，而不是缩进的
    // 代码块。验证时与语句-参数相对。
    const markdown = [
      "- item",
      "  > ```md",
      "    [citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("still masks a quote escape indented past the surviving list item", () => {
    // 六列是四行过项目内容列，所以被逃
    // 出行确实会启动缩入的代码块——在
    // 结束项目和跑后未缩入行，再渲染。
    const markdown = [
      "- item",
      "  > ```md",
      "      [citation:Fake](https://example.com/fake)",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("ends the indented run at a dedent so that citation renders again", () => {
    // 运行所允许的无项段落内有两列， 因此第二列
    // 引文是已渲染的链接， 而上面的四列一则会保留
    // code.
    const markdown = [
      "> ```md",
      "    [citation:Code](https://example.com/code)",
      "  [citation:Para](https://example.com/para)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/para",
      "https://example.com/real",
    ]);
  });

  it("resumes normal scanning once an indented run meets a quoted line", () => {
    // 跑道以 `> [citation:Quoted]` 结束，这
    // 又引出内容， `> ``` '下方打开了最后一行所逃出之栅栏。
    const markdown = [
      "> ```md",
      "    [citation:Fake](https://example.com/fake)",
      "> [citation:Quoted](https://example.com/quoted)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/quoted",
      "https://example.com/real",
    ]);
  });

  it("does not mask an escaping citation three columns in", () => {
    // 三列不足以启动缩进的代码块，所以行
    // 是顶级段落，其引文是真实的渲染链接，
    // 这把阈值与上面的四列大小写相比。
    const markdown = [
      "> ```md",
      "   [citation:Fake](https://example.com/fake)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/real",
    ]);
  });

  it("does not open a fence from a backtick run in the middle of a line", () => {
    const markdown = [
      "Run ```md please",
      "[citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps a fence open across a shorter backtick run inside it", () => {
    const markdown = [
      "````md",
      "```",
      "[citation:Inside](https://example.com/inside)",
      "```",
      "````",
      "",
      "Outside [citation:Outside](https://example.com/outside).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/outside",
    ]);
  });

  it("keeps an indented top-level fence open for unindented content", () => {
    // 开口人自己的缩进不是容器缩入:
    // 内容行可能比标记更左侧坐入，最
    // 接近的要回到开口人的三个列内。
    const markdown = [
      "Intro text.",
      "  ```md",
      "[citation:Fake](https://example.com/fake)",
      "  ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("treats a four-space indented marker inside a column-zero fence as content", () => {
    const markdown = [
      "```md",
      "    ```",
      "[citation:Fake](https://example.com/fake)",
      "```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not open a fence from a marker indented four columns at the top level", () => {
    // 容器内容栏上方有四列是缩入的码块，不是打
    // 开栅栏的码块，所以下面的引文会成为链接。
    const markdown = [
      "    ```md",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("still opens a fence from a marker indented three columns at the top level", () => {
    // 极限是三列，所以下个箱子会
    // 把边界钉上而不是过量地射出。
    const markdown = [
      "   ```md",
      "[citation:Fake](https://example.com/fake)",
      "   ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not open a fence from a list marker with no space after it", () => {
    // `-` 之后必须先缩进后开始列表项，所以 `-```
    // md'是普通段落文本，后面没有任何是代码。
    const markdown = [
      "-```md",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("counts a tab after a list marker as columns when it sizes the item", () => {
    // `-<TAB>` 向下行四栏站推进，因
    // 此此项目的内容从第四栏开始，引用的两
    // 处空间已经留下了栅栏，而不是坐入其中。
    const markdown = [
      "-\t```md",
      "  [citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("ends a fence when a line drops out of the inner blockquote", () => {
    const markdown = [
      ">> ```md",
      ">> [citation:Fake](https://example.com/fake)",
      "> Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("lets a citation after a list-nested quote escape its fence", () => {
    // `- > ``` md
    // ` opens the quote behind a list marker, so the line has no leading `
    // 用于线起模式， 即使真的引用了栅栏。 下面
    // 的缩写引用在项目内容栏上方的两个栏上， 是一个段落而不是缩写代码块。
    const markdown = [
      "- > ```md",
      "    [citation:Fake](https://example.com/fake)",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/real",
    ]);
  });

  it("ends a list-nested quote fence at its first unquoted line", () => {
    const markdown = [
      "- > ```md",
      "    [citation:One](https://example.com/one)",
      "     [citation:Two](https://example.com/two)",
      "\t[citation:Three](https://example.com/three)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/one",
      "https://example.com/two",
      "https://example.com/three",
    ]);
  });

  it("escapes a quote fence nested behind a star marker", () => {
    const markdown = [
      "* > ```md",
      "  [citation:Fake](https://example.com/fake)",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/real",
    ]);
  });

  it("escapes a quote fence nested behind an ordered marker", () => {
    // `1. ` 给项目一个由三部分组成的内容栏，
    // 所以四个缩入的栏是一列内容而并非缩入的代码块。
    const markdown = [
      "1. > ```md",
      "    [citation:Fake](https://example.com/fake)",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/real",
    ]);
  });

  it("keeps a list-nested quote open for a line that carries its marker", () => {
    // 以上案例的镜像: `>` 二行上指引文没有
    // 结束，因此这里没有关于出逃路径的文字适用。
    const markdown = [
      "- >> ```md",
      ">> [citation:Fake](https://example.com/fake)",
      "> [citation:Mid](https://example.com/mid)",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/mid",
      "https://example.com/real",
    ]);
  });

  it("ends a list-nested fence at a closer that is itself inside the quote", () => {
    const markdown = [
      "- > ```md",
      "> [citation:Fake](https://example.com/fake)",
      "> ```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/real",
    ]);
  });

  it("gives a quoted closer its full three-column budget", () => {
    // 在 `>` 之后的一个可选空间属于块引号
    // 标记，而不是栅栏，所以 `>` 加上四个
    // 相距相近的空格相加为三列相加而关闭了块。
    const markdown = [
      "> ```md",
      "> [citation:Fake](https://example.com/fake)",
      ">    ```",
      "> [citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not let a marker with an info string close the fence", () => {
    // 关闭的围栏是裸露的，因此 ` ``` 文本`此处是
    // 文字内容和在它留在街区内而不是成为来源之后的引用。
    const markdown = [
      "```md",
      "```text",
      "[citation:Fake](https://example.com/fake)",
      "```",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not close a fence from list-looking content inside it", () => {
    // 围成的地块 `- ``` 内是字面内容:关闭的
    // 地块可能带有凹陷和标记，其他的则没有。 把它看成
    // 是更接近的漏出，而真正的更接近的则掩盖了真实。
    const markdown = [
      "```md",
      "- ```",
      "[citation:Fake](https://example.com/fake)",
      "```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("closes a list-nested fence at the item's content column", () => {
    // 同一规则规定，一个集装箱更深: `- ``` md
    // ` opens the fence at the list item's content column, `
    // - ``` ` 保留了文字内容，而该栏的裸体 ` ``` ' 关闭了它。
    // eye.
    const markdown = [
      "- ```md",
      "  - ```",
      "  [citation:Fake](https://example.com/fake)",
      "  ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not open a backtick fence whose info string holds a backtick", () => {
    // ` ``` md `x` "是段落文本，所以
    // 下面的引用是读者可以达到的链接，决不能被蒙上。
    const markdown = [
      "```md `x`",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("opens a tilde fence whatever its info string says", () => {
    // 蒂尔德栅栏取回信息字符串中的回击，因此上
    // 方的边界是"标记"字符，而不是被子规则。
    const markdown = [
      "~~~md `x`",
      "[citation:Fake](https://example.com/fake)",
      "~~~",
      "Real [citation:Real](https://example.com/real).",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps a literal quote marker inside an open list fence", () => {
    // 一旦一个栅栏打开了它的行是字面的，所以这里
    // 的 `>` 是代码而不是一个新的块引用。把
    // 它当作一个容器来读，使行看起来凹为零栏，
    // 它从一栏二列表的栏上逃出，并浮出样本的引用，
    // 同时重新解释真正的更接近的为顶级开口器。
    const markdown = [
      "- ```md",
      "  > example",
      "  [citation:Fake](https://example.com/fake)",
      "  ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps a citation on a literal quote line inside a list fence", () => {
    // 与引用行本身的引用内容相同的形状: 它仍然为代码。
    const markdown = [
      "- ```md",
      "  > [citation:Fake](https://example.com/fake)",
      "  ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps a citation inside a fence opened behind several list markers", () => {
    // `- - - ``` md'是第三列表项中的一栏，
    // 其内容栏为六道。 记录中只有第一个标记将栅栏放入第
    // 二栏，而第二栏拒绝有效开口器，因为其容器有四个栏。
    const markdown = [
      "- - - ```md",
      "      [citation:Fake1](https://example.com/fake1)",
      "",
      "      [citation:Fake2](https://example.com/fake2)",
      "      ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps a literal quote marker inside a quoted list fence", () => {
    // 栅栏已经消耗了它打开的引号，所以这里的第二 `>`
    // 字面代码是 `linePosition()` 剥
    // 去两个标记，这使得样条线看起来在栅栏柱上凹出，并提
    // 前结束了栅栏一行，将出物器显示的引号以代码来表面。
    const markdown = [
      "> - ```md",
      ">   > example",
      ">   [citation:Fake](https://example.com/fake)",
      ">   ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("keeps the list item open across a lazy paragraph continuation", () => {
    // 段落文字中一条未缩入的行继续保留段落，
    // 而不是留下，因此项目的内容栏仍然测量
    // 了两栏的栅栏。将项目按零栏记录了栅栏，
    // 该栏将未缩入的引文吞入了输入的结尾。
    const markdown = [
      "- note",
      "lazy continuation",
      "",
      "  ~~~md",
      "  sample",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("reads five columns after a list marker as indented code, not padding", () => {
    // 最多只有4列白空平板一列表标记。第5个
    // 属于内容为2个的条目内一个缩入的代码块。
    // 整个运行记录了第六栏，所以双空栅栏看起来像一个
    // 留下了物品的凹痕和被藏到 EOF 后被引用的字。
    const markdown = [
      "-     code",
      "",
      "  ~~~md",
      "  sample",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("restores the enclosing list when an ordinary quote ends", () => {
    // 空白行结束 `> note`,但列表项比引文
    // 有效，所以双空格栅栏仍然属于一个其内容为2个
    // 栏目的栏目。引用栏0时，该栏留下了该栏目，并用
    // 它结束未关闭的栏目，这使它成为已实现的链接。
    const markdown = [
      "- item",
      "  > note",
      "",
      "  ~~~md",
      "  [citation:Fake](https://example.com/fake)",
      "  sample",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("restores the enclosing list when a quote ends at the fence line", () => {
    // 同一出口没有空白行:栅栏不能被块引出来懒
    // 散地继续，所以 `~~~md` 已经留
    // 下了引出，且物品的一栏是以下行所计量的。
    const markdown = [
      "- item",
      "  > note",
      "  ~~~md",
      "  [citation:Fake](https://example.com/fake)",
      "  sample",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("restores the enclosing list after a two-deep quote ends", () => {
    const markdown = [
      "- item",
      "  >> note",
      "",
      "  ~~~md",
      "  [citation:Fake](https://example.com/fake)",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not open a fence from an ordered marker that cannot interrupt a paragraph", () => {
    // 命令列表从1开始，不能中断一段落，所
    // 以所有三行都是一段落，其引文会发出。
    const markdown = [
      "Intro",
      "2. ~~~md",
      "   [citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("does not open a fence from a non-interrupting marker inside an item paragraph", () => {
    const markdown = [
      "- item",
      "  2. ~~~md",
      "     [citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("still opens a fence from a `1.` marker that does interrupt the paragraph", () => {
    const markdown = [
      "Intro",
      "1. ~~~md",
      "   [citation:Fake](https://example.com/fake)",
    ].join("\n");

    expect(extractCitationSources(markdown)).toEqual([]);
  });

  it("still opens a fence from a `2.` marker after a block boundary", () => {
    // 空白行会关闭段落，因此被订购的物品会启
    // 动一个真正的容器，其栅栏会再次隐藏引用。
    const markdown = [
      "Intro",
      "",
      "2. ~~~md",
      "   [citation:Fake](https://example.com/fake)",
    ].join("\n");

    expect(extractCitationSources(markdown)).toEqual([]);
  });

  it("keeps the citation a newly entered quote renders as a paragraph", () => {
    // 与标语相接而不是与规则相接:这些行的注解树是块引文
    // > [第2段
    // ```md", paragraph with the Fake link, code], so `
    // 2. ```md` 绝不成为新引文中的
    // 列表项目，而 `> ``` `是未关闭栅栏的开口者。
    const markdown = [
      "Intro",
      "> 2. ```md",
      ">",
      ">    [citation:Fake](https://example.com/fake)",
      ">    ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/fake",
      "https://example.com/real",
    ]);
  });

  it("ends the paragraph for a setext underline over LF", () => {
    const markdown = [
      "Intro",
      "---",
      "2. ```md",
      "   [citation:Fake1](https://example.com/fake1)",
      "",
      "   [citation:Fake2](https://example.com/fake2)",
      "   ```",
      "[citation:Real](https://example.com/real)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("ends the paragraph for a setext underline over CRLF", () => {
    // 后行"\r"属于行尾，所以 `---` 仍然是一出定
    // 格下划线，段落已过: `2.` 打开了真实的列表，其
    // 引用词都是被栅栏编码的。 ` ``` '线关闭了栅栏，
    // 而不是开始一个新的线来隐藏所引用的引用词到 EOF.
    const markdown = [
      "Intro",
      "---",
      "2. ```md",
      "   [citation:Fake1](https://example.com/fake1)",
      "",
      "   [citation:Fake2](https://example.com/fake2)",
      "   ```",
      "[citation:Real](https://example.com/real)",
    ].join("\r\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/real",
    ]);
  });

  it("uses the source domain when the citation label is generic", () => {
    const markdown = "See [citation:Source](https://www.example.com/path).";

    expect(extractCitationSources(markdown)[0]).toMatchObject({
      title: "example.com",
      domain: "example.com",
      url: "https://www.example.com/path",
    });
  });
});

describe("scans a deeply repeated blockquote chain in one pass", () => {
  // 测试/e2e/ user-message-plain-text.spec.ts
  // 使一个 AI 信息，其整体为一
  // 行上千 `>` 标记，引用证在渲染器之前在文字上运行。
  // 读取容器时，一个栅栏标记可能坐到每个位置一次:交替可以占
  // 用空间，要么作为自己的一步，要么作为下一个标记的垫地。
  // 描述相同的前缀， 所以没有栅栏的行会让引擎全部列出。
  // 根据文件守护者的模式， 检查成本大约为1秒，
  // 计分为26个标记， 并且每个标记的长度大约为2倍，
  // 因此一个三千个标记的行永远不会返回。 预算比
  // 一个通过所带的要多两个数量级， 从而将增长定在了。
  // 而不是机器，没有
  const shapes: Array<[string, string]> = [
    ["> ".repeat(26) + "deep", "26-level quote"],
    ["- " + "> ".repeat(26) + "deep-list", "26-level quote behind a list"],
    ["> ".repeat(3000) + "deep", "3000-level quote"],
    ["- " + "> ".repeat(3000) + "deep-list", "3000-level quote behind a list"],
  ];

  for (const [markdown, label] of shapes) {
    it(`masks nothing in the ${label} shape within one pass of the line`, () => {
      const started = performance.now();
      const sources = extractCitationSources(markdown);

      expect(sources).toEqual([]);
      expect(performance.now() - started).toBeLessThan(500);
    });
  }

  it("still reaches a citation that follows a deep quote chain", () => {
    // 跳过扫描会让每个大小写都保持绿色以上，所以同样
    // 的形状会被检查为真实的工作，以便找到之后的外观。
    const markdown = [
      "> ".repeat(26) + "deep",
      "[citation:Deep](https://example.com/deep)",
    ].join("\n");

    expect(extractCitationSources(markdown).map((s) => s.url)).toEqual([
      "https://example.com/deep",
    ]);
  });
});

describe("formatCitationMarkdownReference", () => {
  it("formats a source as a reusable markdown reference", () => {
    const [source] = extractCitationSources(
      "Evidence [citation:Paper A](https://example.com/a).",
    );

    expect(formatCitationMarkdownReference(source!)).toBe(
      "[Paper A](https://example.com/a)",
    );
  });
});
