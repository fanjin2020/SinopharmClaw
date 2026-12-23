import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { BreakdownPreview } from "@/components/workspace/administration/applications/breakdown-preview";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("仅提交已发布二维字段，并区分零值和不可计算", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      metrics: [{ name: "记录数" }],
      companies: [{ id: "a", code: "A", name: "公司甲" }],
      dimensions: [{ table: "orders", field: "type", label: "类别" }],
      drill: true,
    })
    .mockResolvedValueOnce({
      data: [
        {
          company: "A",
          group: "甲类",
          period: "202601",
          value: "0",
          baseline_period: "",
          baseline: null,
          change: null,
        },
        {
          company: "A",
          group: "乙类",
          period: "202601",
          value: null,
          baseline_period: "",
          baseline: null,
          change: null,
        },
      ],
      unit: "笔",
      export_allowed: false,
    });
  render(<BreakdownPreview path="applications/app/sources/source" />);
  fireEvent.click(screen.getByRole("button", { name: "读取已授权组合" }));
  await screen.findByRole("option", { name: "公司 × 类别" });
  fireEvent.change(screen.getByLabelText("查询方式"), {
    target: { value: "0" },
  });
  fireEvent.change(screen.getByLabelText("起始月份"), {
    target: { value: "202601" },
  });
  fireEvent.change(screen.getByLabelText("截止月份"), {
    target: { value: "202601" },
  });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));

  expect(await screen.findByText("0")).toBeTruthy();
  expect(screen.getByText("不可计算")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "复核并导出 CSV" })).toBeNull();
  expect(directoryApi).toHaveBeenLastCalledWith(
    "applications/app/sources/source/breakdowns",
    "POST",
    expect.objectContaining({
      dimension_table: "orders",
      dimension_field: "type",
    }),
  );
});
