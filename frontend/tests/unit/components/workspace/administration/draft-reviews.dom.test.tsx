import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import {
  ShadowRegression,
  StructureRemap,
} from "@/components/workspace/administration/applications/draft-reviews";
import { knowledgePayload } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));

afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("影子回归只关联已检查的草稿，编辑后将结果标为待复测", async () => {
  const api = rs.mocked(directoryApi);
  api.mockResolvedValueOnce({
    enabled: true,
    cases: [{ id: "case", question: "一月收入" }],
  });
  api.mockResolvedValueOnce({
    id: "report",
    status: "changed",
    direction: "up",
    expires_at: "2099-01-01T00:00:00Z",
  });
  const onAccept = rs.fn();
  const draft = {
    tables: {},
    relations: [],
    revision: 3,
    scanned_at: "2026-01-01",
  };
  const payload = knowledgePayload(draft);
  const { rerender } = render(
    <ShadowRegression
      path="applications/app/sources/source"
      payload={payload}
      disabled={false}
      onAccept={onAccept}
    />,
  );
  fireEvent.change(await screen.findByLabelText("标准问答用例"), {
    target: { value: "case" },
  });
  fireEvent.click(screen.getByRole("button", { name: "运行影子回归" }));
  fireEvent.click(
    await screen.findByRole("button", { name: "关联至本次发布" }),
  );
  expect(onAccept).toHaveBeenCalledWith("report", payload);
  rerender(
    <ShadowRegression
      path="applications/app/sources/source"
      payload={knowledgePayload({ ...draft, revision: 4 })}
      disabled={false}
      onAccept={onAccept}
    />,
  );
  expect(screen.getByText("草稿已更改，请重新运行回归。")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "关联至本次发布" })).toBeNull();
});

test("重映射预览互斥候选，再提交版本与影响摘要", async () => {
  const api = rs.mocked(directoryApi);
  api.mockResolvedValueOnce({
    revision: 3,
    generation: "generation",
    requires_key_review: [],
    candidates: [
      {
        table: "ledger",
        previous: "a",
        replacement: "new",
        previous_type: "INT",
        replacement_type: "INT",
      },
      {
        table: "ledger",
        previous: "b",
        replacement: "new",
        previous_type: "INT",
        replacement_type: "INT",
      },
    ],
  });
  const preview = {
    metrics: ["收入"],
    affected: ["收入"],
    role_review: [],
    authorization: {
      stamp: "snapshot",
      roles: 1,
      grants: 0,
      assets: 0,
      bindings: 0,
      joint: 0,
      names: [],
    },
  };
  api.mockResolvedValueOnce(preview);
  api.mockResolvedValueOnce({ ...preview, draft: { revision: 4 } });
  const onApplied = rs.fn();
  render(
    <StructureRemap
      path="applications/app/sources/source"
      revision={3}
      disabled={false}
      onApplied={onApplied}
      onBusy={rs.fn()}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "查看扫描到的替换候选" }));
  const [first, second] =
    await screen.findAllByRole<HTMLInputElement>("checkbox");
  fireEvent.click(first!);
  expect(second?.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "预览草稿补丁" }));
  expect(onApplied).not.toHaveBeenCalled();
  fireEvent.click(
    await screen.findByRole("button", { name: "确认保存重映射草稿" }),
  );
  await waitFor(() => expect(onApplied).toHaveBeenCalledWith({ revision: 4 }));
  expect(api).toHaveBeenLastCalledWith(
    "applications/app/sources/source/remap/apply",
    "POST",
    {
      revision: 3,
      mappings: [{ table: "ledger", previous: "a", replacement: "new" }],
      impact_stamp: "snapshot",
    },
  );
});

test("影子回归支持一键批量回归与同量纲单位归一化提示", async () => {
  const api = rs.mocked(directoryApi);
  api.mockResolvedValueOnce({
    enabled: true,
    cases: [
      { id: "c1", question: "一月收入" },
      { id: "c2", question: "二月收入" },
    ],
  });
  api.mockResolvedValueOnce({
    enabled: true,
    summary: {
      total: 2,
      equal: 1,
      changed: 0,
      missing: 0,
      incomparable: 1,
      denied: 0,
    },
    items: [
      {
        case_id: "c1",
        question: "一月收入",
        id: "r1",
        status: "equal",
        metric: "收入",
        old_unit: "元",
        new_unit: "万元",
        unit_normalized: true,
        expires_at: "2099-01-01T00:00:00Z",
      },
      {
        case_id: "c2",
        question: "二月收入",
        status: "incomparable",
        reason: "跨量纲",
      },
    ],
  });
  const onAccept = rs.fn();
  const payload = knowledgePayload({
    tables: {},
    relations: [],
    revision: 3,
    scanned_at: "2026-01-01",
  });
  render(
    <ShadowRegression
      path="applications/app/sources/source"
      payload={payload}
      disabled={false}
      onAccept={onAccept}
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "批量回归全部用例（2）" }),
  );
  expect(
    await screen.findByText(/批量回归汇总：共 2 条 · 一致 1/),
  ).toBeTruthy();
  expect(screen.getByText(/单位已归一化（元 → 万元）/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "关联此结果" }));
  expect(onAccept).toHaveBeenCalledWith("r1", payload);
});
