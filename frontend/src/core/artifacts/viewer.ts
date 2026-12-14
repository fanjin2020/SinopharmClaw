import { resolveStaticDemoArtifact } from "@/core/threads/static-demo";
import { checkCodeFile, getFileName } from "@/core/utils/files";

import { getTabularDelimiter } from "./preview";
import { urlOfArtifact } from "./utils";

/** 独立路线，使存储的产物与应用程序自己的渲染器相配合。 */
export const ARTIFACT_VIEWER_ROUTE = "/artifacts/view";

export type ArtifactViewerTarget = {
  filepath: string;
  threadId: string;
  isMock: boolean;
};

/**
 * 使用语言工艺品面板制作一个*存储* 的产物。
 *
 * `.skill` 档案是ZIP的 `SKILL.md` 成员是板上所装(见
 * `loadArtifactContent` ),因此它们像板上所装的一样做成平分。
 * 放在这，而不是在面板上，所以独立取景器和
 * 面板不能漂移在"这是被标记下"的意思上。
 */
export function resolveStoredArtifactLanguage(filepath: string) {
  if (filepath.endsWith(".skill")) {
    return "markdown";
  }
  return checkCodeFile(filepath).language;
}

/**
 * 产物面板"在新窗口打开"动作目标。
 *
 * Markdown和表格式文件都去到应用中的取景器路由，这使得它
 * 与面板的组件相同，而不是将浏览器的 `text/markdown`
 * 响应只显示为原始源。 Everything 保存了原始的网
 * 关 URL ——特别是 HTML, SVG,以及其他 XML 文
 * 件，这些网关文件故意充当下载如此活跃的内容，从未在其中执行过。
 * 申请来源。
 */
export function resolveArtifactOpenURL({
  filepath,
  threadId,
  isMock = false,
}: {
  filepath: string;
  threadId: string;
  isMock?: boolean;
}) {
  const language = resolveStoredArtifactLanguage(filepath);
  if (language !== "markdown" && getTabularDelimiter(language) === null) {
    return urlOfArtifact({ filepath, threadId, isMock });
  }
  return buildArtifactViewerURL({ filepath, threadId, isMock });
}

/**
 * *目标*的取景窗口地址。
 *
 * 与 `resolveArtifactOpenURL` 不同，这从未回到网关 URL:
 * 已经是取景窗口的调用者——为后登录返回重
 * 建自己地址的认证守护者——需要路径本身。
 */
export function buildArtifactViewerURL({
  filepath,
  threadId,
  isMock,
}: ArtifactViewerTarget) {
  const params = new URLSearchParams({ path: filepath, thread_id: threadId });
  if (isMock) {
    params.set("mock", "true");
  }
  return `${ARTIFACT_VIEWER_ROUTE}?${params.toString()}`;
}

/** 读取一个查看器目标从路由的查询字符串中返回。 */
export function parseArtifactViewerParams(
  params: URLSearchParams,
): ArtifactViewerTarget | null {
  const filepath = params.get("path")?.trim();
  const threadId = params.get("thread_id")?.trim();
  if (!filepath || !threadId) {
    return null;
  }
  return { filepath, threadId, isMock: params.get("mock") === "true" };
}

/**
 * 解析 a Next.js `searchParams` ) 记录入取景目标。
 *
 * 重复的查询参数作为数组到达。取第一个值
 * 而不是让一个附加在共享链接上的第二个
 * `?path=` 决定窗口负载是什么。
 */
export function parseArtifactViewerQuery(
  query: Record<string, string | string[] | undefined> | undefined,
): ArtifactViewerTarget | null {
  if (!query) {
    return null;
  }
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    const first = Array.isArray(value) ? value[0] : value;
    if (first !== undefined) {
      params.set(key, first);
    }
  }
  return parseArtifactViewerParams(params);
}

/**
 * 浏览器窗口的浏览器- tab 标题。
 *
 * 通过路由应用 `generateMetadata`,不是
 * `document.title`: App路由器拥有
 * 标题元素，并在任何写出效果的事物上重新应用了布局元数据。
 */
export function artifactViewerTitle(filepath: string | undefined) {
  return filepath
    ? `${getFileName(filepath)} - SinopharmClaw`
    : "SinopharmClaw";
}

/**
 * 查看器窗口是否必须坐落在用户-自动门后。
 *
 * 公开 `/showcase` 会话与 `isMock`
 * 一起渲染，他们的艺术品由未经认证的演示路径提供，这只
 * 为允许的一组文件提供答案。 将这些内容将让每个登出展览
 * 的访客反弹到 /login 已经公开的文件上 — —
 * 而这个原始的艺术品 URL 被更换的窗户仍然可以到达。
 *
 * 许可列表是权威，而不是旗帜: `mock=true`
 * 是呼叫者提供，并且凭自己的赠款是一无所有，因
 * 为一个目标演示路线会回答404仍然需要一个会话。
 */
export function requiresAuthenticatedViewer(target: ArtifactViewerTarget) {
  if (!target.isMock) {
    return true;
  }
  const segments = target.filepath
    .replace(/^\/+/, "")
    .split("/")
    .map((segment) => encodeURIComponent(segment));
  return resolveStaticDemoArtifact(target.threadId, segments) === null;
}
