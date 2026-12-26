import { gatewayRawFetch } from "@/core/api/gateway-request";

import { AUTH_REQUEST_TIMEOUT_MS } from "./constants";
import { parseAuthError } from "./types";

export type SetupStatusResponse = {
  needs_setup?: boolean;
  registration_enabled?: boolean;
};

export type SetupStatusCheck = {
  checked: boolean;
  status: SetupStatusResponse | null;
};

export const setupStatusFetchInit = {
  cache: "no-store",
  credentials: "include",
} satisfies RequestInit;

export async function fetchSetupStatus(): Promise<SetupStatusResponse> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), AUTH_REQUEST_TIMEOUT_MS);

  try {
    const response = await gatewayRawFetch("", "/api/v1/auth/setup-status", {
      ...setupStatusFetchInit,
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new Error(`setup-status failed: ${response.status}`);
    }
    return (await response.json()) as SetupStatusResponse;
  } finally {
    clearTimeout(timeout);
  }
}

export function isSystemAlreadyInitializedError(data: unknown): boolean {
  return parseAuthError(data).code === "system_already_initialized";
}

export function canCreateRegularAccount(check: SetupStatusCheck): boolean {
  // 旧的 registration_enabled 没
  // 有网关，视此为允许，所以只有在后端积极关闭时才消失。
  return (
    check.checked &&
    check.status?.needs_setup !== true &&
    check.status?.registration_enabled !== false
  );
}
