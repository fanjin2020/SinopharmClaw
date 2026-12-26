import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetch } from "@/core/api/gateway-request";

import { isStaticWebsiteOnly } from "../static-mode";

import type { ModelsResponse } from "./types";

const STATIC_MODELS_RESPONSE: ModelsResponse = {
  models: [],
  token_usage: { enabled: false },
};

export async function loadModels(): Promise<ModelsResponse> {
  if (isStaticWebsiteOnly()) {
    return STATIC_MODELS_RESPONSE;
  }

  const res = await gatewayFetch("/api/models", undefined);
  if (!res.ok) {
    await throwGatewayApiError(
      res,
      `Failed to load models: ${res.status} ${res.statusText}`.trim(),
    );
  }
  const data = (await res.json()) as Partial<ModelsResponse>;
  return {
    models: data.models ?? [],
    token_usage: data.token_usage ?? { enabled: false },
  };
}
