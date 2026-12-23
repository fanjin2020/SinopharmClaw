import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { HealthScorecard } from "@/components/workspace/administration/applications/health-scorecard";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));

afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("显示各分项分母及缺数据原因，刷新仅访问本应用健康记录", async () => {
  const empty = { numerator: 0, denominator: 0 };
  const record = {
    collected_at: "2026-12-22T00:00:00Z",
    enabled: true,
    connections: {
      ...empty,
      status: "no_sources",
      items: [],
      covered: 0,
      freshness_hours: 72,
    },
    fields: {
      ...empty,
      status: "no_published_fields",
      items: [],
      requirements: {},
    },
    authorization: {
      ...empty,
      status: "no_published_metrics",
      items: [],
      role_permission: { ...empty, status: "no_published_metrics" },
      role_assignment: { ...empty, status: "no_published_metrics" },
      valid_assignment: { ...empty, status: "no_published_metrics" },
    },
    quality: {
      ...empty,
      status: "unpublished",
      last_test_at: null,
      pending_retest: 0,
      counts: {},
    },
    answers: {
      ...empty,
      status: "no_requests",
      from: "2026-11-22T00:00:00Z",
      last_request_at: null,
      mean_ms: null,
      accuracy: {
        numerator: null,
        denominator: null,
        status: "no_independent_labels",
      },
      counts: {},
      outcomes: {},
    },
  };
  rs.mocked(directoryApi).mockResolvedValue(record);
  const navigate = rs.fn();
  render(<HealthScorecard aid="app-1" onOpen={navigate} />);

  expect(await screen.findByText("近 30 天无请求")).toBeTruthy();
  expect(screen.getByText("未接入独立人工标注")).toBeTruthy();
  expect(screen.getAllByText("0 / 0 ·").length).toBeGreaterThan(0);
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/app-1/health",
    "GET",
    undefined,
    expect.any(AbortSignal),
  );
  fireEvent.click(screen.getByRole("button", { name: "查看角色分配" }));
  expect(navigate).toHaveBeenCalledWith("roles");
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  expect(directoryApi).toHaveBeenCalledTimes(2);
  expect(directoryApi).toHaveBeenLastCalledWith(
    "applications/app-1/health",
    "GET",
    undefined,
    expect.any(AbortSignal),
  );
});
