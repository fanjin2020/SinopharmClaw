import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { PublishedMetricPreview } from "@/components/workspace/administration/applications/published-metric-preview";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("财季累计仅提交截止年月并保留关账要求", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({ metrics: [{ name: "营业额" }], companies: [] })
    .mockResolvedValueOnce({ answer: "QTD · 当前期间：已关账" });
  render(<PublishedMetricPreview path="applications/a/sources/s" />);
  fireEvent.click(screen.getByRole("button", { name: "读取本人可用指标" }));
  const mode = await screen.findByLabelText("期间口径");
  fireEvent.change(mode, { target: { value: "QTD" } });
  expect(screen.queryByLabelText("起始年月")).toBeNull();
  fireEvent.change(screen.getByLabelText("截止年月"), {
    target: { value: "202605" },
  });
  fireEvent.click(screen.getByLabelText("仅使用已关账期间"));
  fireEvent.click(screen.getByRole("button", { name: "执行真数试算" }));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "applications/a/sources/s/metric-preview",
      "POST",
      expect.objectContaining({
        mode: "QTD",
        start: null,
        end: 202605,
        closed_only: true,
      }),
    ),
  );
  expect(await screen.findByText("QTD · 当前期间：已关账")).toBeTruthy();
});
