import { type QueryClient } from "@tanstack/react-query";

import { type LarkIntegrationStatus } from "./types";

export const larkIntegrationQueryKey = ["integrations", "lark"] as const;

type LarkIntegrationQueryClient = Pick<
  QueryClient,
  "cancelQueries" | "setQueryData" | "invalidateQueries"
>;

function hasUnprobedRuntime(status: LarkIntegrationStatus): boolean {
  return !status.sandbox_runtime_probed;
}

export async function cacheLarkMutationStatus(
  queryClient: LarkIntegrationQueryClient,
  status: LarkIntegrationStatus,
): Promise<void> {
  // 等待取消， 飞行状态在突变快照降落前完全解决:
  // 火灾和遗忘取消将输给一个 GET, 其
  // 获取已解决， 但缓存写仍然排队， 且 stale
  // proof 将会使更新的突变状态崩溃。
  await queryClient.cancelQueries({ queryKey: larkIntegrationQueryKey });
  queryClient.setQueryData<LarkIntegrationStatus>(
    larkIntegrationQueryKey,
    (current) =>
      current && hasUnprobedRuntime(status)
        ? {
            ...status,
            sandbox_runtime_mode: current.sandbox_runtime_mode,
            sandbox_runtime_probed: current.sandbox_runtime_probed,
            sandbox_runtime_ready: current.sandbox_runtime_ready,
            sandbox_runtime_detail: current.sandbox_runtime_detail,
          }
        : status,
  );
  if (hasUnprobedRuntime(status)) {
    // 未经鉴定表示反应来自一个在球场出场之
    // 前的后端。 被取消的飞行中 GET
    // 携带了权威运行时球场，因此回溯而不是
    // 冒险保守回退被滞留到下个焦点/重载。
    void queryClient.invalidateQueries({ queryKey: larkIntegrationQueryKey });
  }
}
