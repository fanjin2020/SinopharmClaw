import { z } from "zod";

import { gatewayFetch } from "@/core/api/gateway-request";

const contributions = z.array(
  z.object({
    namespace: z.string(),
    viewer_id: z.string().nullable().optional(),
    module: z.string().nullable(),
    backend_actions: z.array(z.string()).optional(),
    entry: z.string().nullable(),
    // 保留未知的运输方式，以便装载器能够拒绝仅该贡献。
    transport: z.string().nullable().optional(),
    title: z.string(),
    description: z.string(),
    settings: z.record(
      z.string(),
      z.union([z.boolean(), z.number(), z.string()]),
    ),
  }),
);

export const frontendExtensionsQueryKey = ["frontend-extensions"] as const;

export async function fetchFrontendExtensions() {
  const response = await gatewayFetch("/api/plugins", {
    cache: "no-store",
  });
  if (!response.ok)
    throw new Error(`Frontend extensions unavailable (${response.status})`);
  return contributions.parse(await response.json());
}
