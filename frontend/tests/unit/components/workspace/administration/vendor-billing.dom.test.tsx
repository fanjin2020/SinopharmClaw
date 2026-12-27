import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { VendorBilling } from "@/components/workspace/administration/vendor-billing";
import { directoryApi } from "@/core/organization/directory";
import {
  parseVendorCopy,
  vendorExample,
} from "@/core/organization/vendor-billing";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
rs.mock("sonner", () => ({ toast: { success: rs.fn(), error: rs.fn() } }));

afterEach(() => {
  cleanup();
  rs.restoreAllMocks();
  rs.clearAllMocks();
});

const month = "2025-02";
const bill = vendorExample(month);
const terms = { ...bill, rate: null, sealed: true };
const item = {
  category: "price",
  method: "aggregate",
  reason: "折后金额不同",
  expected: "0.001",
  actual: "0.000940",
  vendor: bill.rows,
  platform: [
    {
      run_id: "RUN-01",
      call_id: "CALL-01",
      inputs: 100,
      outputs: 20,
      cache: 25,
    },
  ],
  billed: bill.rows[0],
  measured: bill.rows[0],
};

test("粘贴的资料有额外敏感字段或选错月份时，浏览器先拒绝", () => {
  const unmasked = { ...bill, rows: [{ ...bill.rows[0], prompt: "secret" }] };
  expect(() => parseVendorCopy(JSON.stringify(unmasked), month)).toThrow(
    /脱敏/,
  );
  expect(() => parseVendorCopy(JSON.stringify(bill), "2025-01")).toThrow(
    /账期/,
  );
});

test("预览后改动副本撤销确认，导入需复核摘要，处理差异只提交结论和凭证", async () => {
  const api = rs.mocked(directoryApi);
  const confirm = rs
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValue(true);
  const history = {
    items: [{ ...terms, ...item, id: "check-1" }],
    count: 1,
    page_size: 20,
  };
  const preview = {
    digest: "test-digest",
    existing: false,
    terms,
    items: [item],
  };
  api
    .mockResolvedValueOnce({ count: 0, items: [], page_size: 20 })
    .mockResolvedValueOnce(preview)
    .mockResolvedValueOnce(preview)
    .mockResolvedValueOnce({ added: 1 })
    .mockResolvedValueOnce(history)
    .mockResolvedValueOnce({ success: true })
    .mockResolvedValue(history);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <VendorBilling month={month} viewer="admin" />
    </QueryClientProvider>,
  );
  expect(api).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("厂商账单对账与差异处理"));
  await screen.findByText("暂无导入记录");
  const input = screen.getByLabelText("脱敏账单副本");
  fireEvent.change(input, { target: { value: JSON.stringify(bill) } });
  fireEvent.click(screen.getByText("预览厂商对账"));
  fireEvent.click(await screen.findByText("确认导入脱敏副本"));
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledTimes(2);
  fireEvent.change(input, { target: { value: JSON.stringify(bill, null, 2) } });
  expect(screen.queryByText("确认导入脱敏副本")).toBeNull();
  fireEvent.click(screen.getByText("预览厂商对账"));
  fireEvent.click(await screen.findByText("确认导入脱敏副本"));
  const reference = await screen.findByLabelText("差异处理凭证");
  expect(api).toHaveBeenCalledWith("billing/vendor/import", "POST", {
    bill,
    digest: "test-digest",
    redacted: true,
  });
  expect(screen.getByText(/CALL-01/)).toBeTruthy();
  expect(screen.getByText(/原行 L-001/)).toBeTruthy();
  fireEvent.change(reference, { target: { value: "CHECK-02" } });
  fireEvent.click(screen.getByText("登记处理"));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("billing/vendor/check-1/resolve", "POST", {
      decision: "verified",
      reference: "CHECK-02",
    }),
  );
});
