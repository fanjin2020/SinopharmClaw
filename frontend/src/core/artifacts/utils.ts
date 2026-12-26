import type { Message } from "@langchain/langgraph-sdk";

import { gatewayUrl } from "@/core/api/gateway-path";

import { getBackendBaseURL } from "../config";
import { extractPresentFilesFromMessage } from "../messages/utils";
import { isStaticWebsiteOnly } from "../static-mode";
import type { AgentThreadState } from "../threads";

const EMPTY_ARTIFACT_PATHS: readonly string[] = [];

export function areStringArraysEqual(
  previous: readonly string[],
  next: readonly string[],
) {
  return (
    previous.length === next.length &&
    previous.every((value, index) => value === next[index])
  );
}

function decodePathSegment(segment: string) {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function splitPathSuffix(src: string) {
  const [path = ""] = src.split(/[?#]/, 1);
  return {
    path,
    suffix: src.slice(path.length),
  };
}

function encodeArtifactPath(filepath: string) {
  // 这是文件系统路径， 而不是一个 URL: 字元"% 20
  // " 在服务器解码请求路径一次后必须保留文件名的一部分。
  return filepath
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

export function buildWriteFileArtifactURL({
  filepath,
  messageId,
  toolCallId,
}: {
  filepath: string;
  messageId?: string;
  toolCallId?: string;
}) {
  const url = new URL("write-file:/");
  url.pathname = filepath.replaceAll("%", "%25");
  if (messageId) {
    url.searchParams.set("message_id", messageId);
  }
  if (toolCallId) {
    url.searchParams.set("tool_call_id", toolCallId);
  }
  return url.toString();
}

function decodeRelativeArtifactPath(filepath: string) {
  return filepath.split("/").map(decodePathSegment).join("/");
}

export function urlOfArtifact({
  filepath,
  threadId,
  download = false,
  isMock = false,
}: {
  filepath: string;
  threadId: string;
  download?: boolean;
  isMock?: boolean;
}) {
  if (isStaticWebsiteOnly()) {
    return staticDemoArtifactURL({ filepath, threadId, download });
  }
  const encodedThreadId = encodeURIComponent(threadId);
  const encodedFilepath = encodeArtifactPath(filepath);
  if (isMock) {
    return `${getBackendBaseURL()}/mock/api/threads/${encodedThreadId}/artifacts${encodedFilepath}${download ? "?download=true" : ""}`;
  }
  return gatewayUrl(
    "/api/threads/{thread_id}/artifacts/{path}",
    { thread_id: threadId, path: filepath.replace(/^\//, "") },
    download ? "download=true" : undefined,
  );
}

export function urlOfArtifactArchive({
  threadId,
  runId,
}: {
  threadId: string;
  runId: string;
}) {
  return gatewayUrl(
    "/api/threads/{thread_id}/runs/{run_id}/artifacts/archive",
    { thread_id: threadId, run_id: runId },
  );
}

export function extractArtifactsFromThread(thread: {
  values: Pick<AgentThreadState, "artifacts">;
}) {
  return thread.values.artifacts ?? EMPTY_ARTIFACT_PATHS;
}

/**
 * 添加 `/mnt/` 路径 `present_files` 内
 * `messages` 编号会话产物列表，重新打开会话从“区域”重建其价值网关's
 * POST /history 头，它带信息，但不会 `artifacts`;
 * 后端从相同的 `present_files` 呼叫中填充
 * `artifacts`,所以信件足以恢复列表。当没有信件
 * 显示文件时，返回 `stateArtifacts` 本身。
 */
export function collectThreadArtifactPaths(
  stateArtifacts: readonly string[],
  messages: readonly Message[],
): readonly string[] {
  const presented = messages
    .flatMap((message) => extractPresentFilesFromMessage(message))
    .filter(
      (path): path is string =>
        typeof path === "string" && path.startsWith("/mnt/"),
    );
  if (presented.length === 0) {
    return stateArtifacts;
  }
  return [...new Set([...stateArtifacts, ...presented])];
}

export function resolveArtifactURL(absolutePath: string, threadId: string) {
  if (isStaticWebsiteOnly()) {
    return staticDemoArtifactURL({ filepath: absolutePath, threadId });
  }
  return urlOfArtifact({ threadId, filepath: absolutePath });
}

export function resolveMarkdownArtifactURL(src: string, threadId: string) {
  const { path, suffix } = splitPathSuffix(src);
  // 马克下地目的地已经携带 URL 出逃。在将
  // 生道交给产物 URL 之前，只在此边界解码。
  return `${resolveArtifactURL(decodeRelativeArtifactPath(path), threadId)}${suffix}`;
}

export interface ArtifactImageContext {
  filepath: string;
  threadId: string;
  isMock?: boolean;
}

export function resolveArtifactImageURL(
  src: string,
  { filepath, threadId, isMock }: ArtifactImageContext,
) {
  const { path, suffix } = splitPathSuffix(src);
  if (
    !path ||
    !filepath.startsWith("/mnt/") ||
    (path.startsWith("/") && !path.startsWith("/mnt/")) ||
    /^[a-z][a-z\d+.-]*:/i.test(path)
  ) {
    return src;
  }

  try {
    const decodedPath = decodeRelativeArtifactPath(path);
    if (decodedPath.includes("\\")) return src;
    // 技能预览在档案内读取 SKILL.md,如 loadArtifactContent.
    const documentPath = filepath.endsWith(".skill")
      ? `${filepath}/SKILL.md`
      : filepath;
    const base = new URL(
      encodeArtifactPath(documentPath),
      "https://artifact.invalid",
    );
    const resolved = new URL(encodeArtifactPath(decodedPath), base);
    if (
      resolved.origin !== base.origin ||
      !resolved.pathname.startsWith("/mnt/")
    ) {
      return src;
    }
    return `${urlOfArtifact({
      filepath: decodeRelativeArtifactPath(resolved.pathname),
      threadId,
      isMock,
    })}${suffix}`;
  } catch {
    return src;
  }
}

function parseRelativeArtifactReference(src: string) {
  const { path: relativePath, suffix } = splitPathSuffix(src);
  const normalizedPath = relativePath.replace(/^(?:\.\/)+/, "");
  const decodedPath = decodeRelativeArtifactPath(normalizedPath);
  if (
    !normalizedPath ||
    normalizedPath.startsWith("/") ||
    /^[a-z][a-z\d+.-]*:/i.test(normalizedPath) ||
    normalizedPath.startsWith("//") ||
    normalizedPath.split("/").includes("..") ||
    decodedPath.split("/").includes("..")
  ) {
    return null;
  }
  return { decodedPath, suffix };
}

/**
 * True 用于无图的相对路径，包括无效的产物路径，例如:
 * `../report.md`。该类中的信息链接必
 * 须解决已知的产物，或渲染惰性，而不是相对于聊天进行导航
 * route.
 */
export function isPotentialRelativeArtifactReference(src: string) {
  const { path } = splitPathSuffix(src);
  return (
    Boolean(path) &&
    !path.startsWith("/") &&
    !path.startsWith("//") &&
    !/^[a-z][a-z\d+.-]*:/i.test(path)
  );
}

/**
 * True 对于一个可以命名为会话产物的无计划相对参考 `report.md`,
 * `./out/a.png`,没有计划，没有领导 `/`,没有部分
 * `..`,没有空道(因此 `#anchor` 和 `?query` 除外).
 */
export function isRelativeArtifactReference(src: string) {
  return parseRelativeArtifactReference(src) !== null;
}

/**
 * 确定此会话产物的相对参考 URL,当它完全与后缀匹配
 * 的产物路径一致时，返回 `null` 不是相对参考
 * `src`,或者当零或多件产物相匹配时，则会相对参照。
 */
export function resolveRelativeArtifactURL(
  src: string,
  threadId: string,
  artifactPaths: readonly string[],
) {
  const reference = parseRelativeArtifactReference(src);
  if (!reference) {
    return null;
  }

  const matches = artifactPaths.filter((path) =>
    path.endsWith(`/${reference.decodedPath}`),
  );
  if (matches.length !== 1) {
    return null;
  }

  return `${resolveArtifactURL(matches[0]!, threadId)}${reference.suffix}`;
}

export function resolveMessageImageURL(
  src: string,
  threadId: string,
  artifactPaths: readonly string[],
) {
  if (src.startsWith("/mnt/")) {
    return resolveMarkdownArtifactURL(src, threadId);
  }

  return resolveRelativeArtifactURL(src, threadId, artifactPaths) ?? src;
}

function staticDemoArtifactURL({
  filepath,
  threadId,
  download = false,
}: {
  filepath: string;
  threadId: string;
  download?: boolean;
}) {
  const demoPath = encodeArtifactPath(filepath.replace(/^\/mnt\//, "/"));
  return `${getBackendBaseURL()}/demo/threads/${encodeURIComponent(threadId)}${demoPath}${download ? "?download=true" : ""}`;
}
