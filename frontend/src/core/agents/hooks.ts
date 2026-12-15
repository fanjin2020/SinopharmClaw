import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useSyncExternalStore } from "react";

import { GatewayApiError, UnauthorizedError } from "@/core/api/errors";

import {
  createAgent,
  deleteAgent,
  fetchAgentsApiEnabled,
  getAgent,
  importAgentPackage,
  listAgentToolGroups,
  listAgents,
  updateAgent,
} from "./api";
import {
  readCachedAgentsApiEnabled,
  resolveAgentsApiEnabled,
  subscribeAgentsApiEnabled,
  writeCachedAgentsApiEnabled,
} from "./feature-cache";
import type { CreateAgentRequest, UpdateAgentRequest } from "./types";

export function useAgentsApiEnabled() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "agents_api"],
    queryFn: () => fetchAgentsApiEnabled(),
    // 每次打开时重新检查服务端开关，让配置变更及时生效。
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });

  // 服务端不读取浏览器缓存。首次渲染后再用上次确认的开关处理网络故障。
  const cached = useSyncExternalStore(
    subscribeAgentsApiEnabled,
    readCachedAgentsApiEnabled,
    () => undefined,
  );
  useEffect(() => {
    if (data !== undefined) writeCachedAgentsApiEnabled(data);
  }, [data]);

  return {
    enabled: resolveAgentsApiEnabled(data, cached),
    isLoading: isPending,
  };
}

export function useAgents(enabled = true) {
  const { data, isLoading, isFetching, error, refetch } = useQuery({
    queryKey: ["agents"],
    queryFn: () => listAgents(),
    // 登录或权限问题需要用户处理。网络不稳、网关暂时不可用时只自动重试一次。
    retry: (attempt, reason) => {
      if (attempt >= 1 || reason instanceof UnauthorizedError) return false;
      return (
        !(reason instanceof GatewayApiError) ||
        reason.status >= 500 ||
        reason.status === 408
      );
    },
    enabled,
    refetchOnWindowFocus: "always",
    refetchOnReconnect: "always",
  });
  return {
    agents: error || !enabled ? [] : (data ?? []),
    isLoading,
    isFetching,
    error,
    refetch,
  };
}

export function useAgentToolGroups() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["agent-tool-groups"],
    queryFn: () => listAgentToolGroups(),
  });
  return { toolGroups: data ?? [], isLoading, error };
}

export function useAgent(name: string | null | undefined) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["agents", name],
    queryFn: () => getAgent(name!),
    enabled: !!name,
    refetchOnWindowFocus: "always",
    refetchOnReconnect: "always",
    // 共享智能体的创建者可在其他账号中增删技能，已打开的会话也要跟进。
    refetchInterval: (query) =>
      query.state.data?.is_assigned ? 30_000 : false,
  });
  return { agent: error ? null : (data ?? null), isLoading, error };
}

export function useCreateAgent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (request: CreateAgentRequest) => createAgent(request),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}

export function useImportAgentPackage() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      agentPackage,
      name,
    }: {
      agentPackage: unknown;
      name?: string;
    }) => importAgentPackage(agentPackage, name),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}

export function useUpdateAgent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      name,
      request,
    }: {
      name: string;
      request: UpdateAgentRequest;
    }) => updateAgent(name, request),
    onSuccess: async (agent, { name }) => {
      await queryClient.cancelQueries({ queryKey: ["agents", name] });
      queryClient.setQueryData(["agents", name], agent);
      await queryClient.invalidateQueries({
        queryKey: ["agents"],
        exact: true,
      });
    },
  });
}

export function useDeleteAgent() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => deleteAgent(name),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}
