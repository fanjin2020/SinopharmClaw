"use client";

import { useEffect, useMemo, useState } from "react";

import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";

import { useFrontendExtensions } from "./hooks";
import { searchExtensionMentions } from "./mentions";

const empty = { items: [], failed: false };
export function useExtensionMentions(query: string, threadId: string) {
  const { user } = useAuth();
  const { locale } = useI18n();
  const extensions = useFrontendExtensions();
  const [attempt, retry] = useState(0);
  const scope = useMemo(
    () => ({
      userId: user?.id,
      locale,
      threadId,
      entries: extensions.data,
    }),
    [user?.id, locale, threadId, extensions.data],
  );
  const hasProviders = (scope.entries ?? []).some(
    (entry) =>
      entry.viewer_id === scope.userId &&
      entry.settings.enabled === true &&
      (entry.extension?.mentionProviders?.length ?? 0) > 0,
  );
  const request = useMemo(
    () => ({ scope, query, attempt }),
    [scope, query, attempt],
  );
  const [state, setState] = useState<{
    request: typeof request;
    result: Awaited<ReturnType<typeof searchExtensionMentions>>;
  }>();
  useEffect(() => {
    if (!hasProviders) return;
    const abort = new AbortController();
    const timer = setTimeout(() => {
      void searchExtensionMentions(
        (scope.entries ?? []).filter(
          (entry) => entry.viewer_id === scope.userId,
        ),
        request.query,
        {
          locale: scope.locale,
          threadId: scope.threadId,
          signal: abort.signal,
        },
      )
        .then((result) => {
          if (!abort.signal.aborted) setState({ request, result });
        })
        .catch(() => {
          /* 卸载，账户， 会话，或查询更改。 */
        });
    }, 150);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [scope, request, hasProviders]);
  // 在查询/重试时保留已解决的建议， 但绝对不会横跨查看器，
  // 会话， locale 或已安装的 snapshot 更改。
  const result = !hasProviders
    ? empty
    : state?.request.scope === scope
      ? state.result
      : undefined;
  return {
    ...(result ?? empty),
    failed: extensions.isError || result?.failed === true,
    loading: extensions.isPending || result === undefined,
    retry: () => {
      void extensions.refetch();
      retry((value) => value + 1);
    },
  };
}
