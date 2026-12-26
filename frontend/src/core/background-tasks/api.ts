import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";

import type { BackgroundTask, BackgroundTaskDetail } from "./types";

function threadTasksUrl(threadId: string, path = ""): string {
  return `/api/threads/${encodeURIComponent(threadId)}/mcp-tasks${path}`;
}

export async function fetchBackgroundTasks(
  threadId: string,
): Promise<BackgroundTask[]> {
  const response = await gatewayFetchRelative(
    `${threadTasksUrl(threadId)}?limit=20`,
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to load background tasks: ${response.statusText}`,
    );
  }
  return response.json();
}

export async function fetchBackgroundTask(
  threadId: string,
  taskId: string,
): Promise<BackgroundTaskDetail> {
  const response = await gatewayFetchRelative(
    threadTasksUrl(threadId, `/${encodeURIComponent(taskId)}`),
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to load background task: ${response.statusText}`,
    );
  }
  return response.json();
}

export async function cancelBackgroundTask(
  threadId: string,
  taskId: string,
): Promise<BackgroundTaskDetail> {
  const response = await gatewayFetchRelative(
    threadTasksUrl(threadId, `/${encodeURIComponent(taskId)}/cancel`),
    { method: "POST" },
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to cancel background task: ${response.statusText}`,
    );
  }
  return response.json();
}
