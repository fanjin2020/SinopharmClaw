import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { CatalogReview } from "@/components/workspace/administration/applications/catalog-review";
import type { Source } from "@/core/organization/applications";

afterEach(cleanup);

test("复检卡展示临期、过期及恢复状态，手动重试受当前操作状态约束", () => {
  const retry = rs.fn();
  const review = {
    reference: "8abfd12ce144",
    failures: 2,
    category: "超时",
    last_success_at: "2026-12-23T02:00:00Z",
    remaining_seconds: 86400,
    recovered_at: null,
    alerting: true,
  };
  const card = (info: Source["review"], disabled = false) => (
    <CatalogReview
      source={{ review: info } as Source}
      disabled={disabled}
      retry={retry}
    />
  );
  const { rerender } = render(card(review));
  expect(screen.getByText(/连续失败 2 次（超时）/)).toBeTruthy();
  expect(screen.getByText(/核验剩余 24 小时/)).toBeTruthy();
  expect(screen.getByText(/核验编号 8abfd12ce144/)).toBeTruthy();
  expect(retry).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "重试核验" }));
  rerender(card({ ...review, remaining_seconds: 0 }, true));
  expect(screen.getByText(/核验已过期，暂停读取/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "重试核验" }));
  expect(retry).toHaveBeenCalledTimes(1);
  rerender(
    card({
      ...review,
      failures: 0,
      category: null,
      recovered_at: "2026-12-26T03:00:00Z",
      alerting: false,
    }),
  );
  expect(screen.getByText(/上次恢复/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "重试核验" })).toBeNull();
});
