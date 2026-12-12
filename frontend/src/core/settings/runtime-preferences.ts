import { fetch as apiFetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

export interface RuntimePreferences {
  run_max_steps: number | null;
  run_timeout_seconds: number | null;
  skill_context_kib: number | null;
  chat_history_turns: number | null;
}

export interface RuntimePreferencesResult {
  settings: RuntimePreferences;
  limits: {
    max_steps: number;
    default_steps: number;
    max_timeout_seconds: number;
    max_skill_context_kib: number;
    max_history_turns: number;
  };
}

export function runtimePreferencesKey(userId: string | undefined) {
  return ["runtime-preferences", userId] as const;
}

function preferencesRequest(
  userId: string,
  settings?: Partial<RuntimePreferences>,
) {
  return apiFetch(`${getBackendBaseURL()}/api/v1/auth/preferences/runtime`, {
    method: settings ? "PATCH" : "GET",
    headers: {
      "Content-Type": "application/json",
      "X-Expected-User-Id": userId,
    },
    cache: "no-store",
    body: settings ? JSON.stringify(settings) : undefined,
  });
}

export async function getRuntimePreferences(
  userId: string,
): Promise<RuntimePreferencesResult> {
  const response = await preferencesRequest(userId);
  if (!response.ok) throw new Error(String(response.status));
  return (await response.json()) as RuntimePreferencesResult;
}

export async function saveRuntimePreferences(
  userId: string,
  settings: Partial<RuntimePreferences>,
) {
  const response = await preferencesRequest(userId, settings);
  if (!response.ok) throw new Error(String(response.status));
}
