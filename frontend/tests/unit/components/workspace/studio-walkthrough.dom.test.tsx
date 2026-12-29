import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { StudioWalkthrough } from "@/components/workspace/skill-studio/studio-walkthrough";

afterEach(() => {
  cleanup();
  rs.restoreAllMocks();
});

test("空目录练习区分本次比较和草稿，重新练习不留状态，不发请求", () => {
  const fetcher = rs
    .spyOn(globalThis, "fetch")
    .mockRejectedValue(new Error("不应联网"));
  render(<StudioWalkthrough />);
  const press = (name: string) =>
    fireEvent.click(screen.getByRole("button", { name }));
  fireEvent.click(screen.getByText(/上手练习/));
  press("期末在岗人数");
  press("保留 11 月，标注待结账");
  expect(screen.getByText(/待结账，不补零/)).toBeTruthy();
  press("改成环比");
  press("只改本次试跑");
  expect(screen.getByText("本次试跑用环比，练习草稿默认同比。")).toBeTruthy();
  press("重新练习");
  press("月均在岗人数");
  press("改看完整的 10 月");
  expect(screen.getByText(/月均在岗人数与上年同期比较/)).toBeTruthy();
  press("改成环比");
  press("同步更新练习草稿");
  expect(screen.getByText("本次试跑用环比，练习草稿默认环比。")).toBeTruthy();
  expect(fetcher).not.toHaveBeenCalled();
});
