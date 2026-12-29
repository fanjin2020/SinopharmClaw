import { afterEach, expect, rs, test } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";

import { api } from "@/components/workspace/skill-studio/api";
import { CatalogStart } from "@/components/workspace/skill-studio/catalog-start";

rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const source = { source_id: "s", metric: "收入", name: "收入", unit: "元" };
const asset = { ...source, version: 1, stale: false, enabled: true };

test("无已发布指标时链接到本应用数据源和指标中心，不推荐同步", async () => {
  rs.mocked(api).mockResolvedValueOnce({ choices: [], history: [] });
  render(<CatalogStart app="sales & ops" onRegistry={rs.fn()} />);
  expect(
    (await screen.findByRole("link", { name: "去数据源" })).getAttribute(
      "href",
    ),
  ).toBe("/workspace/admin/applications?app=sales+%26+ops&view=sources");
  expect(
    screen.getByRole("link", { name: "去指标中心" }).getAttribute("href"),
  ).toBe("/workspace/admin/applications?app=sales+%26+ops&view=metrics");
  expect(screen.queryByRole("button", { name: /同步/ })).toBeNull();
  expect(api).toHaveBeenCalledWith(
    "/sales%20%26%20ops/registry",
    undefined,
    expect.any(AbortSignal),
  );
});

test("新来源和同单位失效指标仅提示前往资产管理，不直接写入", async () => {
  const onRegistry = rs.fn();
  rs.mocked(api).mockResolvedValueOnce({
    choices: [source, { name: "跨源", unit: "人", joint_id: "joint" }],
    history: [{ ...asset, stale: true }],
  });
  render(<CatalogStart app="ops" onRegistry={onRegistry} />);
  fireEvent.click(
    await screen.findByRole("button", { name: "前往同步已发布指标" }),
  );
  expect(onRegistry).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledTimes(1);
});

test("新版本已登记、停用或单位变更时不引导重复同步", async () => {
  const joint = { name: "跨源", unit: "人", joint_id: "joint" };
  rs.mocked(api).mockResolvedValueOnce({
    choices: [source, joint],
    history: [
      { ...asset, version: 2, enabled: false },
      { ...asset, stale: true },
      { ...joint, version: 1, unit: "户", stale: true },
    ],
  });
  render(<CatalogStart app="ops" onRegistry={rs.fn()} />);
  expect(
    await screen.findByRole("button", { name: "核对已登记资产" }),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: /同步/ })).toBeNull();
});

test("切换应用时旧请求被取消，失败不误判为空，重试只加载当前应用", async () => {
  let finish!: (value: unknown) => void;
  rs.mocked(api)
    .mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
    .mockRejectedValueOnce(new Error("internal"))
    .mockResolvedValueOnce({ choices: [source], history: [] });
  const view = render(<CatalogStart app="old" onRegistry={rs.fn()} />);
  view.rerender(<CatalogStart app="new" onRegistry={rs.fn()} />);
  expect(rs.mocked(api).mock.calls[0]?.[2]?.aborted).toBe(true);
  expect((await screen.findByRole("alert")).textContent).not.toContain(
    "internal",
  );
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await screen.findByRole("button", { name: /同步/ });
  await act(async () => finish({ choices: [], history: [] }));
  expect(screen.queryByRole("link")).toBeNull();
  expect(rs.mocked(api).mock.calls.map(([path]) => path)).toEqual([
    "/old/registry",
    "/new/registry",
    "/new/registry",
  ]);
});
