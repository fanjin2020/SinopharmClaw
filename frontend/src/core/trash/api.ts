import { fetch as fetchWithAuth } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

import type {
  EmptyTrashResult,
  RestoreDocumentResult,
  TrashDocument,
} from "./types";

/** ``GET /api/trash/documents`` 信封(参见第6.5节). */
export type TrashListResponse = {
  documents: TrashDocument[];
  total: number;
  limit: number;
  offset: number;
};

export const TRASH_QUERY_KEY = ["trash", "documents"] as const;

/**
 * 恢复冲突( HTTP 409): 被丢弃的行的内容文件缺失或损坏
 * ``content_missing``, spect §8.3)
 * ,所以行会被丢弃。 UI 与平地的404 明显地表面相去甚远。
 */
export class RestoreConflictError extends Error {
  constructor(
    message: string,
    readonly detail: string,
  ) {
    super(message);
    this.name = "RestoreConflictError";
  }
}

/**
 * 还原/列表未找到 HTTP 404):要么是垃圾行已消
 * 失，要么是恢复没有有效目标(原项目已去/存档，没有提
 * 供，第8.2段),垃圾视图用项目拾取器回答无目标情况，
 * 并用一个明确字 ``project_id`` 来重复。
 */
export class TrashNotFoundError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TrashNotFoundError";
  }
}

async function readTrashAPIError(
  response: Response,
  fallback: string,
): Promise<{ message: string; detail: string }> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail) {
      return { message: body.detail, detail: body.detail };
    }
  } catch {
    // 调用方提供的信息。
  }
  return { message: fallback, detail: "" };
}

function trashUrl(suffix = ""): string {
  return `${getBackendBaseURL()}/api/trash${suffix}`;
}

export async function listTrashDocuments(
  params: { limit?: number; offset?: number } = {},
): Promise<TrashListResponse> {
  const search = new URLSearchParams();
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.size > 0 ? `?${search.toString()}` : "";
  const response = await fetchWithAuth(trashUrl(`/documents${query}`), {
    method: "GET",
  });

  if (!response.ok) {
    const { message } = await readTrashAPIError(
      response,
      "Failed to load trash.",
    );
    throw new Error(message);
  }

  return (await response.json()) as TrashListResponse;
}

/**
 * 只有在原出地项目不复存在或存档时，才能恢复被倒置的文档(spec §
 * 8.2 ``projectId``;否则服务器会恢复到原出地。
 * 409 ``content_missing`` 抛出
 * ``RestoreConflictError``,所以 UI 可以保留行并解释原因。
 */
export async function restoreTrashDocument(
  documentId: string,
  { projectId }: { projectId?: string } = {},
): Promise<RestoreDocumentResult> {
  const response = await fetchWithAuth(
    trashUrl(`/documents/${encodeURIComponent(documentId)}/restore`),
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(
        projectId !== undefined ? { project_id: projectId } : {},
      ),
    },
  );

  if (!response.ok) {
    const { message, detail } = await readTrashAPIError(
      response,
      "Failed to restore document.",
    );
    if (response.status === 409) {
      throw new RestoreConflictError(message, detail);
    }
    if (response.status === 404) {
      throw new TrashNotFoundError(message);
    }
    throw new Error(message);
  }

  return (await response.json()) as RestoreDocumentResult;
}

/** 永久清除一被倒置的文档(204;无法被撤销,§8.3). */
export async function purgeTrashDocument(documentId: string): Promise<void> {
  const response = await fetchWithAuth(
    trashUrl(`/documents/${encodeURIComponent(documentId)}/purge`),
    {
      method: "POST",
    },
  );

  if (!response.ok) {
    const { message } = await readTrashAPIError(
      response,
      "Failed to delete document permanently.",
    );
    throw new Error(message);
  }
}

/**
 * 清空垃圾: 永久删除每个被丢弃的文档， 不管
 * 保留窗口是什么 — 确定覆盖整个列表， 过
 * 期行是服务器侧扫描的担忧， 绝不是此动作的门
 * (spec §8.3).
 */
export async function emptyTrash(): Promise<EmptyTrashResult> {
  const response = await fetchWithAuth(trashUrl("/purge"), {
    method: "POST",
  });

  if (!response.ok) {
    const { message } = await readTrashAPIError(
      response,
      "Failed to empty trash.",
    );
    throw new Error(message);
  }

  return (await response.json()) as EmptyTrashResult;
}
