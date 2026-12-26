import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { BillingPanel } from "@/components/workspace/administration/billing-panel";
import { DeliveryPanel } from "@/components/workspace/administration/delivery-panel";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
rs.mock("sonner", () => ({ toast: { success: rs.fn(), error: rs.fn() } }));
afterEach(() => {
  cleanup();
  rs.restoreAllMocks();
  rs.clearAllMocks();
});

test("未绑定账号只提交本月核账依据和费用公司，取消确认不写入", async () => {
  const api = rs.mocked(directoryApi);
  api.mockResolvedValue({
    review_queue: [
      { kind: "account", subject: "user-A", label: "待核对账号", revision: 0 },
    ],
    total: "0",
    records: 1,
    pending: 1,
    unassigned: 1,
    closed: false,
    rates: [],
    items: [],
  });
  const confirm = rs
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValue(true);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BillingPanel viewer="admin" />
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByText("费用归属与零调用核实"));
  fireEvent.change(screen.getByLabelText("费用公司编码"), {
    target: { value: "61003" },
  });
  fireEvent.change(screen.getByLabelText("核账凭证编号"), {
    target: { value: "INV-001" },
  });
  const button = screen.getByText("核定归属");
  fireEvent.click(button);
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(button);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("billing/review", "POST", {
      kind: "account",
      subject: "user-A",
      revision: 0,
      month: expect.stringMatching(/^\d{4}-\d{2}$/),
      reference: "INV-001",
      company_code: "61003",
    }),
  );
});

test("回调列表显示隔离标记，确认编号不一致时不清理", async () => {
  const api = rs.mocked(directoryApi);
  api.mockResolvedValue({
    service_running: true,
    enabled: true,
    writable: true,
    worker_online: false,
    pending: 0,
    oldest_seconds: 0,
    isolated: 1,
    items: [
      {
        delivery_id: "event-88",
        attempts: 6,
        isolated_at: 100,
        error_kind: "timeout",
        first_failure_at: 50,
      },
    ],
  });
  const prompt = rs
    .spyOn(window, "prompt")
    .mockReturnValueOnce("event-89")
    .mockReturnValue("event-88");
  render(
    <QueryClientProvider client={new QueryClient()}>
      <DeliveryPanel viewer="admin" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText("GitHub 回调与消费进程"));
  fireEvent.click(await screen.findByText("event-88"));
  expect(screen.getByText(/心跳缺失或过期/)).toBeTruthy();
  const clear = screen.getByText("清除载荷");
  fireEvent.click(clear);
  expect(prompt).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(clear);
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("channel-deliveries", "POST", {
      action: "clear",
      delivery_id: "event-88",
      confirmation: "event-88",
    }),
  );
});
