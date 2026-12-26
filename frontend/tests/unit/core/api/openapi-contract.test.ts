import { describe, expect, it } from "@rstest/core";

import {
  GATEWAY_OPENAPI_PATHS,
  type GatewayApiPath,
} from "@/core/api/openapi-contract";

describe("OpenAPI gateway route contract", () => {
  it("contains all core enterprise route paths with HTTP methods", () => {
    const requiredPaths: readonly GatewayApiPath[] = [
      "/health",
      "/health/ready",
      "/api/v1/auth/setup-status",
      "/api/v1/admin/system/ops-health",
      "/api/v1/admin/applications",
    ];
    for (const routePath of requiredPaths) {
      expect(GATEWAY_OPENAPI_PATHS[routePath].methods.length).toBeGreaterThan(
        0,
      );
    }
    expect(Object.keys(GATEWAY_OPENAPI_PATHS).length).toBeGreaterThanOrEqual(
      300,
    );
  });
});
