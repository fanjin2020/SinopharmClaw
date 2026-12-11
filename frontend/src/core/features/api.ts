import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

export interface FeaturesResponse {
  agents_api: { enabled: boolean };
  browser_control?: { enabled: boolean };
  mcp_tasks?: { enabled: boolean };
  subagent_batches?: {
    enabled?: boolean;
    repository_available?: boolean;
    worker_running?: boolean;
    max_running?: number;
  };
  conversation_references?: {
    enabled?: boolean;
    max_references?: number;
  };
  knowledge_base?: {
    scope_selection_enabled?: boolean;
  };
  scheduled_tasks?: {
    available?: boolean;
    running?: boolean;
    tool_enabled?: boolean;
    group_notifications?: boolean;
    min_interval_seconds?: number;
  };
  thread_activity?: {
    available?: boolean;
  };
}

export interface ScheduledTasksFeature {
  /** 预定任务 API 存在于此服务器上。 */
  available: boolean;
  /** ——此网关'调度器正在运行:任务按计划运行，可以创建出新的任务。 */
  running: boolean;
  /** 聊天可以创建和管理任务，跑可以暂停自己的日程。 */
  toolEnabled: boolean;
  /** 在提交额外费修组之前，需要明确支持。 */
  groupNotifications: boolean;
  /** 最短的间隔和最短的一次延迟，以秒计。 */
  minIntervalSeconds: number;
}

/**
 * 假设后端发送了"No `scheduled_tasks`
 * "块(更古老的后端或测试模拟):页面保持了以前的工作，而只
 * 聊天的复制(停止条件,"在任何聊天中的任务")仍然被隐藏。
 */
export const DEFAULT_SCHEDULED_TASKS_FEATURE: ScheduledTasksFeature = {
  available: true,
  running: true,
  toolEnabled: false,
  groupNotifications: false,
  minIntervalSeconds: 60,
};

export interface ThreadActivityFeature {
  /**
   * 活性饲料，读取标记和未读状态存在 SQL stainable).
   * 当 false 侧栏不进行民意调查，聊天时则从未被标记为读取。
   */
  available: boolean;
}

/** 假设在加载时， 在错误时， 当一个更旧的后端发送不块时。 */
export const DEFAULT_THREAD_ACTIVITY_FEATURE: ThreadActivityFeature = {
  available: false,
};

export interface ConversationReferencesCapability {
  enabled: boolean;
  maxReferences: number;
}

export interface SubagentBatchesCapability {
  repositoryAvailable: boolean;
  workerRunning: boolean;
  maxRunning: number;
}

export async function fetchFeatures(): Promise<FeaturesResponse> {
  const res = await fetch(`${getBackendBaseURL()}/api/features`);
  if (!res.ok) {
    throw new Error(`Failed to load features: ${res.statusText}`);
  }
  return (await res.json()) as FeaturesResponse;
}

export async function fetchAgentsApiEnabled(): Promise<boolean> {
  return (await fetchFeatures()).agents_api.enabled;
}

export async function fetchBrowserControlEnabled(): Promise<boolean> {
  return (await fetchFeatures()).browser_control?.enabled ?? false;
}

export async function fetchMcpTasksEnabled(): Promise<boolean> {
  return (await fetchFeatures()).mcp_tasks?.enabled ?? false;
}

export async function fetchSubagentBatchesCapability(): Promise<SubagentBatchesCapability> {
  const feature = (await fetchFeatures()).subagent_batches;
  const legacyEnabled = feature?.enabled ?? false;
  return {
    repositoryAvailable: feature?.repository_available ?? legacyEnabled,
    workerRunning: feature?.worker_running ?? legacyEnabled,
    maxRunning: feature?.max_running ?? 0,
  };
}

export async function fetchConversationReferencesCapability(): Promise<ConversationReferencesCapability> {
  const features = await fetchFeatures();
  const capability = features.conversation_references;
  const maxReferences = capability?.max_references;
  return {
    enabled: capability?.enabled === true,
    maxReferences:
      typeof maxReferences === "number" &&
      Number.isInteger(maxReferences) &&
      maxReferences > 0
        ? maxReferences
        : 0,
  };
}

export async function fetchKnowledgeBaseFeature(): Promise<{
  scopeSelectionEnabled: boolean;
}> {
  const feature = (await fetchFeatures()).knowledge_base;
  return {
    scopeSelectionEnabled: feature?.scope_selection_enabled ?? false,
  };
}

export async function fetchScheduledTasksFeature(): Promise<ScheduledTasksFeature> {
  const feature = (await fetchFeatures()).scheduled_tasks;
  const defaults = DEFAULT_SCHEDULED_TASKS_FEATURE;
  const minInterval = feature?.min_interval_seconds;
  return {
    available:
      typeof feature?.available === "boolean"
        ? feature.available
        : defaults.available,
    running:
      typeof feature?.running === "boolean"
        ? feature.running
        : defaults.running,
    toolEnabled:
      typeof feature?.tool_enabled === "boolean"
        ? feature.tool_enabled
        : defaults.toolEnabled,
    groupNotifications: feature?.group_notifications === true,
    minIntervalSeconds:
      typeof minInterval === "number" &&
      Number.isInteger(minInterval) &&
      minInterval > 0
        ? minInterval
        : defaults.minIntervalSeconds,
  };
}

export async function fetchThreadActivityFeature(): Promise<ThreadActivityFeature> {
  const feature = (await fetchFeatures()).thread_activity;
  return {
    available: feature?.available === true,
  };
}
