import { afterEach, expect, test, rs } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { KnowledgeEditor } from "@/components/workspace/administration/applications/knowledge-editor";
import { enUS } from "@/core/i18n/locales/en-US";
import type {
  Application,
  BusinessField,
  Knowledge,
  Source,
} from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

rs.mock(
  "@/components/workspace/administration/applications/enterprise-glossary",
  () => ({ EnterpriseGlossary: () => null, GlossaryRulesForm: () => null }),
);
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));

afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("派生维度能按字段类型编辑并与同一版本草稿保存", async () => {
  const textField: BusinessField = {
    label: "状态",
    aliases: "",
    type: "TEXT",
    unique: false,
    numeric: false,
    enabled: true,
  };
  const initial: Knowledge = {
    revision: 4,
    scanned_at: "2026-01-01",
    tables: {
      orders: {
        label: "订单",
        enabled: true,
        mode: "code",
        company_key: "company",
        fields: {
          company: { ...textField, label: "公司编码" },
          status: textField,
          amount: {
            ...textField,
            label: "金额",
            numeric: true,
            type: "NUMERIC(12, 2)",
            unit: "元",
          },
        },
      },
    },
    relations: [],
    metrics: [],
  };
  rs.mocked(directoryApi).mockResolvedValue({ revision: 5 });
  render(
    <KnowledgeEditor
      app={{ id: "a" } as Application}
      source={
        {
          id: "s",
          name: "订单库",
          kind: "database",
          connection: "postgresql",
        } as Source
      }
      initial={initial}
      initialTab="metrics"
      refresh={async () => undefined}
      close={rs.fn()}
    />,
  );

  const editor = within(screen.getByRole("region", { name: "派生维度" }));
  fireEvent.click(editor.getByRole("button", { name: "添加数值分桶" }));
  const numeric = within(editor.getByRole("group", { name: /数值分桶/ }));
  fireEvent.change(numeric.getByLabelText("分组名称"), {
    target: { value: "金额分层" },
  });
  fireEvent.change(numeric.getByLabelText("类别"), {
    target: { value: "不足百元" },
  });
  fireEvent.change(numeric.getByLabelText("上限"), {
    target: { value: "100" },
  });

  fireEvent.click(editor.getByRole("button", { name: "添加枚举分桶" }));
  const enumGroup = within(editor.getByRole("group", { name: /枚举分桶/ }));
  expect(enumGroup.queryByRole("option", { name: "公司编码" })).toBeNull();
  fireEvent.change(enumGroup.getByLabelText("分组名称"), {
    target: { value: "处理阶段" },
  });
  fireEvent.change(enumGroup.getByLabelText("类别"), {
    target: { value: "已完成" },
  });
  fireEvent.change(enumGroup.getByLabelText("原值"), {
    target: { value: "done " },
  });

  expect(directoryApi).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "applications/a/sources/s/draft",
      "PUT",
      expect.objectContaining({
        revision: 4,
        derived_dimensions: [
          expect.objectContaining({
            name: "金额分层",
            kind: "numeric",
            field: "amount",
            unit: "元",
            buckets: [{ label: "不足百元", lower: null, upper: "100" }],
          }),
          expect.objectContaining({
            name: "处理阶段",
            kind: "enum",
            field: "status",
            buckets: [{ label: "已完成", values: ["done "] }],
          }),
        ],
      }),
    ),
  );
});
