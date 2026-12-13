import {
  type InfiniteData,
  type QueryClient,
  type UseInfiniteQueryResult,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { isStaticWebsiteOnly } from "../static-mode";
import { INFINITE_THREADS_QUERY_KEY_PREFIX } from "../threads/hooks";

import {
  archiveProject,
  attachProjectDocument,
  createProject,
  deleteProject,
  deleteProjectDocument,
  getProject,
  getProjectsConfig,
  listProjectDocuments,
  listProjects,
  listProjectThreadFiles,
  listProjectThreads,
  patchProject,
  PROJECTS_QUERY_KEY,
  promoteThreadFile,
  restoreProject,
  uploadProjectDocument,
  type ProjectDocumentListResponse,
  type ProjectDocumentUploadResponse,
  type ProjectsConfig,
  type ProjectThreadFilesResponse,
} from "./api";
import type {
  AttachProjectDocumentResult,
  Project,
  ProjectCreateInput,
  ProjectPatchInput,
  ProjectStatus,
  ProjectThread,
  PromoteThreadFileInput,
} from "./types";

/**
 * 无效的项目查询存档/ 重存/ 删除如何改变侧边栏中
 * 的成员组会话， 因此这些突变也使无限会话搜索缓存
 * 通过 ``includeThreads`` 失效。
 */
function invalidateProjectCaches(
  queryClient: QueryClient,
  { includeThreads = false }: { includeThreads?: boolean } = {},
) {
  void queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
  if (includeThreads) {
    void queryClient.invalidateQueries({
      queryKey: INFINITE_THREADS_QUERY_KEY_PREFIX,
    });
  }
}

export function useProjects(
  status?: ProjectStatus,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery<Project[]>({
    queryKey: [...PROJECTS_QUERY_KEY, { status }],
    queryFn: () => listProjects(status),
    // 静态-demo模式没有网关。从不向那里开火项目请求。
    enabled: enabled && !isStaticWebsiteOnly(),
  });
}

/**
 * 服务器配置的项目限制 ``GET /api/projects/config``.
 * 调用方在加载或出错时会倒回
 * ``PROJECTS_CONFIG_DEFAULT`` ——老网关)404个终点，因此
 * ``retry: false`` 避免了在回退起跳前的默认重试回放。
 */
export function useProjectsConfig({
  enabled = true,
}: { enabled?: boolean } = {}) {
  return useQuery<ProjectsConfig>({
    queryKey: [...PROJECTS_QUERY_KEY, "config"],
    queryFn: getProjectsConfig,
    retry: false,
    // 配置只通过服务器的重新部署来改变。在最后手
    // 段的422个后卫旁边读取的已死字是无害的。
    staleTime: 5 * 60_000,
    enabled: enabled && !isStaticWebsiteOnly(),
  });
}

export function useProject(id: string) {
  return useQuery<Project>({
    queryKey: [...PROJECTS_QUERY_KEY, "detail", id],
    queryFn: () => getProject(id),
    // 被删除或外国项目 404s 确定，页面有专用的未找到
    // 状态。不要先将默认的重试回接~7s花在"加载"上。
    // Matches useThreadMetadata /
    // useThreadTokenUsage.
    retry: false,
    enabled: !isStaticWebsiteOnly(),
  });
}

export const PROJECT_THREADS_PAGE_SIZE = 100;

/**
 * 工程键入无限会话列表将项目id 栅栏上
 * 所积累的键入: 旧页响应只能在其发布的查
 * 询中着陆， 并使用一页无效回转通过
 * TanStack 而不是赛车手动抵消状态。
 */
export function useInfiniteProjectThreads(
  id: string,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useInfiniteQuery<
    ProjectThread[],
    Error,
    InfiniteData<ProjectThread[]>,
    readonly unknown[],
    number
  >({
    queryKey: [...PROJECTS_QUERY_KEY, "threads", id],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      listProjectThreads(id, {
        limit: PROJECT_THREADS_PAGE_SIZE,
        offset: pageParam,
      }),
    getNextPageParam: (lastPage, allPages) =>
      lastPage.length === PROJECT_THREADS_PAGE_SIZE
        ? allPages.reduce((total, page) => total + page.length, 0)
        : undefined,
    enabled: enabled && !isStaticWebsiteOnly(),
  });
}

export type ProjectThreadsQueryResult = UseInfiniteQueryResult<
  InfiniteData<ProjectThread[]>,
  Error
>;

export function useCreateProject() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: ProjectCreateInput) => createProject(input),
    onSettled() {
      invalidateProjectCaches(queryClient);
    },
  });
}

export function usePatchProject() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      projectId,
      input,
    }: {
      projectId: string;
      input: ProjectPatchInput;
    }) => patchProject(projectId, input),
    onSettled() {
      invalidateProjectCaches(queryClient);
    },
  });
}

export function useArchiveProject() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (projectId: string) => archiveProject(projectId),
    onSettled() {
      invalidateProjectCaches(queryClient, { includeThreads: true });
    },
  });
}

export function useRestoreProject() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (projectId: string) => restoreProject(projectId),
    onSettled() {
      invalidateProjectCaches(queryClient, { includeThreads: true });
    },
  });
}

export function useDeleteProject() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (projectId: string) => deleteProject(projectId),
    onSettled() {
      invalidateProjectCaches(queryClient, { includeThreads: true });
    },
  });
}

export const PROJECT_DOCUMENTS_PAGE_SIZE = 100;

/**
 * 工程键入无限架列表。 响应信封携带 ``total``,所以
 * ``hasNextPage`` 准确。 架平了页并提供了加载多键(与
 * ``useInfiniteProjectThreads`` 相同).
 */
export function useInfiniteProjectDocuments(
  projectId: string,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useInfiniteQuery<
    ProjectDocumentListResponse,
    Error,
    InfiniteData<ProjectDocumentListResponse>,
    readonly unknown[],
    number
  >({
    queryKey: [...PROJECTS_QUERY_KEY, "documents", projectId],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      listProjectDocuments(projectId, {
        limit: PROJECT_DOCUMENTS_PAGE_SIZE,
        offset: pageParam,
      }),
    getNextPageParam: (lastPage) => {
      const loaded = lastPage.offset + lastPage.documents.length;
      return loaded < lastPage.total ? loaded : undefined;
    },
    enabled: enabled && !isStaticWebsiteOnly(),
  });
}

/**
 * 工程键入无限对讲文件视图。 信封中包含成员线程光标
 * ``next_offset``, 所以 ``hasNextPage`` 直接来
 * 自它。 浏览器平整了页面， 并提供了一个加载多按钮( 和
 * ``useInfiniteProjectDocuments`` 相同的常
 * 规)。 与手动累积的页面图不同， 每个保留页面都保留订阅: 无效
 * 或窗口焦点再切换可以刷新全部，因此被
 * 移动/删除的成员会话不能留下一个被扭
 * 曲的组，被移动的页面边界不能重复组。
 */
export function useInfiniteProjectThreadFiles(
  projectId: string,
  {
    thread_limit,
    file_limit,
  }: { thread_limit?: number; file_limit?: number } = {},
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useInfiniteQuery<
    ProjectThreadFilesResponse,
    Error,
    InfiniteData<ProjectThreadFilesResponse>,
    readonly unknown[],
    number
  >({
    queryKey: [
      ...PROJECTS_QUERY_KEY,
      "thread-files",
      projectId,
      { thread_limit, file_limit },
    ],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      listProjectThreadFiles(projectId, {
        offset: pageParam,
        thread_limit,
        file_limit,
      }),
    getNextPageParam: (lastPage) => lastPage.next_offset ?? undefined,
    // 静态-demo模式没有网关。从不向那里开火项目请求。
    enabled: enabled && !isStaticWebsiteOnly(),
  });
}

export function useUploadProjectDocument(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    ProjectDocumentUploadResponse,
    Error,
    { file: File; name?: string }
  >({
    mutationFn: (input) => uploadProjectDocument(projectId, input),
    onSettled() {
      invalidateProjectCaches(queryClient);
    },
  });
}

export function usePromoteThreadFile(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    ProjectDocumentUploadResponse,
    Error,
    PromoteThreadFileInput
  >({
    mutationFn: (input) => promoteThreadFile(projectId, input),
    onSettled() {
      invalidateProjectCaches(queryClient);
    },
  });
}

export function useAttachProjectDocument(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    AttachProjectDocumentResult,
    Error,
    { documentId: string; threadId: string }
  >({
    mutationFn: ({ documentId, threadId }) =>
      attachProjectDocument(projectId, documentId, threadId),
    onSettled() {
      // 读取的架子没有改变，但目标会话的上传情况确实如此。
      invalidateProjectCaches(queryClient);
      void queryClient.invalidateQueries({ queryKey: ["threads"] });
    },
  });
}

export function useDeleteProjectDocument(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: (documentId) => deleteProjectDocument(projectId, documentId),
    onSettled() {
      invalidateProjectCaches(queryClient);
    },
  });
}
