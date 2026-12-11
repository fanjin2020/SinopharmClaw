import { expect, rs, test } from "@rstest/core";
import { QueryClient } from "@tanstack/react-query";

import { cacheLarkMutationStatus } from "@/core/integrations/lark/cache";
import { type LarkIntegrationStatus } from "@/core/integrations/lark/types";

const status: LarkIntegrationStatus = {
  installed: true,
  version: "v1.0.65",
  manifest_version: "v1.0.65",
  latest_available_version: null,
  runtime_version_mismatch: false,
  app_configured: true,
  app_id: "cli_mock",
  app_brand: "feishu",
  skills_expected: 27,
  skills_installed: 27,
  installed_skills: ["lark-doc"],
  enabled_skills: ["lark-doc"],
  install_path: "/tmp/lark",
  cli: {
    available: true,
    path: "/usr/bin/lark-cli",
    version: "v1.0.65",
    error: null,
  },
  auth: {
    status: "authenticated",
    message: null,
    user: "Alice",
    verified: true,
  },
  sandbox_runtime_mode: "init-container",
  sandbox_runtime_probed: true,
  sandbox_runtime_ready: true,
  sandbox_runtime_detail: null,
};

test("mutation status cancels stale reads before populating an empty cache", async () => {
  const queryClient = new QueryClient();
  const cancelQueries = rs.spyOn(queryClient, "cancelQueries");

  await cacheLarkMutationStatus(queryClient, status);

  expect(cancelQueries).toHaveBeenCalledWith({
    queryKey: ["integrations", "lark"],
  });
  expect(queryClient.getQueryData(["integrations", "lark"])).toEqual(status);
});

test("unprobed mutation status preserves runtime fields from the authoritative GET", async () => {
  const queryClient = new QueryClient();
  const invalidateQueries = rs.spyOn(queryClient, "invalidateQueries");
  queryClient.setQueryData(["integrations", "lark"], {
    ...status,
    auth: { ...status.auth, verified: false },
  });
  const mutationStatus: LarkIntegrationStatus = {
    ...status,
    // 与缓存状态不同的模式，因此下面的断
    // 言证明运行时字段来自缓存而不是突变。
    sandbox_runtime_mode: "gateway-download",
    sandbox_runtime_probed: false,
    sandbox_runtime_ready: false,
    sandbox_runtime_detail: null,
  };

  await cacheLarkMutationStatus(queryClient, mutationStatus);

  expect(
    queryClient.getQueryData<LarkIntegrationStatus>(["integrations", "lark"]),
  ).toMatchObject({
    auth: { verified: true },
    sandbox_runtime_mode: "init-container",
    sandbox_runtime_probed: true,
    sandbox_runtime_ready: true,
    sandbox_runtime_detail: null,
  });
  // 无被检出突变反应自愈:取消的飞行中
  // GET 被重新调试，使保守派回退不能停留。
  expect(invalidateQueries).toHaveBeenCalledWith({
    queryKey: ["integrations", "lark"],
  });
});

test("missing sandbox_runtime_probed (older backend) is treated as unprobed", async () => {
  const queryClient = new QueryClient();
  const invalidateQueries = rs.spyOn(queryClient, "invalidateQueries");
  queryClient.setQueryData(["integrations", "lark"], status);
  // 模拟一个前场后端响应:即使类型标
  // 记它需要，键在运行时时还是没有。
  const mutationStatus = { ...status } as Partial<LarkIntegrationStatus>;
  delete mutationStatus.sandbox_runtime_probed;

  await cacheLarkMutationStatus(
    queryClient,
    mutationStatus as LarkIntegrationStatus,
  );

  expect(
    queryClient.getQueryData<LarkIntegrationStatus>(["integrations", "lark"]),
  ).toMatchObject({
    sandbox_runtime_mode: "init-container",
    sandbox_runtime_probed: true,
    sandbox_runtime_ready: true,
  });
  expect(invalidateQueries).toHaveBeenCalledWith({
    queryKey: ["integrations", "lark"],
  });
});

test("explicitly probed unready status does not depend on detail text", async () => {
  const queryClient = new QueryClient();
  queryClient.setQueryData(["integrations", "lark"], status);
  const mutationStatus: LarkIntegrationStatus = {
    ...status,
    sandbox_runtime_probed: true,
    sandbox_runtime_ready: false,
    sandbox_runtime_detail: null,
  };

  await cacheLarkMutationStatus(queryClient, mutationStatus);

  expect(
    queryClient.getQueryData<LarkIntegrationStatus>(["integrations", "lark"]),
  ).toMatchObject({
    sandbox_runtime_probed: true,
    sandbox_runtime_ready: false,
    sandbox_runtime_detail: null,
  });
});

test("probed mutation status replaces older runtime fields", async () => {
  const queryClient = new QueryClient();
  queryClient.setQueryData(["integrations", "lark"], {
    ...status,
    sandbox_runtime_ready: false,
    sandbox_runtime_detail: "provisioner was unavailable",
  });
  const mutationStatus: LarkIntegrationStatus = {
    ...status,
    sandbox_runtime_mode: "broker",
    sandbox_runtime_probed: true,
  };

  await cacheLarkMutationStatus(queryClient, mutationStatus);

  expect(
    queryClient.getQueryData<LarkIntegrationStatus>(["integrations", "lark"]),
  ).toMatchObject({
    sandbox_runtime_mode: "broker",
    sandbox_runtime_probed: true,
    sandbox_runtime_ready: true,
    sandbox_runtime_detail: null,
  });
});
