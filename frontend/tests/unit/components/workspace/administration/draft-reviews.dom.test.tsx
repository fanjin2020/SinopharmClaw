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
      path="source"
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
      path="source"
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
      path="source"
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
  expect(api).toHaveBeenLastCalledWith("source/remap/apply", "POST", {
    revision: 3,
    mappings: [{ table: "ledger", previous: "a", replacement: "new" }],
    impact_stamp: "snapshot",
  });
});
