import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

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
  writeCachedAgentsApiEnabled,
} from "./feature-cache";
import type { CreateAgentRequest, UpdateAgentRequest } from "./types";

export function useAgentsApiEnabled() {
  const { data, isPending } = useQuery({
    queryKey: ["features", "agents_api"],
    queryFn: () => fetchAgentsApiEnabled(),
    // 重新检查每个翻转的挂载 config.yaml
    // +重访智能体的区块自动启用功能而不重建。
    staleTime: 0,
    refetchOnMount: true,
    retry: false,
  });

  // localStorage 只在浏览器中存在，所以在挂载后读
  // 取最后已知的值(在渲染过程中没有读取),这可以保持第一个客
  // 户端的渲染量与服务器的等同(缓存未知 ~ 失败时允许访问),
  // 避免了未加载边栏上的水合不匹配。粘度值被应用在下一个边栏上
  // render.
  const [cached, setCached] = useState<boolean | undefined>(undefined);
  useEffect(() => {
    setCached(readCachedAgentsApiEnabled());
  }, []);

  // 坚持每个明确答案，这样在 /api/features
  // 年)出道期间冷起一回可以倒回它，而不
  // 是失败开放并再引入403风暴#3757年).
  useEffect(() => {
    if (data !== undefined) {
      writeCachedAgentsApiEnabled(data);
      setCached(data);
    }
  }, [data]);

  // 活接答取胜。否则会停留在最后已知的值上(粘着),
  // 而只有在从未观察到任何值的情况下失败时允许访问。
  return {
    enabled: resolveAgentsApiEnabled(data, cached),
    isLoading: isPending,
  };
}

export function useAgents(enabled = true) {
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["agents"],
    queryFn: () => listAgents(),
    enabled,
    refetchOnWindowFocus: "always",
    refetchOnReconnect: "always",
  });
  return {
    agents: error || !enabled ? [] : (data ?? []),
    isLoading,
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
