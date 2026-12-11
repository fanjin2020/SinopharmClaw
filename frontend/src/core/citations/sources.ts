export type CitationOccurrence = {
  index: number;
  title: string;
};

export type CitationSource = {
  id: string;
  title: string;
  url: string;
  domain: string;
  count: number;
  occurrences: CitationOccurrence[];
  knowledge?: RetrievalSource;
};

export type RetrievalSource = {
  id: string;
  provider: string;
  title: string;
  excerpt: string;
  dataset_name?: string;
  url?: string;
  page?: number;
};

/** 卫生前缀为碎片目的地，以防止 DOM 被打出血来。 */
export function retrievalSourceId(href: string | undefined): string | null {
  return (
    /^#(?:user-content-)?knowledge-source-([a-f0-9]{32})$/.exec(
      href ?? "",
    )?.[1] ?? null
  );
}

/** SDK 消息对象是不可改变的。每个对象的缓存不保留历史。 */
export function createKnowledgeSourceReader() {
  const cache = new WeakMap<object, RetrievalSource[]>();
  return (message: object): RetrievalSource[] => {
    let sources = cache.get(message);
    if (!sources) {
      sources = readKnowledgeSources([message]);
      cache.set(message, sources);
    }
    return sources;
  };
}

const KNOWLEDGE_REFERENCE_RE =
  /(?<!!)\[citation:\s*((?:\\.|[^\]\\])+?)\]\((#knowledge-source-[a-f0-9]{32})\)/gi;

function exceedsTextLimit(text: string, limit: number): boolean {
  // JSON Schema/Pydantic 计数码分。避免为短文分出。
  return text.length > limit && [...text].length > limit;
}

/** 来源只接受有证据的工具产物，包括回放。 */
export function readKnowledgeSources(
  messages: readonly unknown[],
): RetrievalSource[] {
  const sources = new Map<string, RetrievalSource>();
  for (const value of messages) {
    if (!value || typeof value !== "object") continue;
    const message = value as Record<string, unknown>;
    if (message.type !== "tool" || typeof message.content !== "string")
      continue;
    const artifact = message.artifact as Record<string, unknown> | undefined;
    const rawSources = Array.isArray(artifact?.knowledge_sources)
      ? artifact.knowledge_sources
      : artifact?.retrieval_sources;
    if (artifact?.knowledge_sources_version !== 1 || !Array.isArray(rawSources))
      continue;
    for (const raw of rawSources.slice(0, 100) as unknown[]) {
      if (!raw || typeof raw !== "object") continue;
      const source = raw as Record<string, unknown>;
      if (
        typeof source.id !== "string" ||
        !/^[a-f0-9]{32}$/.test(source.id) ||
        typeof source.provider !== "string" ||
        !source.provider.trim() ||
        exceedsTextLimit(source.provider, 100) ||
        typeof source.title !== "string" ||
        !source.title.trim() ||
        exceedsTextLimit(source.title, 500) ||
        typeof source.excerpt !== "string" ||
        !source.excerpt.trim() ||
        exceedsTextLimit(source.excerpt, 100_000) ||
        (source.dataset_name !== undefined &&
          (typeof source.dataset_name !== "string" ||
            exceedsTextLimit(source.dataset_name, 500)))
      )
        continue;
      if (
        source.page !== undefined &&
        (!Number.isSafeInteger(source.page) || (source.page as number) <= 0)
      )
        continue;
      if (
        source.url !== undefined &&
        (typeof source.url !== "string" || !normalizeUrl(source.url))
      )
        continue;
      if (
        !message.content.includes(source.excerpt) ||
        !message.content.includes(`#knowledge-source-${source.id}`)
      )
        continue;
      sources.set(source.id, {
        id: source.id,
        provider: source.provider,
        title: source.title,
        excerpt: source.excerpt,
        ...(typeof source.dataset_name === "string"
          ? { dataset_name: source.dataset_name }
          : {}),
        ...(typeof source.url === "string"
          ? { url: normalizeUrl(source.url)! }
          : {}),
        ...(typeof source.page === "number" ? { page: source.page } : {}),
      });
    }
  }
  return [...sources.values()];
}

// 使用非消耗性的外观后缀(? <!) 跳过图像链接(!
// [引用:.])而不吃边界字符，所以背对背引用两个字匹
// 配。 URL 子模式消耗非参数字符或平衡的(.)
// 组， 从而模糊不清的URL, 如。 /Foo_ (a)
// _(b) 存活下来，而不是在第一个内侧参数中切入。
const CITATION_LINK_RE =
  /(?<!!)\[citation:\s*([^\]]+?)\]\((https?:\/\/(?:[^\s()]|\([^\s()]*\))+)\)/gi;

const GENERIC_CITATION_TITLES = new Set(["source", "来源"]);

export function extractCitationSources(
  markdown: string,
  knowledgeSources: readonly RetrievalSource[] = [],
): CitationSource[] {
  if (!markdown) {
    return [];
  }

  const searchable = maskCitationCode(markdown);
  const sourcesByUrl = new Map<string, CitationSource>();

  for (const match of searchable.matchAll(CITATION_LINK_RE)) {
    const rawTitle = (match[1] ?? "").trim();
    const rawUrl = match[2] ?? "";
    const url = normalizeUrl(rawUrl);
    if (!url) {
      continue;
    }

    const domain = extractDomain(url);
    const title = normalizeTitle(rawTitle, domain);
    const index = match.index ?? 0;
    const existing = sourcesByUrl.get(url);

    if (existing) {
      existing.count += 1;
      existing.occurrences.push({ index, title });
      continue;
    }

    sourcesByUrl.set(url, {
      id: url,
      title,
      url,
      domain,
      count: 1,
      occurrences: [{ index, title }],
    });
  }

  const evidenceById = new Map(
    knowledgeSources.map((source) => [source.id, source]),
  );
  for (const match of searchable.matchAll(KNOWLEDGE_REFERENCE_RE)) {
    const reference = match[2]!;
    const evidence = evidenceById.get(
      reference.slice("#knowledge-source-".length),
    );
    if (!evidence) continue;
    const index = match.index ?? 0;
    const existing = sourcesByUrl.get(reference);
    if (existing) {
      existing.count += 1;
      existing.occurrences.push({ index, title: evidence.title });
    } else {
      sourcesByUrl.set(reference, {
        id: reference,
        title: evidence.title,
        url: reference,
        domain: evidence.provider,
        count: 1,
        occurrences: [{ index, title: evidence.title }],
        knowledge: evidence,
      });
    }
  }
  return Array.from(sourcesByUrl.values()).sort(
    (a, b) => a.occurrences[0]!.index - b.occurrences[0]!.index,
  );
}

export function formatCitationMarkdownReference(
  source: CitationSource,
): string {
  return `[${source.title}](${source.url})`;
}

function normalizeTitle(title: string, domain: string): string {
  const compact = title.replace(/\s+/g, " ").trim();
  if (!compact || GENERIC_CITATION_TITLES.has(compact.toLowerCase())) {
    return domain;
  }
  return compact;
}

function normalizeUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return null;
    }
    if (url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

function extractDomain(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./i, "");
  } catch {
    return url;
  }
}

// 将代码区域划出， 以实例为例， 代码内部引用不
// 会被刮去作为真实来源， 同时保留字符串长度(
// 和新行), 因此发生指数仍然与原标记下值一致。
export function maskCitationCode(markdown: string): string {
  return maskInlineCode(maskFencedCodeBlocks(markdown));
}

// 栅栏可以嵌入列表项或块状引出物中，因此其
// 标记可能位于容器前缀后并缩入容器。以前只有
// 柱-0形状被识别出来，而缩入的栅栏由于整
// 份文件背部的对接碰巧关闭而被意外地打空了。
// 安克:一个后背吸管跑入一行是内在代码，而不是开口。
// 列表标记仅在白色空间随行时才打开容器，因此
// `-``` md`是段落文本而不是一个打开栅栏的器。
//
// 容器前缀被扫描，而不是匹配。一个空间可以被读取，无
// 论是它之前的标记的贴上，还是它自己的一步，所以一个
// 相交 `>`,列表标记和空格描述同样的前缀的多种
// 方式:一行重复标记，没有栅栏，让引擎尝试全部，这在
// 标记计数中是指数化的，永远没有完成对上千人的标记。
// 标记中包含一个深引文信息。此循环访问每
// 个位置一次，在标记之前跳过粘贴不会丢
// 失任何东西，因为栅栏标记从来不是空格。
const CONTAINER_QUOTE_RE = />/y;
const CONTAINER_LIST_RE = /(?:[-+*]|\d{1,9}[.)])[ \t]/y;
const FENCE_OPEN_MARKER_RE = /(`{3,}|~{3,})/y;

type FenceOpener = { prefix: string; marker: string; consumed: number };

function fenceOpener(line: string): FenceOpener | null {
  let index = 0;
  for (;;) {
    while (line[index] === " " || line[index] === "\t") {
      index += 1;
    }
    CONTAINER_QUOTE_RE.lastIndex = index;
    if (CONTAINER_QUOTE_RE.test(line)) {
      index += 1;
      continue;
    }
    CONTAINER_LIST_RE.lastIndex = index;
    if (CONTAINER_LIST_RE.test(line)) {
      index = CONTAINER_LIST_RE.lastIndex;
      continue;
    }
    break;
  }
  FENCE_OPEN_MARKER_RE.lastIndex = index;
  const marker = FENCE_OPEN_MARKER_RE.exec(line)?.[0];
  if (marker === undefined) {
    return null;
  }
  return {
    prefix: line.slice(0, index),
    marker,
    consumed: index + marker.length,
  };
}

const BLOCKQUOTE_PREFIX_RE = /^(?:[ \t]*>)+/;
const LIST_ITEM_RE = /^(?:[-+*]|\d{1,9}[.)])[ \t]+/;
// 所订购标记的位数，因此扫描仪可以将 `1.` 项(
// 可能打断一段落)从 `2.` 项(可能不会)中分出。
const ORDERED_MARKER_DIGITS_RE = /^(\d{1,9})[.)][ \t]+/;

// 关闭的栅栏是缩进和标记，其他的则没有，因此不能
// 再利用 `fenceOpener`:扫描也接受列
// 表标记，一旦栅栏打开，这些标记就是平庸的内容。
const FENCE_CLOSER_RE = /^([ \t]*)(`{3,}|~{3,})/;

// 内线横跨区块边界，而不只是一行空白:见
// `inlineSpanStarts` 核心/信息
// / utils.ts 中形状和相匹配扫描仪。
const BLANK_LINE_RE = /^(?:[ \t]*>)*[ \t]*$/;
const ATX_HEADING_RE = /^(?:[ \t]*>)*[ \t]{0,3}#{1,6}(?:[ \t]|$)/;
const THEMATIC_BREAK_RE =
  /^(?:[ \t]*>)*[ \t]{0,3}(?:(?:=+|-+)[ \t]*|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|(?:-[ \t]*){3,})$/;
const INTERRUPTING_LIST_RE = /^(?:[ \t]*>)*[ \t]{0,3}(?:[-+*]|1[.)])[ \t]+\S/;

const INLINE_CODE_SPAN_RE = /(`+)[\s\S]*?\1/g;

// 从“从” `column` 结束 `text`,将标
// 签扩展到下一个四栏，停止前进 CommonMark 字
// 符计算会 `-\t` 当它真正到达第四栏时，两列宽。
function advanceColumns(column: number, text: string): number {
  let reached = column;
  for (const char of text) {
    reached += char === "\t" ? 4 - (reached % 4) : 1;
  }
  return reached;
}

function indentationColumns(text: string): number {
  let column = 0;
  for (const char of text) {
    if (char !== " " && char !== "\t") {
      break;
    }
    column += char === "\t" ? 4 - (column % 4) : 1;
  }
  return column;
}

// 一条被分割成块的行会将其坐入其中，文本位于最内
// 侧。最后一个 `>` 之后有一个可选的空间或标
// 签是引号标记自己的粘贴，而不是缩入，所以在任何
// 东西被测量之前都会被剥去:在三栏限制读取时，它
// 会留下更近的一面被作为四列来计算，然后被拒绝。
function quoteContext(line: string): { quoteDepth: number; rest: string } {
  const quoted = BLOCKQUOTE_PREFIX_RE.exec(line)?.[0];
  if (!quoted) {
    return { quoteDepth: 0, rest: line };
  }
  return {
    quoteDepth: quoted.split(">").length - 1,
    rest: line.slice(quoted.length).replace(/^[ \t]?/, ""),
  };
}

function splitIndentation(content: string): { indent: number; body: string } {
  const body = content.replace(/^[ \t]+/, "");
  return {
    indent: indentationColumns(content.slice(0, content.length - body.length)),
    body,
  };
}

// 一条行在被剥去后坐落的块引号:它有多深，其内
// 容从其中开始，然后缩入后则会出现文字。一条行
// 丢失了 `>` 的块引号，留下了有栅栏的块取
// 号，这就是为什么深度被计算而不是测试为布尔。
function linePosition(line: string): {
  quoteDepth: number;
  indent: number;
  body: string;
} {
  // 在"\n" a CRLF 结尾的分出后，仍
  // 然将"\r"放入了线上,"\r"是结尾的另一
  // 半而不是内容:读作"正体" CRLF 一行
  // 无边行",这清除了一个代码块中间的缩入跑道。
  const content = line.endsWith("\r") ? line.slice(0, -1) : line;
  const { quoteDepth, rest } = quoteContext(content);
  return { quoteDepth, ...splitIndentation(rest) };
}

// 同样的测量， 假设没有块引用容器: 打开
// 的栅栏内一条线是字面的， 所以有一个
// `>` 有代码并保留它占据的柱子。 曾经
// 检查一个没有被引用的栅栏的封隔， 将标记
// 剥去后将缩进的内容行读作栏0并逃离栅栏。
function literalPosition(line: string): {
  quoteDepth: number;
  indent: number;
  body: string;
} {
  const content = line.endsWith("\r") ? line.slice(0, -1) : line;
  return { quoteDepth: 0, ...splitIndentation(content) };
}

// 栏栏一栏标记起自从最内侧块引出的内容来测量。 集
// 装箱前缀是相抵的一部分，所以 `- ``` md
// ` and ` ```md` 都读作第二栏。
function fenceMarkerColumn(line: string, marker: string): number {
  const rest = quoteContext(line).rest;
  return advanceColumns(0, rest.slice(0, rest.indexOf(marker)));
}

// 线条的表示值越接近， 或者 null, 其内容为字面上的
// 表示值。 只有缩进值在标记前， 并且只有白空间才能遵循它。
function closingFence(line: string): { marker: string; column: number } | null {
  const rest = quoteContext(line).rest;
  const match = FENCE_CLOSER_RE.exec(rest);
  if (!match) {
    return null;
  }
  const [, indentation = "", marker = ""] = match;
  if (marker === "" || rest.slice(match[0].length).trim() !== "") {
    return null;
  }
  return { marker, column: indentationColumns(indentation) };
}

// 沿着其线路上的一个栅栏标记。有两个 CommonMark
// 规则是住在那里:关闭栅栏被剥光，反向栅栏的信息串没有反向的。
// 两者都是核心/信息/ utils.ts 中扫描仪已经执行的。
function fenceTail(line: string, opener: FenceOpener): string {
  return line.slice(opener.consumed);
}

type OpenFence = { quoteDepth: number; column: number };

// 一条线要经过容器内容栏的缩进有多远， 才能成为
// 缩入的代码块而不是段落。 已经有一个标签到达它。
const INDENTED_CODE_COLUMNS = 4;

// 线条缩进时仍保持打开的最深列表项的内容栏，
// 弹出该行已脱出已过时的项目。 扫描
// 回路在读取新列表标记前应用了同样的规则。
function survivingItemColumn(items: number[], indent: number): number {
  while (items.length > 0 && indent < (items[items.length - 1] ?? 0)) {
    items.pop();
  }
  return items[items.length - 1] ?? 0;
}

function maskFencedCodeBlocks(markdown: string): string {
  // 从开口到相匹配的更近处，或者在消息还流出时，将栅
  // 栏上的一个栅栏块划出来，以在栅栏未关闭时结束输入。
  // 标记-意识像共享 FENCE_MARKER_RE:
  // 一个更接近的必须重复开口字符，
  // 至少要长一些，因此块内短跑不会提前关闭。
  //
  // 栅栏也不能超过打开的容器，而标记本身的缩进也
  // 不属于容器的一部分:在任何地方允许高达三列，
  // 因此 ` ``` md`在顶层不断吞入一条未
  // 缩进的样本线。而清单项目内同样两列内容从第二
  // 栏起的，一旦一行下降回倒入，围栏就立即取出。
  // 栏0。 `items` 是这两个字的区别。
  const lines = markdown.split("\n");
  let openMarker: string | null = null;
  let fence: OpenFence | null = null;
  let items: number[] = [];
  let itemsQuoteDepth = 0;
  // 引文可以坐入列表项，而项目比引文活性高:
  // 在引文扫描时，深度-零堆放在这里，所以
  // 以引文结尾的栅栏可以测量它所坐入的项目。
  let outerItems: number[] | null = null;
  // 留下块引用与到达自由文本不同: 一条行行行经过
  // 幸存的列表项， 或者在无时通过栏行为0, 开始
  // 缩进代码块， 因此其引用值会保留代码， 并且
  // 必须保持空白。 引用也可以结束在空白行上， 空
  // 行决定什么。 然后退出会一直待到第一个非空白行
  // 分类。 这样的运行中空行不需要任
  // 何信息。 它们不会带文字来隐藏。
  let indentedRun = false;
  // 有效运行的集装箱栏对四列进行测量。
  let runBase = 0;
  // 设定一个栅栏因其引文而终止时， 在一个线上太
  // 空， 无法从普通结构中告诉一个缩进的代码块。
  let pendingQuoteExit = false;
  // 打开的段落一行可能或不会中断: -1 当最后一个结构行结
  // 束一个块，否则其文本所处的容器列会被打开，块引出深度被读
  // 取。一个容器只有在一段可能被中断时才开始，而一个没有从1起
  // 的被命令的项目可能不是: `Intro` 然后
  // `2. ~~~md` 保留一段，所以该平板机运行在(98730)
  // 栏是保持规则容器意识的一行——在
  // `- item` a `2.` 栏为零后，已脱离
  // 了项目段落并开始一个真实的列表——深度则
  // 保留了一条留下引号(或从未进行标记)的行。
  let paragraphColumn = -1;
  let paragraphQuote = 0;
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]!;
    // 在"\n" a CRLF 结尾的分出后仍然带有它的"\r
    // ","\r"是结尾行的另一半而不是内容:下面的行-被标记
    // 的图案和 `linePosition` 必须读取相同的
    // CR -正态行，或者一个 `---\r` setext
    // 下划线会失败测试，并保留一个完成的段落来阻挡后面的列表。
    const boundary = line.endsWith("\r") ? line.slice(0, -1) : line;
    const position = linePosition(line);
    const opener = fenceOpener(line);
    if (pendingQuoteExit) {
      if (position.quoteDepth === 0 && position.body === "") {
        paragraphColumn = -1;
        continue;
      }
      pendingQuoteExit = false;
      if (position.quoteDepth === 0) {
        const base = survivingItemColumn(items, position.indent);
        if (position.indent - base >= INDENTED_CODE_COLUMNS) {
          runBase = base;
          indentedRun = true;
          paragraphColumn = -1;
          lines[i] = maskKeepingNewlines(line);
          continue;
        }
      }
    }
    if (indentedRun) {
      if (
        position.quoteDepth === 0 &&
        (position.body === "" ||
          position.indent - runBase >= INDENTED_CODE_COLUMNS)
      ) {
        paragraphColumn = -1;
        if (position.body !== "") {
          lines[i] = maskKeepingNewlines(line);
        }
        continue;
      }
      indentedRun = false;
    }
    if (openMarker) {
      // 引文中未打开的栅栏没有引出容器，后行可以离开，其内
      // 容线是文字的:通过 `linePosition()`
      // 测量它们剥去一条线索 `>` 和它的垫子，因此
      // ` > example` 一栏二列表的栅栏被凹为零。
      // 更深的A `>` 比栅栏本身的引号标记是字面代
      // 码，而不是线条所仍然坐入的容器:剥去它使得内容看
      // 起来在栅栏柱上凹出凹出，并提前结束了栅栏一行。
      const containment =
        fence!.quoteDepth === 0 ? literalPosition(line) : position;
      const overQuoted =
        fence!.quoteDepth > 0 && position.quoteDepth > fence!.quoteDepth;
      const escaped =
        !overQuoted &&
        (containment.quoteDepth < fence!.quoteDepth ||
          (containment.body !== "" && containment.indent < fence!.column));
      if (escaped) {
        const leftTheQuote = fence!.quoteDepth > 0 && position.quoteDepth === 0;
        openMarker = null;
        fence = null;
        if (leftTheQuote) {
          // 返回到深度0时，将行接回了引用所
          // 坐入的列表项，所以下面的四栏阈值
          // 是对照幸存项而不是文档根来测量。
          items = outerItems ?? [];
          outerItems = null;
          itemsQuoteDepth = 0;
          if (position.body === "") {
            pendingQuoteExit = true;
          } else {
            runBase = survivingItemColumn(items, position.indent);
            indentedRun = position.indent - runBase >= INDENTED_CODE_COLUMNS;
            if (indentedRun) {
              lines[i] = maskKeepingNewlines(line);
            }
          }
        }
      } else {
        lines[i] = maskKeepingNewlines(line);
        paragraphColumn = -1;
        // 更接近的只是当只有白空间才跟随标记时的:
        // ` ``` 文本 ` inside a `
        // ``` ` )块是文字内容，所以将它作为栅栏末端而
        // 空白，会使以下行上引用的文字会以幻相源来表面。
        const closer = closingFence(line);
        if (
          closer &&
          position.quoteDepth === fence!.quoteDepth &&
          closer.column - fence!.column <= 3 &&
          closer.marker.startsWith(openMarker.charAt(0)) &&
          closer.marker.length >= openMarker.length
        ) {
          openMarker = null;
          fence = null;
        }
        continue;
      }
    }
    // 在栅栏外，该行再次是结构，因此可以打开或关
    // 闭列表项。空白行既不结束项目，也不启动项目。
    if (position.quoteDepth !== itemsQuoteDepth) {
      if (position.quoteDepth === 0 && outerItems !== null) {
        // 持有列表项的引用已经结束， 但项目比它有效，
        // 因此， 堆放在入口上的栈测量出站后的行:
        // 结尾项后打开的栅栏仍然属于项目， 而一行
        // 则掉到栏0 离开它， 而不是隐藏到 EOF。
        items = outerItems;
        outerItems = null;
      } else {
        if (itemsQuoteDepth === 0 && position.quoteDepth > 0) {
          outerItems = items;
        }
        items = [];
      }
      itemsQuoteDepth = position.quoteDepth;
    }
    // 一条线会通过打开的列表项， 只有在它开始
    // 自己的块时才会留下它们。 未缩入的段落文
    // 本是懒惰的继续: 项保持开放， 因此项
    // 目内容列后面的栅栏仍然属于它， 未缩入的
    // 引文会留下栅栏， 而不是隐藏到输入结束。
    const lazyParagraph =
      paragraphColumn >= 0 &&
      paragraphQuote === position.quoteDepth &&
      position.indent < paragraphColumn &&
      opener === null &&
      !ATX_HEADING_RE.test(boundary) &&
      !THEMATIC_BREAK_RE.test(boundary) &&
      !INTERRUPTING_LIST_RE.test(boundary);
    if (position.body !== "" && !lazyParagraph) {
      survivingItemColumn(items, position.indent);
    }
    // 一行可以一次打开多个列表项，而栅栏属于其中最深的:
    // `- - - ``` md'的含量栏为6个，
    // 因此，在记录了的栏2之后，应用标记图案，下面的开
    // 口检查拒绝有效的栅栏，因为有四列经过了它的容器。
    let markerColumn = position.indent;
    let markerRest = position.body;
    let markersPushed = 0;
    let lazyContinuation = false;
    for (
      let item = LIST_ITEM_RE.exec(markerRest);
      item && markerColumn - (items[items.length - 1] ?? 0) <= 3;
      item = LIST_ITEM_RE.exec(markerRest)
    ) {
      // 只有行首标与开口段相竞争，只有一发子弹或一发
      // `1.` 物品可以打断一发: `Intro`
      // 接后 `2. ~~~md` 是一发单段，所
      // 以标出文字并用该线上所跑的瓦子打开了没有栅栏。
      // 块边界后，同一件物品再次成为了真正的容器。
      if (
        markersPushed === 0 &&
        position.indent >= paragraphColumn &&
        position.quoteDepth >= paragraphQuote &&
        paragraphColumn >= 0
      ) {
        const digits = ORDERED_MARKER_DIGITS_RE.exec(item[0])?.[1];
        if (digits !== undefined && digits !== "1") {
          lazyContinuation = true;
          break;
        }
      }
      // 物品的内容栏是其标记文本以栏为结尾，而不是以字符
      // 为结尾: `-\t` 到达了第四栏，读作两栏就可
      // 以在阅读器已经留下的栅栏内保留一个引用两个空格。
      // 上面是四列，但: 第五列属于一个内有缩进的代
      // 码块，其内容从一列开始超过它的标记，所以
      // `- code` 打开一列二项，而不是一列六一。
      const padding = /[ \t]+$/.exec(item[0])?.[0] ?? "";
      const markerEnd = advanceColumns(
        markerColumn,
        item[0].slice(0, item[0].length - padding.length),
      );
      const paddedColumn = advanceColumns(markerEnd, padding);
      markerColumn =
        paddedColumn - markerEnd > INDENTED_CODE_COLUMNS
          ? markerEnd + 1
          : paddedColumn;
      items.push(markerColumn);
      markerRest = markerRest.slice(item[0].length);
      markersPushed += 1;
    }
    if (lazyContinuation) {
      // 该行为段落正文，因此同
      // 一段仍为下行所取取取取。
      continue;
    }
    // 开口者得到与更接近者相同的三列预算:通过
    // 容器内容列的四列是缩入的代码块，因此有一
    // 个标记不能打开栅栏和它不断渲染后的一切。
    const openerMarker = opener?.marker;
    const containerColumn = items[items.length - 1] ?? 0;
    // `BLOCKQUOTE_PREFIX_RE` 仅匹配从行开头，所以在列表标记后打开的引
    // 号 - `- > ```md 时速
    // ` - reads as depth zero even though its fence really is quoted. The opener's own prefix is the truth there: each `
    // 里
    // 面是一个容器，栅栏坐在里面， 一条线放下所有它们留下了引号而不是到达免费文本。
    const prefixQuoteDepth = (opener?.prefix ?? "").split(">").length - 1;
    // 背网栅栏的信息字符串不能牵取回网，因此 ` ```
    // md `x` ) `是带有内线跨度而不是开
    // 口的段落文本。打开栅栏会空白一个读者实际可以点击
    // 的引用。 Tilde 栅栏会取出任何信息字符串。
    const openerTail = opener ? fenceTail(line, opener) : "";
    const infoAllowed =
      !openerMarker ||
      openerMarker.startsWith("~") ||
      !openerTail.includes("`");
    if (
      openerMarker &&
      infoAllowed &&
      fenceMarkerColumn(line, openerMarker) - containerColumn <= 3
    ) {
      openMarker = openerMarker;
      fence = {
        quoteDepth: Math.max(prefixQuoteDepth, position.quoteDepth),
        column: containerColumn,
      };
      if (prefixQuoteDepth > position.quoteDepth) {
        // 上面的列表项是隐形的 `quoteDepth`,
        // 所以把堆放在这里:当栅栏被一行未引用的线上结束
        // 时，下面的逃生没有其他东西可以用来测量它的四列。
        outerItems = [...items];
      }
      paragraphColumn = -1;
      lines[i] = maskKeepingNewlines(line);
    } else {
      // 带出文字的所有其他东西都保持了段落的开口，这是下一行的
      // 第一个容器标记必须中断的状态。标题和主题断开(包括一个
      // 定格下划线)是叶块，空白一行结束段落，两个起首部分读
      // 取相同的 CR -正态行 `linePosition`
      // 分类为: `THEMATIC_BREAK_RE` 是
      // 锚定在行尾，所以一个下划线 `---\r` 未
      // 能成功，并保留了一段内容的段落来阻挡后面的列表。
      //
      // 刚打开的、内容在标记上有四列的以
      // 缩进的代码块开始， 也就是一叶子。
      const indentedItemContent =
        markersPushed > 0 &&
        position.indent - containerColumn >= INDENTED_CODE_COLUMNS;
      if (
        position.body !== "" &&
        !indentedItemContent &&
        !ATX_HEADING_RE.test(boundary) &&
        !THEMATIC_BREAK_RE.test(boundary)
      ) {
        paragraphColumn = containerColumn;
        paragraphQuote = position.quoteDepth;
      } else {
        paragraphColumn = -1;
      }
    }
  }
  return lines.join("\n");
}

function maskInlineCode(markdown: string): string {
  // 只有遮罩闭合的跨度:未闭合回转运行会变成文字文本，所
  // 以在它是一个真实的，渲染出链接后引用，决不能被遮住。
  // 平线停留在一个内线间距内，因为一个间距无法穿过
  // 结束其线的区块边界。没有这个限制，一个更早区块的
  // 偏差回击会偷走后期的开口器并错划出双向。
  // Chunk 抵消了输入的瓦片，所以发生指数保持对齐。
  const starts = inlineSpanStarts(markdown);
  if (starts.length === 1) {
    return markdown.replace(INLINE_CODE_SPAN_RE, maskKeepingNewlines);
  }
  return starts
    .map((start, i) =>
      markdown
        .slice(start, starts[i + 1] ?? markdown.length)
        .replace(INLINE_CODE_SPAN_RE, maskKeepingNewlines),
    )
    .join("");
}

// 新的内线间距开始时的偏移， 将主线/ 消息/ utils.ts
// 中的推理扫描仪映射给分隔符。 应用的是: 空白
// 行( 包括块状词的空续行)、 ATX 标题、 主题断开/
// 设置ext 下划线和中断列表项。 标题或断开结束其自
// 己行两侧的跨度。 列表项只开启了一个新的上下文， 因为它
// 自动包扎的行继续跨度。命令项仅在1号
// 匹配 CommonMark 时中断。
function inlineSpanStarts(markdown: string): number[] {
  const lines = markdown.split("\n");
  const starts: number[] = [0];
  let offset = 0;
  let closesPrevious = false;
  for (const line of lines) {
    const compact = line.endsWith("\r") ? line.slice(0, -1) : line;
    const closes =
      ATX_HEADING_RE.test(compact) || THEMATIC_BREAK_RE.test(compact);
    if (
      closesPrevious ||
      closes ||
      BLANK_LINE_RE.test(compact) ||
      INTERRUPTING_LIST_RE.test(compact)
    ) {
      if (offset > 0 && offset !== starts[starts.length - 1]) {
        starts.push(offset);
      }
    }
    closesPrevious = closes;
    offset += line.length + 1;
  }
  return starts;
}

function maskKeepingNewlines(block: string): string {
  return block.replace(/[^\n]/g, " ");
}
