import type { BaseStream } from "@langchain/langgraph-sdk/react";

import { fetch } from "@/core/api/fetcher";
import { gatewayFetch } from "@/core/api/gateway-request";
import { isStaticWebsiteOnly } from "@/core/static-mode";

import type { AgentThreadState } from "../threads";

import { buildWriteFileDraftContent, parseWriteFileArtifact } from "./preview";
import { urlOfArtifact } from "./utils";

function fnv1aHash(value: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

async function sha256OfText(content: string): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) {
    // crypto.subtle 仅在安全的情况下才暴露(HTTPS 或减减 localhost).
    // 在不可靠的来源上，如 http: // <lan-ip
    // >:<port> 是不定义的，所以散列会扔出
    // 并打破产物预览+内置编辑(问题#4864). 网
    // 关通过ETag头返回真 SHA -256,因此，这
    // 个回退只是当该头不见时用于草稿调和的最后的指纹。
    return fnv1aHash(content);
  }
  const digest = await subtle.digest(
    "SHA-256",
    new TextEncoder().encode(content),
  );
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

export const ARTIFACT_PREVIEW_MAX_BYTES = 1024 * 1024;

export function parseContentRange(value: string | null) {
  const match = value?.match(/^bytes (?:(\d+)-(\d+)|\*)\/(\d+)$/);
  if (!match) return undefined;
  return {
    end: match[2] === undefined ? undefined : Number(match[2]),
    total: Number(match[3]),
  };
}

export async function loadArtifactContent({
  filepath,
  threadId,
  isMock,
  full = false,
}: {
  filepath: string;
  threadId: string;
  isMock?: boolean;
  full?: boolean;
}) {
  let enhancedFilepath = filepath;
  if (filepath.endsWith(".skill")) {
    enhancedFilepath = filepath + "/SKILL.md";
  }
  const url = urlOfArtifact({ filepath: enhancedFilepath, threadId, isMock });
  const init = {
    cache: "no-store",
    headers: full
      ? undefined
      : { Range: `bytes=0-${ARTIFACT_PREVIEW_MAX_BYTES - 1}` },
  } satisfies Omit<RequestInit, "method">;
  const response =
    isMock || isStaticWebsiteOnly()
      ? await fetch(url, init)
      : await gatewayFetch("/api/threads/{thread_id}/artifacts/{path}", init, {
          thread_id: threadId,
          path: enhancedFilepath.replace(/^\//, ""),
        });
  const contentRange = parseContentRange(response.headers.get("Content-Range"));
  if (response.status === 416 && contentRange?.total === 0) {
    return {
      content: "",
      url,
      truncated: false,
      previewBytes: 0,
      totalBytes: 0,
      sha256:
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", // SHA - 256 空内容(保留空出品可编辑于不安全出产地).
    };
  }
  if (!response.ok) {
    throw new Error(`Failed to load artifact: ${response.status}`);
  }

  const bytes = await response.arrayBuffer();
  const truncated =
    !full &&
    response.status === 206 &&
    (contentRange?.end === undefined ||
      contentRange.total > contentRange.end + 1);
  // 流出解码有意地持有一个不完整的后导 UTF -8
  // 码点，而不是在射程边界上编织出U+ FFFD.
  const content = new TextDecoder().decode(bytes, { stream: truncated });
  const etag = response.headers.get("etag");
  const sha256 =
    etag?.match(/^(?:W\/)?"([0-9a-fA-F]{64})"$/)?.[1]?.toLowerCase() ??
    (!truncated ? await sha256OfText(content) : undefined);
  const contentLengthHeader = response.headers.get("Content-Length");
  const contentLength =
    contentLengthHeader === null ? undefined : Number(contentLengthHeader);
  return {
    content,
    url,
    sha256,
    truncated,
    previewBytes: bytes.byteLength,
    totalBytes:
      contentRange?.total ??
      (contentLength !== undefined && Number.isFinite(contentLength)
        ? contentLength
        : undefined),
  };
}

export function loadArtifactContentFromToolCall({
  url: urlString,
  thread,
}: {
  url: string;
  thread: BaseStream<AgentThreadState>;
}) {
  const target = parseWriteFileArtifact(urlString);
  if (!target) {
    return undefined;
  }

  const draftContent = buildWriteFileDraftContent({
    filepath: urlString,
    messages: thread.messages,
  });
  if (draftContent !== undefined) {
    return draftContent;
  }

  const { messageId, toolCallId } = target;
  if (messageId && toolCallId) {
    const message = thread.messages.find((message) => message.id === messageId);
    if (message?.type === "ai" && message.tool_calls) {
      const toolCall = message.tool_calls.find(
        (toolCall) => toolCall.id === toolCallId,
      );
      if (toolCall) {
        return toolCall.args.content;
      }
    }
  }
}
