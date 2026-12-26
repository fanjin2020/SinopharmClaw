import { gatewayUrl } from "@/core/api/gateway-path";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";
import { gatewayFetch } from "@/core/api/gateway-request";
import {
  ARTIFACT_PREVIEW_MAX_BYTES,
  parseContentRange,
} from "@/core/artifacts/loader";

import type {
  AttachProjectDocumentResult,
  Project,
  ProjectCreateInput,
  ProjectDocument,
  ProjectPatchInput,
  ProjectStatus,
  ProjectThread,
  ProjectThreadFileGroup,
  PromoteThreadFileInput,
} from "./types";

export type ProjectListResponse = {
  projects: Project[];
};

/** ``GET /api/projects/{id}/documents`` 信封(参见第6.5节). */
export type ProjectDocumentListResponse = {
  documents: ProjectDocument[];
  total: number;
  limit: number;
  offset: number;
};

/**
 * 上传/促进响应: ``deduplicated`` 区分了200
 * 个去向击出(已存在的行，名胜分出,§10.9)和所创建的201行。
 */
export type ProjectDocumentUploadResponse = {
  document: ProjectDocument;
  deduplicated: boolean;
};

/** ``GET /api/projects/{id}/thread-files`` 信封(第7.4节)。 */
export type ProjectThreadFilesResponse = {
  groups: ProjectThreadFileGroup[];
  next_offset: number | null;
  truncated: boolean;
};

export const PROJECTS_QUERY_KEY = ["projects"] as const;

/** ``GET /api/projects/config`` 请求数据(第6.5段). */
export type ProjectsConfig = {
  instructions_max_bytes: number;
  trash_retention_days: number;
};

/**
 * 服务器默认的客户端镜像(config/ projects_config.py:
 * 当配置端点无法使用时，调用者会倒回这些(
 * older 网关，网络故障),匹配一个未配置服务器执行的内容。
 */
export const PROJECTS_CONFIG_DEFAULT: ProjectsConfig = {
  instructions_max_bytes: 8192,
  trash_retention_days: 30,
};

/** 服务器配置工程限制。由编辑器和垃圾共享。 */
export async function getProjectsConfig(): Promise<ProjectsConfig> {
  const response = await gatewayFetch("/api/projects/config", {
    method: "GET",
  });

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load projects config."),
    );
  }

  return (await response.json()) as ProjectsConfig;
}

async function readProjectAPIError(
  response: Response,
  fallback: string,
): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail) {
      return body.detail;
    }
  } catch {
    // 调用方提供的信息。
  }
  return fallback;
}

function projectUrl(projectId: string, suffix = ""): string {
  return `/api/projects/${encodeURIComponent(projectId)}${suffix}`;
}

export async function listProjects(status?: ProjectStatus): Promise<Project[]> {
  const response = await gatewayFetch(
    "/api/projects",
    {
      method: "GET",
    },
    undefined,
    status ? `?status=${encodeURIComponent(status)}` : "",
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load projects."),
    );
  }

  const body = (await response.json()) as ProjectListResponse;
  return body.projects;
}

export async function getProject(projectId: string): Promise<Project> {
  const response = await gatewayFetchRelative(projectUrl(projectId), {
    method: "GET",
  });

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load project."),
    );
  }

  return (await response.json()) as Project;
}

export async function createProject(
  input: ProjectCreateInput,
): Promise<Project> {
  const response = await gatewayFetch("/api/projects", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      name: input.name,
      instructions: input.instructions ?? "",
      presentation: input.presentation ?? {},
    }),
  });

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to create project."),
    );
  }

  return (await response.json()) as Project;
}

export async function patchProject(
  projectId: string,
  input: ProjectPatchInput,
): Promise<Project> {
  const response = await gatewayFetchRelative(projectUrl(projectId), {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ...(input.name !== undefined ? { name: input.name } : {}),
      ...(input.instructions !== undefined
        ? { instructions: input.instructions }
        : {}),
      ...(input.presentation !== undefined
        ? { presentation: input.presentation }
        : {}),
    }),
  });

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to update project."),
    );
  }

  return (await response.json()) as Project;
}

export async function archiveProject(projectId: string): Promise<Project> {
  const response = await gatewayFetchRelative(
    projectUrl(projectId, "/archive"),
    {
      method: "POST",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to archive project."),
    );
  }

  return (await response.json()) as Project;
}

export async function restoreProject(projectId: string): Promise<Project> {
  const response = await gatewayFetchRelative(
    projectUrl(projectId, "/restore"),
    {
      method: "POST",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to restore project."),
    );
  }

  return (await response.json()) as Project;
}

export async function deleteProject(projectId: string): Promise<void> {
  const response = await gatewayFetchRelative(projectUrl(projectId), {
    method: "DELETE",
  });

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to delete project."),
    );
  }
}

export async function listProjectThreads(
  projectId: string,
  params: { limit?: number; offset?: number } = {},
): Promise<ProjectThread[]> {
  const search = new URLSearchParams();
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.size > 0 ? `?${search.toString()}` : "";
  const response = await gatewayFetchRelative(
    projectUrl(projectId, `/threads${query}`),
    {
      method: "GET",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load project threads."),
    );
  }

  return (await response.json()) as ProjectThread[];
}

export async function listProjectDocuments(
  projectId: string,
  params: { limit?: number; offset?: number } = {},
): Promise<ProjectDocumentListResponse> {
  const search = new URLSearchParams();
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const query = search.size > 0 ? `?${search.toString()}` : "";
  const response = await gatewayFetchRelative(
    projectUrl(projectId, `/documents${query}`),
    {
      method: "GET",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load project documents."),
    );
  }

  return (await response.json()) as ProjectDocumentListResponse;
}

/**
 * shelf 准确的每个请求一个文件(spec §17.2);多文
 * 件滴入的 UI 回路。 201所创建和200所去向被击中都成功。
 */
export async function uploadProjectDocument(
  projectId: string,
  { file, name }: { file: File; name?: string },
): Promise<ProjectDocumentUploadResponse> {
  const formData = new FormData();
  formData.append("file", file);
  if (name !== undefined) {
    formData.append("name", name);
  }
  const response = await gatewayFetchRelative(
    projectUrl(projectId, "/documents"),
    {
      method: "POST",
      body: formData,
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to upload project document."),
    );
  }

  return (await response.json()) as ProjectDocumentUploadResponse;
}

/** 在工程架上保存 a会话文件(上载或输出)(Spec §7.4). */
export async function promoteThreadFile(
  projectId: string,
  input: PromoteThreadFileInput,
): Promise<ProjectDocumentUploadResponse> {
  const response = await gatewayFetchRelative(
    projectUrl(projectId, "/documents/from-thread"),
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        thread_id: input.thread_id,
        kind: input.kind,
        name: input.name,
        ...(input.shelf_name !== undefined
          ? { shelf_name: input.shelf_name }
          : {}),
      }),
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to save file to project."),
    );
  }

  return (await response.json()) as ProjectDocumentUploadResponse;
}

/** 通过上传路径(§7.3)将一个架式文档附加到 a 会话。 */
export async function attachProjectDocument(
  projectId: string,
  documentId: string,
  threadId: string,
): Promise<AttachProjectDocumentResult> {
  const response = await gatewayFetchRelative(
    projectUrl(
      projectId,
      `/documents/${encodeURIComponent(documentId)}/attach-to-thread/${encodeURIComponent(threadId)}`,
    ),
    {
      method: "POST",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(
        response,
        "Failed to attach document to thread.",
      ),
    );
  }

  return (await response.json()) as AttachProjectDocumentResult;
}

/** 将一个书架文档移动到垃圾堆 (204; 恢复/清理是垃圾层)。 */
export async function deleteProjectDocument(
  projectId: string,
  documentId: string,
): Promise<void> {
  const response = await gatewayFetchRelative(
    projectUrl(projectId, `/documents/${encodeURIComponent(documentId)}`),
    {
      method: "DELETE",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to delete project document."),
    );
  }
}

/**
 * 内容端点地址(spec § 6.5):默认情况下的内置文本，被
 * 强制附加到 ``download`` 上——用于架行的下载动作。
 */
export function urlOfProjectDocumentContent(
  projectId: string,
  documentId: string,
  { download = false }: { download?: boolean } = {},
): string {
  return gatewayUrl(
    "/api/projects/{project_id}/documents/{document_id}/content",
    { project_id: projectId, document_id: documentId },
    download ? "download=true" : undefined,
  );
}

/**
 * 内容缺失冲突 HTTP 409 ``content_missing``,
 * spec §11):行的字节已去或被损坏，
 * 因此该页面将行作为内容缺失，以移动到垃圾堆作为其唯一动作。
 */
export class ProjectDocumentContentMissingError extends Error {
  constructor() {
    super("content_missing");
    this.name = "ProjectDocumentContentMissingError";
  }
}

/** 媒体将预览对话框解码为文本(仅绑定前缀). */
function isTextPreviewMediaType(contentType: string): boolean {
  return (
    contentType.startsWith("text/") ||
    contentType === "application/json" ||
    contentType === "application/xml" ||
    contentType === "application/javascript" ||
    contentType === "application/x-yaml" ||
    contentType === "application/yaml"
  );
}

/**
 * 活性内容媒体类型——后端的镜像
 * ``sinopharm.utils.text_detection._is_active_content_mime_type``: any
 * WHATWG XML 型 (+ ``text/html``
 * / ``text/xsl`` )) 能够携带脚本，因此内
 * 容端点总是作为附件使用。 预览决不能将它的沙盒式的iframe
 * 导航到一个(空的沙箱会阻断下载并形成一个空白的框架).
 */
const ACTIVE_CONTENT_MEDIA_TYPES = new Set([
  "text/html",
  "application/xhtml+xml",
  "image/svg+xml",
  "text/xml",
  "application/xml",
  "text/xsl",
]);

function isActiveContentMediaType(contentType: string): boolean {
  return (
    ACTIVE_CONTENT_MEDIA_TYPES.has(contentType) || contentType.endsWith("+xml")
  );
}

/**
 * 浏览器使内置于沙箱iframe内-被动二进制。活性内含
 * XML 个家族(包含 SVG 个))被排除在外，因为端点作为
 * 附件 PDF 个)被单独处理(它自己的预览类型):铬将内置取
 * 景器 PDF 个)阻断于内置取景器 ``sandbox=""``
 * 个),所以PDFs在未放出箱iframe中渲染出。
 */
function isBrowserViewableMediaType(contentType: string): boolean {
  if (isActiveContentMediaType(contentType)) {
    return false;
  }
  return (
    contentType.startsWith("image/") ||
    contentType.startsWith("audio/") ||
    contentType.startsWith("video/")
  );
}

/**
 * 预览请求数据用于对架上预览对话框 (§6.5)。 二进制文
 * 档从不解码文本: 浏览器可查看类型使内容变成 URL 在沙
 * 盒式的iframe中,PDFs在iframe中渲染 WITHOUT
 * 编号沙箱属性(铬块块其内置查看器在内)
 * ``sandbox=""``),其他所有东西都得到了明确的下载回退。
 */
export type ProjectDocumentPreview =
  | {
      kind: "text";
      content: string;
      truncated: boolean;
      previewBytes: number;
      totalBytes: number | undefined;
    }
  | { kind: "binary" }
  | { kind: "pdf" }
  | { kind: "unsupported" };
/**
 * 获取预览对话框的架式文档( 第6.5节). 请求最多需要第一个
 * ``ARTIFACT_PREVIEW_MAX_BYTES`` 通过一个 HTTP 字节范围(内
 * 容端点为一Starlette ``FileResponse``,它回答206);
 * 200 上超大小 ``Content-Length``
 * 仍标记预览已切换， 因此对话框会提供清晰的完整文件动
 * 作， 而不是将部分文件变为完整。 任何解码前都会检查响应
 * 媒体类型: 只有文本类型会被解码， 绝不是二进制字节。
 */
export async function fetchProjectDocumentPreview(
  projectId: string,
  documentId: string,
): Promise<ProjectDocumentPreview> {
  const response = await gatewayFetchRelative(
    projectUrl(
      projectId,
      `/documents/${encodeURIComponent(documentId)}/content`,
    ),
    {
      headers: { Range: `bytes=0-${ARTIFACT_PREVIEW_MAX_BYTES - 1}` },
    },
  );
  if (response.status === 409) {
    throw new ProjectDocumentContentMissingError();
  }
  const contentRange = parseContentRange(response.headers.get("Content-Range"));
  if (response.status === 416 && contentRange?.total === 0) {
    return {
      kind: "text",
      content: "",
      truncated: false,
      previewBytes: 0,
      totalBytes: 0,
    };
  }
  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load document content."),
    );
  }

  const contentType = (response.headers.get("Content-Type") ?? "")
    .split(";")[0]!
    .trim()
    .toLowerCase();
  if (contentType === "application/pdf") {
    // PDF获得自己的同类: 对话框使其在一个iframe WITHOUT
    // 属性沙箱 (Chrimium 阻塞其内部内置的取景器
    // ``sandbox=""`` ), 不同于其他可查看的二进制。
    // 绑定前缀是无用的。 任意一种方式—— 释放出身体而不是去解码。
    await response.body?.cancel();
    return { kind: "pdf" };
  }
  if (isBrowserViewableMediaType(contentType)) {
    // 被捆绑的前缀对iframe是无用的，它自己
    // 加载了内容 URL;释放出正体而不是去解码。
    await response.body?.cancel();
    return { kind: "binary" };
  }
  if (!isTextPreviewMediaType(contentType)) {
    await response.body?.cancel();
    return { kind: "unsupported" };
  }

  const bytes = await response.arrayBuffer();
  const contentLengthHeader = response.headers.get("Content-Length");
  const contentLength =
    contentLengthHeader === null ? undefined : Number(contentLengthHeader);
  const totalBytes =
    contentRange?.total ??
    (contentLength !== undefined && Number.isFinite(contentLength)
      ? contentLength
      : undefined);
  const previewBytes = Math.min(bytes.byteLength, ARTIFACT_PREVIEW_MAX_BYTES);
  const truncated =
    (response.status === 206 &&
      (contentRange?.end === undefined ||
        contentRange.total > contentRange.end + 1)) ||
    bytes.byteLength > ARTIFACT_PREVIEW_MAX_BYTES ||
    (totalBytes !== undefined &&
      totalBytes > ARTIFACT_PREVIEW_MAX_BYTES &&
      totalBytes > bytes.byteLength);
  // 流出解码有意地持有一个不完整的后导 UTF -8
  // 码点，而不是在射程边界上编织出U+ FFFD.
  const content = new TextDecoder().decode(
    bytes.byteLength > ARTIFACT_PREVIEW_MAX_BYTES
      ? bytes.slice(0, ARTIFACT_PREVIEW_MAX_BYTES)
      : bytes,
    { stream: truncated },
  );
  return { kind: "text", content, truncated, previewBytes, totalBytes };
}

/** 只读对话-文件视图大于成员会话(spec §7.4. */
export async function listProjectThreadFiles(
  projectId: string,
  params: {
    offset?: number;
    thread_limit?: number;
    file_limit?: number;
  } = {},
): Promise<ProjectThreadFilesResponse> {
  const search = new URLSearchParams();
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  if (params.thread_limit !== undefined) {
    search.set("thread_limit", String(params.thread_limit));
  }
  if (params.file_limit !== undefined) {
    search.set("file_limit", String(params.file_limit));
  }
  const query = search.size > 0 ? `?${search.toString()}` : "";
  const response = await gatewayFetchRelative(
    projectUrl(projectId, `/thread-files${query}`),
    {
      method: "GET",
    },
  );

  if (!response.ok) {
    throw new Error(
      await readProjectAPIError(response, "Failed to load thread files."),
    );
  }

  return (await response.json()) as ProjectThreadFilesResponse;
}
