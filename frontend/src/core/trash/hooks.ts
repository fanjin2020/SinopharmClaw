import {
  type InfiniteData,
  type QueryClient,
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";

import { PROJECTS_QUERY_KEY } from "../projects/api";
import { isStaticWebsiteOnly } from "../static-mode";

import {
  emptyTrash,
  listTrashDocuments,
  purgeTrashDocument,
  restoreTrashDocument,
  TRASH_QUERY_KEY,
  type TrashListResponse,
} from "./api";
import type { EmptyTrashResult, RestoreDocumentResult } from "./types";

/**
 * 无效的垃圾和工程查询。 恢复将文档重新指
 * 向工程的架上( 和 ``merged``
 * 删除垃圾行), 因此两者都一起显示更改。
 */
function invalidateTrashCaches(queryClient: QueryClient) {
  void queryClient.invalidateQueries({ queryKey: TRASH_QUERY_KEY });
  void queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
}

export const TRASH_DOCUMENTS_PAGE_SIZE = 100;

/**
 * 无限垃圾列表。 响应信封包含 ``total``, 所以
 * ``hasNextPage`` 是准确的。 视图会平整页面， 并
 * 提供一个 load- more 按钮( 和工程架相同的常规)。
 */
export function useInfiniteTrashDocuments({
  enabled = true,
}: { enabled?: boolean } = {}) {
  return useInfiniteQuery<
    TrashListResponse,
    Error,
    InfiniteData<TrashListResponse>,
    readonly unknown[],
    number
  >({
    queryKey: TRASH_QUERY_KEY,
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      listTrashDocuments({
        limit: TRASH_DOCUMENTS_PAGE_SIZE,
        offset: pageParam,
      }),
    getNextPageParam: (lastPage) => {
      const loaded = lastPage.offset + lastPage.documents.length;
      return loaded < lastPage.total ? loaded : undefined;
    },
    // 静态- demo 模式没有网关。 永远不要点燃垃圾请求。
    enabled: enabled && !isStaticWebsiteOnly(),
  });
}

export function useRestoreDocument() {
  const queryClient = useQueryClient();
  return useMutation<
    RestoreDocumentResult,
    Error,
    { documentId: string; projectId?: string }
  >({
    mutationFn: ({ documentId, projectId }) =>
      restoreTrashDocument(documentId, { projectId }),
    onSettled() {
      invalidateTrashCaches(queryClient);
    },
  });
}

export function usePurgeDocument() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: (documentId) => purgeTrashDocument(documentId),
    onSettled() {
      invalidateTrashCaches(queryClient);
    },
  });
}

export function useEmptyTrash() {
  const queryClient = useQueryClient();
  return useMutation<EmptyTrashResult, Error, void>({
    mutationFn: () => emptyTrash(),
    onSettled() {
      // 清理垃圾行会更改任何工程的架子。 只有垃圾列表。
      void queryClient.invalidateQueries({ queryKey: TRASH_QUERY_KEY });
    },
  });
}
