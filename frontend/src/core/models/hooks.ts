import { useQuery } from "@tanstack/react-query";

import { UnauthorizedError } from "@/core/api/errors";

import { loadModels } from "./api";

export const MODELS_QUERY_KEY = ["models"] as const;

export function useModels({ enabled = true }: { enabled?: boolean } = {}) {
  const { data, isLoading, isFetching, error, refetch } = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => loadModels(),
    enabled,
    // 表面持续网关故障，同时保留一次
    // 重试，用于瞬态启动或网络出错。
    retry: (failureCount, queryError) =>
      !(queryError instanceof UnauthorizedError) && failureCount < 1,
    refetchOnWindowFocus: false,
    // 模型配置变化很少，每张子任务卡都会挂起自己的查询观察
    // 者。如果没有一个 staleTime,每张新挂起的卡就
    // 会在挂起(默认 staleTime:0)上重新挂起
    // /api/models. 将列表当作会话新鲜，这样与多
    // 张卡片长长的对话会发出一个请求，而不是每个卡片一个。
    staleTime: Infinity,
  });
  return {
    models: data?.models ?? [],
    tokenUsageEnabled: data?.token_usage.enabled ?? false,
    isLoading,
    isFetching,
    error,
    refetch,
  };
}
