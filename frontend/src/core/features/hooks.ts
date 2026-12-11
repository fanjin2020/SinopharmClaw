import { useQuery } from "@tanstack/react-query";

import {
  DEFAULT_SCHEDULED_TASKS_FEATURE,
  DEFAULT_THREAD_ACTIVITY_FEATURE,
  fetchBrowserControlEnabled,
  fetchConversationReferencesCapability,
  fetchKnowledgeBaseFeature,
  fetchMcpTasksEnabled,
  fetchScheduledTasksFeature,
  fetchSubagentBatchesCapability,
  fetchThreadActivityFeature,
} from "./api";

export function useBrowserControlEnabled() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "browser_control"],
    queryFn: () => fetchBrowserControlEnabled(),
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });

  return {
    enabled: data ?? false,
    isLoading: isPending,
  };
}

export function useMcpTasksEnabled() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "mcp_tasks"],
    queryFn: () => fetchMcpTasksEnabled(),
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });

  return {
    enabled: data ?? false,
    isLoading: isPending,
  };
}

export function useSubagentBatchesCapability() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "subagent_batches"],
    queryFn: () => fetchSubagentBatchesCapability(),
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });
  return {
    repositoryAvailable: data?.repositoryAvailable ?? false,
    workerRunning: data?.workerRunning ?? false,
    maxRunning: data?.maxRunning ?? 0,
    isLoading: isPending,
  };
}

export function useConversationReferencesCapability() {
  const { data, isPending, isSuccess, error, refetch } = useQuery({
    queryKey: ["features", "conversation_references"],
    queryFn: () => fetchConversationReferencesCapability(),
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });
  return {
    enabled: isSuccess && (data?.enabled ?? false),
    maxReferences: data?.maxReferences ?? 0,
    isLoading: isPending,
    isSuccess,
    error,
    refetch,
  };
}

export function useKnowledgeBaseEnabled() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "knowledge_base"],
    queryFn: fetchKnowledgeBaseFeature,
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });
  return {
    scopeSelectionEnabled: data?.scopeSelectionEnabled ?? false,
    isLoading: isPending,
  };
}

/**
 * 排程任务可用性。 在加载或请求失败时， 默认值
 * 会适用( 可用和运行， 聊天工具关闭), 因此页
 * 面不会在工作服务器上闪出“ 无法使用” 状态。
 */
export function useScheduledTasksFeature() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "scheduled_tasks"],
    queryFn: fetchScheduledTasksFeature,
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });
  const feature = data ?? DEFAULT_SCHEDULED_TASKS_FEATURE;
  return {
    available: feature.available,
    running: feature.running,
    toolEnabled: feature.toolEnabled,
    groupNotifications: feature.groupNotifications,
    minIntervalSeconds: feature.minIntervalSeconds,
    isLoading: isPending,
  };
}

/**
 * 会话活动(原发地标记的活活性刷新，读取标记，
 * 未读取). 卸载时，错误和服务器上没有块，
 * 因此没有针对缺少端点的后端的民意调查或帖子。
 */
export function useThreadActivityFeature() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "thread_activity"],
    queryFn: fetchThreadActivityFeature,
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });
  const feature = data ?? DEFAULT_THREAD_ACTIVITY_FEATURE;
  return {
    available: feature.available,
    isLoading: isPending,
  };
}
